import { fireEvent, screen, within } from "@testing-library/react";

/** A control in the standard shell's environment stack; collapsed it is inert, so open it first. */
export function environmentButton(name: string) {
  const toggle = screen.getByRole("button", { name: "Environment" });
  if (toggle.getAttribute("aria-expanded") !== "true") fireEvent.click(toggle);
  return within(screen.getByRole("group", { name: "Environment and snapping controls" })).getByRole("button", { name });
}
/** Map's tool bar: the standard shell's ribbon. */
export const mapTools = () => document.querySelector<HTMLElement>(".aui-workspace-ribbon")!;
/** The standard shell's center icon tray (tools, then the bottom-editor toggles). */
export const centerTray = () => screen.getByRole("toolbar", { name: "Center icon tray" });
