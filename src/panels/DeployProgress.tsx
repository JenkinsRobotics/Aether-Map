import { Button, Dialog } from '@aether/ui';
import type { MapDevice } from '../api';

export type StepState = 'done' | 'active' | 'waiting';
export interface DeployStep { label: string; state: StepState; detail?: string; percent?: number }

/** The handoff to a player as it reports it: sent, received (with the
 * download), then drawing. Nothing here is inferred from time passing. */
export function deploySteps(device: MapDevice, documentID: string, revision: number | null, nowS: number): DeployStep[] {
  const status = device.status, download = status?.download;
  const received = !!status && status.show.id === documentID && (revision == null || (status.show.revision ?? 0) >= revision) && !download;
  const render = status?.render;
  const native = received && !!status?.playing;
  const drawing = native || (received && !!render && render.age_s < 60 && render.fps > 0);
  const seen = Math.max(0, Math.round(nowS - device.seen));
  return [
    { label: `Sent to ${device.name}`, state: 'done' },
    download?.kind === 'player'
      ? { label: 'Updating the player first', state: 'active', detail: `File ${(download.done ?? 0) + 1} of ${download.total}`,
        percent: download.total ? Math.round((download.done ?? 0) / download.total * 100) : undefined }
    : download
      ? { label: 'Downloading the show', state: 'active', detail: `${download.done_mb}${download.total_mb ? ` of ${download.total_mb}` : ''} MB`,
        percent: download.total_mb ? Math.min(100, Math.round((download.done_mb ?? 0) / download.total_mb * 100)) : undefined }
      : received ? { label: 'Received by the player', state: 'done' }
        : { label: 'Waiting for the player to check in', state: 'active', detail: `Last heard from ${seen} s ago. Players check every 15 seconds.` },
    drawing ? { label: 'Playing on the projector', state: 'done', detail: native ? 'Video playing in the native player' : `${render!.fps} fps` }
      : { label: 'Playing on the projector', state: received ? 'active' : 'waiting', detail: received ? 'Starting the show…' : undefined },
  ];
}

const MARK: Record<StepState, string> = { done: '✓', active: '…', waiting: '' };

export function DeployProgress({ device, documentID, revision, nowS, onClose }: {
  device: MapDevice; documentID: string; revision: number | null; nowS: number; onClose: () => void;
}) {
  const steps = deploySteps(device, documentID, revision, nowS);
  const finished = steps.every(step => step.state === 'done');
  return <Dialog open title={`Deploying to ${device.name}`} onClose={onClose}
    actions={<Button primary={finished} onClick={onClose}>{finished ? 'Done' : 'Close'}</Button>}>
    <ol className="map-deploy-steps" aria-label="Deployment progress">
      {steps.map(step => <li key={step.label} data-state={step.state}>
        <span className="map-deploy-mark" aria-hidden="true">{MARK[step.state]}</span>
        <div><strong>{step.label}</strong>
          {step.percent != null && <div className="map-deploy-bar" role="progressbar" aria-valuenow={step.percent} aria-valuemin={0} aria-valuemax={100}><div style={{ width: `${step.percent}%` }} /></div>}
          {step.detail && <p className="map-hint">{step.detail}</p>}</div>
      </li>)}
    </ol>
  </Dialog>;
}
