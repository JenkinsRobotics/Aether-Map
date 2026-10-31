import { expect, it } from 'vitest';
import { deploySteps } from './DeployProgress';
import type { DeviceStatus, MapDevice } from '../api';

const device = (status: Partial<DeviceStatus> | null, seen = 100): MapDevice =>
  ({ id: 'pi', name: 'raspberrypi2', mine: true, claimed: true, seen, document: 'doc', status: status as DeviceStatus });
const states = (steps: ReturnType<typeof deploySteps>) => steps.map(step => step.state);

it('follows a deployment from sent, through the download, to drawing on the projector', () => {
  expect(states(deploySteps(device({ show: { id: 'old', revision: 2 } }, 95), 'doc', 7, 100))).toEqual(['done', 'active', 'waiting']);
  expect(deploySteps(device({ show: { id: 'old', revision: 2 } }, 95), 'doc', 7, 100)[1].detail).toMatch(/Last heard from 5 s ago/);
  const downloading = deploySteps(device({ show: { id: 'old', revision: 2 }, download: { name: 'm.mp4', done_mb: 11, total_mb: 22 } }), 'doc', 7, 100);
  expect(downloading[1]).toMatchObject({ label: 'Downloading the show', state: 'active', percent: 50, detail: '11 of 22 MB' });
  // An older revision of the same show is not this deployment yet.
  expect(states(deploySteps(device({ show: { id: 'doc', revision: 6 } }), 'doc', 7, 100))).toEqual(['done', 'active', 'waiting']);
  expect(states(deploySteps(device({ show: { id: 'doc', revision: 7 }, render: null }), 'doc', 7, 100))).toEqual(['done', 'done', 'active']);
  const playing = deploySteps(device({ show: { id: 'doc', revision: 7 }, render: { fps: 24, webgl: false, error: '', age_s: 4 } }), 'doc', 7, 100);
  expect(states(playing)).toEqual(['done', 'done', 'done']);
  expect(playing[2].detail).toBe('24 fps');
  const native = deploySteps(device({ show: { id: 'doc', revision: 7 }, playing: { video: 'm.mp4', age_s: 2 } }), 'doc', 7, 100);
  expect(states(native)).toEqual(['done', 'done', 'done']);
  expect(native[2].detail).toBe('Video playing in the native player');
});
