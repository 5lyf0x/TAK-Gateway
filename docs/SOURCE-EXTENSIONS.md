# Source Extensions

TAK Gateway i192 includes a declarative Source Extension Builder and the
`tak-source-extensions.service` runtime. Source Extensions connect supported
HTTP/HTTPS JSON, GeoJSON, and ArcGIS FeatureServer/MapServer data to Gateway
Data/TAK Map, Direct Feed, configured TAK Server destinations, and Recording
and Replay without requiring third-party Python code.

## Create a source

1. Open the authenticated TAK Gateway Web GUI.
2. Expand **Source Extensions** and select **New Source**.
3. Paste the source URL and select **Connect and Analyze**.
4. Confirm the detected records, fields, geometry, and optional category filter.
5. Configure geometry-aware appearance and inspect the live map preview.
6. Select an update interval and outage behavior.
7. Select publication destinations, run Preview, then save disabled or save and enable.

Completed wizard steps are saved as a resumable draft. Moving backward preserves
entered values. **Reset to Recommended** changes only the current step.

The Appearance and final Preview maps automatically fit the source geometry on first
load. They are read-only but support mouse/touch panning, wheel or pinch zoom,
double-click zoom, and visible plus/minus controls. The current view remains in place
while appearance settings change. The basemap, source geometry, and labels are
recalculated together whenever the builder is resized.

## Edit an installed source

Installed sources remain the single visible source entry while they are edited.
Completed edit steps are preserved in a hidden recovery session associated with
the installed source; they do not appear as a second item in the Drafts list.
The installed-source card shows **Unsaved edit** and changes **Edit** to
**Resume Edit** when recoverable changes exist.

Reopening the source offers to resume the preserved edit session or discard it
and reopen the saved configuration. **Discard Changes** deletes only the hidden
edit recovery session and does not change the installed definition. Saving the
source updates the installed definition and clears the recovery session.

Running **Connect and Analyze** again during an installed-source edit refreshes
the sample, analyzer evidence, source metadata, detected categories, and
recommendations. TAK Gateway conservatively preserves the operator's mappings,
filters, appearance, update interval, lifecycle choices, publication targets,
activation settings, and advanced overrides. A new analysis clears the previous
Preview result. Only steps affected by a changed schema, missing mapped field, or
changed geometry family are marked for review. If analysis fails, the complete
pre-analysis edit state is restored.

## Installed-source actions

- **Run** performs one immediate cycle without changing the enabled state or saved schedule.
- **Edit** opens the source in the builder.
- **Enable/Disable** changes scheduled execution.
- **Export** creates a credential-free `.tkgsource` package.
- **Delete** removes the installed definition after confirmation.

Only one cycle may run for a source at a time. The installed-source card reports
running state, last completion, next scheduled run, record counts, and concise
errors. Manual runs are recorded in the Source Extension audit history.

## Persistence

Package upgrades preserve Source Extension definitions, secrets, new-source drafts,
installed-source edit recovery sessions, samples, schedules, status, audit history,
and last-known-good data under:

- `/etc/tak-gateway/source-extensions/`
- `/var/lib/tak-gateway/source-extensions/`

Credentials are never included in exported packages. Imported packages are
validated before activation and remain disabled until explicitly enabled.

## Service checks

```bash
sudo systemctl status tak-source-extensions --no-pager
sudo journalctl -u tak-source-extensions -n 100 --no-pager
sudo tak-gateway status
```
