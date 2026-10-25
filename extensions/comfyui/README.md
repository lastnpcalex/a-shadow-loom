# ComfyUI extension template

ComfyUI is an extension-owned service, not part of Loom core. Loom's admin
server has no ComfyUI routes, ports, process sweeps or cards; lifecycle goes
through the generic extension registry (Admin > Extensions).

## Use

1. Copy `exo-extension.template.json` to the ComfyUI install root (for example
   `C:\ComfyUI2\ComfyUI\exo-extension.json`). `workspace_root` and `cwd` are `.`,
   so the manifest resolves relative to wherever it is placed. Edit them to
   point elsewhere if the manifest lives outside the install.
2. Register that file path in Admin > Extensions. Registration is manual and
   needs approval; nothing here starts or registers anything.
3. Start/Stop use the registry's verified process identity, never image-name
   or command-line sweeps. Health is loopback `/system_stats` on port 8188; the
   dashboard link is the ComfyUI UI.

To free VRAM for ComfyUI, use the generic Llama **Unload** action, then
Start the extension.

Legacy `/tools/comfyui-*` URLs return 404.
