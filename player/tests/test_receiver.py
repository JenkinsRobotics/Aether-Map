"""Kiosk boundary: LAN setup is temporary; signalling stays on loopback."""
import importlib.util
import json
import re
import types
import sys
import threading
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pytest

ROOT = Path(__file__).parents[1]
for name in ("aether_setup", "aether_receiver", "aether_player"):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
player = sys.modules["aether_player"]
setup = sys.modules["aether_setup"]


class Network:
    def status(self):
        return {"connected": True}


@pytest.fixture
def kiosk(tmp_path, monkeypatch):
    config = {"port": 0, "show_dir": str(tmp_path), "device_id": "test", "server_url": "http://studio.test",
              "setup_complete": True, "token": "private-token", "_path": str(tmp_path / "config.json")}
    requests = []

    def request(*args, **kwargs):
        requests.append((args, kwargs))
        return b'{"session": null}'

    monkeypatch.setattr(player, "request", request)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(player.ShowHandler, directory=str(tmp_path), config=config, network=Network()))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", config, requests
    server.shutdown()
    server.server_close()


def test_proxy_does_not_disclose_credentials(kiosk):
    url, _, requests = kiosk
    with urlopen(url + "/cast") as response:
        assert json.load(response) == {"session": None}
    assert requests[0][0][1] == "/api/map/device/cast"
    with urlopen(url + "/") as response:
        page = response.read().decode()
    assert "private-token" not in page
    assert "RTCPeerConnection" in page


def test_foreign_origins_and_dns_rebinding_cannot_proxy(kiosk):
    url, _, requests = kiosk
    for headers in ({"Origin": "http://evil.test"}, {"Host": "evil.test"}):
        with pytest.raises(HTTPError) as error:
            urlopen(Request(url + "/cast", headers=headers))
        assert error.value.code == 403
    assert requests == []


def test_setup_cannot_reconfigure_a_paired_device(kiosk):
    url, config, _ = kiosk
    with pytest.raises(HTTPError) as error:
        urlopen(Request(url + "/setup/server", data=b'{"server_url":"evil.test"}', headers={"Content-Type": "application/json"}))
    assert error.value.code == 403
    assert config["server_url"] == "http://studio.test"


def test_hotspot_has_fixed_address_password_and_no_autoconnect():
    calls = []

    def run(command, **kw):
        from types import SimpleNamespace
        calls.append(command)
        exists = command == ["nmcli", "connection", "show", "aether-setup"]
        return SimpleNamespace(returncode=1 if exists else 0, stdout="", stderr="")

    radio = setup.NetworkManager(run=run, password="unique-secret")
    assert radio.hotspot(True)[0]
    assert any("192.168.4.1/24" in command and "unique-secret" in command for command in calls)
    assert calls[-1] == ["nmcli", "connection", "up", "aether-setup"]
    assert "password" in calls[1] and "unique-secret" in calls[1]


def test_saved_network_retries_when_wifi_returns():
    calls = []

    def run(command, **kw):
        from types import SimpleNamespace
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="uuid-123:802-11-wireless", stderr="")

    radio = setup.NetworkManager(run=run)
    assert radio.join("Wi-Fi", "secret")[0]
    assert calls[-1] == ["nmcli", "connection", "modify", "uuid", "uuid-123", "connection.autoconnect", "yes", "connection.autoconnect-retries", "0"]


def test_device_audio_policy_does_not_rewrite_saved_show(kiosk):
    url, config, _ = kiosk
    config["permissions"] = {"play_audio": False}
    layout = Path(config["show_dir"]) / "layout.json"
    layout.write_text('{"audioOutput":{"volume":0.5,"muted":false}}')
    with urlopen(url + "/layout.json") as response:
        assert json.load(response)["audioOutput"] == {"volume": 0.5, "muted": True}
    assert json.loads(layout.read_text())["audioOutput"]["muted"] is False


@pytest.mark.parametrize("origin", [
    "http://localhost:8780", "https://LOCALHOST./", "http://sub.localhost", "http://127.0.0.1",
    "http://127.1", "http://2130706433", "http://0x7f000001", "http://0.0.0.0", "http://[::]",
    "http://[::1]", "http://[::ffff:127.0.0.1]", "http://224.0.0.1", "http://[fe80::1%25en0]",
    "https://user:secret@studio.local", "https://studio.local/?next=evil", "https://studio.local/#secret",
    "https://studio.local/override", "javascript:alert(1)", "https://studio.local:99999", "https://studio.local:",
    "https://studio.local\\@evil.test", "https://studio.local\n", "https://%6cocalhost", "http://-bad.local",
])
def test_pairing_qr_rejects_unusable_or_credential_bearing_origins(origin):
    receiver = sys.modules["aether_receiver"]
    link, message = receiver.pairing_details({"server_url": origin, "_pairing": {"code": "123456"}})
    assert link == "" and "network address" in message


@pytest.mark.parametrize("origin,expected", [
    ("https://Studio.local:8780/", "https://studio.local:8780"),
    ("http://192.168.1.25:8780", "http://192.168.1.25:8780"),
    ("https://[fd00::25]:8780", "https://[fd00::25]:8780"),
    ("https://例子.test", "https://xn--fsqu00a.test"),
])
def test_pairing_link_contains_only_origin_fixed_route_and_code(origin, expected):
    receiver = sys.modules["aether_receiver"]
    link, message = receiver.pairing_details({"server_url": origin, "_pairing": {"code": "001234"},
                                           "pairing_secret": "never-expose", "device_id": "private-name"})
    assert link == expected + "/map/index.html?pair=001234" and message == ""


@pytest.mark.parametrize("code", ["", "12345", "1234567", "１２３４５６", "123456&next=evil", 123456, None])
def test_pairing_link_requires_an_unclaimed_six_digit_code(code):
    receiver = sys.modules["aether_receiver"]
    config = {"server_url": "https://studio.local", "_pairing": {"code": code}}
    assert receiver.pairing_details(config) == ("", "")
    config["_pairing"]["code"] = "123456"
    config["token"] = "private-token"
    assert receiver.pairing_details(config) == ("", "")


def test_local_qr_is_uncached_rotates_and_disappears_after_claim(kiosk):
    receiver = sys.modules["aether_receiver"]
    url, config, _ = kiosk
    config.pop("token")
    config["pairing_secret"] = "private-proof"
    config["_pairing"] = {"claimed": False, "code": "123456"}
    with urlopen(url + "/player-status") as response:
        assert response.headers["Cache-Control"] == "no-store"
        state = json.load(response)
    assert state["pairingUrl"] == "http://studio.test/map/index.html?pair=123456"
    assert "private-proof" not in json.dumps(state)
    with urlopen(url + "/pairing.svg?code=999999&url=https://evil.test") as response:
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        first = response.read()
    assert first == receiver.pairing_svg(state["pairingUrl"])
    assert b"private-proof" not in first and b"http" not in first.replace(b"http://www.w3.org/2000/svg", b"")
    config["_pairing"]["code"] = "654321"
    with urlopen(url + "/pairing.svg") as response:
        assert response.read() != first
    with pytest.raises(HTTPError) as error:
        urlopen(Request(url + "/pairing.svg", headers={"Host": "evil.test"}))
    assert error.value.code == 403
    config["token"] = "private-token"
    with pytest.raises(HTTPError) as error:
        urlopen(url + "/pairing.svg")
    assert error.value.code == 404
    with urlopen(url + "/player-status") as response:
        assert json.load(response)["pairingUrl"] == ""


def test_vendored_qr_encoder_matches_licensed_upstream():
    import hashlib
    source = (ROOT / "aether_receiver.py").read_text()
    vendor = source.split("# Only change: the future-annotations import is moved to this module's header.\n", 1)[1].split("\n# END VENDORED QR ENCODER", 1)[0]
    restored = vendor.replace("import collections, itertools, re", "from __future__ import annotations\nimport collections, itertools, re", 1)
    assert hashlib.sha256(restored.encode()).hexdigest() == "b089855caf16185c61421ea4927c1b213cf9468940d71fa8ab11ef83662dcc84"
    assert "Copyright (c) Project Nayuki. (MIT License)" in vendor


CAST_HARNESS = r'''
const vm = require('node:vm'), assert = require('node:assert/strict');
const script = require('node:fs').readFileSync(0, 'utf8');
const [sdp, accepts] = JSON.parse(process.argv[1]);
const element = () => ({style:{}, dataset:{}, append() {}, setAttribute() {}, addEventListener() {},
  play: async () => {}, getTracks: () => []});
const handed = [];
const show = {src:'/index.html?output=1', dataset:{}, getAttribute() {return this.src;},
  contentWindow:{aetherCast: stream => { handed.push(stream); return accepts; }}};
const peers = [];
class Peer { constructor() { peers.push(this); this.iceGatheringState = 'complete'; this.connectionState = 'new'; }
  async setRemoteDescription() {} async createAnswer() { return {}; } async setLocalDescription() { this.localDescription = {sdp:'answer'}; }
  addEventListener() {} close() {} }
class Stream { constructor() { this.tracks = []; } addTrack(t) { this.tracks.push(t); } getTracks() { return this.tracks; }
  getVideoTracks() { return this.tracks; } }
const body = {dataset:{}, append() {}};
const context = {
  playerPermissions:{play_audio:true, keep_display_awake:false}, navigator:{}, console,
  document:{createElement: element, getElementById: id => id === 'saved-show' ? show : null, body,
    addEventListener() {}, removeEventListener() {}, visibilityState:'visible'},
  window:{addEventListener() {}, removeEventListener() {}},
  fetch: async (_url, options) => ({ok:true, json: async () => options && options.method === 'POST' ? {} :
    {session:{id:'s1', offer:{type:'offer', sdp}}}}),
  AbortSignal:{timeout: () => undefined}, AbortController, RTCPeerConnection: Peer, MediaStream: Stream,
  setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {}, Date,
};
vm.runInNewContext(script, context);
setTimeout(() => {
  const pc = peers[0], track = {id:'v', kind:'video', readyState:'live', addEventListener() {}};
  pc.ontrack({track});
  const video = context.__video;
  video.paused = false; video.videoWidth = 1280; video.onplaying();
  console.log(JSON.stringify({handed: handed.length, live: body.dataset.liveCast, display: video.style.display,
    show: show.src, sameStream: handed[0] === video.srcObject}));
}, 50);
'''


@pytest.mark.parametrize("sdp,accepts,expected", [
    ("v=0\r\nm=video 9 UDP\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n", True,
     {"handed": 1, "live": "cast", "display": "none", "show": "/index.html?output=1", "sameStream": True}),
    ("v=0\r\nm=video 9 UDP\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n", False,
     {"handed": 1, "live": "playing", "display": "block", "show": "about:blank", "sameStream": True}),
    ("v=0\r\nm=video 9 UDP\r\n", True,
     {"handed": 0, "live": "playing", "display": "block", "show": "about:blank", "sameStream": False}),
])
def test_cast_plays_inside_the_show_and_a_mirror_or_castless_show_goes_full_screen(sdp, accepts, expected):
    """A cast (offer with a data channel) goes to the show's Cast surfaces while the show keeps running."""
    import subprocess
    script = player.aether_receiver.SCRIPT.replace("const liveVideo = document.createElement('video');",
                                                   "const liveVideo = document.createElement('video');globalThis.__video=liveVideo;")
    result = subprocess.run(['node', '-e', CAST_HARNESS, json.dumps([sdp, accepts])], input=script, text=True,
                            capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == expected


def _web_calls(monkeypatch, active=True):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return types.SimpleNamespace(returncode=0 if active or argv[1:3] != ["--user", "is-active"] else 3)

    monkeypatch.setattr(player.subprocess, "run", run)
    monkeypatch.setattr(player, "WEB_WINDOW", {"wanted": None})
    return calls


WANTED = {"url": "https://www.disneyplus.com/", "x": 200, "y": 100, "width": 960, "height": 540}


def test_web_window_opens_over_its_surface_and_is_replaced_only_when_it_changes(monkeypatch):
    calls = _web_calls(monkeypatch)
    player.web_window({"permissions": {"play_audio": True}}, dict(WANTED))
    assert calls[0] == ["systemctl", "--user", "stop", "aether-web"]
    launch = calls[1]
    assert launch[:6] == ["systemd-run", "--user", "--unit=aether-web", "--collect", "--quiet", "--"]
    assert "--app=https://www.disneyplus.com/" in launch and "--window-position=200,100" in launch
    assert "--window-size=960,540" in launch and "--ozone-platform=x11" in launch and "--mute-audio" not in launch
    assert "--password-store=basic" in launch  # no keyring prompt on the projector
    calls.clear()
    player.web_window({}, dict(WANTED))
    assert calls == [["systemctl", "--user", "is-active", "--quiet", "aether-web"]]
    calls.clear()
    player.web_window({"permissions": {"play_audio": False}}, {**WANTED, "x": 300})
    assert calls[0][2] == "stop" and "--window-position=300,100" in calls[1] and "--mute-audio" in calls[1]
    calls.clear()
    player.web_window({}, None)
    assert calls == [["systemctl", "--user", "stop", "aether-web"]]


def test_a_closed_web_window_reopens(monkeypatch):
    calls = _web_calls(monkeypatch, active=False)
    player.web_window({}, dict(WANTED))
    calls.clear()
    player.web_window({}, dict(WANTED))
    assert calls[0][2] == "is-active" and calls[-1][0] == "systemd-run"


@pytest.mark.parametrize("bad", [
    {**WANTED, "url": "http://example.com/"}, {**WANTED, "url": "https://example.com/ --flag"},
    {**WANTED, "url": "javascript:alert(1)"}, {**WANTED, "url": "https://" + "a" * 2050},
    {**WANTED, "width": 10}, {**WANTED, "x": -5}, {**WANTED, "y": 1.5}, {**WANTED, "height": True}, ["https://x"],
])
def test_web_window_accepts_only_https_and_sane_rectangles(monkeypatch, bad):
    calls = _web_calls(monkeypatch)
    with pytest.raises(ValueError):
        player.web_window({}, bad)
    assert calls == []


def test_only_the_kiosk_on_this_pi_can_open_a_web_window(kiosk, monkeypatch):
    url, _config, _requests = kiosk
    calls = _web_calls(monkeypatch)
    post = lambda body, **headers: urlopen(Request(url + "/web-window", data=json.dumps(body).encode(), method="POST",
                                                   headers={"Content-Type": "application/json", **headers}))
    assert json.load(post({"window": WANTED})) == {"ok": True}
    assert calls[-1][0] == "systemd-run"
    with pytest.raises(HTTPError) as refused:
        post({"window": WANTED}, Origin="https://evil.test")
    assert refused.value.code == 403
    with pytest.raises(HTTPError) as invalid:
        post({"window": {**WANTED, "url": "http://plain.test/"}})
    assert invalid.value.code == 400


def test_the_menu_runs_device_actions_only_for_the_kiosk_on_this_pi(kiosk, monkeypatch):
    url, _config, _requests = kiosk
    post = lambda body, **headers: urlopen(Request(url + "/menu-action", data=json.dumps(body).encode(), method="POST",
                                                   headers={"Content-Type": "application/json", **headers}))
    player.WAKE.clear()
    assert json.load(post({"action": "sync"})) == {"ok": True, "detail": "syncing now"}
    assert player.WAKE.is_set()
    for bad, code in (({"action": "set_server"}, 400), ({"action": "sync"}, 403)):
        with pytest.raises(HTTPError) as refused:
            post(bad, **({"Origin": "https://evil.test"} if code == 403 else {}))
        assert refused.value.code == code


def test_menu_status_says_whether_studio_answered_recently(monkeypatch):
    config = {"server_url": "https://aetherstudio.local:8780", "show_name": "Halloween projection", "revision": 3}
    monkeypatch.setattr(player, "local_address", lambda _config: "192.168.1.40")
    monkeypatch.setattr(player, "CONTACT", {"at": 0.0})
    status = player.menu_status(config)
    assert status["server"] == "aetherstudio.local" and status["online"] is False and status["contact_age_s"] is None
    player.CONTACT["at"] = player.time.time() - 5
    assert player.menu_status(config)["online"] is True
    player.CONTACT["at"] = player.time.time() - 600
    assert player.menu_status(config)["online"] is False and player.menu_status(config)["show"] == "Halloween projection"
    assert player.menu_status(config)["updated_age_s"] is None
    config["last_update"] = {"version": "abc123", "at": player.time.time() - 120}
    assert 119 <= player.menu_status(config)["updated_age_s"] <= 121


def test_the_home_screen_exits_to_the_desktop_only_for_the_kiosk_on_this_pi(kiosk, monkeypatch):
    url, _config, _requests = kiosk
    calls = _web_calls(monkeypatch)
    post = lambda **headers: urlopen(Request(url + "/kiosk-exit", data=b"{}", method="POST", headers={"Content-Type": "application/json", **headers}))
    assert json.load(post()) == {"ok": True}
    assert ["systemctl", "--user", "stop", "aether-kiosk.service"] in calls
    assert ["systemctl", "--user", "stop", "aether-web"] in calls
    calls.clear()
    with pytest.raises(HTTPError) as refused:
        post(Origin="https://evil.test")
    assert refused.value.code == 403 and calls == []


def test_the_desktop_gets_a_way_back_and_chromium_stops_asking_for_a_keyring(tmp_path):
    install, home = tmp_path / "opt", tmp_path / "home"
    install.mkdir()
    (install / "kiosk.sh").write_text('exec chromium \\\n  --kiosk "$URL" \\\n  --no-first-run \\\n  --noerrdialogs\n')
    player.prepare_desktop(home, install)
    player.prepare_desktop(home, install)
    kiosk = (install / "kiosk.sh").read_text()
    assert kiosk.count("--password-store=basic") == 1 and "--no-first-run \\\n  --password-store=basic \\\n  --noerrdialogs" in kiosk
    for entry in (home / "Desktop/aether-map.desktop", home / ".local/share/applications/aether-map.desktop"):
        assert "Exec=systemctl --user restart aether-kiosk.service" in entry.read_text()
        assert entry.stat().st_mode & 0o111


def test_kiosk_forwards_the_shows_web_window_to_the_player():
    import subprocess
    script = re.search(r'<script>(.*?)</script>', player.PLAYER_START_PAGE, re.S)[1]
    harness = r'''
const vm = require('node:vm'), assert = require('node:assert/strict');
const script = require('node:fs').readFileSync(0, 'utf8');
const listeners = {}, posts = [];
const context = {
  fetch: async (url, options) => { if (options) posts.push([url, JSON.parse(options.body)]); return {json: async () => ({})}; },
  setTimeout: () => {}, encodeURIComponent, location: {origin: 'http://127.0.0.1:8777'}, devicePixelRatio: 2,
  window: {dispatchEvent() {}, addEventListener(name, fn) { listeners[name] = fn; }}, CustomEvent: class {},
  document: {addEventListener() {}, getElementById: () => ({removeAttribute() {}}), querySelector: () => ({}), body: {dataset: {}}},
};
vm.runInNewContext(script, context);
const show = {url: 'https://www.disneyplus.com/', x: 100, y: 50, width: 480, height: 270};
listeners.message({origin: 'https://evil.test', data: {aetherWebWindow: show}});
listeners.message({origin: 'http://127.0.0.1:8777', data: {other: 1}});
listeners.message({origin: 'http://127.0.0.1:8777', data: {aetherWebWindow: show}});
listeners.message({origin: 'http://127.0.0.1:8777', data: {aetherWebWindow: null}});
setImmediate(() => {
  assert.deepEqual(posts, [
    ['/web-window', {window: {url: show.url, x: 200, y: 100, width: 960, height: 540}}],
    ['/web-window', {window: null}],
  ]);
});
'''
    result = subprocess.run(['node', '-e', harness], input=script, text=True, capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr


def _key(code, value, kind=1):
    return player.KEY_EVENT.pack(0, 0, kind, code, value)


def test_function_key_presses_are_read_from_raw_keyboard_events():
    data = _key(59, 1) + _key(59, 0) + _key(4, 0, kind=4) + _key(30, 1) + _key(88, 1) + _key(60, 2)
    assert player.hotkeys_in(data) == ["F1", "F12"]


def test_insert_reaches_the_show_for_its_live_overlay():
    assert player.hotkeys_in(_key(110, 1) + _key(110, 0)) == ["Insert"]


def test_a_pressed_hotkey_reaches_a_waiting_kiosk_at_once_and_is_not_replayed():
    hub = player.Hotkeys()
    assert hub.wait(-1, 0) == {"id": 0, "key": None}
    got = []
    waiter = threading.Thread(target=lambda: got.append(hub.wait(0, 5)))
    waiter.start()
    hub.press("F2")
    waiter.join(timeout=2)
    assert got == [{"id": 1, "key": "F2"}]
    assert hub.wait(1, 0) == {"id": 1, "key": None}


def test_kiosk_hands_hotkeys_to_the_show_and_the_player_may_read_keyboards(kiosk, monkeypatch):
    url, _config, _requests = kiosk
    monkeypatch.setattr(player, "HOTKEYS", player.Hotkeys())
    player.HOTKEYS.press("F5")
    assert json.load(urlopen(url + "/hotkey?after=0")) == {"id": 1, "key": "F5"}
    with pytest.raises(HTTPError) as refused:
        urlopen(Request(url + "/hotkey?after=0", headers={"Host": "evil.test"}))
    assert refused.value.code == 403
    assert "postMessage({aetherHotkey:" in player.PLAYER_START_PAGE
    assert "SupplementaryGroups=input" in (ROOT / "install.sh").read_text()


LIVE_HARNESS = r'''
const vm = require('node:vm');
const script = require('node:fs').readFileSync(0, 'utf8');
const element = () => ({style:{}, dataset:{}, append() {}, setAttribute() {}, addEventListener() {},
  play: async () => {}, getTracks: () => []});
const posted = [];
const show = {src:'/index.html?output=1', dataset:{}, contentWindow:{postMessage: (data, origin) => posted.push([data, origin])}};
const peers = [];
class Peer { constructor() { peers.push(this); this.iceGatheringState = 'complete'; this.connectionState = 'new'; }
  async setRemoteDescription() {} async createAnswer() { return {}; } async setLocalDescription() { this.localDescription = {sdp:'answer'}; }
  addEventListener() {} close() {} }
class Stream { getTracks() { return []; } getVideoTracks() { return []; } addTrack() {} }
const body = {dataset:{}, append() {}};
const states = [];
const context = {
  playerPermissions:{play_audio:true, keep_display_awake:false}, navigator:{}, console, location:{origin:'http://127.0.0.1:8777'},
  document:{createElement: element, getElementById: id => id === 'saved-show' ? show : null, body,
    addEventListener() {}, removeEventListener() {}, visibilityState:'visible'},
  window:{addEventListener() {}, removeEventListener() {}},
  fetch: async (_url, options) => { if (options && options.method === 'POST') { states.push(JSON.parse(options.body).state); return {ok:true, json: async () => ({})}; }
    return {ok:true, json: async () => ({session:{id:'s1', offer:{type:'offer', sdp:'v=0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n'}}})}; },
  AbortSignal:{timeout: () => undefined}, AbortController, RTCPeerConnection: Peer, MediaStream: Stream,
  setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {}, Date,
};
vm.runInNewContext(script, context);
setTimeout(() => {
  const pc = peers[0], channel = {label:'aether-live'};
  pc.ondatachannel({channel});
  channel.onmessage({data:'#2'}); channel.onmessage({data:'{"half":'}); channel.onmessage({data:'1}'});
  const live = body.dataset.liveCast;
  pc.connectionState = 'closed'; pc.onconnectionstatechange();
  console.log(JSON.stringify({posted: posted.map(p => p[0].aetherLiveShow), origin: posted[0] && posted[0][1], live,
    after: body.dataset.liveCast || null, connected: states.includes('connected'), notice: context.__notice.style.display}));
}, 50);
'''


def test_live_edit_relays_the_show_to_the_renderer_and_restores_it_when_the_editor_leaves():
    import subprocess
    script = player.aether_receiver.SCRIPT.replace("const liveNotice = document.createElement('div');",
                                                   "const liveNotice = document.createElement('div');globalThis.__notice=liveNotice;")
    result = subprocess.run(['node', '-e', LIVE_HARNESS], input=script, text=True, capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {
        "posted": ['{"half":1}', None], "origin": "http://127.0.0.1:8777", "live": "live",
        "after": None, "connected": True, "notice": "none"}


ESC_HARNESS = r'''
const vm = require('node:vm');
const script = require('node:fs').readFileSync(0, 'utf8');
const els = {}, posts = [], polls = [];
const el = id => els[id] ??= {id, style:{}, dataset:{}, textContent:'', hidden:id==='result', removeAttribute() {}, setAttribute() {},
  getAttribute(name) { return this[name]; }, remove() { delete els[this.id]; },
  set src(v) { this._src = v; }, get src() { return this._src; }};
let keys = [];
const nextKey = () => new Promise(resolve => keys.push(resolve));
const context = {
  fetch: async (url, options) => {
    if (url.startsWith('/hotkey')) return {json: () => nextKey()};
    if (options && options.method === 'POST') { posts.push([url, JSON.parse(options.body)]); return {json: async () => ({})}; }
    return {json: async () => ({ready: true, claimed: true, setup: {step: 'done'}, name: 'Porch', generation: 'g1',
      menu: {server: 'aetherstudio.local', online: true, contact_age_s: 4, show: 'Halloween projection', revision: 3,
        address: '192.168.1.40', temperature_c: 48.3, player_version: 'abc123', render: {fps: 24, webgl: false, error: ''}}})};
  },
  setTimeout: (fn, ms) => { if (ms === 2000) polls.push(fn); else setTimeout(fn, 0); }, encodeURIComponent,
  location: {origin: 'http://127.0.0.1:8777', port: '8777'}, devicePixelRatio: 1,
  window: {dispatchEvent() {}, addEventListener() {}}, CustomEvent: class {},
  document: {addEventListener(name, fn) { if (name === 'keydown') context.keydown = fn; },
    getElementById: id => id === 'saved-show' ? els[id] : el(id), querySelector: () => el('h1'), body: {dataset: {}, append(e) { els[e.id] = e; }},
    createElement: () => ({style:{}, dataset:{}, getAttribute() { return this.src; }, remove() { delete els[this.id]; }})},
};
const tick = () => new Promise(r => setTimeout(r, 5));
const poll = async () => { const fn = polls.shift(); fn(); await tick(); };
(async () => {
  vm.runInNewContext(script, context); await tick();
  const before = !!els['saved-show'];
  keys.shift()({id: 1, key: 'Escape'}); await tick(); await poll();
  const stopped = {frame: !!els['saved-show'], status: els.status.textContent, name: els.detail.textContent, web: posts.at(-1), menu: !els.menu.hidden, lines: els['menu-status'].textContent.split('\n')};
  await new Promise(r => setTimeout(r, 450));
  keys.shift()({id: 2, key: 'Escape'}); await tick(); await poll();
  const resumed = !!els['saved-show'] && els.menu.hidden;
  // The same press also reaching the page counts once; a keyboard with no device access still works.
  context.keydown({key: 'Escape', preventDefault() {}}); await poll();
  const deduped = !!els['saved-show'];
  await new Promise(r => setTimeout(r, 450));
  context.keydown({key: 'Escape', preventDefault() {}}); await poll();
  console.log(JSON.stringify({before, stopped, resumed, deduped, pageStops: !els['saved-show']}));
})();
'''


def test_escape_on_the_player_keyboard_stops_the_show_for_the_home_screen_and_back():
    import subprocess
    assert player.hotkeys_in(_key(1, 1) + _key(1, 0)) == ["Escape"]
    script = re.search(r'<script>(.*?)</script>', player.PLAYER_START_PAGE, re.S)[1]
    result = subprocess.run(['node', '-e', ESC_HARNESS], input=script, text=True, capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {
        "before": True,
        "stopped": {"frame": False, "status": "Show paused. Press Esc (top-left key) to play it.", "name": "Porch",
                    "web": ["/web-window", {"window": None}], "menu": True,
                    "lines": ["\u25cf Connected to aetherstudio.local", "Show: Halloween projection \u00b7 revision 3",
                              "Display: 24 fps \u00b7 no WebGL", "Address 192.168.1.40 \u00b7 48.3 \u00b0C \u00b7 player abc123"]},
        "resumed": True, "deduped": True, "pageStops": True}


def test_the_show_page_reports_what_it_draws_and_status_carries_it(kiosk, monkeypatch):
    url, config, _requests = kiosk
    monkeypatch.setattr(player, "RENDER", {"report": None, "at": 0.0})
    assert player.device_status({**config, "show_dir": config["show_dir"]})["render"] is None
    post = lambda body, **headers: urlopen(Request(url + "/render-health", data=json.dumps(body).encode(), method="POST",
                                                   headers={"Content-Type": "application/json", **headers}))
    assert json.load(post({"fps": 23.6, "webgl": False, "error": ""})) == {"ok": True}
    render = player.device_status(config)["render"]
    assert render["fps"] == 24 and render["webgl"] is False and render["age_s"] >= 0
    for bad in ({"fps": 24}, {"fps": True, "webgl": True, "error": ""}, {"fps": 24, "webgl": True, "error": "x" * 301},
                {"fps": 24, "webgl": True, "error": "", "extra": 1}):
        with pytest.raises(HTTPError) as refused:
            post(bad)
        assert refused.value.code == 400
    with pytest.raises(HTTPError) as foreign:
        post({"fps": 24, "webgl": True, "error": ""}, Origin="https://evil.test")
    assert foreign.value.code == 403
    assert "aetherHealth" in player.PLAYER_START_PAGE


def test_the_native_kiosk_reports_what_vlc_is_playing(kiosk, monkeypatch):
    url, _config, _requests = kiosk
    monkeypatch.setattr(player, "NATIVE_PLAYING", {"video": "", "at": 0.0})
    post = lambda body: urlopen(Request(url + "/native-playing", data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"}))
    assert player.native_playing() is None
    assert json.load(post({"video": "/opt/show/.current/media/baked.mp4"})) == {"ok": True}
    assert player.native_playing()["video"] == "baked.mp4"
    post({"video": ""})
    assert player.native_playing() is None
