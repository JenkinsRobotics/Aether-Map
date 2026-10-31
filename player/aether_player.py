#!/usr/bin/env python3
"""Aether Map player — the output device's sync agent.

This process never draws a pixel. Chromium renders the show; systemd keeps both
alive. The player announces the device, pulls whatever show it has been
assigned, and serves it to the browser beside it on localhost.

Standard library only: a device should need nothing but python3.
"""

from __future__ import annotations

import argparse
import base64
import collections
import hashlib
import io
import ipaddress
import json
import os
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

POLL_INTERVAL_SECONDS = 15
TIMEOUT_SECONDS = 30
CONFIG_LOCK = threading.RLock()

# Remote management. A projector is often bolted somewhere nobody can reach, so
# everything a person would otherwise do at the device — update the player,
# restart, reboot, resync, change Wi-Fi or the host — arrives over the network.
PLAYER_FILES = ("aether_player.py", "aether_setup.py", "aether_receiver.py")
INSTALL_DIR = Path(__file__).resolve().parent
# Player software checks once a day; shows still arrive within seconds of a deploy,
# and Update player on the Players page fetches a new player at once.
UPDATE_INTERVAL_SECONDS = 24 * 60 * 60
# A new player is trusted once it has run this long and reached the host;
# until then install.sh's guard rolls it back if it keeps failing to start.
CONFIRM_AFTER_SECONDS = 60
STARTED = time.monotonic()
RECENT_LOG: collections.deque = collections.deque(maxlen=200)
WAKE = threading.Event()


# Which show-file versions this player will deploy. The renderer that actually
# draws them is the deployed app bundle, and its parser (aether-map's
# show-file.ts) migrates older files forward — so this is a sanity gate, not the
# authority, and it must not be narrower than that parser accepts. It went stale
# once: the document format moved to 3 and this list still said (1, 2), which
# made every current show fail to deploy with "unsupported layout". The test
# suite now reads show-file.ts and fails if the two disagree.
SUPPORTED_LAYOUT_VERSIONS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13)


try:
    import aether_receiver
    import aether_setup
except ImportError:  # pragma: no cover - only on an install that predates setup
    aether_setup = None


def log(message: str) -> None:
    """Diagnostics on stderr, unbuffered so `journalctl -f` is live.

    journald captures both streams, so nothing is lost by keeping stdout
    clean — and something is gained: a caller that reads this process's
    stdout for a value is not handed a log line instead.
    """
    RECENT_LOG.append(time.strftime("%Y-%m-%d %H:%M:%S ") + message)
    print(f"[aether-player] {message}", file=sys.stderr, flush=True)


def load_config(path: Path) -> dict:
    config = json.loads(path.read_text())
    # `server_url` is no longer required: a device installed from the
    # downloadable installer has never seen a host, and the setup wizard is
    # what asks for one.
    for key in ("device_id", "show_dir", "port"):
        if key not in config:
            raise SystemExit(f"{path}: missing required key {key!r}")
    config["server_url"] = str(config.get("server_url", "")).rstrip("/")
    config["_path"] = str(path)
    # A device provisioned before the wizard existed is already configured;
    # adopt it rather than marching it through setup on its next restart.
    if not config.get("setup_password"):
        config["setup_password"] = secrets.token_hex(6)
        save_config(config)
    if aether_setup and aether_setup.adopt(config):
        log("adopting an already-provisioned device; setup not required")
        save_config(config)
    return config


def save_config(config: dict) -> None:
    path = Path(config["_path"])
    stored = {k: v for k, v in config.items() if not k.startswith("_")}
    with CONFIG_LOCK:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as staging:
            json.dump(stored, staging, indent=2)
        Path(staging.name).replace(path)


# A large download in progress: reported in status, so a slow Pi reads as busy, not gone.
DOWNLOAD = {"name": "", "done": 0, "total": 0, "at": 0.0, "started": 0.0, "start_done": 0}
STALLED_SECONDS = 20
HEARTBEAT_SECONDS = 15


def _stream(config: dict, reply, target: Path) -> bytes:
    """Write a reply to `target` in pieces, checking in while it runs. A 206
    reply continues a partial file, so a dropped download resumes, not restarts."""
    resumed = target.stat().st_size if reply.status == 206 and target.is_file() else 0
    DOWNLOAD.update(name=target.name.removesuffix(".part"), done=resumed, total=resumed + int(reply.headers.get("Content-Length") or 0), at=time.monotonic(),
                    started=time.monotonic(), start_done=resumed)
    beat = time.monotonic()
    try:
        with target.open("ab" if resumed else "wb") as out:
            while chunk := reply.read(256 * 1024):
                out.write(chunk)
                DOWNLOAD["done"] += len(chunk)
                DOWNLOAD["at"] = time.monotonic()
                if time.monotonic() - beat > HEARTBEAT_SECONDS:
                    beat = time.monotonic()
                    _post_status(config)
    finally:
        DOWNLOAD.update(name="", done=0, total=0)
    return b""


def request(config: dict, path: str, *, data: bytes | None = None, timeout: int = TIMEOUT_SECONDS,
            auth: bool = True, quiet: bool = False, stream_to: Path | None = None) -> bytes | None:
    # Until setup names a host there is nothing to call. A device out of the
    # box now boots into the wizard, so this is the normal early state, not a
    # broken install.
    if not config.get("server_url"):
        return None
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if auth and config.get("token"):
        headers["Authorization"] = "Bearer " + config["token"]
    if stream_to is not None and stream_to.is_file() and stream_to.stat().st_size:
        # Ask for the rest; a host without ranges answers 200 and the file restarts.
        headers["Range"] = f"bytes={stream_to.stat().st_size}-"
    call = urllib.request.Request(
        config["server_url"] + path,
        data=data,
        headers=headers,
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(call, timeout=timeout) as reply:
            return reply.read() if stream_to is None else _stream(config, reply, stream_to)
    except urllib.error.HTTPError as error:
        # A deliberate refusal is different from an unavailable host. Never keep
        # showing a cached deployment after the host revokes its device/account.
        if path == "/api/map/device/show" and error.code in (401, 403, 404):
            log("show access revoked — stopping cached playback")
            return b'{"show":null}'
        if not quiet:
            log(f"{path} failed ({error})")
        return None
    except (urllib.error.URLError, OSError) as error:
        if not quiet:
            log(f"{path} failed ({error})")
        return None


def announce(config: dict) -> None:
    """Say hello, and collect the device token once someone has claimed us."""
    # Persist before any network request so retries/restarts prove the same
    # device, even if the host's initial response is lost.
    if not config.get("pairing_secret"):
        config["pairing_secret"] = secrets.token_urlsafe(32)
        save_config(config)
    body = json.dumps(
        {"device_id": config["device_id"], "name": config.get("name", config["device_id"]),
         "pairing_secret": config["pairing_secret"]}
    ).encode()
    raw = request(config, "/api/map/devices/announce", data=body)
    if raw is None:
        return
    try:
        reply = json.loads(raw)
    except ValueError:
        return
    config["_pairing"] = {"claimed": bool(reply.get("claimed")), "code": reply.get("code", "")}
    config["_contact"] = time.monotonic()
    if reply.get("claimed"):
        if reply.get("token") and reply["token"] != config.get("token"):
            config["token"] = reply["token"]
            save_config(config)
            log("claimed — device token stored")
    else:
        log(f"waiting to be claimed — pairing code {reply.get('code', '?')}")


def pull_show(config: dict) -> None:
    """Fetch the assigned show, its media and the app, and write them to disk.

    Everything lands locally so the device keeps running with the network gone.
    """
    if not config.get("token"):
        return
    raw = request(config, "/api/map/device/show")
    if raw is None:
        return
    try:
        payload = json.loads(raw)
    except ValueError:
        return

    root = Path(config["show_dir"])
    show_dir = deployed_directory(root)
    show = payload.get("show")
    if show is None:
        # An acknowledged Stop replaces the projection with black. A network
        # failure above deliberately keeps the last good show running offline.
        if config.get("document") or (show_dir / "layout.json").is_file():
            # Version 2 on purpose: the legacy single-output shape, which the
            # renderer's parser migrates. A blank scene is all this needs to say.
            write_layout(show_dir, {
                "version": 2, "output": {"width": 1920, "height": 1080},
                "media": [], "scenes": [{"id": "stopped", "name": "Stopped",
                    "durationS": 1, "surfaces": []}],
                "activeSceneId": "stopped", "playback": {"mode": "once"},
            })
            config.pop("document", None)
            config.pop("revision", None)
            save_config(config)
        return
    if not isinstance(show, dict):
        return
    if (show.get("id") == config.get("document")
            and show.get("revision") == config.get("revision")
            and (show_dir / "layout.json").is_file()):
        return
    try:
        layout = json.loads(base64.b64decode(show["layout_base64"]))
        if not isinstance(layout, dict) or layout.get("version") not in SUPPORTED_LAYOUT_VERSIONS:
            raise ValueError("unsupported layout")
    except (ValueError, KeyError, TypeError) as error:
        log(f"invalid layout ({error})")
        return
    log(f"deploying {show.get('name')} revision {show.get('revision')}")
    releases = root / ".releases"
    staging = None
    published = False
    pointer = root / ".current.part"
    try:
        releases.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="release-", dir=releases))
        # Retain old hashed assets for a renderer still finishing a request.
        # Media is immutable by stored filename; hard links avoid copying video.
        def copy_cached(source, target):
            if Path(source).relative_to(show_dir).parts[0] == "media":
                try:
                    os.link(source, target)
                    return target
                except OSError:
                    pass
            return shutil.copy2(source, target)

        if show_dir.is_dir():
            shutil.copytree(show_dir, staging, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(".releases", ".current", ".current.part", ".media"),
                            copy_function=copy_cached)
        # A native player plays one baked video: it downloads that file and nothing
        # else, no renderer and no source media. A browser player needs them all.
        native = NATIVE_MARK in _text(str(INSTALL_DIR / "kiosk.sh"))
        update_renderer = config.get("permissions", {}).get("allow_updates", True)
        if not native and (update_renderer or not (staging / "index.html").is_file()) and not fetch_app(config, staging):
            return
        wanted_files = native_files(layout, str(config.get("device_id", ""))) if native else [m.get("file", "") for m in layout.get("media", [])]
        for name in wanted_files:
            if not fetch_media(config, staging, name):
                return
        write_layout(staging, layout)
        # One same-filesystem rename publishes all bytes, after every download.
        pointer.unlink(missing_ok=True)
        pointer.symlink_to(staging.relative_to(root), target_is_directory=True)
        pointer.replace(root / ".current")
        published = True
        config["document"] = show.get("id")
        config["revision"] = show.get("revision")
        config["show_name"] = str(show.get("name") or "")
        save_config(config)
        log(f"deployed {show.get('name')}")
        # The published show holds its media now; keep the cache to what it uses.
        wanted = set(wanted_files)
        for cached in (root / ".media").glob("*"):
            if cached.name not in wanted:
                cached.unlink(missing_ok=True)
        # Keep the previous generation for already-open HTTP requests. Only
        # directories created by this publisher are eligible for cleanup.
        for old in releases.glob("release-*"):
            if old not in (staging, show_dir) and old.is_dir() and not old.is_symlink():
                shutil.rmtree(old)
    except OSError as error:
        log(f"deployment failed ({error})")
    finally:
        if staging is not None and not published:
            try:
                pointer.unlink(missing_ok=True)
            except OSError:
                pass
            shutil.rmtree(staging, ignore_errors=True)


def deployed_directory(root: Path) -> Path:
    """Resolve a complete release; legacy installations keep their old layout."""
    pointer = root / ".current"
    if pointer.is_symlink():
        target = pointer.resolve()
        if target.parent == (root / ".releases").resolve() and target.is_dir():
            return target
    return root


def write_layout(show_dir: Path, layout: dict) -> None:
    """The renderer polls this file; it must never read a partial deployment."""
    show_dir.mkdir(parents=True, exist_ok=True)
    target = show_dir / "layout.json"
    staging = show_dir / "layout.json.part"
    staging.write_text(json.dumps(layout, indent=2))
    staging.replace(target)


def fetch_app(config: dict, show_dir: Path) -> bool:
    # Streamed beside the release, so the screen can show its progress.
    bundle = show_dir.parent / (show_dir.name + "-app.zip")
    raw = request(config, "/api/map/app.zip", stream_to=bundle)
    if raw is None:
        bundle.unlink(missing_ok=True)
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(raw) if raw else bundle) as archive:
            if "index.html" not in archive.namelist():
                log("app bundle has no index.html")
                return False
            for name in archive.namelist():
                # These belong to deployment, not the frontend archive. In
                # particular, never overwrite a hard-linked cached media file.
                parts = Path(name).parts
                if not parts or parts[0] in ("media", "layout.json") or any(part.startswith(".") for part in parts):
                    log(f"refused reserved archive entry {name!r}")
                    return False
                # Never trust an archive path: keep every entry inside show_dir.
                target = (show_dir / name).resolve()
                if not target.is_relative_to(show_dir.resolve()):
                    log(f"refused archive entry {name!r}")
                    return False
            archive.extractall(show_dir)
    except (zipfile.BadZipFile, OSError) as error:
        log(f"app bundle failed ({error})")
        return False
    finally:
        bundle.unlink(missing_ok=True)
    return True


def fetch_media(config: dict, show_dir: Path, name: str) -> bool:
    if not name or "/" in name or name.startswith("."):
        log(f"refused media name {name!r}")
        return False
    target = show_dir / "media" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        return True
    # Finished files wait in a cache beside the releases, so a deployment that
    # fails partway resumes with what it already has instead of starting over.
    cached = Path(config.get("show_dir") or show_dir.parent) / ".media" / name
    if not cached.is_file():
        cached.parent.mkdir(parents=True, exist_ok=True)
        # Write beside and rename: a half-file must never reach the projector.
        part = cached.with_name(name + ".part")
        raw = request(config, "/api/map/media/" + name, stream_to=part)
        if raw is None:
            return False
        if raw:
            part.write_bytes(raw)
        part.replace(cached)
    try:
        os.link(cached, target)
    except OSError:
        shutil.copy2(cached, target)
    return True


def sync_forever(config: dict, stop: threading.Event, network=None) -> None:
    next_update = time.monotonic() + CONFIRM_AFTER_SECONDS
    while not stop.is_set():
        offer_setup_network(config, network)
        announce(config)
        pull_show(config)
        check_in(config)
        confirm_update(config)
        if time.monotonic() >= next_update:
            next_update = time.monotonic() + UPDATE_INTERVAL_SECONDS
            if update_player(config):
                restart_player()
        WAKE.wait(POLL_INTERVAL_SECONDS)
        WAKE.clear()


# --- Player self-update ------------------------------------------------------

def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def player_version(directory: Path | None = None) -> str:
    """A short fingerprint of the installed player, the same on every device."""
    digest = hashlib.sha256()
    for name in PLAYER_FILES:
        digest.update(name.encode() + b"\0" + _read(Path(directory or INSTALL_DIR) / name) + b"\0")
    return digest.hexdigest()[:12]


def update_player(config: dict, directory: Path | None = None, force: bool = False) -> bool:
    """Install the player the host serves, if it differs. True means restart now.

    The host's copies are the same public downloads install.sh fetches, over the
    same TLS trust. Every file must compile before any is replaced; the old ones
    are kept for install.sh's guard, which restores them if the new player keeps
    failing to start and remembers that version so it is not tried again.
    """
    directory = Path(directory or INSTALL_DIR)
    if not force and config.get("permissions", {}).get("allow_updates", True) is False:
        return False
    fresh = {}
    try:
        for index, name in enumerate(PLAYER_FILES):
            DOWNLOAD.update(name="player update", done=index, total=len(PLAYER_FILES))
            fresh[name] = request(config, "/api/map/" + name, auth=False, quiet=True)
    finally:
        DOWNLOAD.update(name="", done=0, total=0)
    for name, raw in fresh.items():
        if not raw or len(raw) > 1024 * 1024:
            return False
        try:
            compile(raw, name, "exec")
        except (SyntaxError, ValueError):
            log(f"refused player update: {name} is not valid Python")
            return False
    if b"def main(" not in fresh["aether_player.py"]:
        log("refused player update: aether_player.py has no entry point")
        return False
    if b"def update_player(" not in fresh["aether_player.py"]:
        # An older host's player cannot update itself, so installing it would
        # leave this device unreachable for updates for good.
        log("refused player update: it cannot update itself remotely")
        return False
    current = {name: _read(directory / name) for name in PLAYER_FILES}
    if fresh == current or fresh == {name: _read(directory / ".rejected" / name) for name in PLAYER_FILES}:
        return False
    old = player_version(directory)
    try:
        previous = directory / ".previous"
        previous.mkdir(exist_ok=True)
        for name, raw in current.items():
            if raw:
                (previous / name).write_bytes(raw)
        for name, raw in fresh.items():
            (directory / (name + ".part")).write_bytes(raw)
        (directory / ".update-pending").write_text("0")
        for name in fresh:
            (directory / (name + ".part")).replace(directory / name)
    except OSError as error:
        log(f"player update failed ({error})")
        return False
    log(f"player updated {old} → {player_version(directory)}; restarting")
    return True


def confirm_update(config: dict, directory: Path | None = None) -> None:
    marker = Path(directory or INSTALL_DIR) / ".update-pending"
    if (marker.exists() and time.monotonic() - STARTED >= CONFIRM_AFTER_SECONDS
            and config.get("_contact", 0) > STARTED):
        marker.unlink(missing_ok=True)
        log(f"player {player_version(directory)} confirmed")


def restart_player() -> None:
    """systemd restarts the service whenever it exits."""
    log("restarting player")
    os._exit(0)


# The show asks for at most one web window: a site such as a streaming service,
# opened by Chromium itself in its own profile and placed over its surface.
WEB_WINDOW: dict = {"wanted": None}


def _valid_web_window(wanted) -> dict | None:
    if wanted is None:
        return None
    if not isinstance(wanted, dict):
        raise ValueError("web window must be an object")
    url = wanted.get("url")
    if not isinstance(url, str) or not url.startswith("https://") or len(url) > 2048 or any(ord(c) <= 32 or c == "\x7f" for c in url):
        raise ValueError("web window needs an https address")
    rect = {}
    for key, low in (("x", 0), ("y", 0), ("width", 32), ("height", 32)):
        value = wanted.get(key)
        if type(value) is not int or not low <= value <= 16384:
            raise ValueError(f"web window {key} is out of range")
        rect[key] = value
    return {"url": url, **rect}


# Chromium otherwise asks on the projector to create a password keyring, which
# nobody at a projector wants and which blocks the screen until answered.
NO_KEYRING = "--password-store=basic"
DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name=Aether Map
Comment=Return to the show on this projector
Exec=systemctl --user restart aether-kiosk.service
Icon=video-display
Terminal=false
Categories=AudioVideo;
"""


def prepare_desktop(home: Path | None = None, install_dir: Path | None = None) -> None:
    """Make the desktop a way back to the show, on devices installed before these
    existed too: a launcher on the desktop and in the menu, and no keyring prompt."""
    home, install_dir = Path(home or Path.home()), Path(install_dir or INSTALL_DIR)
    try:
        kiosk = install_dir / "kiosk.sh"
        text = kiosk.read_text() if kiosk.is_file() else ""
        if text and NO_KEYRING not in text and "  --no-first-run \\\n" in text:
            kiosk.write_text(text.replace("  --no-first-run \\\n", f"  --no-first-run \\\n  {NO_KEYRING} \\\n", 1))
        for entry in (home / "Desktop" / "aether-map.desktop", home / ".local/share/applications/aether-map.desktop"):
            entry.parent.mkdir(parents=True, exist_ok=True)
            if not entry.is_file() or entry.read_text() != DESKTOP_ENTRY:
                entry.write_text(DESKTOP_ENTRY)
            entry.chmod(0o755)
    except OSError as error:
        log(f"desktop launcher not written ({error})")


def _user_systemctl(*argv: str) -> subprocess.CompletedProcess:
    env = {**os.environ}
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return subprocess.run(list(argv), env=env, capture_output=True, timeout=15, check=False)


def web_window(config: dict, wanted) -> None:
    """Open, move or close the web window. The kiosk's user manager carries the
    desktop environment, so the window runs there, beside the kiosk."""
    wanted = _valid_web_window(wanted)
    if wanted is not None and wanted == WEB_WINDOW["wanted"]:
        if _user_systemctl("systemctl", "--user", "is-active", "--quiet", "aether-web").returncode == 0:
            return
    else:
        _user_systemctl("systemctl", "--user", "stop", "aether-web")
    WEB_WINDOW["wanted"] = wanted
    if wanted is None:
        return
    browser = shutil.which("chromium") or shutil.which("chromium-browser") or "chromium"
    argv = ["systemd-run", "--user", "--unit=aether-web", "--collect", "--quiet", "--", browser,
            f"--app={wanted['url']}", f"--user-data-dir={INSTALL_DIR / 'web-profile'}", "--class=aether-web",
            # X11 is the protocol that lets a window choose its own position.
            "--ozone-platform=x11", f"--window-position={wanted['x']},{wanted['y']}",
            f"--window-size={wanted['width']},{wanted['height']}",
            "--no-first-run", "--noerrdialogs", "--autoplay-policy=no-user-gesture-required", NO_KEYRING]
    if config.get("permissions", {}).get("play_audio") is False:
        argv.append("--mute-audio")
    log(f"web window {urlsplit(wanted['url']).hostname} at {wanted['x']},{wanted['y']} {wanted['width']}x{wanted['height']}")
    _user_systemctl(*argv)


# Scene hotkeys: the player reads keyboards itself, so F1-F12 switch scenes
# whichever window has focus, a web window included.
KEY_EVENT = struct.Struct("llHHi")  # struct input_event: timeval, type, code, value
# Esc is the operator's way out: it stops the show for the home screen, and back.
KEY_NAMES = {**{59 + i: f"F{i + 1}" for i in range(10)}, 87: "F11", 88: "F12", 1: "Escape", 110: "Insert"}


def hotkeys_in(data: bytes) -> list[str]:
    keys = []
    for offset in range(0, len(data) - KEY_EVENT.size + 1, KEY_EVENT.size):
        _sec, _usec, kind, code, value = KEY_EVENT.unpack_from(data, offset)
        if kind == 1 and value == 1 and code in KEY_NAMES:  # EV_KEY press, not release or repeat
            keys.append(KEY_NAMES[code])
    return keys


class Hotkeys:
    """The latest press, numbered, for kiosks that wait on it."""

    def __init__(self):
        self.changed = threading.Condition()
        self.id, self.key = 0, None

    def press(self, key: str) -> None:
        with self.changed:
            self.id, self.key = self.id + 1, key
            self.changed.notify_all()

    def wait(self, after: int, timeout: float) -> dict:
        with self.changed:
            if after >= 0:
                self.changed.wait_for(lambda: self.id > after, timeout)
            if after >= 0 and self.id > after:
                return {"id": self.id, "key": self.key}
            return {"id": self.id, "key": None}


HOTKEYS = Hotkeys()


def watch_keyboards(stop: threading.Event) -> None:
    """Follow keyboards as they come and go, Bluetooth ones included."""
    watching: set[str] = set()

    def read(path: str) -> None:
        try:
            with open(path, "rb", buffering=0) as device:
                while not stop.is_set():
                    data = device.read(KEY_EVENT.size * 64)
                    if not data:
                        break
                    for key in hotkeys_in(data):
                        log(f"hotkey {key}")
                        HOTKEYS.press(key)
        except OSError:
            pass
        watching.discard(path)

    while not stop.is_set():
        for path in sorted(str(p) for p in Path("/dev/input").glob("event*")):
            if path not in watching and os.access(path, os.R_OK):
                watching.add(path)
                threading.Thread(target=read, args=(path,), daemon=True).start()
        stop.wait(5)


def reboot_device() -> None:
    log("rebooting")
    try:
        subprocess.run(["systemctl", "reboot"], check=True, timeout=30, capture_output=True)
    except (OSError, subprocess.SubprocessError) as error:
        log(f"reboot failed ({error})")


# --- Check-in and commands ---------------------------------------------------

def _text(path: str) -> str:
    try:
        return Path(path).read_text().strip("\0\n ")
    except OSError:
        return ""


def local_address(config: dict) -> str:
    """The address this device uses to reach the host (no packet is sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((urlsplit(config.get("server_url", "")).hostname or "192.0.2.1", 9))
            return probe.getsockname()[0]
    except (OSError, ValueError):
        return ""


def device_status(config: dict) -> dict:
    root = Path(config["show_dir"])
    release = deployed_directory(root)
    try:
        free = shutil.disk_usage(root if root.exists() else "/").free // (1024 * 1024)
    except OSError:
        free = None
    try:
        temperature = round(int(_text("/sys/class/thermal/thermal_zone0/temp")) / 1000, 1)
    except ValueError:
        temperature = None
    try:
        system_uptime = int(float(_text("/proc/uptime").split()[0]))
    except (ValueError, IndexError):
        system_uptime = None
    os_name = next((line.split("=", 1)[1].strip('"') for line in _text("/etc/os-release").splitlines()
                    if line.startswith("PRETTY_NAME=")), "")
    problems = ("failed", "refused", "invalid")
    return {
        "player_version": player_version(),
        "download": download_status(),
        # Plays baked video natively instead of rendering shows in a browser.
        "native": NATIVE_MARK in _text(str(INSTALL_DIR / "kiosk.sh")),
        "kiosk_note": kiosk_mode()["note"],
        "playing": native_playing(),
        "app_release": release.name if release != root else "",
        "show": {"id": config.get("document"), "revision": config.get("revision")},
        "uptime_s": int(time.monotonic() - STARTED),
        "system_uptime_s": system_uptime,
        "disk_free_mb": free,
        "temperature_c": temperature,
        "model": _text("/proc/device-tree/model"),
        "os": os_name,
        "hostname": socket.gethostname(),
        "address": local_address(config),
        "permissions": config.get("permissions") or {},
        "last_error": next((line for line in reversed(RECENT_LOG) if any(word in line for word in problems)), ""),
        "update_pending": (INSTALL_DIR / ".update-pending").exists(),
        "render": render_health(),
    }


# The show page's own report of what it draws; None until it has sent one.
RENDER = {"report": None, "at": 0.0}


def valid_render_health(report) -> dict:
    """A frame rate, WebGL support and the page's last error; anything else is refused."""
    if not isinstance(report, dict) or set(report) != {"fps", "webgl", "error"}:
        raise ValueError("render health")
    fps, webgl, error = report["fps"], report["webgl"], report["error"]
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not 0 <= fps <= 1000:
        raise ValueError("fps")
    if not isinstance(webgl, bool) or not isinstance(error, str) or len(error) > 300:
        raise ValueError("render health")
    return {"fps": round(fps), "webgl": webgl, "error": error}


def render_health():
    if RENDER["report"] is None:
        return None
    return {**RENDER["report"], "age_s": int(time.monotonic() - RENDER["at"])}


def download_status() -> dict | None:
    if not DOWNLOAD["name"]:
        return None
    if DOWNLOAD["name"] == "player update":
        return {"name": "player update", "kind": "player", "done": DOWNLOAD["done"], "total": DOWNLOAD["total"]}
    return {"name": DOWNLOAD["name"], "kind": "renderer" if DOWNLOAD["name"].endswith("-app.zip") else "media",
            "stalled": time.monotonic() - DOWNLOAD["at"] > STALLED_SECONDS,
            "mb_per_s": round((DOWNLOAD["done"] - DOWNLOAD["start_done"]) / 1048576 / max(1.0, time.monotonic() - DOWNLOAD["started"]), 2),
            "done_mb": round(DOWNLOAD["done"] / 1048576, 1),
            "total_mb": round(DOWNLOAD["total"] / 1048576, 1) if DOWNLOAD["total"] else None}


# The native kiosk's report that VLC is on screen: its counterpart of render health.
NATIVE_PLAYING = {"video": "", "at": 0.0}


def native_playing() -> dict | None:
    if not NATIVE_PLAYING["video"] or time.monotonic() - NATIVE_PLAYING["at"] > 60:
        return None
    return {"video": NATIVE_PLAYING["video"], "age_s": int(time.monotonic() - NATIVE_PLAYING["at"])}


# When Studio last answered a check-in: the menu's "connected" is this, not a guess.
CONTACT = {"at": 0.0}
ONLINE_SECONDS = 60


def menu_status(config: dict) -> dict:
    """What the on-screen menu tells someone standing at the projector."""
    contact = CONTACT["at"]
    try:
        temperature = round(int(_text("/sys/class/thermal/thermal_zone0/temp")) / 1000, 1)
    except ValueError:
        temperature = None
    return {
        "server": urlsplit(str(config.get("server_url") or "")).hostname or "",
        "online": bool(contact) and time.time() - contact < ONLINE_SECONDS,
        "contact_age_s": int(time.time() - contact) if contact else None,
        "show": config.get("show_name") or "", "revision": config.get("revision"),
        "address": local_address(config), "temperature_c": temperature,
        "player_version": player_version(), "render": render_health(), "download": download_status(), "kiosk": kiosk_mode(),
        "updated_age_s": int(time.time() - (config.get("last_update") or {}).get("at", 0)) if config.get("last_update") else None,
    }


# The menu's buttons are the remote commands, run here instead of from Studio.
MENU_ACTIONS = ("sync", "update", "reload", "reboot")


def player_flags(config: dict) -> dict:
    """What remote commands ask of the screen, read by the start page."""
    return {"identify": time.time() < config.get("_identify_until", 0),
            "reload": config.get("_reload", 0), "name": config.get("name", ""), "menu": menu_status(config)}


def reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/api/map/ping", timeout=10) as reply:
            return reply.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def run_command(config: dict, kind: str, args: dict) -> tuple[bool, str, object]:
    """Carry out one command. Returns (ok, detail, what to do after reporting)."""
    if kind == "sync":
        config.pop("revision", None)
        WAKE.set()
        return True, "syncing now", None
    if kind == "update":
        if update_player(config, force=True):
            config["last_update"] = {"version": player_version(), "at": time.time()}
            save_config(config)
            return True, f"updated to player {player_version()}; restarting it now", restart_player
        return True, f"up to date: player {player_version()} is the newest", None
    if kind == "restart":
        return True, "restarting player", restart_player
    if kind == "reboot":
        return True, "rebooting", reboot_device
    if kind == "reload":
        config["_reload"] = config.get("_reload", 0) + 1
        return True, "reloading the display", None
    if kind == "identify":
        seconds = max(1, min(120, int(args.get("seconds", 20)) if str(args.get("seconds", 20)).isdigit() else 20))
        config["_identify_until"] = time.time() + seconds
        return True, f"identifying for {seconds} s", None
    if kind == "logs":
        lines = max(1, min(200, int(args.get("lines", 100)) if str(args.get("lines", 100)).isdigit() else 100))
        return True, "\n".join(list(RECENT_LOG)[-lines:])[-8000:], None
    if kind == "set_server":
        url = aether_setup.valid_server_url(str(args.get("url", ""))) if aether_setup else None
        if not url:
            return False, "not a valid host address", None
        if not reachable(url):
            return False, f"could not reach {url}; keeping {config.get('server_url')}", None
        config["server_url"] = url
        save_config(config)
        return True, f"now using {url}", None
    if kind == "set_permissions":
        known = aether_setup.PERMISSIONS if aether_setup else {}
        merged = {**known, **(config.get("permissions") or {})}
        merged.update({key: value for key, value in args.items() if key in known and isinstance(value, bool)})
        config["permissions"] = merged
        config["_reload"] = config.get("_reload", 0) + 1
        save_config(config)
        return True, "permissions saved; display awake applies after the next reboot", None
    if kind == "add_wifi":
        ssid, password = str(args.get("ssid", "")), str(args.get("password", ""))
        if not 0 < len(ssid.encode()) <= 32 or (password and not 8 <= len(password) <= 63):
            return False, "a network name and an 8 to 63 character password are required", None
        # Saved, not joined: switching networks remotely would cut this device off
        # if the details were wrong. It connects whenever this network is in range
        # and the current one is not.
        command = ["nmcli", "connection", "add", "type", "wifi", "con-name", "aether-" + ssid[:24],
                   "ssid", ssid, "connection.autoconnect", "yes"]
        if password:
            command += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as error:
            return False, f"could not save the network ({error})", None
        if result.returncode != 0:
            return False, (result.stderr or result.stdout or "nmcli failed").strip()[:500], None
        return True, f"saved {ssid}; used when it is in range", None
    return False, f"unknown command {kind}", None


def check_in(config: dict) -> None:
    """Report status, collect commands, and report their results.

    Hosts without remote management answer nothing here, which is harmless.
    A command's id is saved as done before it runs, so a reboot whose report
    was lost is acknowledged again rather than repeated.
    """
    if not config.get("token"):
        return
    raw = _post_status(config)
    if raw is None:
        return
    try:
        commands = json.loads(raw).get("commands") or []
    except (ValueError, AttributeError):
        return
    after = []
    done = config.setdefault("done_commands", [])
    for command in commands if isinstance(commands, list) else []:
        if not isinstance(command, dict) or not isinstance(command.get("id"), str):
            continue
        ident = command["id"]
        if ident in done:
            if not any(result["id"] == ident for result in config.setdefault("_results", [])):
                config["_results"].append({"id": ident, "ok": True, "detail": "already done"})
            continue
        done.append(ident)
        del done[:-50]
        save_config(config)
        args = command.get("args") if isinstance(command.get("args"), dict) else {}
        try:
            ok, detail, then = run_command(config, str(command.get("type", "")), args)
        except Exception as error:  # A bad command must never stop playback.
            ok, detail, then = False, f"failed ({error})", None
        log(f"command {command.get('type')}: {detail.splitlines()[0] if detail else ''}")
        config.setdefault("_results", []).append({"id": ident, "ok": ok, "detail": detail})
        if then:
            after.append(then)
    if after or config.get("_results"):
        _post_status(config)
    for then in after:
        then()


def _post_status(config: dict) -> bytes | None:
    results = list(config.get("_results", []))
    body = json.dumps({"status": device_status(config), "results": results}).encode()
    raw = request(config, "/api/map/device/status", data=body, timeout=10, quiet=True)
    if raw is not None:
        CONTACT["at"] = time.time()
        config["_results"] = [result for result in config.get("_results", []) if result not in results]
    return raw


def offer_setup_network(config: dict, network=None) -> bool:
    """With no network of its own, the Pi becomes one so it can be set up.

    A projector has no keyboard, so a device that cannot reach a host is
    otherwise a dead end: nothing to type on, nothing to talk to. Raising its
    own access point is what makes the box turnkey — the operator joins it
    from a phone and finishes setup there.

    Returns whether the access point is up, so the caller can say so. Does
    nothing once the device has a network, including one it just joined.
    """
    network = network or (aether_setup.NetworkManager(password=config.get("setup_password", "")) if aether_setup else None)
    if network is None:
        return False
    if config.get("setup_complete"):
        # A configured projector with no network is a projector waiting for
        # the router to come back, still playing its last good show. Taking
        # its wifi down to raise an access point nobody is looking for would
        # turn an outage into an outage plus a lost show.
        return False
    status = network.status()
    if status.get("connected"):
        return False
    if status.get("hotspot"):
        return True
    raised, detail = network.hotspot(True)
    log(f"no network; setup access point {'up' if raised else 'failed: ' + detail}")
    return raised


def output_for_device(show_dir: Path, device_id: str) -> str:
    """Which output in the deployed show this device is the projector for.

    A show can drive several projectors, and each output names the paired
    device it plays on. Without this every Pi opened the renderer with no
    output id and drew `outputs[0]` — so a second device on the same show
    projected the first one's scene and its own binding did nothing.

    Falls back to "", which the renderer reads as "the show's first output":
    that is what a single-projector show wants, and what every show deployed
    before outputs named their devices already relied on.
    """
    try:
        layout = json.loads((show_dir / "layout.json").read_text())
    except (OSError, ValueError):
        return ""
    outputs = layout.get("outputs")
    if not isinstance(outputs, list):
        return ""
    for output in outputs:
        if isinstance(output, dict) and output.get("deviceId") == device_id:
            return str(output.get("id") or "")
    return ""


# Available even before the React bundle is deployed. Only the public pairing
# code is exposed here; the device token remains inside the daemon.
PLAYER_START_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>Aether Map — Player</title><style>
html,body{margin:0;background:#000;color:#fff;font:600 30px system-ui;height:100%}
body{display:grid;place-content:center;text-align:center;padding:3vh 5vw;box-sizing:border-box}
#pairing-qr{width:min(36vh,320px);height:min(36vh,320px);margin:0 auto;background:white}
#pairing-guidance{max-width:80vw;font-size:20px;overflow-wrap:anywhere}
strong{font-size:64px;letter-spacing:4px}
.detail{font:32px ui-monospace,monospace;color:#8ad;margin-top:8px}
/* A TV menu: sized to the screen, big tiles, arrows and Enter, readable on a keystoned wall. */
body[data-home="1"]>h1,body[data-home="1"]>#code,body[data-home="1"]>#status,body[data-home="1"]>#detail,body[data-home="1"]>#hint{display:none}
#menu{position:fixed;inset:0;z-index:4;display:flex;flex-direction:column;justify-content:center;gap:3vh;padding:5vh 7vw;box-sizing:border-box;
  background:radial-gradient(120% 90% at 15% 0%,#14213d 0%,#000 65%);text-align:left}
#menu[hidden]{display:none}
#menu-head{display:flex;align-items:baseline;gap:2vw;font:800 6.5vh system-ui;letter-spacing:-.02em}
#menu-head small{font:600 3.2vh system-ui;color:#8ab4ff}
#menu-status{white-space:pre-line;font:600 2.8vh/1.55 system-ui;color:#d6deea;margin:0}
#menu-tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:3vh 2.4vw}
#menu-tiles button{height:21vh;border:0;border-radius:2.6vh;background:#1b2130;color:#fff;font:700 3.8vh system-ui;cursor:pointer;
  display:flex;flex-direction:column;align-items:center;justify-content:center;gap:1.4vh;transition:transform .12s,background .12s,box-shadow .12s}
#menu-tiles button span{font-size:7vh;line-height:1}
#menu-tiles button:focus,#menu-tiles button:hover{outline:none;background:#1f6feb;transform:scale(1.05);box-shadow:0 0 0 .7vh #fff}
#result{position:fixed;inset:0;z-index:6;display:grid;place-items:center;background:rgba(0,0,0,.6)}#result[hidden]{display:none}
#result-card{width:min(62vw,1000px);box-sizing:border-box;padding:5vh 4vw 4vh;border-radius:3vh;background:#fff;color:#111;text-align:center}
#result-icon{width:17vh;height:17vh;margin:0 auto 3vh;border-radius:50%;border:.9vh solid #1f6feb;color:#1f6feb;display:grid;place-items:center;font:800 10vh system-ui}
#result.bad #result-icon,#result.warn #result-icon{border-color:#d1242f;color:#d1242f}
#result-buttons{display:flex;gap:2vw}#result-buttons button{flex:1}
#result-yes{padding:2.8vh;border:0;border-radius:2vh;background:#d1242f;color:#fff;font:800 4.6vh system-ui;cursor:pointer}
#result-yes:focus{outline:.6vh solid #111;outline-offset:.4vh}#result-yes[hidden]{display:none}
#result.warn #result-ok{background:#e8ebf0;color:#111}
#result-title{font:800 7vh system-ui;margin:0 0 1.5vh;letter-spacing:-.02em}#result-detail{font:600 3.8vh/1.3 system-ui;color:#555;margin:0 0 4.5vh;overflow-wrap:anywhere}#result-detail:empty{display:none}
#result-ok{width:100%;padding:2.8vh;border:0;border-radius:2vh;background:#1f6feb;color:#fff;font:800 4.6vh system-ui;cursor:pointer}
#result-ok:focus{outline:.6vh solid #111;outline-offset:.4vh}#result-ok[hidden]{display:none}.keys{font:600 2.6vh system-ui;color:#aab4c3;margin:0}
/* A deployment arriving: progress over whatever is on screen, never a blank wall. */
#download{position:fixed;left:50%;bottom:6vh;transform:translateX(-50%);z-index:5;width:min(64vw,1000px);box-sizing:border-box;padding:3vh 3vw;
  border-radius:2.4vh;background:rgba(10,14,24,.92);text-align:left}#download[hidden]{display:none}
#download-title{font:800 4vh system-ui;margin:0 0 2vh}#download-bar{height:1.8vh;border-radius:1vh;background:#2a3142;overflow:hidden}
#download-fill{height:100%;width:0;background:#1f6feb;transition:width .5s}#download-detail{font:600 2.8vh system-ui;color:#c9d2e0;margin:1.6vh 0 0}
#hint{position:fixed;right:24px;bottom:16px;z-index:5;margin:0;padding:8px 16px;border-radius:8px;background:rgba(0,0,0,.6);font-size:18px}
</style></head><body><h1>Aether Map</h1><strong id="code"></strong>
<p id="status">Starting…</p><p id="detail" class="detail"></p>
<img id="pairing-qr" hidden alt="Scan to pair this player"/><p id="pairing-guidance" hidden></p>
<div id="menu" hidden><div id="menu-head">Aether Map <small id="menu-name"></small></div><p id="menu-status"></p>
<div id="menu-tiles"><button id="menu-play" onclick="pressed('Escape')"><span>▶</span>Play show</button>
<button onclick="menuAction('reload')"><span>↻</span>Restart show</button>
<button onclick="menuAction('sync')"><span>⬇</span>Get latest show</button>
<button onclick="menuAction('update')"><span>⬆</span>Update player</button>
<button onclick="confirmAction('reboot')"><span>⏻</span>Restart device</button>
<button onclick="confirmAction('exit')"><span>↖</span>Exit to desktop</button></div>

<p class="keys">Arrows choose · Enter selects · Esc plays the show · The Aether Map icon on the desktop brings this back</p></div>
<div id="result" hidden role="alertdialog" aria-labelledby="result-title"><div id="result-card"><div id="result-icon"></div>
<h2 id="result-title"></h2><p id="result-detail"></p>
<div id="result-buttons"><button id="result-yes" hidden>Yes</button><button id="result-ok" onclick="closeResult()">OK</button></div></div></div>
<div id="download" hidden><p id="download-title">Downloading a new show</p><div id="download-bar"><div id="download-fill"></div></div><p id="download-detail"></p></div>
<p id="hint" hidden>Esc · menu</p><script>
// This screen has no keyboard. While setup is unfinished it says what to join
// and where to go; the operator answers on a phone.
const SAY={wifi:['Set up this projector','Join the Wi-Fi network below, then open the address in a browser.'],
server:['Continue setup on your phone','Open the address below to point this projector at your host.'],
name:['Continue setup on your phone','Open the address below to name this projector.'],
permissions:['Continue setup on your phone','Open the address below to finish setup.']};
let reloadMark,webWindow='null',home=false;
const $=id=>document.getElementById(id);
// A pressed tile always answers in a pop-up: working, then done or what went wrong, with OK.
// Big words, one short line: read from across a room on a tilted wall.
const DOING={reload:'Restarting show',sync:'Getting latest show',update:'Checking for updates',reboot:'Restarting device'};
const version=d=>(String(d).match(/[0-9a-f]{12}/)||[''])[0];
const DONE={reload:()=>['Show restarted',''],sync:()=>['Checking now','The new show plays as soon as it arrives'],reboot:()=>['Restarting','Back in about a minute'],
update:d=>/^updated/.test(d)?['Updated','Restarting the player'+(version(d)?' · '+version(d):'')]:['Up to date','Player '+version(d)]};
let resultFrom=null;
function showResult(state,title,detail,onYes){const box=$('result');if(!box)return;
if(box.hidden)resultFrom=document.activeElement;box.hidden=false;box.className=state==='bad'||state==='warn'?state:'';
$('result-icon').textContent=state==='busy'?'…':state==='bad'?'✕':state==='warn'?'!':'✓';$('result-title').textContent=title;$('result-detail').textContent=detail;
const yes=$('result-yes'),ok=$('result-ok');yes.hidden=!onYes;yes.onclick=onYes||null;ok.textContent=onYes?'No':'OK';
ok.hidden=state==='busy';if(state!=='busy')ok.focus?.();}
// Stopping the show takes a yes; No is chosen, so a stray Enter changes nothing.
const ASK={reboot:['Restart the device?','The show stops for about a minute'],exit:['Exit to desktop?','The Aether Map icon brings the show back']};
function confirmAction(action){const [title,line]=ASK[action];showResult('warn',title,line,()=>{if(action==='exit'){closeResult();exitKiosk();}else menuAction(action);});}
function closeResult(){const box=$('result');if(box)box.hidden=true;resultFrom?.focus?.();}
const resultOpen=()=>$('result')&&!$('result').hidden;
function menuAction(action){showResult('busy',DOING[action]||'Working','');
fetch('/menu-action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action})})
.then(r=>r.json()).then(r=>{const [title,line]=r.ok&&DONE[action]?DONE[action](r.detail||''):['Didn\u2019t work',r.detail||''];showResult(r.ok?'ok':'bad',title,line);})
.catch(()=>showResult('bad','No answer','Try again, or restart the device'));}
const ago=s=>s<90?s+' s ago':s<5400?Math.round(s/60)+' min ago':Math.round(s/3600)+' h ago';
// Someone at the projector needs to know at a glance whether this device is healthy.
function describe(m){if(!m)return'';return[
(m.online?'● Connected to ':'○ Not connected to ')+(m.server||'Aether Studio')+(m.online||m.contact_age_s==null?'':' · last contact '+ago(m.contact_age_s))+(m.online?'':' · playing its saved copy'),
'Show: '+(m.show||'none deployed')+(m.revision?' · revision '+m.revision:'')+(m.download?' · downloading '+m.download.done_mb+(m.download.total_mb?' of '+m.download.total_mb:'')+' MB':''),
'Display: '+(m.render?m.render.fps+' fps'+(m.render.webgl?'':' · no WebGL')+(m.render.error?' · '+m.render.error:''):'no report yet'),
'Address '+(m.address||'unknown')+(m.temperature_c!=null?' · '+m.temperature_c+' °C':'')+' · player '+m.player_version+(m.updated_age_s!=null?' (updated '+ago(m.updated_age_s)+')':''),
...(m.kiosk?[(m.kiosk.mode==='native'?'Native player (no browser)':'Browser player')+(m.kiosk.note?' · '+m.kiosk.note:'')]:[])].join('\\n');}
function exitKiosk(){fetch('/kiosk-exit',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}).catch(()=>{});}
// The show reports its web window; the player opens it over that rectangle.
// Hotkeys arrive the moment they are pressed; the show picks the scene.
// A key can arrive twice, from the keyboard device and from this page; act once.
let lastKey={key:'',at:0};
function pressed(key){const now=Date.now();if(key===lastKey.key&&now-lastKey.at<400)return;lastKey={key,at:now};
if(key==='Escape'&&resultOpen()){closeResult();return;}
if(key==='Escape'){home=!home;document.body.dataset.home=home?'1':'';
// Open at once, over the show, with Play show chosen so Enter or Esc resumes it.
if($('menu'))$('menu').hidden=!home;if(home){$('menu-play')?.focus?.();webWindow=JSON.stringify({window:null});
fetch('/web-window',{method:'POST',headers:{'Content-Type':'application/json'},body:webWindow}).catch(()=>{});}}
else if(!home)document.getElementById('saved-show')?.contentWindow?.postMessage({aetherHotkey:key},location.origin);}
(async function hotkeys(after){for(;;){try{const h=await(await fetch('/hotkey?after='+after,{cache:'no-store'})).json();if(typeof h.id!=='number')throw 0;
if(h.key)pressed(h.key);after=h.id;}
catch{await new Promise(r=>setTimeout(r,2000));}}})(-1);
// Without keyboard-device access (an older install), the focused page still hears keys.
// Arrows move between the menu's tiles, three to a row, as on a TV remote.
const MOVE={ArrowLeft:-1,ArrowRight:1,ArrowUp:-3,ArrowDown:3};
const browserKey=e=>{if(resultOpen()&&(e.key==='ArrowLeft'||e.key==='ArrowRight')){e.preventDefault();
const choices=[$('result-yes'),$('result-ok')].filter(b=>b&&!b.hidden);choices[(choices.indexOf(document.activeElement)+1)%choices.length]?.focus?.();return;}
if(home&&e.key in MOVE&&!resultOpen()){const tiles=[...document.querySelectorAll('#menu-tiles button')],at=tiles.indexOf(document.activeElement);
e.preventDefault();tiles[Math.min(tiles.length-1,Math.max(0,at<0?0:at+MOVE[e.key]))]?.focus();return;}
if(e.repeat||!(e.key==='Escape'||e.key==='Insert'||/^F([1-9]|1[0-2])$/.test(e.key)))return;e.preventDefault();pressed(e.key);};
document.addEventListener('keydown',browserKey,true);
// The show reports whether it is drawing; the player passes that to Studio.
window.addEventListener('message',e=>{if(e.origin!==location.origin||!e.data||!e.data.aetherHealth)return;
fetch('/render-health',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(e.data.aetherHealth)}).catch(()=>{});});
window.addEventListener('message',e=>{if(e.origin!==location.origin||!e.data||!('aetherWebWindow' in e.data))return;
const w=e.data.aetherWebWindow,r=devicePixelRatio||1;
const body=JSON.stringify({window:w&&{url:w.url,x:Math.round(w.x*r),y:Math.round(w.y*r),width:Math.round(w.width*r),height:Math.round(w.height*r)}});
if(body===webWindow&&!w)return;webWindow=body;
fetch('/web-window',{method:'POST',headers:{'Content-Type':'application/json'},body}).catch(()=>{});});
async function poll(){try{const r=await fetch('/player-status',{cache:'no-store'});
const s=await r.json();
// Remote commands from Aether Map: reload the display, or flash this
// projector's name so the right one is obvious from across the venue.
if(reloadMark===undefined)reloadMark=s.reload;else if(s.reload!==reloadMark){location.reload();return;}
let mark=document.getElementById('identify');
if(s.identify){if(!mark){mark=document.createElement('div');mark.id='identify';
  mark.style.cssText='position:fixed;inset:0;z-index:10;display:grid;place-content:center;text-align:center;background:#1f6feb;color:#fff;font:bold 14vh system-ui;border:3vh solid #fff;box-sizing:border-box';
  document.body.append(mark);}mark.textContent=s.name||'Aether Map';}
else if(mark)mark.remove();window.dispatchEvent(new CustomEvent('player-permissions',{detail:(s.setup||{}).permissions||{}}));const step=(s.setup||{}).step||'done';
const code=document.getElementById('code');
const status=document.getElementById('status');
const detail=document.getElementById('detail');
const qr=document.getElementById('pairing-qr'), guidance=document.getElementById('pairing-guidance');
const pairable=step==='done' && !s.claimed && !!s.code;
qr.hidden=!pairable || !s.pairingUrl;guidance.hidden=!pairable;
if(!qr.hidden){
  const image='/pairing.svg?code='+encodeURIComponent(s.code);
  if(qr.getAttribute('src')!==image)qr.src=image;
  guidance.textContent='Scan with your phone on the same network, then sign in and select Pair. '+new URL(s.pairingUrl).origin;
}else{qr.removeAttribute('src');guidance.textContent=s.pairingMessage||'';}

if(step!=='done' || !s.ready || !s.claimed)document.getElementById('saved-show')?.remove();
if($('menu'))$('menu').hidden=!(step==='done'&&s.ready&&s.claimed&&home);
if($('menu-status'))$('menu-status').textContent=describe(s.menu);
const dl=s.menu&&s.menu.download,box=$('download');
if(box){box.hidden=!dl;if(dl&&dl.kind==='player'){$('download-title').textContent='Updating the player';$('download-fill').style.width=Math.round(dl.done/dl.total*100)+'%';
  $('download-detail').textContent='File '+(dl.done+1)+' of '+dl.total;}else if(dl){$('download-title').textContent='Downloading a new show';const pct=dl.total_mb?Math.min(100,Math.round(dl.done_mb/dl.total_mb*100)):null;
  $('download-fill').style.width=(pct??25)+'%';
  $('download-detail').textContent=(dl.kind==='renderer'?'Show player':'Video')+' \u00b7 '+dl.done_mb+(dl.total_mb?' of '+dl.total_mb:'')+' MB'+(pct!=null?' \u00b7 '+pct+'%':'')+(dl.stalled?' \u00b7 waiting for the network':' \u00b7 '+dl.mb_per_s+' MB/s');}}
if($('menu-name'))$('menu-name').textContent=s.name||'';
if(step!=='done'){
  document.querySelector('h1').textContent=SAY[step][0];
  code.textContent=step==='wifi'&&s.setup.hotspot?s.setup.setup_ssid:'';
  status.textContent=SAY[step][1];
  detail.textContent=step==='wifi'&&s.setup.hotspot
    ?'Password: '+s.setup.setup_password+' · Open http://192.168.4.1:'+location.port+'/setup'
    :s.setup.setup_url;
}else if(s.ready && s.claimed && home){
  document.getElementById('saved-show')?.remove();
  document.querySelector('h1').textContent='Aether Map';code.textContent='';
  status.textContent='Show paused. Press Esc (top-left key) to play it.';detail.textContent=s.name||'';
}else if(s.ready && s.claimed){
  let frame=document.getElementById('saved-show');
  const url='/index.html?output=1'+(s.outputID?'&outputID='+encodeURIComponent(s.outputID):'')+'&release='+encodeURIComponent(s.generation||'');
  if(!frame){frame=document.createElement('iframe');frame.id='saved-show';frame.title='Assigned show';
    // Keys typed while the show itself has focus.
    frame.addEventListener?.('load',()=>{try{frame.contentWindow.addEventListener('keydown',browserKey,true);}catch{}});
    frame.allow='autoplay';frame.style.cssText='position:fixed;inset:0;width:100%;height:100%;border:0;background:black';
    document.body.append(frame);
    // Say once where the menu is, then get out of the picture.
    const hint=$('hint');if(hint){hint.hidden=false;setTimeout(()=>{hint.hidden=true;},6000);}}
  // Retain the latest release without restarting a saved show behind live video.
  if(document.body.dataset.liveCast==='playing'){
    frame.dataset.resume=url;
    if(frame.getAttribute('src')!=='about:blank')frame.src='about:blank';
  // While an editor is live, each autosave is a new saved revision; reloading
  // for it would blank the projector mid-edit. The next poll after live ends loads it.
  }else if(document.body.dataset.liveCast==='live'){}
  else if(frame.getAttribute('src')!==url)frame.src=url;
}

else{document.querySelector('h1').textContent='Aether Map';
  code.textContent=s.claimed?'':s.code;detail.textContent='';
  status.textContent=s.claimed?'Paired. Deploy a show from Aether Map.':
  s.code?'Enter this code in Aether Map \u2192 Devices.':'Connecting to Aether Studio\u2026';}
}catch{}setTimeout(poll,2000)}poll();
</script></body></html>"""


class ShowHandler(SimpleHTTPRequestHandler):
    """Serves the deployed show to the Chromium instance on this same device."""

    def __init__(self, *args, config=None, network=None, **kwargs):
        self.config = config or {}
        # Held, not built per request: a scan shells out, and the setup page
        # polls. Tests hand in a fake and never reach nmcli.
        self.network = network or (aether_setup.NetworkManager(password=self.config.get("setup_password", "")) if aether_setup else None)
        super().__init__(*args, **kwargs)

    # Setup is answered from a phone, so these are the only endpoints on this
    # server that a second device talks to.
    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, markup: str) -> None:
        body = markup.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _progress(self) -> dict:
        state = aether_setup.progress(self.config, self.network.status(), bool(self.config.get("token")))
        hostname = socket.gethostname().split(".")[0]
        state["setup_url"] = f"http://{hostname}.local:{self.server.server_port}/setup"
        return state

    def _local(self):
        try:
            hostname = urlsplit("http://" + self.headers.get("Host", "")).hostname
            return ipaddress.ip_address(self.client_address[0]).is_loopback and hostname in ("127.0.0.1", "localhost", "::1")
        except ValueError:
            return False

    def _same_origin(self):
        origin = self.headers.get("Origin")
        return not origin or urlsplit(origin).netloc == self.headers.get("Host")

    def _cast(self, write=False):
        if not self._local() or not self._same_origin():
            self.send_error(403)
            return
        if not self.config.get("token"):
            self._json({"session": None})
            return
        data = None
        if write:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 70000 or self.headers.get_content_type() != "application/json":
                    raise ValueError()
                data = self.rfile.read(length)
                if not isinstance(json.loads(data), dict):
                    raise ValueError()
            except (ValueError, UnicodeDecodeError):
                self.send_error(400)
                return
        raw = request(self.config, "/api/map/device/cast", data=data, timeout=3)
        try:
            self._json(json.loads(raw) if raw else {"session": None})
        except ValueError:
            self._json({"session": None}, 502)

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/cast":
            self._cast(write=True)
            return
        if path == "/render-health":
            if not self._local() or not self._same_origin():
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1024:
                    raise ValueError()
                RENDER.update(report=valid_render_health(json.loads(self.rfile.read(length))), at=time.monotonic())
            except (ValueError, UnicodeDecodeError):
                self.send_error(400)
                return
            self._json({"ok": True})
            return
        if path == "/menu-action":
            if not self._local() or not self._same_origin():
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                action = json.loads(self.rfile.read(length)).get("action") if 0 < length <= 256 else None
            except (ValueError, UnicodeDecodeError, AttributeError):
                action = None
            if action not in MENU_ACTIONS:
                self.send_error(400)
                return
            ok, detail, after = run_command(self.config, action, {})
            self._json({"ok": ok, "detail": detail})
            if after:
                # After the answer, so the screen hears what is about to happen.
                threading.Timer(1.0, after).start()
            return
        if path == "/native-playing":
            if not self._local() or not self._same_origin():
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                video = json.loads(self.rfile.read(length)).get("video") if 0 < length <= 1024 else None
            except (ValueError, UnicodeDecodeError, AttributeError):
                video = None
            NATIVE_PLAYING.update(video=Path(str(video)).name if video else "", at=time.monotonic())
            self._json({"ok": True})
            return
        if path == "/kiosk-exit":
            # The home screen's way to the desktop; the launcher there brings it back.
            if not self._local() or not self._same_origin():
                self.send_error(403)
                return
            web_window(self.config, None)
            _user_systemctl("systemctl", "--user", "stop", "aether-kiosk.service")
            self._json({"ok": True})
            return
        if path == "/web-window":
            if not self._local() or not self._same_origin():
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError()
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError()
                web_window(self.config, body.get("window"))
            except (ValueError, UnicodeDecodeError):
                self.send_error(400)
                return
            self._json({"ok": True})
            return
        if self.config.get("setup_complete") or not self._same_origin():
            self.send_error(403)
            return
        if not (aether_setup and path.startswith("/setup/")):
            self.send_error(404)
            return
        step = path[len("/setup/") :]
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length)) if 0 < length <= 8192 else {}
        except (ValueError, OSError):
            body = {}
        if not isinstance(body, dict):
            body = {}
        applied, error = aether_setup.apply_step(step, body, self.config, self.network)
        if applied:
            save_config(self.config)
            # Joining a network takes this Pi's own access point down, which
            # drops the phone that asked. The answer is saved first, so the
            # operator reconnects to the real network and carries on.
            if step == "wifi":
                self.network.hotspot(False)
        self._json({"ok": applied, "error": error,
                    "progress": self._progress() if applied else None})

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        base = Path(self.config.get("show_dir", self.directory))
        root = deployed_directory(base)
        self.directory = str(root)
        if path == "/cast":
            self._cast()
            return
        if path == "/hotkey":
            if not self._local() or not self._same_origin():
                self.send_error(403)
                return
            try:
                after = int(dict(part.split("=", 1) for part in urlsplit(self.path).query.split("&") if "=" in part).get("after", "-1"))
            except ValueError:
                after = -1
            self._json(HOTKEYS.wait(after, 20))
            return
        if not self._local() and (self.config.get("setup_complete") or not path.startswith("/setup")):
            self.send_error(403)
            return
        if path == "/layout.json" and self.config.get("permissions", {}).get("play_audio") is False:
            try:
                layout = json.loads((root / "layout.json").read_text())
                layout["audioOutput"] = {**layout.get("audioOutput", {}), "muted": True}
                self._json(layout)
            except (OSError, ValueError):
                self.send_error(404)
            return
        if aether_setup and path == "/setup":
            self._html(aether_setup.load_page())
            return
        if aether_setup and path == "/setup/state":
            self._json(self._progress())
            return
        if aether_setup and path == "/setup/networks":
            self._json({"networks": self.network.scan()})
            return
        if path == "/pairing.svg":
            link, _ = aether_receiver.pairing_details(self.config) if aether_setup else ("", "")
            if not link:
                self.send_error(404)
                return
            body = aether_receiver.pairing_svg(link)
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/player-status":
            pairing_url, pairing_message = aether_receiver.pairing_details(self.config) if aether_setup else ("", "")
            body = json.dumps({
                "generation": root.name if root != base else "",
                "ready": (root / "layout.json").is_file() and (root / "index.html").is_file(),
                "claimed": bool(self.config.get("token")),
                "code": self.config.get("_pairing", {}).get("code", ""),
                "pairingUrl": pairing_url, "pairingMessage": pairing_message,
                # Empty means "the show's first output", which is what a
                # single-projector show wants.
                "outputID": output_for_device(root, str(self.config.get("device_id", ""))),
                "native": kiosk_playback(root, str(self.config.get("device_id", ""))),
                "permissions": self.config.get("permissions") or {},
                # A device still in setup must not drop into the renderer
                # behind the operator's back, even if a show is already there.
                "setup": self._progress() if aether_setup else {"step": "done"},
                **player_flags(self.config),
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/":
            script = aether_receiver.SCRIPT if aether_setup else ""
            permissions = json.dumps(self.config.get("permissions") or {"keep_display_awake": True, "play_audio": True})
            body = PLAYER_START_PAGE.replace("</body>", "<script>const playerPermissions=" + permissions + ";" + script + "</script></body>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass  # One line per media range request would drown the journal.

    def end_headers(self) -> None:
        # The show is replaced in place on deploy; never let the kiosk hold a
        # stale frame from its HTTP cache.
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def serve(config: dict) -> None:
    show_dir = Path(config["show_dir"])
    show_dir.mkdir(parents=True, exist_ok=True)
    handler = partial(ShowHandler, directory=str(show_dir), config=config)
    server = ThreadingHTTPServer(("0.0.0.0", int(config["port"])), handler)
    server.daemon_threads = True
    log(f"serving {show_dir} on http://127.0.0.1:{config['port']}")
    server.serve_forever()


# --- Native kiosk -------------------------------------------------------------
#
# A Pi 2 cannot decode, warp and composite video in a browser smoothly, so the
# projector runs a small native app instead: a TV-style menu in Tk and VLC
# playing the show's baked video, which already holds the mapping. The browser
# kiosk starts only while an editor is live on this player, to draw the mapping
# grid, and stops when live ends. Shipped in this file so Update player brings it.

NATIVE_MARK = "# aether-native-kiosk"


def kiosk_mode(install_dir: Path | None = None) -> dict:
    """Which projector app this player runs, and why it is not native, for the menus."""
    if NATIVE_MARK in _text(str(Path(install_dir or INSTALL_DIR) / "kiosk.sh")):
        return {"mode": "native", "note": ""}
    import importlib.util
    missing = [what for what, ok in (("VLC (cvlc)", shutil.which("cvlc")), ("python3-tk", importlib.util.find_spec("_tkinter"))) if not ok]
    return {"mode": "browser", "note": f"native needs {' and '.join(missing)}" if missing else "native starts after the next restart"}


def native_kiosk_available() -> bool:
    import importlib.util
    return bool(shutil.which("cvlc")) and importlib.util.find_spec("_tkinter") is not None


def use_native_kiosk(install_dir: Path, port: int) -> bool:
    """Swap the browser kiosk for the native one, keeping the browser's script
    for live sessions. False leaves the browser kiosk alone."""
    kiosk, browser = install_dir / "kiosk.sh", install_dir / "kiosk-chromium.sh"
    text = kiosk.read_text() if kiosk.is_file() else ""
    if not text or NATIVE_MARK in text:
        return NATIVE_MARK in text
    if not native_kiosk_available():
        log("native kiosk needs VLC (cvlc) and python3-tk; keeping the browser kiosk")
        return False
    browser.write_text(text)
    browser.chmod(0o755)
    kiosk.write_text(f"""#!/bin/bash
{NATIVE_MARK}: written by the Aether Map player. kiosk-chromium.sh is the browser
# kiosk it replaced; it still runs while an editor is live on this player.
export DISPLAY="${{DISPLAY:-:0}}"
xset s off -dpms s noblank 2>/dev/null || true
until curl -fsS "http://127.0.0.1:{port}/player-status" >/dev/null; do sleep 1; done
exec /usr/bin/python3 "{install_dir / 'aether_player.py'}" --kiosk {port} --browser "{browser}"
""")
    kiosk.chmod(0o755)
    log("projector kiosk is now the native player")
    # The browser kiosk is still on screen; restart the projector app into the native one.
    _user_systemctl("systemctl", "--user", "restart", "aether-kiosk.service")
    return True


def kiosk_playback(root: Path, device_id: str) -> dict:
    """What the native kiosk plays: the baked video of this player's scene."""
    try:
        layout = json.loads((root / "layout.json").read_text())
    except (OSError, ValueError):
        return {"video": None, "reason": "No show is deployed to this player yet."}
    outputs = [o for o in layout.get("outputs") or [] if isinstance(o, dict)]
    output = next((o for o in outputs if o.get("deviceId") == device_id), outputs[0] if outputs else None)
    scene = next((s for s in layout.get("scenes") or [] if isinstance(s, dict) and output and s.get("id") == output.get("sceneId")), None)
    if not scene:
        return {"video": None, "reason": "The deployed show has no scene for this player."}
    bake = scene.get("bake") if isinstance(scene.get("bake"), dict) else None
    media = next((m for m in layout.get("media") or [] if isinstance(m, dict) and bake and m.get("id") == bake.get("mediaId")), None)
    path = root / "media" / str(media.get("file")) if media else None
    mode = (layout.get("playback") or {}).get("mode", "loop")
    if not path or not path.is_file():
        # Not baked: play the scene's own video as it is, unmapped, rather than nothing.
        source = scene_video(layout, scene, root)
        if source:
            return {"video": str(source), "loop": mode != "once", "reason": "",
                    "note": "Playing the show's video without its mapping. Bake it in Aether Map to see the mapped show."}
        return {"video": None, "reason": f"{scene.get('name') or 'This scene'} is not baked. In Aether Map, open the show in Chrome and press Bake video."}
    # An outdated bake still plays: the newest picture the player has beats a black wall.
    note = "The baked video is older than the show. Bake again in Aether Map to update it." if bake.get("stale") else ""
    return {"video": str(path), "loop": mode != "once", "reason": "", "note": note}


def native_files(layout: dict, device_id: str) -> list[str]:
    """The only files a native player downloads: the baked videos of the scene
    its output shows and of the scenes its hotkeys switch to."""
    outputs = [o for o in layout.get("outputs") or [] if isinstance(o, dict)]
    output = next((o for o in outputs if o.get("deviceId") == device_id), outputs[0] if outputs else None)
    scenes = [s for s in layout.get("scenes") or [] if isinstance(s, dict) and (s.get("id") == (output or {}).get("sceneId") or s.get("hotkey"))]
    baked = {(s.get("bake") or {}).get("mediaId") for s in scenes if isinstance(s.get("bake"), dict)}
    return [str(m.get("file")) for m in layout.get("media") or [] if isinstance(m, dict) and m.get("id") in baked and m.get("file")]


def scene_video(layout: dict, scene: dict, root: Path) -> Path | None:
    """The first downloaded video the scene's visuals play, for an unbaked show."""
    media = {m.get("id"): m for m in layout.get("media") or [] if isinstance(m, dict) and m.get("kind") == "video"}
    pool = {a.get("id"): a for a in layout.get("pool") or [] if isinstance(a, dict)}
    for visual in layout.get("visuals") or []:
        if not isinstance(visual, dict) or visual.get("enabled") is False:
            continue
        if not any(isinstance(t, dict) and t.get("sceneID") == scene.get("id") for t in visual.get("targets") or []):
            continue
        source = visual.get("source") or (pool.get(visual.get("assetID")) or {}).get("source") or {}
        found = media.get(source.get("mediaId"))
        if found and (root / "media" / str(found.get("file"))).is_file():
            return root / "media" / str(found["file"])
    return None


def vlc_argv(video: str, loop: bool, mute: bool) -> list[str]:
    # Esc quits VLC rather than leaving fullscreen: the kiosk then shows its menu.
    return ["cvlc", "--fullscreen", "--no-osd", "--no-video-title-show", "--no-mouse-events",
            "--key-quit=Esc", "--key-leave-fullscreen=Ctrl+Alt+Shift+F11",
            "--loop" if loop else "--play-and-pause", *(["--no-audio"] if mute else []), video]


def kiosk_screen(status: dict, home: bool, live: bool) -> str:
    """Which screen the native kiosk shows for the player's status."""
    if live:
        return "live"
    if (status.get("setup") or {}).get("step", "done") != "done" or not status.get("claimed"):
        return "setup"
    if home:
        return "menu"
    return "play" if (status.get("native") or {}).get("video") else "message"


def native_kiosk(port: int, browser: str) -> int:
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception as error:  # No display or no Tk: the browser kiosk is better than a black wall.
        log(f"native kiosk unavailable ({error}); starting the browser kiosk")
        os.execvp("bash", ["bash", browser])
    return NativeKiosk(root, port, browser).run()


class NativeKiosk:
    # Four to a row: the details live behind Device info, not on the screen.
    TILES = [("▶", "Play show", "play"), ("↻", "Restart show", "reload"), ("⬇", "Get latest show", "sync"), ("ⓘ", "Device info", "info"),
             ("⬆", "Update player", "update"), ("⏻", "Restart device", "reboot"), ("↖", "Exit to desktop", "exit")]
    COLUMNS = 4
    ASK = {"reboot": ("Restart the device?", "The show stops for about a minute"), "exit": ("Exit to desktop?", "The Aether Map icon brings the show back")}
    DOING = {"reload": "Restarting show", "sync": "Getting latest show", "update": "Checking for updates", "reboot": "Restarting device"}

    def __init__(self, root, port: int, browser: str):
        import queue
        import tkinter as tk
        self.tk, self.root, self.base, self.browser = tk, root, f"http://127.0.0.1:{port}", browser
        self.events, self.status, self.home, self.cast_gone = queue.Queue(), {}, False, 0
        self.vlc = self.vlc_video = self.chrome = None
        self.tiles, self.popup_buttons = [], []
        root.title("Aether Map")
        root.configure(bg="black", cursor="none")
        # Cover the screen now, and ask for fullscreen again once the window is mapped:
        # the Pi's window manager applies it only to a window already on screen.
        root.geometry(f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}+0+0")
        root.attributes("-fullscreen", True)
        for delay in (300, 1500, 4000):
            root.after(delay, lambda: (root.attributes("-fullscreen", True), root.lift(), root.focus_force()))
        # Text scales with the smaller of width and height, so a 4:3 or small
        # projector keeps every label inside its tile.
        unit = min(root.winfo_screenwidth() / 1920, root.winfo_screenheight() / 1080) * 1080
        self.font = lambda scale, weight="bold": ("Helvetica", max(9, int(unit * scale)), weight)
        self.frame = tk.Frame(root, bg="black")
        self.frame.place(relx=.5, rely=.5, anchor="center", relwidth=.86, relheight=.9)
        root.bind("<Escape>", lambda _e: self.key("Escape"))
        for key in ("Left", "Right", "Up", "Down"):
            root.bind(f"<{key}>", lambda _e, k=key: self.move(k))
        self.screen = self.popup = None
        threading.Thread(target=self.poll, daemon=True).start()
        threading.Thread(target=self.hotkeys, daemon=True).start()

    # The player's own local API, from the poll threads.
    def call(self, path: str, data: dict | None = None, timeout: float = 5):
        body = None if data is None else json.dumps(data).encode()
        call = urllib.request.Request(self.base + path, data=body, headers={"Content-Type": "application/json"} if body else {})
        with urllib.request.urlopen(call, timeout=timeout) as reply:
            return json.loads(reply.read() or b"{}")

    def poll(self):
        while True:
            try:
                status = self.call("/player-status")
                status["cast"] = bool((self.call("/cast", timeout=4) if status.get("claimed") else {}).get("session"))
                vlc = self.vlc
                self.call("/native-playing", {"video": self.vlc_video if vlc and vlc.poll() is None else ""})
                self.events.put(("status", status))
            except (OSError, ValueError):
                pass
            time.sleep(2)

    def hotkeys(self):
        after = -1
        while True:
            try:
                pressed = self.call(f"/hotkey?after={after}", timeout=25)
                if isinstance(pressed.get("id"), int):
                    after = pressed["id"]
                    if pressed.get("key"):
                        self.events.put(("key", pressed["key"]))
            except (OSError, ValueError):
                time.sleep(2)

    def run(self) -> int:
        self.pump()
        self.root.mainloop()
        return 0

    def pump(self):
        while not self.events.empty():
            kind, value = self.events.get()
            if kind == "status":
                self.status = value
                self.apply()
            elif kind == "key":
                self.key(value)
            elif kind == "result":
                self.show_result(*value)
        # VLC quit by its own Esc: that is the operator asking for the menu.
        if self.vlc and self.vlc.poll() is not None:
            self.vlc = None
            if self.vlc_video:
                self.home = True
                self.apply()
        self.root.after(250, self.pump)

    def apply(self):
        status = self.status
        # A live session wants the browser; give it the screen until the session ends.
        self.cast_gone = 0 if status.get("cast") else self.cast_gone + 1
        if status.get("cast") and not self.chrome:
            self.stop_vlc()
            self.chrome = subprocess.Popen(["bash", self.browser], start_new_session=True)
        elif self.chrome and self.cast_gone >= 3:
            try:
                os.killpg(self.chrome.pid, 15)
            except OSError:
                pass
            self.chrome = None
        screen = kiosk_screen(status, self.home, self.chrome is not None)
        if screen == "play":
            native = status["native"]
            if not self.vlc or self.vlc_video != native["video"]:
                self.stop_vlc()
                mute = (status.get("permissions") or {}).get("play_audio") is False
                self.vlc_video = native["video"]
                self.vlc = subprocess.Popen(vlc_argv(native["video"], native.get("loop", True), mute))
        elif screen != "live":
            self.stop_vlc()
        self.draw(screen)

    def stop_vlc(self):
        if self.vlc and self.vlc.poll() is None:
            self.vlc.terminate()
        self.vlc, self.vlc_video = None, None

    def key(self, key: str):
        if key != "Escape":
            return
        if self.popup:
            self.close_popup()
            return
        self.home = not self.home
        self.apply()

    def move(self, key: str):
        tiles = self.tiles
        if self.popup:
            choices = [b for b in self.popup_buttons if b.winfo_ismapped()]
            focused = self.root.focus_get()
            if key in ("Left", "Right") and choices:
                choices[(choices.index(focused) + 1) % len(choices) if focused in choices else 0].focus_set()
            return
        if not tiles:
            return
        focused = self.root.focus_get()
        at = tiles.index(focused) if focused in tiles else -1
        step = {"Left": -1, "Right": 1, "Up": -self.COLUMNS, "Down": self.COLUMNS}[key]
        tiles[min(len(tiles) - 1, max(0, 0 if at < 0 else at + step))].focus_set()

    def clear(self):
        for child in self.frame.winfo_children():
            child.destroy()
        self.tiles = []

    def label(self, text, scale, color="white", **pack):
        widget = self.tk.Label(self.frame, text=text, fg=color, bg="black", font=self.font(scale), justify="left", wraplength=int(self.root.winfo_screenwidth() * .8))
        widget.pack(anchor="w", **pack)
        return widget

    def draw(self, screen: str):
        status, menu = self.status, self.status.get("menu") or {}
        # Only what changes the layout redraws; numbers and the bar update in place, so nothing flashes.
        steady = {k: v for k, v in menu.items() if k not in ("download", "contact_age_s", "temperature_c", "render", "updated_age_s")}
        key = (screen, json.dumps(steady, sort_keys=True), bool(menu.get("download")), json.dumps(status.get("native"), sort_keys=True), json.dumps(status.get("setup"), sort_keys=True))
        if key == self.screen:
            self.refresh(menu)
            return
        self.screen = key
        self.clear()
        if screen in ("play", "live"):
            # VLC or the live browser covers the screen; the menu waits behind it.
            self.label("Starting the show…" if screen == "play" else "Live from Aether Map…", .05, pady=(self.root.winfo_screenheight() * .35, 0))
            return
        # One top row: the app, this device, whether Studio answers, and the player's own version.
        head = self.tk.Frame(self.frame, bg="black")
        head.pack(fill="x", pady=(0, 20))
        item = lambda text, color, scale: self.tk.Label(head, text=text, fg=color, bg="black", font=self.font(scale))
        item("Aether Map", "white", .04).pack(side="left", padx=(0, 28))
        if status.get("name"):
            item(status["name"], "#8ab4ff", .022).pack(side="left", padx=(0, 28))
        self.status_label = item(menu_connection(menu), "#7ee2a8" if menu.get("online") else "#ffd28a", .022)
        self.status_label.pack(side="left")
        if menu.get("player_version"):
            item(f"Player {menu['player_version'][:6]}", "#aab4c3", .022).pack(side="right")
        if screen == "setup":
            setup = status.get("setup") or {}
            if setup.get("step", "done") != "done":
                self.label("Continue setup on your phone", .045)
                self.label(" · ".join(str(v) for v in (setup.get("setup_ssid"), setup.get("setup_url")) if v), .032, "#8ad")
            else:
                self.label("Enter this code in Aether Map → Devices" if status.get("code") else "Connecting to Aether Studio…", .045)
                if status.get("code"):
                    self.label(status["code"], .12, pady=(10, 0))
            return
        download = menu.get("download")
        if download:
            self.progress(download)
        # The show in one line: its name and whether what plays is current.
        native = status.get("native") or {}
        state = ("not baked yet" if not native.get("video") else "playing unmapped, not baked" if "without its mapping" in (native.get("note") or "")
                 else "baked video older than the show" if native.get("note") else "up to date")
        if menu.get("show"):
            self.label(f"{menu['show']} · {state}", .022, "#d6deea" if state == "up to date" else "#ffd28a", pady=(0, 12))
        grid = self.tk.Frame(self.frame, bg="black")
        grid.pack(fill="both", expand=True)
        for index, (icon, text, action) in enumerate(self.TILES):
            tile = self.block(grid, f"{icon}\n{text}", .024, "#1b2130", "white", "#1f6feb", lambda a=action: self.act(a))
            tile.grid(row=index // self.COLUMNS, column=index % self.COLUMNS, sticky="nsew", padx=10, pady=10)
            self.tiles.append(tile)
        for column in range(self.COLUMNS):
            grid.columnconfigure(column, weight=1)
        for row in range(2):
            grid.rowconfigure(row, weight=1)
        self.label("Arrows choose · Enter selects · Esc plays the show", .016, "#aab4c3", pady=(14, 0))
        (self.tiles[0] if screen == "menu" else self.tiles[2]).focus_set()

    def block(self, parent, text: str, scale: float, background: str, foreground: str, focused: str, activate, focus_foreground: str | None = None):
        """A tile or button drawn as a frame and a label: the same colours on
        every platform (a native Tk button ignores them on some), with keyboard
        focus, Enter, Space and a click."""
        frame = self.tk.Frame(parent, bg=background, takefocus=1, highlightthickness=4, highlightcolor="white", highlightbackground=parent["bg"])
        label = self.tk.Label(frame, text=text, font=self.font(scale), fg=foreground, bg=background, justify="center")
        label.place(relx=.5, rely=.5, anchor="center")
        def paint(color, text_color):
            frame.configure(bg=color); label.configure(bg=color, fg=text_color)
        frame.bind("<FocusIn>", lambda _e: paint(focused, focus_foreground or foreground))
        frame.bind("<FocusOut>", lambda _e: paint(background, foreground))
        for key in ("<Return>", "<space>"):
            frame.bind(key, lambda _e: activate())
        for widget in (frame, label):
            widget.bind("<Button-1>", lambda _e: (frame.focus_set(), activate()))
        frame.invoke = activate
        return frame

    def progress(self, download: dict):
        player = download.get("kind") == "player"
        self.label("Updating the player" if player else "Downloading a new show", .026, pady=(0, 8))
        self.bar_width = int(self.root.winfo_screenwidth() * .7)
        self.bar = self.tk.Canvas(self.frame, width=self.bar_width, height=18, bg="#2a3142", highlightthickness=0)
        self.bar.pack(anchor="w")
        self.bar_fill = self.bar.create_rectangle(0, 0, 0, 18, fill="#1f6feb", width=0)
        self.bar_label = self.label("", .02, "#c9d2e0", pady=(8, 16))
        self.update_progress(download)

    def update_progress(self, download: dict):
        player = download.get("kind") == "player"
        done, total = (download.get("done", 0), download.get("total")) if player else (download.get("done_mb") or 0, download.get("total_mb"))
        self.bar.coords(self.bar_fill, 0, 0, int(self.bar_width * min(1, done / total)) if total else self.bar_width // 4, 18)
        speed = "" if player else (" · waiting for the network" if download.get("stalled") else f" · {download.get('mb_per_s', 0)} MB/s")
        self.bar_label.configure(text=f"File {done + 1} of {total}" if player
                                 else f"{'Show player' if download.get('kind') == 'renderer' else 'Video'} · {done}{f' of {total}' if total else ''} MB{speed}")

    def refresh(self, menu: dict):
        """Same screen, new numbers: change the text and bar without rebuilding."""
        if getattr(self, "status_label", None) and self.status_label.winfo_exists():
            self.status_label.configure(text=menu_connection(menu), fg="#7ee2a8" if menu.get("online") else "#ffd28a")
        if menu.get("download") and getattr(self, "bar", None) and self.bar.winfo_exists():
            self.update_progress(menu["download"])

    def act(self, action: str):
        if action == "info":
            self.show_popup("info", "Device info", menu_lines(self.status.get("menu") or {}))
        elif action == "play":
            self.home = False
            self.apply()
        elif action in self.ASK:
            self.show_popup("warn", *self.ASK[action], on_yes=lambda: self.confirmed(action))
        else:
            self.run_action(action)

    def confirmed(self, action: str):
        self.close_popup()
        if action == "exit":
            threading.Thread(target=lambda: self.call("/kiosk-exit", {}), daemon=True).start()
        else:
            self.run_action(action)

    def run_action(self, action: str):
        self.show_popup("busy", self.DOING.get(action, "Working"), "")
        def work():
            try:
                reply = self.call("/menu-action", {"action": action}, timeout=120)
            except (OSError, ValueError):
                reply = {"ok": False, "detail": "The player did not answer. Try again, or restart the device."}
            self.events.put(("result", (action, reply)))
        threading.Thread(target=work, daemon=True).start()

    def show_result(self, action: str, reply: dict):
        detail = str(reply.get("detail") or "")
        version = next((part.strip("();,.") for part in detail.split() if len(part.strip("();,.")) == 12), "")
        if not reply.get("ok"):
            self.show_popup("bad", "Didn’t work", detail)
        elif action == "update":
            self.show_popup("ok", *(("Updated", "Restarting the player") if detail.startswith("updated") else ("Up to date", f"Player {version}")))
        else:
            self.show_popup("ok", {"reload": "Show restarted", "sync": "Checking now", "reboot": "Restarting"}.get(action, "Done"),
                            {"sync": "The new show plays as soon as it arrives", "reboot": "Back in about a minute"}.get(action, ""))

    def show_popup(self, state: str, title: str, detail: str, on_yes=None):
        tk = self.tk
        self.close_popup()
        card = tk.Frame(self.root, bg="white", padx=40, pady=30)
        card.place(relx=.5, rely=.5, anchor="center", relwidth=.6)
        color = "#d1242f" if state in ("bad", "warn") else "#1f6feb"
        tk.Label(card, text={"busy": "…", "bad": "✕", "warn": "!", "ok": "✓", "info": "i"}[state], fg=color, bg="white", font=self.font(.06)).pack()
        tk.Label(card, text=title, fg="#111", bg="white", font=self.font(.04)).pack(pady=(4, 8))
        if detail:
            tk.Label(card, text=detail, fg="#555", bg="white", font=self.font(.022, "normal"), wraplength=int(self.root.winfo_screenwidth() * .5)).pack(pady=(0, 20))
        row = tk.Frame(card, bg="white")
        row.pack(fill="x")
        self.popup, self.popup_buttons = card, []
        if state == "busy":
            return
        def button(text, command, background, foreground="white"):
            widget = self.block(row, text, .026, background, foreground, "#111" if background != "#111" else background, command, "white")
            widget.configure(height=int(self.font(.026)[1] * 2.6))
            widget.pack(side="left", fill="x", expand=True, padx=8)
            self.popup_buttons.append(widget)
            return widget
        if on_yes:
            button("Yes", on_yes, "#d1242f")
        # No is chosen, so a stray Enter changes nothing.
        button("No" if on_yes else "OK", self.close_popup, "#e8ebf0" if on_yes else "#1f6feb", "#111" if on_yes else "white").focus_set()

    def close_popup(self):
        if self.popup:
            self.popup.destroy()
        self.popup, self.popup_buttons = None, []
        if self.tiles:
            self.tiles[0].focus_set()


def menu_connection(menu: dict) -> str:
    """The top row's word on Aether Studio: does it answer this player."""
    return "● Studio connected" if menu.get("online") else "○ Studio offline"


def menu_lines(menu: dict) -> str:
    """The menu's status block, as the browser menu words it."""
    if not menu:
        return ""
    age = menu.get("contact_age_s")
    since = "" if menu.get("online") or age is None else f" · last contact {age} s ago"
    lines = [("● Connected to " if menu.get("online") else "○ Not connected to ") + (menu.get("server") or "Aether Studio") + since
             + ("" if menu.get("online") else " · playing its saved copy"),
             "Show: " + (menu.get("show") or "none deployed") + (f" · revision {menu['revision']}" if menu.get("revision") else ""),
             "Address " + (menu.get("address") or "unknown") + (f" · {menu['temperature_c']} °C" if menu.get("temperature_c") is not None else "")
             , f"Player version {menu.get('player_version', '')}"]
    kiosk = menu.get("kiosk") or {}
    if kiosk:
        lines.append(("Native player (no browser)" if kiosk.get("mode") == "native" else "Browser player") + (f" · {kiosk['note']}" if kiosk.get("note") else ""))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Aether Map player daemon")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("/etc/aether-player/config.json"),
        help="Device configuration written by install.sh",
    )
    parser.add_argument(
        "--once", action="store_true", help="Sync once and exit, without serving."
    )
    parser.add_argument("--kiosk", type=int, metavar="PORT", help="Run the native projector kiosk against the local player.")
    parser.add_argument("--browser", default=str(INSTALL_DIR / "kiosk-chromium.sh"), help="The browser kiosk, for live sessions.")
    args = parser.parse_args(argv)
    if args.kiosk:
        return native_kiosk(args.kiosk, args.browser)

    config = load_config(args.config)
    log(f"device {config['device_id']} → {config.get('server_url') or 'awaiting setup'}")

    if args.once:
        announce(config)
        pull_show(config)
        return 0

    prepare_desktop()
    if config.get("port"):
        use_native_kiosk(INSTALL_DIR, int(config["port"]))
    stop = threading.Event()
    threading.Thread(target=sync_forever, args=(config, stop), daemon=True).start()
    threading.Thread(target=watch_keyboards, args=(stop,), daemon=True).start()
    try:
        serve(config)
    except KeyboardInterrupt:
        stop.set()
        log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
