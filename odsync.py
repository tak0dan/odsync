#!/usr/bin/env python3
"""odsync: one-way sync of OneDrive/SharePoint folders (by URL) into local folders.

Signs in itself, or reuses the login of the `onedrive` client. Never writes online, never deletes
local files, never overwrites a file you edited.
"""
import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

HOME = Path.home()
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config"))
PAIRS = CONFIG / "odsync/pairs.json"
STATE = Path(os.environ.get("XDG_STATE_HOME", HOME / ".local/state")) / "odsync"
CLIENT_ID = "d50ca740-c83f-4d1b-b616-12c519384f0c"  # the abraunegg `onedrive` client
GRAPH = "https://graph.microsoft.com/v1.0"
UNITS = CONFIG / "systemd/user"


GUI = False  # set by gui(): prefer graphical password prompts


class Error(Exception):
    pass


def load(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(path)


# --- Microsoft Graph -------------------------------------------------------

def fetch(req):
    """urlopen with retries for throttling and transient server errors."""
    for attempt in range(5):
        try:
            return urllib.request.urlopen(req, timeout=60)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 502, 503, 504) or attempt == 4:
                raise
            time.sleep(min(int(e.headers.get("Retry-After") or 2 ** attempt), 60))


AUTH = "https://login.microsoftonline.com/common/oauth2/v2.0"
REDIRECT = "https://login.microsoftonline.com/common/oauth2/nativeclient"
SCOPE = "Files.Read Files.Read.All Sites.Read.All offline_access"


def store_token(name, token):
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = STATE / f".token-{name}.{os.getpid()}-{threading.get_ident()}"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(token)
    tmp.replace(STATE / f"token-{name}")


def token_request(**fields):
    body = urllib.parse.urlencode({"client_id": CLIENT_ID, **fields}).encode()
    return json.load(fetch(urllib.request.Request(f"{AUTH}/token", body)))


def logins():
    """Names of known logins: our own plus those of the `onedrive` client."""
    return sorted({p.parent.name for p in CONFIG.glob("onedrive*/refresh_token")}
                  | {p.name.removeprefix("token-") for p in STATE.glob("token-*")})


def refresh(name):
    """(status, access token or None); status is 'ok', 'expired' or 'offline'."""
    status = "expired"
    # our copy first (rotated or from relog); the client's file is only ever read
    for src in (STATE / f"token-{name}", CONFIG / name / "refresh_token"):
        if not src.exists():
            continue
        try:
            r = token_request(grant_type="refresh_token", refresh_token=src.read_text().strip())
        except urllib.error.HTTPError as e:
            if e.code not in (400, 401):
                status = "offline"
            continue
        except OSError:
            return "offline", None
        if r.get("refresh_token"):
            store_token(name, r["refresh_token"])
        return "ok", r["access_token"]
    return status, None


def auth_status():
    return [(name, refresh(name)[0]) for name in logins()]


def login_url():
    return f"{AUTH}/authorize?" + urllib.parse.urlencode({
        "client_id": CLIENT_ID, "response_type": "code", "redirect_uri": REDIRECT,
        "scope": SCOPE, "prompt": "login"})


def login_finish(name, response):
    """Exchange the address the browser landed on after sign-in."""
    code = urllib.parse.parse_qs(urllib.parse.urlsplit(response.strip()).query).get("code")
    if not code:
        raise Error("that address has no sign-in code; copy the whole address of the blank page")
    try:
        r = token_request(grant_type="authorization_code", code=code[0], redirect_uri=REDIRECT)
    except urllib.error.HTTPError as e:
        raise Error(f"sign-in failed (HTTP {e.code}); the code is single-use and short-lived, retry") from None
    store_token(name, r["refresh_token"])


LOGIN_HELP = ("Sign in in the browser. When it shows a blank page, copy that page's full address "
              "and paste it here.")


def login_cli(name):
    print(f"\n{LOGIN_HELP}\n\n{login_url()}\n")
    webbrowser.open(login_url())
    login_finish(name, input("Address: "))
    print("signed in")


def check_auth():
    """Print login status; offer to sign in again where needed."""
    state = auth_status()
    for name, status in state:
        print(f"login {name}: {status}")
    todo = [name for name, status in state if status == "expired"] if state else ["odsync"]
    if not state:
        print("not signed in")
    for name in todo:
        if sys.stdin.isatty() and input(f"Sign in again for '{name}'? [y/N] ").lower() == "y":
            try:
                login_cli(name)
            except (Error, OSError) as e:
                print(f"error: {e}")


def tokens():
    """An access token for every working login."""
    out = [token for name in logins() if (token := refresh(name)[1])]
    if not out:
        raise Error("no working OneDrive login (offline or expired). Run `odsync login`.")
    return out


def get(url, token):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    return json.load(fetch(req))


def canonical(url):
    """Turn a browser address (…?id=/personal/x/Documents/dir) into the folder's own URL."""
    url = url.strip()
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" or not p.netloc:
        raise Error("not an https:// URL")
    ident = urllib.parse.parse_qs(p.query).get("id", [""])[0]
    if ident.startswith(("/personal/", "/sites/", "/teams/")):
        return f"https://{p.netloc}{urllib.parse.quote(ident)}"
    return url


def share_item(token, url):
    sid = "u!" + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    return get(f"{GRAPH}/shares/{sid}/driveItem", token)


def resolve(url):
    """Return (token, driveItem) for a folder URL, trying every login."""
    target = urllib.parse.urlsplit(canonical(url))
    parts = target.path.rstrip("/").split("/")
    last = None
    for token in tokens():
        # A subfolder of a shared folder is refused directly: find the shared parent, then descend.
        for cut in range(len(parts), 1, -1):
            try:
                item = share_item(token, urllib.parse.urlunsplit(
                    target._replace(path="/".join(parts[:cut]))) if cut < len(parts) else target.geturl())
                if cut < len(parts):
                    drive = item["parentReference"]["driveId"]
                    item = get(f"{GRAPH}/drives/{drive}/items/{item['id']}:/{'/'.join(parts[cut:])}", token)
            except urllib.error.HTTPError as e:
                last = last or e
                continue
            if "folder" not in item:
                raise Error("that URL is a file, not a folder")
            return token, item
    raise Error(f"cannot open that URL (HTTP {last.code}). Is it shared with your account?")


def walk(token, drive, item_id, prefix=""):
    """Yield (relative path, driveItem) for every file below a folder."""
    url = f"{GRAPH}/drives/{drive}/items/{item_id}/children"
    while url:
        page = get(url, token)
        for it in page["value"]:
            name = it["name"]
            if name in ("", ".", "..") or "/" in name or "\0" in name:
                continue  # remote names are untrusted
            if "folder" in it:
                yield from walk(token, drive, it["id"], f"{prefix}{name}/")
            elif "file" in it:
                yield prefix + name, it
        url = page.get("@odata.nextLink")


# --- sync ------------------------------------------------------------------

def download(item, target, mtime):
    tmp = target.with_name(f".{target.name[:200]}.odsync-part")
    tmp.unlink(missing_ok=True)
    try:
        # pre-authenticated URL: deliberately no Authorization header
        with fetch(item["@microsoft.graph.downloadUrl"]) as r, open(tmp, "xb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        if tmp.stat().st_size != item["size"] and not target.suffix.lower().startswith((".doc", ".xls", ".ppt")):
            raise Error("incomplete download")  # SharePoint rewrites Office files, so sizes differ there
        if target.exists():
            tmp.chmod(target.stat().st_mode & 0o7777)
        os.utime(tmp, (mtime, mtime))
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def apply(rel, item, dest, state, dry=False):
    """Bring one file up to date. Returns None, 'new', 'updated' or 'conflict'."""
    target = dest / rel
    if target.is_symlink() or not target.parent.resolve().is_relative_to(dest.resolve()):
        raise Error("path goes through a symlink, skipped")
    tag = item.get("cTag") or item.get("eTag")
    stamp = item.get("fileSystemInfo", item)["lastModifiedDateTime"]
    mtime = datetime.fromisoformat(stamp).timestamp()
    seen = state.get(rel)
    result, out = "new", target
    if target.exists():
        st = target.stat()
        if seen and seen["tag"] == tag:
            return None  # remote unchanged; local edits stay
        if seen and seen["size"] == st.st_size and seen["mtime"] == st.st_mtime_ns:
            result = "updated"
        elif st.st_size == item["size"] and abs(st.st_mtime - mtime) < 2:
            if not dry:
                state[rel] = {"tag": tag, "size": st.st_size, "mtime": st.st_mtime_ns}
            return None  # already the same file, adopt it
        else:
            result = "conflict"
            out = target.with_name(f"{target.stem}.remote{target.suffix}")
            if out.is_symlink():
                raise Error("conflict copy is a symlink, skipped")
    if dry:
        return result
    out.parent.mkdir(parents=True, exist_ok=True)
    download(item, out, mtime)
    st = out.stat()
    state[rel] = {"tag": tag, "size": -1 if result == "conflict" else st.st_size, "mtime": st.st_mtime_ns}
    return result


def state_path(url, directory):
    return STATE / f"{hashlib.sha256(f'{url}\0{directory}'.encode()).hexdigest()[:16]}.json"


@contextlib.contextmanager
def lock(entry_id):
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / f"{entry_id}.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Error("a sync of this folder is already running") from None
        yield


def sync_pair(pair, dry=False, log=print):
    """One URL into each of its directories."""
    name = pair["name"]
    try:
        with lock(pair["id"]):
            token, root = resolve(pair["url"])
            files = list(walk(token, root["parentReference"]["driveId"], root["id"]))
            ok = True
            for directory in pair["dirs"]:
                try:
                    ok &= sync_dir(pair, files, directory, dry, log)
                except (Error, OSError) as e:
                    log(f"[{name}] ERROR {directory}: {e}")
                    ok = False
            return ok
    except (Error, OSError) as e:
        log(f"[{name}] ERROR: {e}")
        return False


def sync_dir(pair, files, directory, dry, log):
    name, dest = pair["name"], Path(directory)
    if not dry:
        dest.mkdir(parents=True, exist_ok=True)
    state_file = state_path(pair["url"], directory)
    state = load(state_file, {})
    count = {"new": 0, "updated": 0, "conflict": 0, "failed": 0}
    try:
        for rel, item in files:
            try:
                result = apply(rel, item, dest, state, dry)
            except (Error, OSError, KeyError) as e:
                count["failed"] += 1
                log(f"[{name}] FAILED {dest / rel}: {e}")
                continue
            if result:
                count[result] += 1
                log(f"[{name}] {result}: {dest / rel}")
    finally:
        if not dry:
            save(state_file, state)  # keep progress if interrupted
    log(f"[{name}] {directory}: {'dry run, ' if dry else ''}" + ", ".join(f"{v} {k}" for k, v in count.items()))
    return not count["failed"]


def sync(pairs, dry=False, log=print):
    """Sync several entries in parallel. True if all succeeded."""
    if not pairs:
        log("nothing to sync")
        return True
    with ThreadPoolExecutor(4) as pool:
        return all(list(pool.map(lambda p: sync_pair(p, dry, log), pairs)))


# --- write access ----------------------------------------------------------

def writable(path):
    """Can we create files at path (or create path itself)?"""
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return p.is_dir() and os.access(p, os.W_OK | os.X_OK)


def elevators(cmd):
    """Ways available right now to run cmd as root, best first."""
    if os.geteuid() == 0:
        return [cmd]
    graphical = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    tty = sys.stdin is not None and sys.stdin.isatty()
    polkit = [[t, *cmd] for t in ("pkexec", "run0") if graphical and shutil.which(t)]
    term = [[t, *cmd] for t in ("sudo", "doas") if tty and shutil.which(t)]
    out = polkit + term if GUI or not tty else term + polkit
    if graphical and shutil.which("sudo"):
        if os.environ.get("SUDO_ASKPASS"):
            out.append(["sudo", "-A", *cmd])
        # last resort: a terminal window that shows the sudo prompt
        for t, flag in ((os.environ.get("TERMINAL"), "-e"), ("xdg-terminal-exec", None), ("kitty", None),
                        ("foot", None), ("alacritty", "-e"), ("konsole", "-e"), ("gnome-terminal", "--"),
                        ("xterm", "-e")):
            if t and shutil.which(t):
                flags = {"konsole": ["--nofork", "-e"], "gnome-terminal": ["--wait", "--"]}.get(t, [flag] if flag else [])
                out.append([t, *flags, "sh", "-c", f"sudo {shlex.join(cmd)} || {{ echo failed; sleep 5; }}"])
                break
    return out


def ensure_writable(directory):
    """Ask for root once to hand the user write access; syncing itself never runs as root."""
    if writable(directory):
        return
    path = Path(directory)
    if len(path.parts) <= 2:
        raise Error(f"{directory} is a system directory; pick a folder inside it")
    uid = str(os.getuid())
    if not path.exists():
        cmd = ["install", "-d", "-o", uid, "-g", str(os.getgid()), str(path)]
    elif path.is_dir():
        cmd = ["setfacl", "-R", "-P", "-m", f"u:{uid}:rwX,d:u:{uid}:rwX", str(path)]
    else:
        raise Error(f"{directory} is not a directory")
    print(f"{directory} is not writable by you, asking for permission: {shlex.join(cmd)}", file=sys.stderr)
    for attempt in elevators(cmd):
        code = subprocess.run(attempt).returncode
        if writable(directory):
            return
        if code == 126 and attempt[0] == "pkexec":
            break  # the user dismissed the dialog: do not nag with another prompt
    raise Error(f"no write access to {directory}. Run as root: {shlex.join(cmd)}")


# --- entries and their services --------------------------------------------

def clean_dirs(dirs):
    out = [str(Path(d.strip()).expanduser().resolve()) for d in dirs if d.strip()]
    if not out:
        raise Error("directory is empty")
    return list(dict.fromkeys(out))


def check_free(pairs, dirs, owner=None):
    for p in pairs:
        if p is not owner and (taken := set(p["dirs"]) & set(dirs)):
            raise Error(f"{taken.pop()} already belongs to '{p['name']}'")


def add(url, dirs):
    """New entry, or more directories for the entry that already has this URL."""
    dirs = clean_dirs(dirs)
    pairs = load(PAIRS, [])
    entry = next((p for p in pairs if canonical(p["url"]) == canonical(url)), None)
    check_free(pairs, dirs, entry)
    name = entry["name"] if entry else resolve(url)[1]["name"]  # fail on a bad URL before any password prompt
    for d in dirs:
        ensure_writable(d)
    if entry:
        entry["dirs"] = list(dict.fromkeys(entry["dirs"] + dirs))
    else:
        entry = {"id": secrets.token_hex(4), "name": name, "url": url.strip(), "dirs": dirs}
        pairs.append(entry)
    save(PAIRS, pairs)
    return entry["name"]


def entry_at(pairs, index):
    if not 0 <= index < len(pairs):
        raise Error("no such entry, see `odsync list`")
    return pairs[index]


def set_dirs(index, dirs):
    pairs = load(PAIRS, [])
    entry, dirs = entry_at(pairs, index), clean_dirs(dirs)
    check_free(pairs, dirs, entry)
    for d in dirs:
        ensure_writable(d)
    entry["dirs"] = dirs
    save(PAIRS, pairs)


def remove(index):
    pairs = load(PAIRS, [])
    gone = entry_at(pairs, index)
    if service_state(gone) != "off":
        service(gone, False)
    pairs.pop(index)
    save(PAIRS, pairs)
    return gone


def systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def write_units():
    UNITS.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()
    (UNITS / "odsync@.service").write_text(
        "[Unit]\nDescription=odsync: sync entry %i\n\n[Service]\nType=oneshot\n"
        f'ExecStart="{sys.executable}" "{script}" sync --id %i\nTimeoutStartSec=30min\n')
    (UNITS / "odsync@.timer").write_text(
        "[Unit]\nDescription=odsync: hourly sync of entry %i\n\n[Timer]\nOnCalendar=hourly\nPersistent=true\n"
        "RandomizedDelaySec=2min\n\n[Install]\nWantedBy=timers.target\n")
    systemctl("daemon-reload")


def service(entry, enable):
    """Turn the hourly service of one entry on or off."""
    if enable:
        write_units()
    r = systemctl("enable" if enable else "disable", "--now", f"odsync@{entry['id']}.timer")
    if r.returncode:
        raise Error(r.stderr.strip())


def service_state(entry):
    if systemctl("is-enabled", f"odsync@{entry['id']}.timer").returncode:
        return "off"
    failed = systemctl("is-failed", f"odsync@{entry['id']}.service").returncode == 0
    return "on, last run failed" if failed else "on"


def describe(i, p, state):
    return f"{i + 1}. [{state}] {p['name']} -> {', '.join(p['dirs'])}"


# --- TUI -------------------------------------------------------------------

def tui():
    import curses
    import readline  # noqa: F401  (lifts the 4095-char input() limit for long URLs)

    def outside(screen, fn):
        curses.endwin()
        try:
            fn()
            input("\nEnter to return...")
        except (Error, OSError) as e:
            input(f"error: {e}\nEnter to return...")
        except (KeyboardInterrupt, EOFError):
            pass
        screen.refresh()

    def ask_dirs():
        dirs = []
        while d := input("Local directory (empty line to finish): ").strip():
            dirs.append(d)
        return dirs

    def ask_add():
        url = input("OneDrive folder URL: ")
        print("added", add(url, ask_dirs()))

    def ask_edit(index):
        print("Current directories:", *load(PAIRS, [])[index]["dirs"], sep="\n  ")
        print("Type the full new list.")
        if dirs := ask_dirs():
            set_dirs(index, dirs)
            print("saved")

    def run(screen):
        curses.curs_set(0)
        sel = 0
        state = auth_status()
        expired = [n for n, st in state if st == "expired"] if state else ["odsync"]
        if expired:
            line = f"Login {', '.join(expired)} expired or missing. Sign in now? y/N"
            screen.addnstr(0, 0, line, screen.getmaxyx()[1] - 1, curses.A_BOLD)
            if screen.getch() == ord("y"):
                outside(screen, lambda: [login_cli(n) for n in expired])
                state = auth_status()
        while True:
            pairs = load(PAIRS, [])
            sel = max(0, min(sel, len(pairs) - 1))
            states = [service_state(p) for p in pairs]
            screen.erase()
            h, w = screen.getmaxyx()
            def line(y, text, attr=0):
                if 0 <= y < h - 1:
                    screen.addnstr(y, 0, text, w - 1, attr)
            line(0, "odsync   [on/off] = hourly service", curses.A_BOLD)
            line(1, "login: " + (", ".join(f"{n} {st}" for n, st in state) or "not signed in"))
            top = max(0, sel - (h - 5))
            for row, i in enumerate(range(top, min(len(pairs), top + h - 4))):
                line(2 + row, describe(i, pairs[i], states[i]), curses.A_REVERSE if i == sel else 0)
            if not pairs:
                line(2, "No folders yet. Press a to add one.")
            line(h - 2, "a add  e dirs  d remove  t service on/off  s sync  S all  n dry  l sign in  q quit")
            k = screen.getch()
            if k == ord("q"):
                return
            elif k in (curses.KEY_UP, ord("k")):
                sel -= 1
            elif k in (curses.KEY_DOWN, ord("j")):
                sel += 1
            elif k == ord("a"):
                outside(screen, ask_add)
            elif k == ord("d") and pairs:
                line(h - 2, f"Remove '{pairs[sel]['name']}' from the list? Files are kept. y/N".ljust(w))
                if screen.getch() == ord("y"):
                    remove(sel)
            elif k == ord("s") and pairs:
                outside(screen, lambda: sync([pairs[sel]]))
            elif k == ord("S"):
                outside(screen, lambda: sync(pairs))
            elif k == ord("n") and pairs:
                outside(screen, lambda: sync([pairs[sel]], dry=True))
            elif k == ord("l"):
                name = next((n for n, st in state if st == "expired"), "odsync")
                outside(screen, lambda: login_cli(name))
                state = auth_status()
            elif k == ord("e") and pairs:
                outside(screen, lambda: ask_edit(sel))
            elif k == ord("t") and pairs:
                outside(screen, lambda: service(pairs[sel], states[sel] == "off"))

    curses.wrapper(run)


# --- GUI -------------------------------------------------------------------

def gui():
    from PyQt6.QtCore import QObject, pyqtSignal
    from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
                                 QHeaderView, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
                                 QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

    class Bus(QObject):
        log = pyqtSignal(str)
        done = pyqtSignal()
        auth = pyqtSignal(list)

    global GUI
    GUI = True
    app = QApplication(sys.argv[:1])
    app.setDesktopFileName("odsync")
    win, bus = QWidget(), Bus()
    win.setWindowTitle("odsync")
    win.resize(820, 520)
    url, folder = QLineEdit(), QLineEdit()
    url.setPlaceholderText("Paste OneDrive / SharePoint folder URL")
    folder.setPlaceholderText("Local directories, separated by ;")
    table = QTableWidget(0, 4)
    table.setHorizontalHeaderLabels(["Folder", "Hourly service", "Local directories", "URL"])
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    table.horizontalHeader().setStretchLastSection(True)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    logbox = QPlainTextEdit(readOnly=True)
    buttons = {t: QPushButton(t) for t in ("Browse…", "Add", "Remove", "Directories…", "Enable service", "Disable service", "Sync selected", "Sync all")}

    def refresh():
        pairs = load(PAIRS, [])
        table.setRowCount(len(pairs))
        for r, p in enumerate(pairs):
            for c, text in enumerate((p["name"], service_state(p), "; ".join(p["dirs"]), p["url"])):
                table.setItem(r, c, QTableWidgetItem(text))
        table.resizeColumnToContents(0)
        table.resizeColumnToContents(1)
        table.setColumnWidth(2, 340)

    def selected():
        return sorted({i.row() for i in table.selectedIndexes()})

    def busy(on):
        for b in buttons.values():
            b.setEnabled(not on)

    def background(fn):
        busy(True)
        def work():
            try:
                fn()
            except (Error, OSError) as e:
                bus.log.emit(f"error: {e}")
            finally:
                bus.done.emit()
        threading.Thread(target=work, daemon=True).start()

    def on_add():
        u, d = url.text(), folder.text()
        background(lambda: bus.log.emit(f"added {add(u, d.split(';'))}"))

    def on_remove():
        rows = selected()[::-1]
        if rows and QMessageBox.question(win, "Remove", f"Remove {len(rows)} from the list? Local files are kept.") \
                == QMessageBox.StandardButton.Yes:
            background(lambda: [remove(r) for r in rows])

    def on_sync(everything):
        pairs = load(PAIRS, [])
        if not everything:
            pairs = [pairs[r] for r in selected()]
        background(lambda: sync(pairs, log=bus.log.emit))

    def on_service(enable):
        pairs = load(PAIRS, [])
        chosen = [pairs[r] for r in selected()]
        background(lambda: [service(p, enable) for p in chosen])

    def on_dirs():
        if not (rows := selected()):
            return
        text, ok = QInputDialog.getMultiLineText(win, "Local directories", "One per line:",
                                                 "\n".join(load(PAIRS, [])[rows[0]]["dirs"]))
        if ok:
            background(lambda: set_dirs(rows[0], text.splitlines()))

    bus.log.connect(logbox.appendPlainText)
    bus.done.connect(lambda: (busy(False), refresh()))
    def browse():
        if picked := QFileDialog.getExistingDirectory(win, "Local directory", str(HOME)):
            folder.setText("; ".join(filter(None, (folder.text(), picked))))

    buttons["Browse…"].clicked.connect(browse)
    buttons["Add"].clicked.connect(on_add)
    buttons["Remove"].clicked.connect(on_remove)
    buttons["Sync selected"].clicked.connect(lambda: on_sync(False))
    buttons["Sync all"].clicked.connect(lambda: on_sync(True))
    buttons["Directories…"].clicked.connect(on_dirs)
    buttons["Enable service"].clicked.connect(lambda: on_service(True))
    buttons["Disable service"].clicked.connect(lambda: on_service(False))

    layout = QVBoxLayout(win)
    layout.addWidget(url)
    for widgets in ((folder, buttons["Browse…"], buttons["Add"]), (table,),
                    (buttons["Remove"], buttons["Directories…"], buttons["Enable service"], buttons["Disable service"],
                     buttons["Sync selected"], buttons["Sync all"]), (logbox,)):
        row = QHBoxLayout()
        for w in widgets:
            row.addWidget(w)
        layout.addLayout(row)
    status = QLabel("Checking sign-in…")
    signin = QPushButton("Sign in")
    head = QHBoxLayout()
    head.addWidget(status, 1)
    head.addWidget(signin)
    layout.insertLayout(0, head)

    def check():
        threading.Thread(target=lambda: bus.auth.emit(auth_status()), daemon=True).start()

    def relog(name):
        app.clipboard().setText(login_url())
        webbrowser.open(login_url())
        address, ok = QInputDialog.getText(win, f"Sign in: {name}", f"{LOGIN_HELP}\n\n"
                                           "No browser window? The link is on your clipboard.")
        if ok and address:
            try:
                login_finish(name, address)
            except (Error, OSError) as e:
                logbox.appendPlainText(f"error: {e}")
            check()

    expired = []

    def on_auth(state):
        status.setText("Login: " + (", ".join(f"{n} {st}" for n, st in state) or "not signed in"))
        expired[:] = [n for n, st in state if st == "expired"] if state else ["odsync"]
        if expired and QMessageBox.question(
                win, "Sign in", f"Login '{expired[0]}' is expired or missing. Sign in now?") \
                == QMessageBox.StandardButton.Yes:
            relog(expired[0])

    bus.auth.connect(on_auth)
    signin.clicked.connect(lambda: relog(expired[0] if expired else "odsync"))
    refresh()
    win.show()
    check()
    return app.exec()


# --- CLI -------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(prog="odsync", description="One-way sync of OneDrive folders by URL.")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("add", help="add a folder URL with one or more local directories")
    a.add_argument("url")
    a.add_argument("dirs", nargs="+", metavar="dir")
    sub.add_parser("list", help="show configured folders")
    sub.add_parser("status", help="check sign-in, offer to sign in again")
    sub.add_parser("login", help="sign in").add_argument("name", nargs="?", default="odsync")
    sub.add_parser("remove", help="forget an entry (files are kept)").add_argument("number", type=int)
    s = sub.add_parser("sync", help="sync all, or the given numbers")
    s.add_argument("numbers", type=int, nargs="*")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--id", help=argparse.SUPPRESS)  # used by the service
    d = sub.add_parser("dirs", help="replace the directories of an entry")
    d.add_argument("number", type=int)
    d.add_argument("dirs", nargs="+", metavar="dir")
    for action in ("enable", "disable"):
        sub.add_parser(action, help=f"{action} the hourly service of entries").add_argument(
            "numbers", nargs="+", help="entry numbers, or 'all'")
    sub.add_parser("tui", help="terminal interface")
    sub.add_parser("gui", help="window")
    args = ap.parse_args(argv)
    try:
        pairs = load(PAIRS, [])
        if args.cmd in (None, "list", "add", "status"):
            check_auth()
        match args.cmd:
            case "status":
                pass
            case "login":
                if not args.name.replace("-", "").isalnum():
                    raise Error("login name: letters, digits and dashes only")
                login_cli(args.name)
            case "add":
                print("added", add(args.url, args.dirs))
            case "dirs":
                set_dirs(args.number - 1, args.dirs)
            case "list":
                for i, p in enumerate(pairs):
                    print(describe(i, p, service_state(p)))
            case "remove":
                print("removed", remove(args.number - 1)["name"])
            case "sync":
                chosen = [entry_at(pairs, n - 1) for n in args.numbers] or pairs
                if args.id:
                    chosen = [p for p in pairs if p["id"] == args.id]
                    if not chosen:
                        raise Error(f"no entry with id {args.id}")
                return 0 if sync(chosen, args.dry_run) else 1
            case "enable" | "disable":
                if args.numbers == ["all"]:
                    chosen = pairs
                elif all(n.isdigit() for n in args.numbers):
                    chosen = [entry_at(pairs, int(n) - 1) for n in args.numbers]
                else:
                    raise Error("give entry numbers, or 'all'")
                for p in chosen:
                    service(p, args.cmd == "enable")
                    print(f"{p['name']}: {service_state(p)}")
            case "tui":
                tui()
            case "gui":
                return gui()
            case _:
                ap.print_help()
    except (Error, OSError) as e:
        print(f"odsync: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
