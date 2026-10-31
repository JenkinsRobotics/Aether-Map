// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { useFilesPanelActions, type DocumentConnection } from '@aether/ui';
import { MapFilesPanel } from './MapFilesPanel';
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const connection = { flush: async () => {} } as unknown as DocumentConnection;
// The suite's standard Files panel (Aether UI FilesPanel): "Media pool | Drive".
it('switches between the media pool and Drive', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ user: { id: 'u' }, organizations: [{ id: 'o', name: 'Org' }], workspaces: [] }))));
  render(<MapFilesPanel documentID={null} connection={connection}><p>Open shows here</p></MapFilesPanel>);
  const tabs = screen.getByRole('radiogroup', { name: 'Files view' });
  expect(within(tabs).getAllByRole('radio').map(r => r.textContent?.trim())).toEqual(['Media pool', 'Drive']);
  expect(screen.getByText('Open shows here')).toBeTruthy();
  fireEvent.click(within(tabs).getByRole('radio', { name: /Drive/ }));
  expect(screen.queryByText('Open shows here')).toBeNull();
  expect(await screen.findByRole('region', { name: 'Drive files' })).toBeTruthy();
});
function Pool({ onSelect }: { onSelect: (id: string) => void }) {
  useFilesPanelActions({ items: [{ id: 'new-scene', label: 'New scene' }, { id: 'import', label: 'Import media…' }], onSelect });
  return <p>pool</p>;
}
it("offers the pool's full action list from the header and imports files dropped anywhere on the panel", () => {
  const onSelect = vi.fn(), onFiles = vi.fn();
  render(<MapFilesPanel documentID="doc" connection={connection} onFiles={onFiles}><Pool onSelect={onSelect}/></MapFilesPanel>);
  fireEvent.click(screen.getByRole('button', { name: 'Add to Files' }));
  expect(screen.getAllByRole('menuitem').map(item => item.textContent?.trim())).toEqual(['New scene', 'Import media…']);
  fireEvent.click(screen.getByRole('menuitem', { name: 'Import media…' }));
  expect(onSelect).toHaveBeenCalledWith('import');
  const video = new File(['v'], 'Halloween.mp4', { type: 'video/mp4' });
  fireEvent.drop(screen.getByRole('region', { name: 'Files navigation' }), { dataTransfer: { types: ['Files'], files: [video] } });
  expect(onFiles).toHaveBeenCalledWith([video]);
});
