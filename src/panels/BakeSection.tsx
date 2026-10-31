import { useState } from 'react';
import { Button, InspectorSection } from '@aether/ui';
import type { MapShow } from '../document';
import type { DeviceStatus } from '../api';
import { freshBake } from '../bake';
import { useMapDevices } from '../use-map-devices';

export type BakeRunner = (deviceID: string, status: DeviceStatus | null | undefined, progress: (text: string, percent?: number) => void) => Promise<void>;

/** Render's bake: one row per player output, its state, and a bar while it bakes. */
export function BakeSection({ show, onBake }: { show: MapShow; onBake: BakeRunner }) {
  const { list } = useMapDevices();
  const [running, setRunning] = useState<{ id: string; text: string; percent?: number } | null>(null);
  const [error, setError] = useState('');
  const outputs = show.outputs.filter(o => o.kind === 'edge' && o.deviceId);
  return <InspectorSection title="Bake video">
    {!outputs.length && <p className="map-hint">Add an Edge device output to bake a video for a player.</p>}
    {outputs.map(output => {
      const device = list.find(d => d.id === output.deviceId), scene = show.scenes.find(s => s.id === output.sceneId);
      const baked = !!scene && !!freshBake(show, scene), mine = running?.id === output.id;
      return <div key={output.id} className="map-bake-row">
        <p><strong>{device?.name ?? output.name}</strong> · {scene?.name ?? 'No scene'} · {baked ? 'Baked' : 'Not baked'}</p>
        <Button primary={!baked} disabled={running !== null} onClick={async () => {
          setError(''); setRunning({ id: output.id, text: 'Choose this tab when Chrome asks what to share.' });
          try { await onBake(output.deviceId!, device?.status, (text, percent) => setRunning({ id: output.id, text, percent })); }
          catch (problem) { setError((problem as Error).message); }
          finally { setRunning(null); }
        }}>{baked ? 'Bake again' : 'Bake video'}</Button>
        {mine && <><div className="map-deploy-bar" role="progressbar" aria-label="Bake progress" aria-valuenow={running.percent ?? 0} aria-valuemin={0} aria-valuemax={100}>
          <div style={{ width: `${running.percent ?? 4}%` }} /></div><p className="map-hint">{running.text}</p></>}
      </div>;
    })}
    {error && <p className="map-error">{error}</p>}
  </InspectorSection>;
}
