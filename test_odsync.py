"""Run: python3 test_odsync.py — checks that sync never destroys local work. No network."""
import os
import tempfile
from pathlib import Path

import odsync

remote = {"data": b"one"}


def fake_download(item, target, mtime):
    target.write_bytes(remote["data"])
    os.utime(target, (mtime, mtime))


def item(tag, data):
    remote["data"] = data
    return {"cTag": tag, "size": len(data), "lastModifiedDateTime": "2026-01-01T00:00:00Z"}


odsync.download = fake_download
with tempfile.TemporaryDirectory() as tmp:
    dest, state = Path(tmp) / "d", {}
    dest.mkdir()
    f = dest / "a.txt"
    assert odsync.apply("a.txt", item("1", b"one"), dest, state) == "new"
    assert odsync.apply("a.txt", item("1", b"one"), dest, state) is None
    assert odsync.apply("a.txt", item("2", b"two!"), dest, state) == "updated"
    f.write_bytes(b"my edit")
    assert odsync.apply("a.txt", item("2", b"two!"), dest, state) is None
    assert odsync.apply("a.txt", item("3", b"three"), dest, state) == "conflict"
    assert f.read_bytes() == b"my edit" and (dest / "a.remote.txt").read_bytes() == b"three"
    assert odsync.apply("a.txt", item("4", b"four"), dest, state) == "conflict"
    assert f.read_bytes() == b"my edit"
    (dest / "out").symlink_to(tmp)
    for bad in ("out/x", "../x"):
        try:
            odsync.apply(bad, item("1", b"x"), dest, state)
        except odsync.Error:
            pass
        else:
            raise AssertionError(bad)
    assert not (Path(tmp) / "x").exists()
assert odsync.canonical("https://h/shared?id=%2Fpersonal%2Fu%2FDocuments%2Fa%20b&x=1") \
    == "https://h/personal/u/Documents/a%20b"
odsync.STATE = Path(tempfile.mkdtemp())
try:
    odsync.login_finish("t", "https://x/nativeclient?error=access_denied")
except odsync.Error:
    pass
else:
    raise AssertionError("accepted an address with no code")
assert "Files.ReadWrite" not in odsync.login_url()
# one URL, several directories, one service per entry
odsync.PAIRS = odsync.STATE / "pairs.json"
odsync.resolve = lambda url: ("tok", {"name": "f", "id": "r", "parentReference": {"driveId": "d"}})
calls = []
odsync.systemctl = lambda *a: (calls.append(a), type("R", (), {"returncode": 1 if a[0].startswith("is-") else 0})())[1]
odsync.UNITS = odsync.STATE / "units"
base = Path(tempfile.mkdtemp())
odsync.add("https://h/a", [str(base / "1"), str(base / "2")])
odsync.add("https://h/a", [str(base / "3")])
entry, = odsync.load(odsync.PAIRS, [])
assert len(entry["dirs"]) == 3
try:
    odsync.add("https://h/b", [str(base / "1")])
except odsync.Error:
    pass
else:
    raise AssertionError("shared a directory between entries")
odsync.walk = lambda *a: [("n.txt", item("1", b"multi"))]
assert odsync.sync([entry], log=lambda m: None)
assert all((base / d / "n.txt").read_bytes() == b"multi" for d in "123")
odsync.service(entry, True)
assert calls[-1] == ("enable", "--now", f"odsync@{entry['id']}.timer")
assert "sync --id %i" in (odsync.UNITS / "odsync@.service").read_text()
# elevation: pick whatever this machine offers, never for system directories
odsync.os.geteuid = lambda: 1000
odsync.shutil.which = lambda t: t if t in ("pkexec", "sudo", "xterm") else None
os.environ["WAYLAND_DISPLAY"] = "w"
odsync.GUI = True
ways = odsync.elevators(["true"])
assert ways[0] == ["pkexec", "true"] and ways[-1][0] == "xterm", ways
os.environ.pop("WAYLAND_DISPLAY")
os.environ.pop("DISPLAY", None)
assert all(w[0] not in ("pkexec", "xterm") for w in odsync.elevators(["true"]))
if os.getuid():
    try:
        odsync.ensure_writable("/etc")
    except odsync.Error:
        pass
    else:
        raise AssertionError("granted /etc")
print("ok")
