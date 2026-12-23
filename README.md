[English](README.md) | [Українська](README.uk.md) | [Español](README.es.md) | [Français](README.fr.md)

# odsync

Paste a OneDrive / SharePoint folder URL, pick a local directory, keep it in sync.
CLI, terminal UI and window. Each URL can feed several local directories and has its own hourly service. One Python file. Linux.

## Install

On Sunshine OS (from the `[sunshine]` repository, once published there):

    sudo pacman -S odsync

On Arch: download `PKGBUILD` and run `makepkg -si`. From source:

Needs Python 3.11+. The window needs PyQt6; CLI and TUI need nothing else.

    git clone https://github.com/tak0dan/odsync && cd odsync
    ln -s "$PWD/odsync.py" ~/.local/bin/odsync

## Use

    odsync login                  # sign in with your browser
    odsync add URL DIR [DIR...]   # URL = what the browser address bar shows
    odsync dirs N DIR [DIR...]    # replace the directories of entry N
    odsync enable N|all           # hourly service (systemd user timer), one per URL
    odsync disable N|all
    odsync sync                   # everything, in parallel (or: odsync sync 1 3)
    odsync sync --dry-run
    odsync list | remove N | status
    odsync tui
    odsync gui

On start it shows the state of each sign-in and offers to sign in again when one
has expired. Signing in: the browser ends on a blank page; copy its full address
and paste it into odsync.

## What it does to your files

- **One way**: online to local. It never uploads or changes anything online.
- It never deletes local files, including ones removed online.
- A file you edited stays. If it also changed online, the new version is saved
  next to it as `name.remote.ext`.

## Folders you cannot write to

When you add a directory outside your reach (say `/srv/share/docs`), odsync asks
for permission once, with whatever this machine has: polkit (`pkexec`, `run0`),
`sudo` or `doas` in the terminal, or a terminal window opened for the `sudo`
prompt. It only creates the directory or adds an ACL for your user; syncing never
runs as root.

## Sign-in and storage

odsync uses the public application ID of the
[abraunegg `onedrive` client](https://github.com/abraunegg/onedrive) and asks
for read-only access. If that client is already signed in on your machine, its
login is reused (its files are only read, and that login has whatever access you
gave the client). Tokens live in `~/.local/state/odsync/` (mode 0600), the folder
list in `~/.config/odsync/pairs.json`. Some organisations block third-party apps.

## Test

    python3 test_odsync.py
