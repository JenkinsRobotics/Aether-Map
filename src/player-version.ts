/** The files a player fingerprints itself by (player/aether_player.py PLAYER_FILES), in order. */
const PLAYER_FILES = ['aether_player.py', 'aether_setup.py', 'aether_receiver.py'];

/** The player Studio serves, fingerprinted exactly as a player fingerprints itself,
 * so a Pi's reported version can be called up to date or not. Null when unknown. */
export async function hostPlayerVersion(load: (url: string) => Promise<Response> = url => fetch(url, { cache: 'no-store' })): Promise<string | null> {
  try {
    const files = await Promise.all(PLAYER_FILES.map(async name => {
      const reply = await load(`/api/map/${name}`);
      if (!reply.ok) throw new Error(name);
      return new Uint8Array(await reply.arrayBuffer());
    }));
    const encode = new TextEncoder(), zero = new Uint8Array([0]);
    const parts = PLAYER_FILES.flatMap((name, i) => [encode.encode(name), zero, files[i], zero]);
    const all = new Uint8Array(parts.reduce((size, part) => size + part.length, 0));
    parts.reduce((at, part) => { all.set(part, at); return at + part.length; }, 0);
    const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', all));
    return [...digest].map(b => b.toString(16).padStart(2, '0')).join('').slice(0, 12);
  } catch { return null; }
}
