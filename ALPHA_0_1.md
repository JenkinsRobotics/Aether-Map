# Aether Map — Alpha 0.1

Release tag: `v0.1.0-alpha.1`. This is a developer preview.

## Shared interface

Aether Map renders the locked Aether app shell, `StandardAppShell` from Aether UI
`0.2.0-alpha.289` (2026-11-11): header with search and the floating/docked
switch; Map's tool bar on top; the left tray (Comments, AI advisor, Version
control, Files, item-tree toggle) under the Layers or Show tree; five object
tabs on the right (Inspector holds the selected output's device and render,
Properties the selection, and a visual's Transform, Materials and appearance and
Effects their own tabs); the center icon tray (tools, then the Mapped surfaces
and Timeline bottom-editor toggles, then window commands) with Map's view
controls in the environment stack. Files is Media pool | Drive, with the shared
Drive browser. There are no bottom document tabs; shows and scenes open from
Files. Saved show formats, commands and output-to-scene binding are unchanged.

## Get the versioned packages

The large dependency archives are attached to the GitHub release. After checking
out this tag, run:

```sh
python3 tools/fetch-vendor.py
```

The script verifies every archive against `vendor-manifest.json` before installing
it in the expected local vendor path. It can be rerun without downloading verified
files. Then follow the normal repository setup instructions.

For the web frontend, run `npm ci` and `npm run build` from `the repository root`.
Use the product README for backend requirements and development commands.

The web build archive is a frontend bundle, not a desktop installer or a bundled
server. Product APIs must be provided for connected operations.

## Current limits

Surface authoring, media/timelines, effects and player integration remain product-owned. Offline video/audio export has timing and audio foundations but is not a completed compositor/encoder workflow. Physical receiver, projector and power-loss qualification is still required; no new hardware qualification is claimed by the UI rollout.

Third-party components and artwork retain their individual licenses and
attributions. This release does not change those terms.
