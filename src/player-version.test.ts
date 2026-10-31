import { expect, it } from 'vitest';
import { hostPlayerVersion } from './player-version';

it('fingerprints the host player exactly as a player fingerprints itself', async () => {
  const bodies: Record<string, string> = { '/api/map/aether_player.py': 'player', '/api/map/aether_setup.py': 'setup', '/api/map/aether_receiver.py': 'receiver' };
  // The same files hashed by player/aether_player.py player_version().
  expect(await hostPlayerVersion(async url => new Response(bodies[url]))).toBe('5412ffed38b7');
  expect(await hostPlayerVersion(async () => new Response('', { status: 404 }))).toBeNull();
});
