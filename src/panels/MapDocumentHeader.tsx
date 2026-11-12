import { useState } from "react";
import {
  AetherIcon, ApplicationSettings,
  Button, Dialog, MenuButton, SelectField, SettingsCard, SettingsRow, SettingsWindow,
  TextField, type CommandSearchCommand, type LayoutPreset,
} from "@aether/ui";
import { MAP_WORKSPACES, type MapWorkspace } from "./map-ribbon-layout";
import type { SurfaceLook } from "../document";
import { SurfaceLookSettings } from "./SurfaceLookSettings";

interface MapDocumentHeaderProps {
  file: { id: string; name: string; branch?: string; branch_label?: string } | null;
  workspace: MapWorkspace;
  onWorkspace: (workspace: MapWorkspace) => void;
  preset: LayoutPreset;
  onPresetChange: (preset: LayoutPreset) => void;
  onSave: () => void;
  onImport: () => void;
  onExport: () => void;
  onExportOptions?: () => void;
  onWireframe: () => void;
  canExport: boolean;
  onUndo: () => void;
  onRedo: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onStatus: (message: string) => void;
  onRename: () => void;
  onSaveCopy: () => void;
  surfaceLook: SurfaceLook;
  onSurfaceLook: (look: SurfaceLook) => void;
  /** Panels without an aux-rail button (notes, reminders) open from the palette. */
  onShowPanel?: (id: string) => void;
}

/** Map's document menu, its header-search commands and the settings it opens.
 *  The header itself is the standard shell's. */
export function useMapDocument({ file, onWorkspace, preset, onPresetChange, onSave, onImport, onExport, onExportOptions, onWireframe, canExport, onUndo, onRedo, canUndo, canRedo, onStatus, onRename, onSaveCopy, surfaceLook, onSurfaceLook, onShowPanel }: MapDocumentHeaderProps) {
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [pane, setPane] = useState("workspace");
  const [fallbackLink, setFallbackLink] = useState("");
  const copyLink = async () => {
    if (!file) return;
    const link = new URL("/map/index.html", location.origin);
    link.searchParams.set("document", file.id);
    try {
      if (!navigator.clipboard?.writeText) throw new Error("Clipboard unavailable");
      await navigator.clipboard.writeText(link.href);
      onStatus("Document link copied");
    } catch {
      setFallbackLink(link.href);
    }
  };

  const documentItems = [
          { id: "undo", label: "Undo", icon: <AetherIcon name="undo" />, shortcut: "⌘Z", disabled: !canUndo },
          { id: "redo", label: "Redo", icon: <AetherIcon name="redo" />, shortcut: "⇧⌘Z", disabled: !canRedo },
          { id: "save", label: "Save show", icon: <AetherIcon name="save" />, shortcut: "⌘S", separatorBefore: true },
          { id: "rename", label: "Rename show", icon: <AetherIcon name="document" /> },
          { id: "copy", label: "Save a copy", icon: <AetherIcon name="items" /> },
          { id: "library", label: "Show library", icon: <AetherIcon name="folder" /> },
          { id: "import", label: "Import SVG…", icon: <AetherIcon name="import" />, separatorBefore: true },
          { id: "export", label: "Export show", icon: <AetherIcon name="export" />, disabled: !canExport, disabledReason: "Save the show before exporting." },
          ...(onExportOptions ? [{ id:"export-options", label:"Export options…", icon:<AetherIcon name="export" /> }] : []),
          { id: "wireframe", label: "Download mapping as SVG", icon: <AetherIcon name="file-drawing" /> },
          { id: "link", label: "Copy document link", icon: <AetherIcon name="link" />, disabled: !file, disabledReason: "Save the show to create a document link." },
          { id: "settings", label: "Settings", icon: <AetherIcon name="settings" />, separatorBefore: true },
          { id: "mapping-grid", label: "Mapping grid settings", icon: <AetherIcon name="surface-map" /> },
          { id: "studio", label: "Aether Studio", icon: <AetherIcon name="aether" />, separatorBefore: true },
        ];
  const act = (id: string) => {
    if (id === "undo") onUndo();
    else if (id === "redo") onRedo();
    else if (id === "save") onSave();
    else if (id === "rename") onRename();
    else if (id === "copy") onSaveCopy();
    else if (id === "import") onImport();
    else if (id === "export") onExport();
    else if (id === "export-options") onExportOptions?.();
    else if (id === "wireframe") onWireframe();
    else if (id === "link") void copyLink();
    else if (id === "settings" || id === "file:properties" || id === "about") setSettingsOpen(true);
    else if (id === "mapping-grid") { setPane("surfaces"); setSettingsOpen(true); }
    else if (id === "library") location.assign("/map/");
    else if (id === "studio") location.assign("/");
    else if (id.startsWith("workspace:")) onWorkspace(id.slice("workspace:".length) as MapWorkspace);
    else if (id.startsWith("panel:")) onShowPanel?.(id.slice("panel:".length));
  };
  const menu = <MenuButton label="Document controls" items={documentItems} onSelect={act}><AetherIcon name="menu" /></MenuButton>;
  const commands: CommandSearchCommand[] = [
    ...MAP_WORKSPACES.map(value => ({ id: `workspace:${value.id}`, label: `Switch to ${value.label}`, category: "Workspace" })),
    ...(onShowPanel ? [
      { id: "panel:notes", label: "Open document notes", category: "Workspace" },
      { id: "panel:reminders", label: "Open reminders", category: "Workspace" },
    ] : []),
    ...documentItems.map(({ id, label, icon, shortcut, disabled, disabledReason }) => ({ id, label, icon, shortcut, disabled, disabledReason, category: "Document" })),
  ];
  const overlays = <>
    <ApplicationSettings appID="map" name="Aether Map" onSettings={() => setSettingsOpen(true)} />
    <SettingsWindow open={settingsOpen} title="Aether Map settings"
      sections={[{ title: "General", panes: [
        { id: "workspace", label: "Workspace", icon: <AetherIcon name="windows" /> },
        { id: "surfaces", label: "Surfaces", icon: <AetherIcon name="surface-map" /> },
      ] }]}
      activePaneID={pane} onSelectPane={setPane} onClose={() => setSettingsOpen(false)}>
      {pane === "workspace" ? (
        <SettingsCard title="Workspace" caption="Arrange the panels around your show.">
          <SettingsRow label="Layout">
            <SelectField aria-label="Workspace layout" value={preset} onChange={(event) => onPresetChange(event.target.value as LayoutPreset)}
              options={[{ value: "docked", label: "Docked" }, { value: "floating", label: "Floating" }, { value: "canvas", label: "Canvas" }]} />
          </SettingsRow>
        </SettingsCard>
      ) : (
        <SurfaceLookSettings look={surfaceLook} onChange={onSurfaceLook} />
      )}
    </SettingsWindow>
    <Dialog open={Boolean(fallbackLink)} title="Document link" onClose={() => setFallbackLink("")}
      actions={<Button onClick={() => setFallbackLink("")}>Done</Button>}>
      <p>Select and copy this link to open the saved show.</p>
      <TextField aria-label="Document link" value={fallbackLink} readOnly onFocus={(event) => event.currentTarget.select()} />
    </Dialog>
  </>;
  return { menu, commands, run: act, overlays, openSettings: () => setSettingsOpen(true) };
}

