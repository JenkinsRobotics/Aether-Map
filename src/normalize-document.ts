import { surfaceMotionVersion } from './features/surface-parameters';
import { visualLookVersion } from './visual-looks';
import { sourceMotionVersion } from './source-motion';
import { visualMotionVersion } from './visual-motion';
import type { MapShow } from './document';
import { normalizeVisuals } from './visual-document';
import { normalizeMediaPool } from './media-pool';
import { normalizeSurfaceTimelines } from './surface-timelines';
import { normalizeShowTimeline } from './show-timeline';
import { migrateTimelinesToClips } from './compound-clips';
import { fitOutlines } from './mask/fit-outline';
import { markStaleBakes } from './bake';

/** One document upgrade path for editor opening, edits and saved-file agents. */
export function normalizeDocument(show: MapShow): MapShow {
  return markStaleBakes(fitOutlines(migrateTimelinesToClips(normalizeShowTimeline(surfaceMotionVersion(visualLookVersion(sourceMotionVersion(visualMotionVersion(normalizeSurfaceTimelines(normalizeMediaPool(normalizeVisuals(show)))))))))));
}
