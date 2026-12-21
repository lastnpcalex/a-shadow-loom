# Slop Route Probe

This stateless test extension is designed for a `/slop/probe/` mount. Slop
uses its own listener on port 8108. The probe serves a page,
a relative JavaScript asset, a relative API endpoint, and a health check from
`127.0.0.1:8130`.

For a managed launch, register `slop-route-probe.manifest.json` by absolute
path in Admin under **Extensions**, then start **Slop Route Probe**. For a
standalone test, run this from the checkout root.

```powershell
C:\Python314\python.exe extensions/slop-route-pilot/probe.py --port 8130
```

Use one launch method at a time. Open `http://127.0.0.1:8130/` and click
**Run API check** for the direct check.

Once Tailscale Serve is enabled, add the following private mount from an
Administrator terminal. Use the HTTPS hostname printed by Tailscale.

```powershell
tailscale serve --bg --https=443 --set-path=/slop/probe/ http://127.0.0.1:8130
```

Open the resulting URL from a second tailnet device. The page should report
`Script loaded at /slop/probe/` and the button should report
`API check passed via /slop/probe/api/ping`. The trailing slash keeps relative
requests within the mount.

Remove just the pilot mount with the following command.

```powershell
tailscale serve --https=443 --set-path=/slop/probe/ off
```
