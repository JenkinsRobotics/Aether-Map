// @vitest-environment jsdom
import { render } from "@testing-library/react";
import { expect, test } from "vitest";
import { MapRibbon } from "./MapRibbon";

const none = () => {};
const props = {
  workspace: "mapping" as const, onWorkspace: none, onSave: none, onOutput: none, playing: false, onPlay: none,
  canUndo: false, canRedo: false, onUndo: none, onRedo: none, tool: "select" as const, onTool: none, cutout: false, onCutout: none,
  onAdd: none, onAddCompound: none, onEdit: none, hasSelection: false, onDelete: none, onImport: none, onExport: none,
  canExport: false, onMedia: none, onTransparentPng: none, onNewOutput: none, onDevices: none, onWireframe: none,
  onSetupImage: none, showInput: false, onInput: none, blackout: false, onBlackout: none,
};

test("the Docked layout uses the docked tool bar and every other layout the floating one", () => {
  const { container, rerender } = render(<MapRibbon {...props} docked />);
  expect(container.querySelector(".aui-workspace-ribbon")?.getAttribute("data-variant")).toBe("docked");
  rerender(<MapRibbon {...props} docked={false} />);
  expect(container.querySelector(".aui-workspace-ribbon")?.getAttribute("data-variant")).toBe("floating");
  // The workspace picker is part of the standard tool bar.
  expect(container.querySelector(".aui-workspace-ribbon-workspaces")).not.toBeNull();
});
