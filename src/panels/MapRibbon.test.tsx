// @vitest-environment jsdom
import { renderHook } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { useMapRibbon } from "./MapRibbon";

const none = () => {};
const props = {
  workspace: "mapping" as const, onWorkspace: none, onSave: none, onOutput: none, playing: false, onPlay: none,
  canUndo: false, canRedo: false, onUndo: none, onRedo: none, tool: "select" as const, onTool: none, cutout: false, onCutout: none,
  onAdd: none, onAddCompound: none, onEdit: none, hasSelection: false, onDelete: none, onImport: none, onExport: none,
  canExport: false, onMedia: none, onTransparentPng: none, onNewOutput: none, onDevices: none, onWireframe: none,
  onSetupImage: none, showInput: false, onInput: none, blackout: false, onBlackout: none,
};

// The shell draws the tool bar; Map supplies its workspaces, tabs and tools, and the same tools to header search.
test("supplies the standard tool bar's data and runs tools found by header search", () => {
  const onTool = vi.fn();
  const { result } = renderHook(() => useMapRibbon({ ...props, onTool }));
  expect(result.current.toolbar.workspaces.map(w => w.label)).toEqual(["Mapping", "Content", "Scene", "Show"]);
  expect(result.current.toolbar.tabs.map(t => t.label)).toEqual(["Create"]);
  const pen = result.current.commands.find(c => c.label === "Pen");
  expect(pen?.id).toBe("tool:pen");
  result.current.run("pen");
  expect(onTool).toHaveBeenCalledWith("pen");
});
