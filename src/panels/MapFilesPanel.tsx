import type { ReactNode } from 'react';
import { AetherIcon, FilesPanel, type DocumentConnection } from '@aether/ui';
import { MapDriveBrowser } from './MapDriveBrowser';

/** The suite's standard Files panel: this show's Media pool | Studio Drive. The
 *  media pool inside supplies the header's "+" (its full create/import list). */
export function MapFilesPanel({ documentID, connection, children, onFiles }: { documentID: string | null; connection: DocumentConnection; children: ReactNode;
  /** Image, video and audio files dropped anywhere on the panel import into the pool. */
  onFiles?: (files: File[]) => void }) {
  return <FilesPanel onFiles={onFiles} local={{ label: 'Media pool', icon: <AetherIcon name="collection-folder" />, content: children }}
    drive={<MapDriveBrowser documentID={documentID} connection={connection}/>}/>;
}
