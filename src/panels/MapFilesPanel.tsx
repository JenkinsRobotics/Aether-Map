import { useState, type ReactNode } from 'react';
import { AetherIcon, IconButton, SidePanelHeader, PanelNotifications, SegmentedControl, type DocumentConnection } from '@aether/ui';
import { MapDriveBrowser } from './MapDriveBrowser';

/** Local show entries and Studio Drive share the suite's Files navigation. */
export function MapFilesPanel({ documentID, connection, children, onAdd, onFiles }: { documentID: string | null; connection: DocumentConnection; children: ReactNode;
  /** Import into this show's media pool: the header's + and files dropped anywhere on the panel. */
  onAdd?: () => void; onFiles?: (files: File[]) => void }) {
  const [scope, setScope] = useState('show');
  const dropping = (event: React.DragEvent) => onFiles && event.dataTransfer.types.includes('Files');
  return <PanelNotifications><section className="map-files-panel" aria-label="Files navigation"
    onDragOver={event => { if (dropping(event)) { event.preventDefault(); event.dataTransfer.dropEffect = 'copy'; } }}
    onDrop={event => { if (!dropping(event)) return; event.preventDefault(); const files = [...event.dataTransfer.files]; if (files.length) onFiles!(files); }}>
    <div className="map-files-panel-heading"><SidePanelHeader title="Files" icon="folder" actions={onAdd &&
      <IconButton label="Add media to this show" onClick={onAdd}><AetherIcon name="plus" /></IconButton>}/></div>
    <SegmentedControl variant="panel" className="map-files-panel-scopes" ariaLabel="Files view" value={scope} onChange={setScope} options={[
      { id: 'show', label: 'This show', icon: <AetherIcon name="scene" /> },
      { id: 'drive', label: 'Drive', icon: <AetherIcon name="folder" /> },
    ]}/>
    <div className="map-files-panel-content">
      {scope === 'show' ? children : <MapDriveBrowser documentID={documentID} connection={connection}/>}
    </div>
  </section></PanelNotifications>;
}

