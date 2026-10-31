import { expect, it } from 'vitest';
import { emptyShow, newSurface, type Surface } from '../document';
import { fitOutlines, fitQuadToOutline } from './fit-outline';
import { normalizeDocument } from '../normalize-document';

const wall = (masks: Surface['masks'], corners: Surface['corners'] = [[0, 276], [1920, 276], [1920, 1080], [0, 1080]]): Surface =>
  ({ ...newSurface({ width: 1920, height: 1080 }, 0), corners, masks });

it('grows a rectangle to hold an outline dragged past it, so the picture fills the outline', () => {
  // The Halloween wall: the top edge pulled up to the roofline with a step in it.
  const roof = wall([[[0, 140], [500, 140], [530, 200], [1920, 205], [1920, 1080], [0, 1080]]]);
  expect(fitQuadToOutline(roof).corners).toEqual([[0, 140], [1920, 140], [1920, 1080], [0, 1080]]);
});

it('leaves outlines inside their rectangle, warped quads and plain surfaces as they are', () => {
  const inside = wall([[[100, 400], [800, 400], [800, 900], [100, 900]]]);
  expect(fitQuadToOutline(inside)).toBe(inside);
  const warped = wall([[[0, 0], [1920, 0], [1920, 1080], [0, 1080]]], [[0, 300], [1900, 250], [1920, 1080], [0, 1000]]);
  expect(fitQuadToOutline(warped)).toBe(warped);
  const plain = wall([]);
  expect(fitQuadToOutline(plain)).toBe(plain);
});

it('applies on every edit and open, and changes nothing when nothing reaches out', () => {
  const show = emptyShow();
  expect(fitOutlines(show)).toBe(show);
  show.scenes[0].surfaces = [wall([[[0, 100], [1920, 100], [1920, 1080], [0, 1080]]])];
  expect(normalizeDocument(show).scenes[0].surfaces[0].corners[0]).toEqual([0, 100]);
});
