import { newOutput, quadCorners, type MapShow, type MediaRef, type Scene, type Surface } from './document';
import type { ResolvedSurface } from './playback';

/**
 * A baked scene: its picture rendered once on a capable computer into a video,
 * so a player only has to play a file. Live sources are left out of the bake
 * and drawn over it on demand.
 */
export interface SceneBake { mediaId: string; key: string;
  /** The scene changed after this bake: players still play it, and say so. */
  stale?: boolean }

/** Sources that only exist at playback time, so no video can hold them. */
export function liveOnly(source: Surface['source']): boolean {
  return !!(source.cast || source.web || source.webcam || (source.tracker && !source.tracker.recording));
}

/** What a scene's picture depends on. A bake whose key no longer matches is
 * stale and the player renders the scene live instead. */
export function bakeKey(show: MapShow, scene: Scene): string {
  const { bake: _bake, hidden: _hidden, ...content } = scene;
  // ponytail: whole-show visuals, pool and timelines; an edit to another scene can mark this one stale.
  // Keys sorted: a show the editor built and the same show parsed from its file list fields in different orders.
  const sorted = (_key: string, value: unknown) => value && typeof value === 'object' && !Array.isArray(value)
    ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0)) : value;
  const text = JSON.stringify([content, show.visuals ?? [], show.pool ?? [], show.timelines ?? [], show.lfos ?? null], sorted);
  let hash = 5381;
  for (let i = 0; i < text.length; i++) hash = (hash * 33 + text.charCodeAt(i)) >>> 0;
  return `${text.length.toString(36)}-${hash.toString(36)}`;
}

/** The bake media for a scene, if it still matches what the scene would draw. */
export function freshBake(show: MapShow, scene: Scene): MediaRef | null {
  if (!scene.bake || scene.bake.key !== bakeKey(show, scene)) return null;
  return show.media.find(m => m.id === scene.bake!.mediaId) ?? null;
}

/** A bake that no longer matches its scene stays, marked stale: a player that
 * only plays bakes keeps playing the newest video it has, and says it is older. */
export function markStaleBakes(show: MapShow): MapShow {
  let changed = false;
  const scenes = show.scenes.map(scene => {
    if (!scene.bake) return scene;
    const stale = scene.bake.key !== bakeKey(show, scene);
    if (!!scene.bake.stale === stale) return scene;
    changed = true;
    const { stale: _old, ...bake } = scene.bake;
    return { ...scene, bake: stale ? { ...bake, stale: true } : bake };
  });
  return changed ? { ...show, scenes } : show;
}

/** The show a bake renders: the scene on its own, uncropped, unmixed and on
 * its Main timeline, as a player's output draws it. */
export function bakeShow(show: MapShow, sceneID: string): MapShow {
  return { ...show, outputs: [newOutput('Bake', sceneID)], activeSceneId: sceneID, activeTimelineID: undefined, mix: undefined,
    output: { ...show.output, blackout: false, testPattern: false } };
}

/** Record a finished bake, replacing the scene's previous one. */
export function withBake(show: MapShow, sceneID: string, media: MediaRef, key: string): MapShow {
  const old = show.scenes.find(s => s.id === sceneID)?.bake?.mediaId;
  // ponytail: the replaced file stays in the media store; delete it once the saved show no longer names it.
  return {
    ...show,
    media: [...show.media.filter(m => m.id !== old), media],
    scenes: show.scenes.map(s => s.id === sceneID ? { ...s, bake: { mediaId: media.id, key } } : s),
  };
}

/** The bake as one full-artboard picture, so the output's own crop and
 * video sync play it like any other clip. */
export function bakedSurface(media: MediaRef, size: { width: number; height: number }, timeS: number, loop: boolean): ResolvedSurface {
  const board: [number, number, number, number] = [0, 0, size.width, size.height];
  return {
    id: `bake-${media.id}`, name: 'Baked video', enabled: true, color: '#000000',
    corners: quadCorners(board), source: { mediaId: media.id, rect: [0, 0, media.width, media.height], fit: 'stretch' },
    masks: [], opacity: 1, cues: [], clips: [], mediaTimeS: timeS, mediaLoop: loop,
  };
}

/** The bake size: the artboard scaled to fit `box`, in even pixels as H.264 requires. */
export function bakeSize(artboard: { width: number; height: number }, box: { width: number; height: number }) {
  const scale = Math.min(1, box.width / artboard.width, box.height / artboard.height);
  const even = (n: number) => Math.max(2, Math.round(n * scale / 2) * 2);
  return { width: even(artboard.width), height: even(artboard.height) };
}
