// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const device: Record<string, unknown> = { id: 'pi', name: 'raspberrypi2', mine: true, claimed: true, document: 'other', seen: 0 };
vi.mock('../use-map-devices', () => ({ useMapDevices: () => ({ list: [device], online: () => true }) }));
vi.mock('../api', () => ({ devices: { assign: vi.fn(async () => ({ device_id: 'pi' })), command: vi.fn(async () => ({ id: 'c' })) } }));
vi.mock('../live/live-edit', () => ({ startLiveEdit: vi.fn(), stopLiveEdit: vi.fn(), useLiveEdit: () => null }));
const { devices } = await import('../api');
const { startLiveEdit } = await import('../live/live-edit');
const { emptyShow } = await import('../document');
const { OutputProperties } = await import('./OutputProperties');
afterEach(cleanup);

const mount = (documentID: string | null) => {
  const show = emptyShow(); show.outputs[0] = { ...show.outputs[0], kind: 'edge', deviceId: 'pi' };
  render(<OutputProperties show={show} output={show.outputs[0]} display={null} documentID={documentID} onChange={() => {}} onOpen={() => {}}
    onOpenWireless={() => {}} onMatchDisplay={() => {}} recordingSize="1080p" onRecordingSize={() => {}} />);
  return show;
};

it('streams an edge output to its player like a monitor output opens a window', async () => {
  const show = mount('doc');
  fireEvent.click(screen.getByRole('button', { name: 'Go live on raspberrypi2' }));
  // The player is on another show, so it first takes this one's renderer.
  await waitFor(() => expect(startLiveEdit).toHaveBeenCalledWith('pi', show));
  expect(devices.assign).toHaveBeenCalledWith('pi', 'doc');
});

it('asks for a saved show before streaming', () => {
  mount(null);
  expect((screen.getByRole('button', { name: 'Go live on raspberrypi2' }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText(/Save the show to Studio/)).toBeTruthy();
});

it('updates a player too old for live editing before going live', async () => {
  device.status = { model: 'Raspberry Pi 2' };
  try {
    mount('doc');
    fireEvent.click(screen.getByRole('button', { name: 'Go live on raspberrypi2' }));
    await waitFor(() => expect(startLiveEdit).toHaveBeenCalled());
    expect(devices.command).toHaveBeenCalledWith('pi', 'update');
  } finally { delete device.status; }
});

it('renders and deploys to a native player from the Output device tab', async () => {
  device.status = { native: true, model: 'Raspberry Pi 2' };
  try {
    const show = emptyShow(); show.outputs[0] = { ...show.outputs[0], kind: 'edge', deviceId: 'pi' };
    const onDeploy = vi.fn(async (_id: string, _status: unknown, progress: (text: string, percent?: number) => void) => { progress('Baking Canvas 1 · 50%', 50); });
    render(<OutputProperties show={show} output={show.outputs[0]} display={null} documentID="doc" onChange={() => {}} onOpen={() => {}}
      onOpenWireless={() => {}} onMatchDisplay={() => {}} recordingSize="1080p" onRecordingSize={() => {}} onDeploy={onDeploy} />);
    fireEvent.click(screen.getByRole('button', { name: 'Render and deploy' }));
    await waitFor(() => expect(onDeploy).toHaveBeenCalledWith('pi', device.status, expect.any(Function)));
    expect(await screen.findByText('Deployed. The player downloads it next.')).toBeTruthy();
  } finally { delete device.status; }
});
