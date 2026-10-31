import { expect, it } from 'vitest';
import { emptyShow, type MediaRef } from './document';
import { bakeKey, bakeShow, bakeSize, bakedSurface, freshBake, liveOnly, withBake } from './bake';
import { normalizeDocument } from './normalize-document';
import { parseShow, serializeShow } from './show-file';
import { showForOutput, findOutput } from './document';
import { deploymentReadiness } from './deployment-readiness';

const video: MediaRef = { id: 'mbake', file: 'mbake.mp4', name: 'Baked Main', kind: 'video', bytes: 10, duration: 40, width: 1280, height: 720 };

it('keeps a bake fresh through saving and reopening, and stale after an edit', () => {
  const raw = emptyShow(), { width, height } = raw.output;
  raw.scenes[0].surfaces = [{ id: 'red', name: 'Red', enabled: true, color: '#f00', corners: [[0, 0], [width, 0], [width, height], [0, height]],
    source: { mediaId: null, rect: [0, 0, width, height], fill: '#ff0000' }, masks: [], opacity: 1, clips: [], cues: [] }];
  const show = normalizeDocument(raw), scene = show.scenes[0];
  const baked = normalizeDocument(withBake(show, scene.id, video, bakeKey(show, scene)));
  const reopened = parseShow(serializeShow(baked));
  expect(freshBake(reopened, reopened.scenes[0])?.id).toBe('mbake');
  // The player asks of the show as its output binds it.
  const bound = showForOutput(reopened, findOutput(reopened, null));
  expect(freshBake(bound, bound.scenes[0])?.id).toBe('mbake');
  const edited = { ...reopened, scenes: reopened.scenes.map(s => ({ ...s, durationS: s.durationS + 1 })) };
  expect(freshBake(edited, edited.scenes[0])).toBeNull();
});

it('replaces the previous bake media rather than accumulating it', () => {
  const show = emptyShow(), id = show.scenes[0].id;
  const once = withBake(show, id, video, 'k1'), twice = withBake(once, id, { ...video, id: 'm2', file: 'm2.mp4' }, 'k2');
  expect(twice.media.map(m => m.id)).toEqual(['m2']);
  expect(twice.scenes[0].bake).toEqual({ mediaId: 'm2', key: 'k2' });
});

it('renders the scene uncropped and unmixed on its own output', () => {
  const show = { ...emptyShow(), activeTimelineID: 'other', output: { ...emptyShow().output, blackout: true } };
  const program = bakeShow(show, show.scenes[0].id);
  expect(program.outputs).toHaveLength(1);
  expect(program.outputs[0].sceneId).toBe(show.scenes[0].id);
  expect(program.outputs[0].crop).toBeUndefined();
  expect(program.output.blackout).toBe(false);
  expect(program.activeTimelineID).toBeUndefined();
});

it('fits the artboard into the bake box in even pixels', () => {
  expect(bakeSize({ width: 1920, height: 1080 }, { width: 1280, height: 720 })).toEqual({ width: 1280, height: 720 });
  expect(bakeSize({ width: 1000, height: 333 }, { width: 1920, height: 1080 })).toEqual({ width: 1000, height: 334 });
  expect(bakeSize({ width: 4000, height: 3000 }, { width: 1280, height: 720 })).toEqual({ width: 960, height: 720 });
});

it('covers the artboard with the bake and leaves only live sources out of it', () => {
  const s = bakedSurface(video, { width: 1920, height: 1080 }, 12.5, true);
  expect(s.corners).toEqual([[0, 0], [1920, 0], [1920, 1080], [0, 1080]]);
  expect(s.source).toMatchObject({ mediaId: 'mbake', rect: [0, 0, 1280, 720] });
  expect([s.mediaTimeS, s.mediaLoop]).toEqual([12.5, true]);
  const rect: [number, number, number, number] = [0, 0, 1, 1];
  expect(liveOnly({ mediaId: null, rect, web: { url: 'https://example.com' } })).toBe(true);
  expect(liveOnly({ mediaId: null, rect, cast: true })).toBe(true);
  expect(liveOnly({ mediaId: null, rect, fill: '#ff0000' })).toBe(false);
});

it('tells the operator whether a player will play a bake', () => {
  const show = emptyShow(); show.outputs[0] = { ...show.outputs[0], kind: 'edge', deviceId: 'pi' };
  expect(deploymentReadiness(show, 'pi').notes.join()).toMatch(/not baked/i);
  const baked = withBake(show, show.scenes[0].id, video, bakeKey(show, show.scenes[0]));
  expect(deploymentReadiness(baked, 'pi').notes.join()).toMatch(/baked video/i);
});

it('keeps a stale bake and its video, marked stale, so a player still plays the newest one', async () => {
  const { markStaleBakes } = await import('./bake');
  const show = normalizeDocument(emptyShow()), scene = show.scenes[0];
  const baked = normalizeDocument(withBake(show, scene.id, video, bakeKey(show, scene)));
  expect(baked.scenes[0].bake).toEqual({ mediaId: 'mbake', key: bakeKey(baked, baked.scenes[0]) });
  const edited = parseShow(serializeShow(normalizeDocument({ ...baked, scenes: baked.scenes.map(s => ({ ...s, durationS: s.durationS + 5 })) })));
  expect(edited.scenes[0].bake).toMatchObject({ mediaId: 'mbake', stale: true });
  expect(edited.media.some(m => m.id === 'mbake')).toBe(true);
  expect(markStaleBakes(baked)).toBe(baked);
});

it('tells the operator a native player needs a bake', () => {
  const show = emptyShow(); show.outputs[0] = { ...show.outputs[0], kind: 'edge', deviceId: 'pi' };
  const pi2 = { native: true, model: 'Raspberry Pi 2 Model B Rev 1.1', show: { id: null, revision: null } } as never;
  expect(deploymentReadiness(show, 'pi', pi2).notes.join()).toMatch(/Raspberry Pi 2 .*plays baked video only.*Bake video/);
});
