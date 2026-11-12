import { DriveBrowser, FileIcon, type DocumentConnection } from '@aether/ui';
import { driveRequest, editorURL, fileIcon, fileType, type DriveFile } from '@aether/session/library/drive-api';
import { createNativeFile } from '@aether/session/library/create-native-file';

/** The Drive half of the standard Files panel (the shared DriveBrowser); Map owns only show creation. */
export function MapDrive({ documentID, connection }: { documentID: string | null; connection: DocumentConnection }) {
  return <DriveBrowser documentID={documentID} app="map" documentNoun="show" request={driveRequest} flush={() => connection.flush()}
    describe={file => ({ icon: <FileIcon icon={fileIcon(file as DriveFile)} />, type: fileType(file as DriveFile) })}
    onOpen={file => { location.assign(editorURL(file as DriveFile)); }}
    createItems={[{ id: 'show', label: 'New show…' }]}
    onCreate={async (_kind, name, destination) => { location.assign(editorURL(await createNativeFile<DriveFile>('map', 'show', name, destination, 'drive'))); }} />;
}
