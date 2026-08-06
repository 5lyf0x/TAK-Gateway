# TAK Gateway v1.1.0 Public Release - i192

Package archive: `tak-gateway-v1.1.0-i192.zip`  
Package root: `tak-gateway-public-setup-v192`



## i192 NIFC source-timestamp stale lifecycle

- Enforces NIFC stale time against the authoritative WFIGS perimeter timestamp instead of renewing every record from the current TAK Gateway refresh time.
- Uses `poly_PolygonDateTime`, then `poly_DateCurrent`, then `attr_ModifiedOnDateTime_dt`; fire discovery time is never used as perimeter freshness.
- Calculates one absolute expiry as source perimeter time plus the configured stale duration and publishes that source time/expiry to both ATAK CoT and Gateway Data.
- Removes expired perimeter records before incident grouping, dissolve, hole removal, 10-acre filtering, label planning, transport budgeting, registry assembly, and publication.
- Cleans expired Direct Feed/TAK Server child UIDs through explicit delete CoTs and removes incident-level Gateway Data objects through durable tombstones after a successful validated refresh.
- Preserves last-known-good state on fetch, geometry, publication, or suspicious timestamp-coverage failures without rewriting or extending existing absolute stale times.
- Adds timestamp coverage, fallback-field, oldest/newest update, absolute-expiry, expired-record, cleanup-delete, and Gateway Data tombstone diagnostics.
- Adds regression coverage for ten-day-old records, exact-boundary expiry, mixed fresh/expired incident records, missing/malformed timestamps, cleanup retries, tombstones, and failed-refresh natural aging.
- Preserves the validated i191 dynamic Source Extension registry, i190 Source Extension Builder, i187 Priority Chain, i185 Replay index, and i184 NIFC geometry/labeling behavior.


## i191 dynamic Source Extension discovery for TAK Map

- Extends the Gateway Data source registry with enabled Source Extensions that publish to **Gateway Data/TAK Map**, including zero-object sources before their first successful cycle.
- Publishes a stable `source_extension:<extension-id>` key, display name, state, counts, geometry types, last-success metadata, and Source Extension registry version for every dynamic source row.
- Removes disabled, deleted, or non-Gateway-Data-targeted extensions from the active registry while retaining their Gateway-side configuration and last-known-good data.
- Refreshes Gateway Data source metadata immediately after Source Extension create, update, enable, disable, or delete operations.
- Advertises dynamic source discovery and zero-object Source Extension rows through Gateway Data capabilities and snapshots for TAK Map i611 and later.
- Preserves all validated i190 Source Extension Builder, interactive preview, manual Run, edit recovery, Priority Chain, Replay, NIFC, and external-source behavior.


## i190 declarative Source Extension Builder and runtime

- Uses one responsive interactive preview-map coordinate space for basemap tiles, source geometry, and labels, eliminating viewport-dependent overlay drift.
- Adds read-only pan and zoom to Appearance and final Preview, with initial automatic extent fitting, persistent view during style edits, and no Fit to data button.
- Shows CRS and geographic bounds under advanced preview details.
- Uses compact same-row **Import** and **New Source** actions in the Source Extensions card.
- Integrates the complete validated Source Extension Builder feature set through p6 into the standard TAK Gateway installer and runtime.
- Adds a guided seven-step, URL-first workflow for connecting, analyzing, confirming, styling, scheduling, previewing, activating, and exporting third-party data sources.
- Adds generic ArcGIS FeatureServer/MapServer recognition, evidence-scored field and category detection, GeoJSON geometry mapping, source filtering, dry-run preview, and last-known-good retention.
- Makes Appearance controls geometry-aware for point, line, Polygon, MultiPolygon, and mixed sources, with color selectors, separate opacity controls, optional outline/fill, shared TAK icon selection, and live basemap preview.
- Uses a compact Updates dropdown with one synchronized recommendation, direct Custom controls, compact outage handling, and step-scoped Reset to Recommended.
- Automatically saves completed wizard steps as resumable drafts, preserves values while navigating backward, and shows completed-step checkmarks.
- Keeps visible drafts limited to new, not-yet-installed sources; unsaved installed-source edits are preserved as hidden per-source recovery sessions and remain one installed-source entry.
- Offers Resume Edit or discard for recoverable installed-source changes, and migrates accidental legacy duplicate drafts into the installed source edit session.
- Reruns Connect and Analyze during Edit without erasing operator configuration or all completion checkmarks; only affected steps are marked for review and failed analysis restores the prior edit state.
- Adds side-effect-free package Export for the current in-memory definition; credentials are excluded and export does not install, save, enable, or delete the draft.
- Adds a **Run** action immediately before **Edit** for installed sources, with overlap prevention, Running status, completion polling, record counts, concise errors, next-run information, audit history, and interrupted-worker recovery.
- Installs and enables the hardened `tak-source-extensions.service`, persistent definition/secret/draft/status directories, and `/run/tak-gateway` tmpfiles rule during clean installs and upgrades.
- Preserves installed Source Extension definitions, secrets, drafts, samples, schedules, audit history, and last-known-good data during package upgrades.
- Preserves the validated i187 Priority Chain map behavior, i185 Replay index repair, and i184 NIFC geometry and labeling implementation.


## i187 Priority Chain interaction and map performance

- Displays Priority Callsign fields in lowercase while preserving case-insensitive backend matching with ATAK PLI callsigns.
- Adds drag handles so the five Priority Callsign rows can be reordered directly before saving.
- Moves the Fallback Copy and Map controls beneath the coordinate field, keeps Priority Chain number steppers visible, and slightly reduces the live center value text size.
- Retains and reuses map tiles while panning or zooming instead of rebuilding the complete tile layer on every pointer event.
- Throttles map redraws to animation frames, deduplicates tile downloads, and removes obsolete tile elements only after movement settles.
- Adds an approximately 20 MB tab-memory LRU tile cache and preserves separate Fallback and Resolved Center map views until refresh, logout, or tab closure.
- Precaches only the default zoom-level tile grid for the Fallback and Resolved Center after the Web GUI has finished loading, using bounded low-priority concurrency.
- Keeps ESRI requests routed through TAK Gateway and removes per-tile cache-file fsync overhead while retaining atomic cache publication.
- Preserves the validated i186 Priority Chain resolver behavior, i185 Replay index repair, and i184 NIFC geometry/labeling implementation.


## i186 single Priority Chain center management

- Adds one full-width, two-column **Priority Chain** Web GUI card while preserving the existing TAK Server/OpenTAKServer connection card and all publication modes.
- Configures one chain name, a combined fallback latitude/longitude, and up to five ordered Priority Callsigns with live, last-known, invalid, offline, and not-configured status.
- Lets ADS-B, USGS, NWS, NIFC, NASA FIRMS, AIS, and NHC independently follow the dynamic Priority Chain center or retain the fixed fallback center.
- Switches downward immediately when the active callsign becomes ineligible and requires three consecutive valid PLI updates before returning upward to a restored higher-priority callsign.
- Adds configurable live and last-known freshness limits, invalid-coordinate rejection, sudden-movement rejection, and consistent-update recovery after a rejected jump.
- Adds Copy and card-width Map actions for fallback selection and resolved-center viewing. Fallback map changes require explicit confirmation.
- Writes one resolution-history text file per local day and provides authenticated Web GUI date selection, viewing, and download.
- Keeps general Direct Feed inbound CoT disabled while adding a narrowly scoped PLI-only path for the five configured Priority Callsigns. Unrelated inbound CoT is ignored and is not recorded, relayed, executed, or sent to MeshChat.
- Preserves the validated i185 Replay index repair and i184 NIFC geometry/labeling implementation unchanged.


## i185 cross-process-safe Replay index repair

- Preserves the existing persistent Replay period index during upgrades instead of rebuilding it during installation.
- Detects incomplete index coverage by comparing indexed chunk paths with physical Replay chunk paths.
- Uses one cross-process exclusive rebuild lock so setup-web, Direct Feed, startup validation, APIs, and operator actions cannot run competing rebuilds.
- Builds repairs in a staging table and atomically merges them only after every physical Replay chunk is represented, preventing a failed or interrupted rebuild from replacing the live index with a partial generation.
- Adds a **Rebuild Index** button immediately to the left of **Merge Selected**, with confirmation, live progress, completion/error status, and disabled-in-progress behavior.
- A second request is never queued and reports **Rebuild already in progress.**
- Preserves normal incremental index updates while recording continues.
- Retains the validated i184 NIFC hole removal, sub-10-acre component filtering, and same-name single-label implementation unchanged.

- Fixes the NWS successful-publication regression that raised `name 'candidate' is not defined` after polygon construction.
- Replaces per-CoT localhost TCP connections with one persistent framed publisher connection per source worker.
- Adds a bounded Direct Feed ingest queue, concurrent connection readers, ordered batch processing, backpressure counters, and debounced status writes.
- Stops triangulating NIFC polygon holes into thousands of child events. Gateway Data and ATAK transport now use the same solid, hole-free Polygon/MultiPolygon components.
- Enforces per-incident, per-cycle, and total-vertex NIFC transport budgets. An over-budget cycle publishes nothing and retains last-known-good objects.
- Reports NIFC fetch, validation, grouping, transport preparation, publication progress, and commit phases with live worker heartbeats.
- Adds source-worker deadlines and terminates/reaps stuck workers while preserving prior completed results.
- Schedules each source's next cycle from completion time rather than start time, preventing back-to-back refresh loops.
- Adds WFIGS HTTP/ArcGIS 429 handling with Retry-After support and exponential jittered backoff.
- Preserves i182 incident-level Gateway Data objects, one incident label, last-known-good retention, isolated source workers, command-free Meshtastic, one-hour Web GUI sessions, and systemd hardening.


## i182 isolated External Sources and incident-level NIFC perimeters

- Runs every live external source in its own no-overlap process worker while a responsive coordinator updates status and Gateway Data metadata every two seconds. NWS polygon/raster construction no longer delays USGS, NIFC, FIRMS, AIS, or NHC cycles.
- Preserves each source's last completed result while a new refresh runs, and exposes queue, fetch, processing, publication, and total-cycle timing independently.
- Validates and retries WFIGS/ArcGIS responses, confirms empty results, and requires consecutive empty scheduled cycles before clearing previously active NIFC incidents.
- Retains the last-known-good NIFC registry and Gateway Data snapshot after malformed/empty/incomplete fetches or any partial publication failure.
- Adds bounded retries for NIFC child-polygon sends and never performs destructive cleanup after an incomplete cycle. Failed cleanup sends remain registered for retry.
- Repairs complete Polygon/MultiPolygon geometry, treats range as feature selection rather than clipping, groups records by authoritative incident identity, dissolves overlap/contact/containment/duplicates, fills interior holes, and filters components under 10 acres.
- Publishes one logical Polygon/MultiPolygon and one label per NIFC incident in Gateway Data. Disconnected burned areas remain geometrically separate without false bridges; ATAK transports receive shared-identity, hole-free child polygons only where required.
- Applies the configured NIFC maximum to grouped incidents rather than polygon components and reports source parts, dissolved components, child transport polygons, incident objects, and labels separately.
- Retains all i181 Direct Feed inbound enforcement, command removal, Meshtastic relay, one-hour Web GUI session expiry, systemd hardening, and release-cleanliness corrections.


## i180 AIS fixed upright icons and per-source cycle timing

- Publishes AIS icon metadata for two lightweight native PNG assets: a 20x22 light-green standard-vessel badge and a 27x27 purple law-enforcement badge.
- Stops using AIS course/heading to rotate the display icon while preserving course in remarks and source metadata.
- Adds compact per-source timing notes in every External Sources card, including last full fetch-and-prepare duration and first-run state.
- Records `cycle_started_at`, `cycle_completed_at`, and `total_cycle_duration_seconds` for USGS, NWS, NIFC, FIRMS, AIS, and NHC cycles.
- Includes the matching TAK Map i521 renderer package requirement for native-size image display; older TAK Map builds continue to show their legacy AIS symbol.
- Preserves i179 selectable NWS polygon extent, Gaussian contouring, range clipping, and all existing source behavior.


## i179 selectable NWS polygon extent

- Adds **Polygon Extent** on a compact second row beneath the four equal-width NWS settings controls.
- **Clip to Range - Recommended** keeps the current behavior: matching alert polygons are clipped to the configured radius plus the Gaussian smoothing halo before rasterization and publication.
- **Full Original Shape** still selects alerts by intersection with the configured range, but retains their complete NWS extent for smoothing and publication.
- Polygon-extent changes persist in `external-sources.env` and request an NWS-only rebuild without restarting unrelated adapters.
- Full Original Shape uses a 12,000,000-fine-cell pre-allocation safety limit. Oversized clusters use validated exclusive vector fallback instead of exhausting CPU/RAM or blocking other sources.
- Last-known-good caches are now specific to both raster-cell size and polygon-extent mode; the cache schema advances to `nws-coverage-v12`.
- Changes Raster Cell Size helper text to: **Smaller cells can require a lot of CPU/RAM.**
- Preserves i178 Gaussian marching-squares contours, selectable raster presets, range-based alert selection, complete metadata, land/marine separation, and lightweight-source-first scheduling.

## i178 continuous Gaussian contour vectorization

- Replaces axis-aligned raster-cell rectangle unioning with marching-squares sub-cell contour extraction from the continuous Gaussian score fields.
- Preserves the visible Gaussian sigma effect at every raster preset, including the 500 m / sigma 1.5 Fastest profile.
- Builds one exclusive domain/class partition so adjacent same-domain polygons reuse the same boundary and remain gap/overlap safe.
- Clips the final outer contour to the exact vector range-plus-halo mask rather than publishing a stair-stepped mask edge.
- Adds `coverage_raster_fabric_vectorization_mode`, contour resolution, boundary-cell, segment, and polygonization diagnostics.
- Advances the NWS last-known-good cache schema to `nws-coverage-v11` so pre-i178 row-run geometry cannot be reused.
- Preserves i177 selectable cell sizes, the 300 m recommended default, range clipping, metadata retention, exclusive-owner validation, and lightweight-source-first scheduling.

## i177 configurable NWS raster cell size

- Changes the default NWS display raster to 300 m output cells using a 600 m base grid, 2x supersampling, and Gaussian sigma 1.25. The physical smoothing sigma remains approximately 750 m while the fine-grid workload falls to about 17.4% of the former 125 m profile.
- Adds **Raster Cell Size** directly to the primary NWS settings row, immediately to the right of Max Alerts. Range Radius, Minimum Severity, Max Alerts, and Raster Cell Size share four equal-width columns on desktop, two columns on medium screens, and one column on narrow screens.
- Provides validated presets: 125 m Highest Detail, 200 m High Detail, 250 m Balanced Detail, 300 m Recommended, and 500 m Fastest. TAK Gateway derives base-grid, supersampling, and sigma values automatically.
- Auto-applies cell-size changes without restarting unrelated adapters. The external-source worker consumes an NWS-only rebuild request on its next loop and records the fetch reason as `raster-cell-size-change`.
- Persists the selected preset in `external-sources.env`, reports active cell size, profile label, physical sigma, and relative workload in NWS runtime status, and includes cell size in the completed NWS status message.
- Rejects last-known-good NWS caches built with a different cell-size profile and advances the cache schema to `nws-coverage-v11`.
- Preserves i176 range clipping, circular masking, absorbed-source metadata retention, exclusive-owner-grid validation, strict land/marine separation, V45 UID lifecycle, and lightweight-source-first startup ordering.

## NWS domain separation and exact product membership

- Classifies every NWS source polygon before reconciliation so marine/offshore forecast zones and terrestrial/coastal-land zones are processed independently and never unioned across the shoreline.
- Builds disjoint geographic membership partitions for overlapping products. Each output polygon contains only the alert IDs and products that actually cover that area.
- Combines products that apply to the same exact NWS zone, then merges adjacent parts only when their coverage domain and exact product membership are identical.
- Generates titles, labels, colors, rank, provenance, and member metadata per output part. Beach Hazards cannot contaminate inland labels, while Gale and Small Craft products remain on marine geometry.
- Publishes NWS polygons as `TAKGATE-NWS-V45-POLY-*`, retires V39/V40/V41/V42/V43/V44 objects, and records durable pre-V45 deletion tombstones before services restart.
- Uses the current `nws-coverage-v12` last-known-good schema and rejects caches built with an incompatible raster-cell or polygon-extent profile.
- Preserves the configured NWS range, private GEOS 3.14.1 isolation, strict geometry validation, and all non-NWS services.

Gateway Data tombstones and malformed V39 retirement retained from i168:

- Full Gateway Data snapshots include retained deletion tombstones for UIDs that are no longer active, allowing TAK Map to remove superseded objects during a full refresh.
- Installation sanitizes the preserved Gateway Data snapshot while the external-source worker is stopped and records durable deletion revisions before the first post-upgrade request.
- The two confirmed malformed V39 objects remain explicitly retired.

Private GEOS verification and upgrade-state correction retained from i167:

- Reports the private coverage runtime independently from Shapely: `coverage_geos_version` identifies private GEOS 3.14.1, while `shapely_geos_version` identifies the unchanged system GEOS used by Shapely.
- Determines CoverageCleaner, coverage validation, and coverage simplification support from the private library's version and exported C API symbols rather than from Shapely's GEOS version.
- Adds direct private `GEOSCoverageIsValid_r` validation before cleaned or simplified NWS coverage is accepted.
- Keeps WKB as the strict ownership boundary between Shapely/system GEOS and private GEOS; no geometry pointers cross runtimes.
- Replaces the build-specific NWS last-known-good filename with `/var/lib/tak-gateway/nws-coverage-last-good.json` and automatically migrates compatible i165/i166 caches.
- Clears prior-build external-source status during upgrade and immediately publishes current private-GEOS capability fields while the first NWS fetch is still running, preventing an i165 status row from being mistaken for the active i167 runtime.
- Preserves the i166 canonical-zone CoverageCleaner path, strict GeoJSON/CoT validation, last-known-good safety behavior, stable UIDs, source isolation, and all other Gateway services.


Replay indexing and NHC lifecycle updates retained from i160:

- Adds a persistent SQLite Replay period index. Existing chunks are preserved during install and repaired by startup validation only when coverage is incomplete; new recording writes update the index incrementally, and `/api/replay/v1/periods` reads the index without scanning compressed chunks or the archive directory.
- Validates and repairs the Replay index automatically at startup, cleans stale rows, discovers unindexed chunks, and keeps delete/retention operations synchronized with the index.
- Reworks NOAA NHC object lifecycle around stable storm/product/forecast-hour UIDs so a new advisory updates the existing storm objects instead of layering another advisory on top.
- Rebuilds each NHC arrival swath as one coordinated geometry set, validates rings/seams/overlap/order before publication, and withholds malformed geometry.
- Automatically retires obsolete NHC child objects and performs one-time cleanup of legacy advisory-dependent NHC UID patterns.
- Preserves i159 direct composite-basemap performance, public read-only basemap delivery, and durable TAK Map enrollment.
- Suppresses expected tile-client disconnect write errors so browser cancellations no longer flood Gateway logs.

Composite-basemap performance and enrollment reliability updates in i159:

- TAK Map composites now use a direct base-provider layer plus a transparent TAK Gateway overlay layer, eliminating Gateway base-image compositing for browser clients.
- Standardizes NOAA, RainViewer, IMERG, and GOES overlay generations at 10 minutes while keeping Esri base imagery cached for 30 days on the ATAK compatibility path.
- Adds pooled persistent downloads, 12–16 adaptive download workers, 2–4 CPU render workers, a 128-request backend accept queue, single-flight tile generation, atomic final caches, bounded neighbor prefetch, stale-while-refresh delivery, HTTP/2, ETag/304 responses, and tile timing/cache headers.
- Keys changing upstream imagery by its 10-minute generation so a newly opened generation cannot accidentally reuse a still-young source frame from the previous generation; dynamic source-cache files are pruned independently from long-lived base imagery.
- Reprojects GOES with a cached coarse mesh in worker processes instead of a Python calculation for every output pixel.
- Keeps the ATAK server-composited endpoints, now with final composite caching and parallel base/overlay acquisition.
- Fixes Configure TAK Map Enrollment so it returns to the browser before a delayed graceful nginx reload; unchanged configurations skip reload entirely.

TAK Map enrollment and direct-basemap foundation retained from i158:

- Replaces Configure Replay Enrollment with **Configure TAK Map Enrollment**.
- Reuses or migrates an existing valid Replay certificate into one durable `tak-map-service` identity.
- Configures Replay, Gateway Data, future protected TAK Map services, and a capability/endpoint manifest in one SSH workflow.
- Publishes only the basemap catalog, XML, and tile paths as server-authenticated HTTPS resources so TAK Map browsers request composite tiles directly from TAK Gateway.
- Keeps the Android Controller API and every non-basemap Web/API path protected by its existing client-certificate authorization.

## v1.1.0 / i179 public release

Recording management now supports live-name saving, completed-period renaming, and metadata-only merging of two adjacent recordings with a maximum 2-hour gap. Default names use `MM-DD-YYYY HH:MM`.

- Replay recordings can be named before activation; the field defaults to the date.
- `takgate record status` shows the active recording name and elapsed length.

- Implements ATAK All Chat recording and Replay controls through a non-blocking command worker, with serialized Direct Feed writes to preserve EUD stability.

- Fixes ATAK EUD basemap package/XML/tile downloads on port `8090` after secure Web GUI setup, while keeping all non-basemap HTTP routes blocked from remote clients.
- Groups weather basemaps by source so one checkbox pushes matching ESRI Street and Imagery XMLs. Sources include NOAA Radar, RainViewer, NASA IMERG global precipitation, GOES-18 Pacific, and GOES-19 Atlantic.

- Replaces the corrupted login-background conversion with the clean user-approved tactical world-map PNG as a separately served, preloaded, seven-day cached asset.
- Updates the login recovery label to `Reset Web GUI certificate setup:` while retaining `sudo tak-gateway-auth reset-webgui-auth`.
- Adds ATAK All Chat external-source controls for USGS, NWS, NIFC, NASA FIRMS, and NOAA NHC through the existing `takgate` command path.
- Makes the Replay warning fully bold and explicitly states that users must click Stop Playback to restore live data.
- Historical note: this build generation included three operator PDFs; i185 retires the text-command reference and replaces the remaining PDFs with command-free documentation.
- Preserves i127 scroll-position protection and asynchronous Replay actions.
- Preserves i126 parallel Replay preparation, combined Play/Pause, first-event playback start, and real-time Back 30s behavior.
- The setup-page footer shows `v1.1.0` and `i192`.

## Install

```bash
cd ~/Downloads
unzip -o tak-gateway-v1.1.0-i192.zip
cd tak-gateway-public-setup-v192
chmod +x install.sh
sudo ./install.sh
cd ~/Downloads
```

## Start setup web

```bash
sudo tak-gateway setup-web start
```

Before secure Web GUI auth is complete, open the printed HTTP setup URL from another computer, phone, or tablet on the same network.

After secure Web GUI auth is complete, open:

```text
https://<server-ip>:9443/setup
```

The browser must have the TAK Gateway Web GUI client certificate installed, and login requires a Linux user in `tak-gateway-admins`.


## v121 clean setup-page refresh

- Uses POST/Redirect/GET for setup-page actions so browser refresh never asks to resubmit a form.
- Normalizes the setup page to the canonical `/setup/` URL.
- Preserves Replay and basemap card-local status reporting after redirects.

## v120 Replay card status and unified progress

- Keeps Replay playback notices and errors inside the Replay Mode card.
- Uses one timeline: purple shows buffered coverage and green shows played progress.
- Removes the separate loading bar while preserving chunk and percentage details.
- Fixes Replay status polling so buffered progress updates reliably.


## i158 Configure TAK Map Enrollment

Run **Configure TAK Map Enrollment** once for each existing TAK Map server after upgrading both products. Reuse the same server label to migrate an existing valid Replay enrollment without replacing its certificate. The workflow installs the reusable service identity and manifest on TAK Map, validates Replay and Gateway Data, and verifies the direct HTTPS basemap catalog/XML path.

Client browsers do not need a basemap client certificate. They must trust the HTTPS server certificate presented by TAK Gateway. Future protected TAK Map services can be authorized through the existing enrolled identity without repeating enrollment.

## v120 Replay Enrollment certificate compatibility

- Repairs legacy Replay/Web GUI CA certificates that lack required X.509 CA key-usage extensions while preserving the existing CA private key.
- New CAs include critical `CA:TRUE` basic constraints and `keyCertSign,cRLSign` key usage.
- Existing enrollment labels may be reused for failed retries or certificate rotation.
- Enrollment TLS failures are displayed as readable errors instead of nested JSON.

## v107 highlights

- Keeps the v106 secure Web GUI login baseline, including Ubuntu/Debian `PAM` module support.
- Keeps the approved 50% transparent secure login card.
- Changes the main Web GUI button label from `Save TAK Gateway Configuration` to `Save`.
- Adds auto-apply behavior for Web GUI toggle controls so toggles write their config and apply runtime changes immediately.
- Updates Replay Mode controls to the approved enhanced dark silver/glass button style.
- Makes unselected Playback Speed buttons darker while preserving the existing speed layout.
- Keeps Replay Mode playback control buttons on one row on normal-width screens.


## v108 highlights

- Applies the approved dark silver/glass color scheme to regular Web GUI action buttons.
- Leaves toggles, chips/status pills, Getting Started, and Command Reference controls unchanged.
- Updates the Replay playback progress bar to the approved B4 strong-bevel mid-gray 3D style.
- Preserves the v107 toggle auto-apply behavior and v106 secure Web GUI login baseline.


## v109 highlights

- Adds Replay Mode live dynamic refresh without requiring a full browser page refresh.
- After Replay toggles/actions, Replay dynamic areas refresh immediately once.
- Replay Mode polling pauses when the browser tab is hidden.
- Recording off polls slowly while the Replay card is open; recording on polls every 5 seconds; playback active polls every 1 second.
- Dynamic refresh updates Replay recording/playback status badges, storage meter/status, available replay data list, and playback progress/time/status.


## v110 highlights

- Adds a read-only Replay API foundation for future TAK Map integration.
- Adds account-less, certificate-based Replay API client authentication with `replay-read` scope.
- Adds `tak-gateway-auth create-replay-client-cert`, `list-replay-clients`, and `revoke-replay-client` commands.
- Adds Replay API health, capabilities, periods, manifest, chunk, and events endpoints under `/api/replay/v1/*`.
- Serves replay chunks as gzip-compressed JSONL so TAK Map/browser clients can do parsing, indexing, timeline playback, and rendering client-side.
- Adds configured CORS support for TAK Map browser origins through `TAKGW_REPLAY_API_CORS_ORIGINS`.
- Keeps Replay API read-only with no OTS write-back; EUD replay remains Direct Feed.


## v120 highlights

- Replay Enrollment now requires a unique **Label for TAK Map server** so multiple TAK Map servers can be identified and managed independently.
- The enrollment label accepts only certificate-safe letters, numbers, periods, underscores, and hyphens and cannot reuse an existing Replay client label.
- SSH private-key enrollment now uses a TAK Gateway-styled dropdown of detected secure private keys, ordered with Ed25519, ECDSA, and RSA defaults first.
- The private-key selector excludes public keys, symlinks, insecurely permissioned files, and files that are not recognizable private-key formats.
- A **Custom path…** option remains available for nonstandard key locations. Private-key contents are never exposed in the browser.

## v112 highlights

- Historical note: ADS-B profile naming was simplified; i185 controls profiles through authenticated interfaces/configuration.
- Renames the watchlist-only ADS-B profile to `watch`.
- Adds automated external-source duplicate suppression and UID lifecycle cleanup for USGS, NWS, NIFC, FIRMS, and AIS.
- Adds an active UID registry for external-source objects under `/var/lib/tak-gateway` so replaced/disappeared TAK Gateway objects receive stale/delete CoT automatically.
- Runs an automated one-time legacy external-source cleanup pass from recent replay records to clear stale TAK Gateway external-source objects held by ATAK.
- Stops marking live external-source CoT as archived by default to reduce stale duplicate retention in ATAK.
- Adds visible install-time confirmation that Replay storage and `/etc/tak-gateway/replay.env` were preserved.
- Adds Replay API gap metadata and short-gap stitching so service restart gaps can still appear as one logical TAK Map replay period.

## Gateway Data API

TAK Map can read normalized external-source snapshots over the existing Replay mTLS certificate at `/api/external-sources/v1`. This API is account-less, read-only, and does not expose Gateway administration.
