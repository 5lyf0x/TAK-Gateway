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

The setup web GUI displays continuous recorded periods instead of individual 15-minute chunks. Starting with i205, physical recorder continuity is authoritative for period boundaries: healthy adjacent 15-minute chunks remain one Select Period entry, including zero-event continuity chunks created while sources are quiet. A genuinely missing recorder interval splits Playback into another entry even when the same recording session remained enabled. A real Stop followed by Start is also always a new entry. Select a recorded period row and click `Start Playback` to replay that full period. The Replay list uses compact rows with selection checkboxes and inline rename controls. Individual recorded periods can be deleted from the Replay Mode card after a confirmation dialog. Replay storage clearing remains web-GUI-only.


### i207 Playback gap rows and bulk-delete routing fix

The Playback list remains newest-first. When adjacent entries have a real positive gap, the Web GUI inserts a compact blue-gray informational row between them. Its duration is calculated chronologically from the older entry's actual `end_utc` to the newer entry's actual `start_utc` and is shown in human-friendly units. Gap rows have no checkbox or actions and are excluded from Select All, selected-recording counts, delete, rename, and merge operations.

The i206 multi-delete endpoint is now explicitly registered in the authenticated POST route allowlist. **Delete Selected** therefore reaches `/replay-delete-periods` and receives JSON instead of the previous HTML 404. The browser also reports a clear Replay request error if a future route failure unexpectedly returns non-JSON content.


### i206 Playback entry controls and naming

i206 adds **Select All / Clear All** above the Playback list and **Delete Selected** immediately to the left of **Rebuild Index**. Checked entries can be deleted in one confirmed operation; deletion is exact to the selected logical periods and cleans their physical chunks plus related Replay index/checkpoint/period metadata without deleting adjacent unselected entries.

New Replay entries created after the i206 feature activates receive a server-local `MM-DD-YYYY HH:MM` name based on the time the entry is created. Entries that already existed before upgrading to i206 retain their existing names, and manual Rename remains available. ADS-B provider fallback/failback is source state only and does not create a new entry while recorder continuity remains healthy.

### i204 recorder continuity watchdog

`tak-replay-recorder.service` runs independently with `Restart=always`. While Replay recording is enabled it ensures the current UTC 15-minute chunk exists, even when every enabled source is quiet or all received objects deduplicate to no new CoT records. An empty continuity chunk is a valid gzip file with zero Replay events; it does not fabricate a TAK object. The watchdog creates only the current interval and never backfills intervals missed during a real server/watchdog outage, so genuine coverage loss remains visible in period gap metadata. When a new quiet interval is created, the active state-checkpoint timeline is also asked to extend.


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

The installer preserves `/etc/tak-gateway/replay.env` and `/var/lib/tak-gateway/replay`. If Replay recording was active before an upgrade, the installer keeps the recording setting enabled, restarts the Replay-related runtime services cleanly, and verifies that `tak-replay-recorder.service` becomes active. Existing Replay storage is preserved. A genuine server/service outage that crosses an interval boundary is retained as a coverage gap rather than being silently backfilled.


## i205 retention behavior

Replay retention is a strict wall-clock history window. For example, `14D` retains only Replay chunk intervals inside the most recent 14 calendar days. Because Replay storage uses indivisible 15-minute chunks, the cutoff is rounded **forward** to the next chunk boundary: the retained window can be a few minutes shorter than the configured duration, but never longer. Sparse source activity no longer allows old chunks to survive beyond the configured age. Max-disk and minimum-free-space policies remain additional safety limits and may shorten the retained window further.

## v111 upgrade/storage behavior

Package upgrades preserve `/var/lib/tak-gateway/replay` and `/etc/tak-gateway/replay.env`. The installer prints replay storage file count and size before and after upgrade. If recording was enabled before upgrade, the setting remains enabled after service restart.

Replay storage remains chunk-based for safety. In i205, the i204 watchdog makes healthy quiet intervals explicit as zero-event chunks; therefore a physically missing 15-minute interval is treated as a genuine recorder/server coverage gap and splits Playback into another entry. Recording-session identity is still preserved for naming/history, while Stop/Start is always a hard boundary.

## Replay Index Status (i197)

The Replay Mode Playback card includes a read-only, auto-refreshing **Replay Index Status** panel. It reports the Period Index, whole-recording Search Index, and state-at-time Checkpoint status independently. During maintenance it shows rebuild progress and chunk coverage; it also reports indexed Search identities/aliases, checkpoint count, and the last successful Search-index completion time. Viewing the panel never starts or restarts index maintenance.
