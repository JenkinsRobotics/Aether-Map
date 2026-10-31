import type { MapShow, Surface } from '../document';
import { clipShapes } from './clip';

const EPS = 0.5;

/**
 * A rectangle is a starting outline, not a limit: when its edited outline
 * reaches past the rectangle, the rectangle grows to hold it, so the picture
 * fills the whole outline and the outline cuts it to shape, as a pen-drawn
 * surface does. It only grows, so an outline drawn inside its rectangle keeps
 * its framing.
 * ponytail: unwarped rectangles only; a perspective-warped quad would need its homography extended.
 */
export function fitQuadToOutline(surface: Surface): Surface {
  if (!surface.masks.length) return surface;
  const corners = surface.corners, [a, b, c, d] = corners;
  const rectangle = Math.abs(a[1] - b[1]) < EPS && Math.abs(d[1] - c[1]) < EPS && Math.abs(a[0] - d[0]) < EPS && Math.abs(b[0] - c[0]) < EPS;
  if (!rectangle) return surface;
  const xs = corners.map(p => p[0]), ys = corners.map(p => p[1]);
  const points = clipShapes(surface).flat();
  const left = Math.min(...xs, ...points.map(p => p[0])), right = Math.max(...xs, ...points.map(p => p[0]));
  const top = Math.min(...ys, ...points.map(p => p[1])), bottom = Math.max(...ys, ...points.map(p => p[1]));
  if (left > Math.min(...xs) - EPS && right < Math.max(...xs) + EPS && top > Math.min(...ys) - EPS && bottom < Math.max(...ys) + EPS) return surface;
  // Each corner keeps its side, so a flipped rectangle stays flipped.
  const midX = (Math.min(...xs) + Math.max(...xs)) / 2, midY = (Math.min(...ys) + Math.max(...ys)) / 2;
  return { ...surface, corners: corners.map(([x, y]) => [x <= midX ? left : right, y <= midY ? top : bottom]) as Surface['corners'] };
}

export function fitOutlines(show: MapShow): MapShow {
  let changed = false;
  const fit = (surfaces: Surface[]) => surfaces.map(surface => { const next = fitQuadToOutline(surface); if (next !== surface) changed = true; return next; });
  const scenes = show.scenes.map(scene => { const surfaces = fit(scene.surfaces); return surfaces.some((s, i) => s !== scene.surfaces[i]) ? { ...scene, surfaces } : scene; });
  const unassignedSurfaces = fit(show.unassignedSurfaces);
  return changed ? { ...show, scenes, unassignedSurfaces } : show;
}
