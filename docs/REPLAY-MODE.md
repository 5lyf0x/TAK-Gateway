# TAK Gateway Replay Mode

Replay Mode records CoT replay chunks from selected TAK Gateway Direct Feed output plus inbound EUD PLI. It is disabled by default and configured from the setup web GUI.

Replay playback is Direct Feed only. During playback, TAK Gateway uses exclusive playback behavior: it suppresses live TAK Gateway local-ingest output, sends delete/stale events for known live TAK Gateway/EUD PLI objects, and injects replay-tagged CoT objects until playback stops.

Storage defaults:

- Replay path: `/var/lib/tak-gateway/replay`
- Retention: `6h`
- Max disk use: `500MB`; `0` means no configured replay-size cap
- Minimum free disk: `1GB`
- Backend deduplication: on
- Backend playback tick: `1s`

The Recording name field defaults to gateway-local `MM-DD-YYYY HH:MM` time. It remains editable while recording; use **Save** to rename the active session without splitting it. Blank names use the date/time default. Completed periods can also be renamed. Two adjacent periods may be merged when their gap is no more than 2 hours; replay chunks are not re-encoded. Recording source selection defaults to the currently enabled TAK Gateway sources plus EUD PLI. Sources can be included or excluded from replay recording from the Replay Mode card. Retention and minimum-free-disk controls use compact value/unit buttons in the setup web GUI.

When Max disk use is `0`, the setup web GUI displays replay usage as `used / No limit` and shows filesystem free space instead of a cap percentage. Retention and minimum-free-disk protection still apply.

Replay recording and playback are controlled through the authenticated setup Web GUI and the authenticated Controller/Replay APIs. TAK Gateway i185 does not accept Replay control commands through ATAK GeoChat or Meshtastic text channels. A future authenticated plugin can use the Controller API for operator controls.

The setup web GUI displays continuous recorded periods instead of individual 15-minute chunks. Select a recorded period row and click `Start Playback` to replay that full period. The Replay list uses compact rows with selection checkboxes and inline rename controls. Individual recorded periods can be deleted from the Replay Mode card after a confirmation dialog. Replay storage clearing remains web-GUI-only.


Playback preparation is progressive and parallel. TAK Gateway begins decompressing and buffering the selected replay chunks while it clears current live markers. Marker deletes are sent over one persistent Direct Feed connection, and playback begins after marker cleanup and a small initial event buffer are ready. Status text distinguishes `Clearing live markers...`, `Clearing replay markers...`, and `Buffering playback...`.

The playback timeline starts at the first actual recorded event inside the selected period or custom range. Empty leading time between the nominal period boundary and the first recorded object is skipped.

During playback, the setup web GUI shows a progress bar and compact status text such as:

- `Playing: 00:01:32 of 03:42:21`
- `Progress: 9%`
- `Speed: 5x`
- `Estimated playback: 00:44:29`

The web GUI includes a compact playback speed control in the right column. Presets are `1x`, `2x`, `5x`, `10x`, `15x`, `30x`, and `50x`. A custom numeric field accepts the number only and displays the `x` suffix in the control. Browser-default number steppers are hidden and replaced with TAK Gateway-themed up/down stepper arrows. Custom speeds are clamped to a safe range of `0.25x` through `120x`.

Estimated playback time is calculated as:

`recording real-time length / playback speed`

For example, a `03:45:00` recording at `15x` estimates `00:15:00`; at `45x`, it estimates `00:05:00`. The estimate updates when a recorded row is selected, when a custom replay window is entered, and when speed changes.

The web GUI includes a combined `Play/Pause` transport button plus `Back 30s`. The combined button shows Play before playback begins and while paused, then changes to Pause only after playback is actually running.

`Back 30s` means 30 seconds of real playback time, scaled by playback speed. For example, `5x` moves back 150 recorded seconds, and `15x` moves back 450 recorded seconds. The rewind is clamped at the first actual recorded event and preserves whether playback was playing or paused.

The progress bar is seekable. Clicking a point on the progress bar jumps to that proportional playtime inside the selected replay range. TAK Gateway clears known replay markers, rebuilds/publishes replay object state at the target playtime, updates the status/progress display, and preserves whether playback was playing or paused before the seek.


## Replay period index maintenance

TAK Gateway preserves the existing persistent Replay period index during upgrades. Normal recording updates the active chunk incrementally; there is no scheduled full rebuild. Startup validation compares physical Replay chunk paths with indexed paths and starts one background repair only when coverage is incomplete.

The Replay Mode card includes **Rebuild Index** immediately to the left of **Merge Selected**. The action asks for confirmation and reports live scan/commit progress. Rebuilds use a cross-process exclusive lock and a staging table, so setup-web, Direct Feed, startup validation, APIs, and operator requests cannot replace the live index concurrently. A second request is not queued and returns **Rebuild already in progress.** Recording may continue while the staged index is built; the previous index remains available until the replacement passes path-coverage validation and is merged atomically.


## Replay-safe upgrades

The installer preserves `/etc/tak-gateway/replay.env` and `/var/lib/tak-gateway/replay`. If Replay recording was active before an upgrade, the installer keeps the recording setting enabled, restarts `tak-direct-feed.service` cleanly so the recorder loads the updated code, and prints a notice that existing replay data was preserved. A short recording gap may occur while services restart.


## v100 retention behavior

Replay retention is treated as a recorded-duration buffer. For example, 12H means keep up to 12 hours of recorded replay chunks. Existing chunks are not deleted merely because they are older than 12 wall-clock hours; oldest chunks are removed only when newer recorded data pushes the stored buffer beyond the configured duration, or when disk limits require cleanup.

## v111 upgrade/storage behavior

Package upgrades preserve `/var/lib/tak-gateway/replay` and `/etc/tak-gateway/replay.env`. The installer prints replay storage file count and size before and after upgrade. If recording was enabled before upgrade, the setting remains enabled after service restart.

A service restart may create a short recording gap. Replay storage remains chunk-based for safety, while the Replay API can stitch short gaps into one logical period for TAK Map.
