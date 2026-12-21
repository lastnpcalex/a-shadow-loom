# Exoloom animation and background studio

Exoloom now defaults to the original animated portal renderer. The supplied
image is a still option and a reduced-motion/WebGL-failure fallback. Existing
version-2 Exoloom appearance preferences migrate to animation once; subsequent
choices persist. Legacy Loom retains its own renderer.

Main → Settings → Appearance contains per-Loom style, font, palette, frame
budget and pause-orbit options. Studio edits are drafts until **Apply to Loom**
persists the appearance record. Grid controls live with the shared Admin preset,
with an optional per-Loom `sceneProfile` override from Studio. The title
lettering is larger and the favicon is a simplified SVG black-hole mark, with a
PNG notification export.

Appearance controls in Settings are previews until **Save** succeeds. **Cancel**
or clicking outside Settings restores the last committed appearance. A failed
save keeps the draft open and displays the error. Studio's **Apply to Loom**
is a separate explicit save; closing Settings afterward retains that applied
look. Main and each named Loom store independent appearance records under
their own state roots; syncing browsers of one Loom does not merge Looms.

Studio edits the live chat in place: the real chat stays mounted under a floating editor panel. **Show messages** hides the live chat to inspect the
background alone, while keeping the editor controls available. **Hide Studio controls** shows the full chat view, and **Pick a chat element** selects the part of the live chat you click. Component samples are collapsed and labelled as not your chat layout. **Exoloom
background → Rendering** selects the live renderer, pre-rendered video or
original image. The expanded accretion-disk section exposes rotation speed,
tilt, tilt direction, camera and motion controls. These controls are disabled
for video/image because those assets have a recorded angle.

The Exoloom default is the look the owner set on their laptop. **Reset appearance**
in Settings and choosing **Exoloom** both set it: the Exoloom palette, the
braille loader and colours, stationary viewing at 20 fps, and the published scene
(disk tilt 17°, tilt direction 90°, azimuth 0°). The browser `defaults` in
`static/appearance.js` and `DEFAULTS` in `exo/web/appearance_settings.py` carry
the same values; `tests/test_appearance_defaults_match.py` keeps them in step.
**Reset appearance** saves the restored look immediately instead of leaving it as
an uncommitted preview.

**Restore original Exoloom scene** in Studio previews the published portal/video
preset: disk tilt 17°, tilt direction 90° and stationary viewing azimuth 0°. It
does not change the Admin shared preset. **Apply to Loom** stores the restored
scene only for the current Loom.

Renderer selection preserves edited colors. Studio and the actual interface use
the same animation colors.

Open Settings on the Loom whose appearance you want to change, then use
Appearance or Studio and save/apply there. To copy a look, export it in the
source Loom's Studio, import it in the destination Loom's Studio, choose
**Keep imported preview**, then **Apply to Loom**. Export/import preserves the
theme identity, including Exoloom; it does not save to the source Loom. Named
Studio states are browser-local, while Apply saves only the current Loom.

For recovery, open `/static/appearance-recovery.html` at the affected Loom's
exact origin in the affected browser. This standalone page reads the current
appearance, last Studio copy and named states without loading appearance sync
or changing storage. Its download preserves the raw values; it does not apply
them or establish that an older copy is the desired appearance.

Admin → Settings → Background studio edits the shared preset: circular or
eccentric orbits, closest/farthest radius, inclination, camera position and
rotation, disk tilt and speed, nebula/glow colors, floor/reflection/grid, and
rendering quality. Load displays the current preset. Changes preview without
writing; Save validates and publishes them. Preview suspends outside Settings
or when the page is hidden. Main browsers refresh the preset on focus or within
one minute. The public portal does not gain an Admin route.

Only Admin exposes a write endpoint for the shared preset. The Main endpoint is
read-only and returns non-secret visual values plus the schema used by Studio.
Studio can preview black-hole controls and stores a per-Loom `sceneProfile`
inside the Loom appearance record; that override is applied by the Exoloom
scene without granting Main a shared-preset write. Settings are stored
atomically in `EXO_STATE_DIR/visual-settings.json`, or the usual external
machine state root, not in Git or a project checkout. Invalid/unknown values
and unsafe orbit bounds are rejected. Per-Loom appearance pause/palette options
and the optional scene profile can override the shared view.

The new `/api/visual-settings` routes require the human to reload Main and Admin
through Admin after this agent turn finishes. Agent turns cannot reload their
own Loom host under the host-safety contract. Static animation, typography and
icon updates apply on browser refresh; the current host uses the exported
preset until those API routes are loaded. No automatic host reload is performed.

Validation: isolated preset validation/persistence and API tests; provider-free
Admin browser preview/save with actual eccentric-orbit parameters; touch
appearance persistence/layout; still fallback and accessible heading actions.
Adaptive resolution was added after full-resolution software rendering stalled
a control test. The rerun passed. Physical Pixel performance remains unverified.

Session repair is separate: the approved passkey cookie now survives top-level
OAuth returns while retaining its existing absolute expiry and revocation.
Independent GitHub/Authy and device approval remain required. Google stays
disabled until configured. A previously Strict cookie migrates when the landing
page checks an existing approved session; a user arriving straight from OAuth
may need one final passkey approval before receiving the corrected cookie.

The session repair was deployed as Worker version
`b5073441-fe29-45c7-a716-8f7114843e4f`. Post-deployment checks confirmed
the GitHub allowlist, independent Authy MFA, origin proof and service-token
requirements, blocked Admin routes, and protected HTTP/WebSocket entry points.
Approved sessions retain their existing fixed 24-hour expiry; status checks
do not extend it. Provider logos are bundled locally. Google is not enabled.

The reported conversation 218 turn was persisted: user message 30204 has
assistant reply 30205 on the same Loom thread. Read-only HTTP verification
found its completed response and no active generation for that conversation.
This confirms saved output, not that the original browser painted it correctly.

Navigation repairs capture the submitted payload before async lookup, retain
launch ownership across socket replacement, explicitly subscribe after HTTP
admission when necessary, and preserve queued completion during snapshot
reconstruction. Late acknowledgements cannot paint onto a destination branch.
The isolated provider-free navigation/continuity suite passed 22 cases,
including 10 new browser cases. A legacy backend can still reject WS admission
after its durable cursor moves; use the current atomic HTTP launch backend.

Quality correction: render resolution now defaults to 100%, and adaptive
resolution measures animation scheduling before the intentional FPS cap.
The cap no longer falsely triggers progressive downscaling. Existing explicit
Admin resolution choices remain respected. Header lettering is 34px on desktop
and 22px on phones. Seven settings, branding and touch-browser checks passed;
mobile/desktop screenshots were visually inspected.
