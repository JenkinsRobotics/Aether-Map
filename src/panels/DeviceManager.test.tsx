// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { DeviceManager } from './DeviceManager';
import { devices, androidReceiverAvailable, type MapDevice } from '../api';
import { mirrorDevice } from '../live-cast';
const store = vi.hoisted(() => ({
  list: [{ id: 'pi', name: 'Porch', mine: true, claimed: true, document: null, seen: 0 }] as MapDevice[],
  nowS: 0, error: '', setError: vi.fn(), refresh: vi.fn(), online: () => true,
}));
vi.mock('../use-map-devices', () => ({ useMapDevices: () => store, ago: () => '' }));
vi.mock('../api', () => ({ hosted: true, library: { shows: vi.fn(async () => [{ id: 'cube', name: 'Cube demo.aethermap' }]) }, androidReceiverAvailable: vi.fn(), androidReceiverDownloadURL: () => '/api/map/aether-map-receiver.apk', installerDownloadURL: () => '/installer', devices: { claim: vi.fn(), assign: vi.fn(), forget: vi.fn(), rename: vi.fn(), command: vi.fn() } }));
vi.mock('../live-cast', () => ({ mirrorDevice: vi.fn() }));
vi.mock('../live/live-edit', () => ({ startLiveEdit: vi.fn(), stopLiveEdit: vi.fn(), useLiveEdit: () => null }));
vi.mock('../deploy-to-player', () => ({ deploySavedShow: vi.fn(async () => ['The show plays once and holds its last moment.']) }));
beforeEach(() => { vi.clearAllMocks(); vi.mocked(androidReceiverAvailable).mockResolvedValue(false); store.list = [{ id: 'pi', name: 'Porch', mine: true, claimed: true, document: null, seen: 0 }]; store.refresh.mockResolvedValue(undefined); });
afterEach(cleanup);
const mount = () => render(<DeviceManager documentID={null} dirty={false} installerURL="https://studio.test/api/map/install.sh" />);

it('keeps a failed pairing visible and preserves its code for correction', async () => {
  vi.mocked(devices.claim).mockRejectedValueOnce(new Error('Code expired. Use the new code on the player.')).mockResolvedValue({ device_id: 'pi' });
  mount(); fireEvent.click(screen.getByRole('button', { name: 'Pair a device' }));
  const input = screen.getByRole('textbox', { name: 'Pairing code' });
  expect((screen.getByRole('button', { name: 'Pair' }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(input, { target: { value: '12345x' } });
  expect((input as HTMLInputElement).value).toBe('12345');
  fireEvent.change(input, { target: { value: '123456' } });
  fireEvent.click(screen.getByRole('button', { name: 'Pair' }));
  await screen.findByRole('alert'); expect(screen.getByRole('alert').textContent).toContain('expired');
  expect((input as HTMLInputElement).value).toBe('123456');
  fireEvent.change(input, { target: { value: '654321' } }); fireEvent.submit(input.closest('form')!);
  await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Pair a device' })).toBeNull());
  expect(devices.claim).toHaveBeenNthCalledWith(2, '654321'); expect(store.refresh).toHaveBeenCalledOnce();
});
it('reports actual video measurements and limitation guidance and stops on demand', async () => {
  let signal!: AbortSignal;
  vi.mocked(mirrorDevice).mockImplementation((_id, stop, status, diagnostics) => {
    signal = stop; status('Mirroring');
    diagnostics?.({ audio: false, width: 1920, height: 1080, fps: 29.7, videoMbps: 4.2, roundTripMs: 21, limitation: 'bandwidth' });
    return new Promise(resolve => stop.addEventListener('abort', () => resolve(), { once: true }));
  });
  mount(); fireEvent.click(screen.getByRole('button', { name: 'Mirror live' }));
  expect(screen.getByLabelText('Live connection details').textContent).toContain('1920 × 1080 · 30 fps · 4.20 Mbps video · 21 ms network round trip');
  expect(screen.getByText(/Network bandwidth is limiting/)).toBeTruthy();
  expect(screen.getByText(/Video only/)).toBeTruthy();
  expect(screen.getByText(/does not include rendering/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Stop mirroring' })); expect(signal.aborted).toBe(true);
  await waitFor(() => expect(screen.queryByLabelText('Live connection details')).toBeNull());
});
it('cancels sharing when the Players panel unmounts', async () => {
  let signal!: AbortSignal;
  vi.mocked(mirrorDevice).mockImplementation((_id, stop) => {
    signal = stop; return new Promise(resolve => stop.addEventListener('abort', () => resolve(), { once: true }));
  });
  const view = mount(); fireEvent.click(screen.getByRole('button', { name: 'Mirror live' })); view.unmount();
  expect(signal.aborted).toBe(true);
});

it('casts into the show on a standalone player, but only mirrors to a TV receiver', async () => {
  vi.mocked(mirrorDevice).mockImplementation((_id, stop, status) => {
    status('Mirroring'); return new Promise(resolve => stop.addEventListener('abort', () => resolve(), { once: true }));
  });
  const view = mount(); fireEvent.click(screen.getByRole('button', { name: 'Cast into show' }));
  expect(vi.mocked(mirrorDevice).mock.calls[0][4]).toBe(true);
  expect(screen.getByRole('status').textContent).toContain('Cast surfaces');
  fireEvent.click(screen.getByRole('button', { name: 'Stop casting' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Cast into show' })).toBeTruthy());
  view.unmount(); store.list[0].kind = 'live_receiver'; mount();
  expect(screen.queryByRole('button', { name: 'Cast into show' })).toBeNull();
});
it('offers live mirroring without offline deployment on a TV receiver', () => {
  store.list[0].kind = 'live_receiver';
  render(<DeviceManager documentID="saved" dirty={false} installerURL="https://studio.test/api/map/install.sh" />);
  expect(screen.getByRole('button', { name: 'Mirror live' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Deploy this show' })).toBeNull();
  expect(screen.getByText(/live receiver/)).toBeTruthy();
  expect(screen.getByText(/Saved shows require/)).toBeTruthy();
});

it('offers a TV installer only when the host has the verified artifact', async () => {
  vi.mocked(androidReceiverAvailable).mockResolvedValue(true);
  mount(); fireEvent.click(screen.getByRole('button', { name: 'Set up a new one' }));
  expect(await screen.findByRole('button', { name: 'Download TV receiver' })).toBeTruthy();
  expect(screen.getByRole('region', { name: 'Android TV receiver setup' }).textContent).toContain('HTTPS');
});
it('keeps a legacy Pi-only host free of an unavailable TV download', async () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: 'Set up a new one' }));
  await waitFor(() => expect(androidReceiverAvailable).toHaveBeenCalledOnce());
  expect(screen.queryByRole('button', { name: 'Download TV receiver' })).toBeNull();
  expect(screen.getByRole('button', { name: 'Download projector installer' })).toBeTruthy();
});

it('a server with its own HTTPS authority pins it before installing', async () => {
  const { bootstrapCommand } = await import('./DeviceManager');
  expect(bootstrapCommand('http://localhost:8780/api/map/install.sh', null)).toBe('curl -sSL http://localhost:8780/api/map/install.sh | bash');
  const pinned = bootstrapCommand('https://aetherstudio.local:8443/api/map/install.sh', 'ab'.repeat(32));
  expect(pinned).toContain('curl -sk https://aetherstudio.local:8443/api/network/ca.pem -o aether-ca.pem');
  expect(pinned).toContain(`echo "${'ab'.repeat(32)}  aether-ca.pem" | sha256sum -c`);
  expect(pinned).toContain('curl --cacert aether-ca.pem -sSL https://aetherstudio.local:8443/api/map/install.sh | bash');
});

const status = { player_version: 'abc123def456', app_release: 'release-1', show: { id: 'saved', revision: 4 }, uptime_s: 7200,
  system_uptime_s: 90000, disk_free_mb: 12000, temperature_c: 52.4, model: 'Raspberry Pi 5 Model B', os: 'Debian GNU/Linux 12',
  hostname: 'porch-pi', address: '10.0.0.5', permissions: { keep_display_awake: true, play_audio: true, allow_updates: true },
  last_error: '2026-10-27 12:00:00 /api/map/media/a.png failed (timed out)', update_pending: false };
const withStatus = (extra: Partial<MapDevice> = {}) => { store.list = [{ ...store.list[0], status, ...extra }]; vi.mocked(devices.command).mockResolvedValue({ id: 'c1' }); };

it('keeps remote controls off a host that does not report device status', () => {
  mount();
  expect(screen.queryByRole('button', { name: 'Restart player' })).toBeNull();
});
it('shows what a remote player reports and sends it commands', async () => {
  withStatus(); mount();
  const details = screen.getByLabelText('Porch details').textContent!;
  for (const text of ['10.0.0.5', '52 °C', 'up 2 h', 'Raspberry Pi 5 Model B']) expect(details).toContain(text);
  expect(screen.getByText('Player abc123')).toBeTruthy();
  expect(screen.getByText(/a\.png failed/)).toBeTruthy();
  for (const [name, type] of [['Identify', 'identify'], ['Sync now', 'sync'], ['Update player', 'update'], ['Restart player', 'restart']] as const) {
    fireEvent.click(screen.getByRole('button', { name }));
    await waitFor(() => expect(devices.command).toHaveBeenLastCalledWith('pi', type, type === 'identify' ? { seconds: 20 } : {}));
  }
  expect(store.refresh).toHaveBeenCalled();
});
it('asks before rebooting a remote player', async () => {
  withStatus(); mount();
  fireEvent.click(screen.getByRole('button', { name: 'Reboot' }));
  expect(devices.command).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Reboot Porch' }));
  await waitFor(() => expect(devices.command).toHaveBeenCalledWith('pi', 'reboot', {}));
});
it('shows the result of the latest command, including logs', async () => {
  withStatus({ commands: [{ id: 'c2', type: 'logs', state: 'done', ok: true, detail: 'line one\nline two', created: 1 }] });
  mount();
  fireEvent.click(screen.getByRole('button', { name: 'Logs' }));
  await waitFor(() => expect(devices.command).toHaveBeenCalledWith('pi', 'logs', { lines: 100 }));
  expect(screen.getByRole('dialog', { name: 'Porch logs' }).textContent).toContain('line two');
  cleanup();
  withStatus({ commands: [{ id: 'c3', type: 'set_server', state: 'done', ok: false, detail: 'could not reach https://x', created: 2 }] });
  mount();
  expect(screen.getByRole('status', { name: 'Porch last command' }).textContent).toContain('could not reach');
});
it('changes Wi-Fi, host and permissions from the network', async () => {
  withStatus(); mount();
  fireEvent.click(screen.getByRole('button', { name: 'Device settings' }));
  const dialog = screen.getByRole('dialog', { name: 'Porch settings' });
  fireEvent.change(screen.getByRole('textbox', { name: 'Wi-Fi network' }), { target: { value: 'Venue' } });
  fireEvent.change(screen.getByLabelText('Wi-Fi password'), { target: { value: 'correct horse' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save network' }));
  await waitFor(() => expect(devices.command).toHaveBeenCalledWith('pi', 'add_wifi', { ssid: 'Venue', password: 'correct horse' }));
  fireEvent.change(screen.getByRole('textbox', { name: 'Host address' }), { target: { value: 'studio.example:8780' } });
  fireEvent.click(screen.getByRole('button', { name: 'Use this host' }));
  await waitFor(() => expect(devices.command).toHaveBeenCalledWith('pi', 'set_server', { url: 'studio.example:8780' }));
  fireEvent.click(screen.getByRole('checkbox', { name: 'Play audio' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save permissions' }));
  await waitFor(() => expect(devices.command).toHaveBeenCalledWith('pi', 'set_permissions', { keep_display_awake: true, play_audio: false, allow_updates: true }));
  expect(dialog).toBeTruthy();
});

it('deploys a saved show from the Players page and names what each player runs', async () => {
  const { deploySavedShow } = await import('../deploy-to-player');
  mount();
  expect(screen.queryByRole('button', { name: 'Deploy this show' })).toBeNull();
  fireEvent.click(await screen.findByRole('button', { name: 'Deploy a show…' }));
  await waitFor(() => expect((screen.getByLabelText('Show to deploy') as HTMLSelectElement).value).toBe('cube'));
  fireEvent.click(screen.getByRole('button', { name: 'Deploy' }));
  await waitFor(() => expect(deploySavedShow).toHaveBeenCalledWith('cube', 'pi', 'Porch', undefined));
  expect(await screen.findByText('The show plays once and holds its last moment.')).toBeTruthy();
  store.list = [{ ...store.list[0], document: 'cube' }];
  cleanup(); mount();
  expect(await screen.findByText(/playing Cube demo/)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Open show' })).toBeTruthy();
});

it('adds an output for an unrouted player, then deploys and goes live with the open show', async () => {
  const { emptyShow } = await import('../document');
  const { startLiveEdit } = await import('../live/live-edit');
  const show = emptyShow(), onRoute = vi.fn();
  const { rerender } = render(<DeviceManager show={show} documentID="doc" dirty={false} onRoute={onRoute} installerURL="https://studio.test/api/map/install.sh" />);
  expect((screen.getByRole('button', { name: 'Go live' }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: 'Add output for this player' }));
  expect(onRoute).toHaveBeenCalledWith('pi', 'Porch');
  const routed = { ...show, outputs: [{ ...show.outputs[0], kind: 'edge' as const, deviceId: 'pi' }] };
  rerender(<DeviceManager show={routed} documentID="doc" dirty={true} onRoute={onRoute} installerURL="https://studio.test/api/map/install.sh" />);
  expect(screen.queryByRole('button', { name: 'Add output for this player' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Go live' }));
  await waitFor(() => expect(startLiveEdit).toHaveBeenCalledWith('pi', routed));
  expect(devices.assign).toHaveBeenCalledWith('pi', 'doc');
});

it('says whether the screen is drawing, from the show page report', async () => {
  const { displayState } = await import('./DeviceRemote');
  const status = { show: { id: 'cube', revision: 4 }, model: 'Raspberry Pi 2' } as Parameters<typeof displayState>[0];
  expect(displayState({ ...status, render: undefined })).toBeNull();
  expect(displayState({ ...status, render: null })).toMatch(/no report/);
  expect(displayState({ ...status, render: { fps: 24, webgl: true, error: '', age_s: 5 } })).toBe('Display · drawing · 24 fps');
  expect(displayState({ ...status, render: { fps: 0, webgl: false, error: 'context lost', age_s: 5 } })).toMatch(/WebGL unavailable.*context lost/);
  expect(displayState({ ...status, render: { fps: 24, webgl: true, error: '', age_s: 600 } })).toMatch(/not drawing.*Restart player/);
});

it('says when a player is still downloading its show', async () => {
  const { downloadState } = await import('./DeviceRemote');
  const status = { show: { id: 'cube', revision: 4 } } as Parameters<typeof downloadState>[0];
  expect(downloadState(status)).toBeNull();
  expect(downloadState({ ...status, download: { name: 'm1.mp4', done_mb: 12.5, total_mb: 22.7 } })).toBe('Downloading the show · m1.mp4 · 12.5 of 22.7 MB');
  expect(downloadState({ ...status, download: { name: 'player update', kind: 'player', done: 1, total: 3 } })).toBe('Updating the player · file 2 of 3');
  const { playerKind } = await import('./DeviceRemote');
  const { playerVersionState } = await import('./DeviceRemote');
  const v = { ...status, player_version: '98e0ac50c887' };
  expect(playerVersionState(v, '98e0ac50c887')).toBe('Player 98e0ac · up to date');
  expect(playerVersionState(v, '31028d02d9b1')).toBe('Player 98e0ac · update available (newest 31028d): press Update player');
  expect(playerVersionState(v, null)).toBe('Player 98e0ac');
  expect(playerKind(status)).toBeNull();
  expect(playerKind({ ...status, native: true })).toMatch(/^Native player/);
  expect(playerKind({ ...status, native: false, kiosk_note: 'native needs VLC (cvlc)' })).toBe('Browser player · native needs VLC (cvlc)');
});

it('updates every managed player at once', async () => {
  const status = { player_version: 'abc', app_release: '', show: { id: null, revision: null }, uptime_s: 1, system_uptime_s: 1, disk_free_mb: 1, temperature_c: 1,
    model: 'Pi', os: '', hostname: '', address: '', permissions: {}, last_error: '', update_pending: false };
  store.list = [{ ...store.list[0], status }, { id: 'tv', name: 'Lobby', mine: true, claimed: true, document: null, seen: 0, kind: 'live_receiver' }, { id: 'pi2', name: 'Garage', mine: true, claimed: true, document: null, seen: 0, status }];
  mount();
  fireEvent.click(screen.getByRole('button', { name: 'Update all players' }));
  await waitFor(() => expect(devices.command).toHaveBeenCalledTimes(2));
  expect(vi.mocked(devices.command).mock.calls.map(c => [c[0], c[1]])).toEqual([['pi', 'update'], ['pi2', 'update']]);
});

it('renders the show to video and then deploys it to a native player, with progress', async () => {
  const { emptyShow } = await import('../document');
  store.list = [{ ...store.list[0], status: { native: true, model: 'Raspberry Pi 2', show: { id: null, revision: null } } as never }];
  const show = emptyShow(), routed = { ...show, outputs: [{ ...show.outputs[0], kind: 'edge' as const, deviceId: 'pi' }] };
  let finish = () => {};
  const onBake = vi.fn((_id: string, _status: unknown, progress: (text: string) => void) => { progress('Baking Canvas 1 · 40%'); return new Promise<void>(resolve => { finish = resolve; }); });
  render(<DeviceManager show={routed} documentID="doc" dirty={false} onBake={onBake} installerURL="https://studio.test/api/map/install.sh" />);
  expect(screen.queryByRole('button', { name: 'Bake video' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Render and deploy' }));
  expect(onBake.mock.calls[0][0]).toBe('pi');
  expect(await screen.findByText('Baking Canvas 1 · 40%')).toBeTruthy();
  expect(devices.assign).not.toHaveBeenCalled();
  finish();
  await waitFor(() => expect(devices.assign).toHaveBeenCalledWith('pi', 'doc'));
  expect(await screen.findByRole('list', { name: 'Deployment progress' })).toBeTruthy();
});

it('opens a deployment progress window when the open show is deployed', async () => {
  const { emptyShow } = await import('../document');
  const show = emptyShow(), routed = { ...show, outputs: [{ ...show.outputs[0], kind: 'edge' as const, deviceId: 'pi' }] };
  render(<DeviceManager show={routed} documentID="doc" revision={3} dirty={false} installerURL="https://studio.test/api/map/install.sh" />);
  fireEvent.click(screen.getByRole('button', { name: 'Deploy this show' }));
  await waitFor(() => expect(devices.assign).toHaveBeenCalledWith('pi', 'doc'));
  expect(await screen.findByRole('list', { name: 'Deployment progress' })).toBeTruthy();
  expect(screen.getByText('Sent to Porch')).toBeTruthy();
  expect(screen.getByText('Waiting for the player to check in')).toBeTruthy();
});
