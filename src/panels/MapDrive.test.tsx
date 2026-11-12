// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { DocumentConnection } from '@aether/ui';
import { MapDrive } from './MapDrive';
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const connection = { flush: async () => {} } as unknown as DocumentConnection;

// The standard Files panel's Drive half is the shared DriveBrowser; Map adds only "New show…".
it('browses Drive with the shared browser and offers a new show', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(String(url).endsWith('/list')
    ? { files: [], path: [] } : { user: { id: 'u' }, organizations: [{ id: 'o', name: 'Org' }], workspaces: [] }))));
  render(<MapDrive documentID={null} connection={connection} />);
  expect(screen.getByRole('region', { name: 'Drive files' })).toBeTruthy();
  const create = screen.getByRole('button', { name: 'Create in Drive' });
  await waitFor(() => expect((create as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(create);
  expect(screen.getAllByRole('menuitem').map(item => item.textContent?.trim())).toEqual(['New show…', 'New folder…']);
});
