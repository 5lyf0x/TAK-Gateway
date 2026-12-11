## v1.1.0 i215

- Add Gateway-only Backup & Restore to the secure Web Portal; preserve configuration, tokens, private keys, issued/revoked certificate registry, saved source-extension definitions/secrets, custom basemaps and persistent metadata.
- Encrypt portable backups with AES-256-GCM and password-derived keys; validate authenticated archive integrity and SHA-256 per file before restoration.
- Exclude generated NWS geometry, provider caches and temporary data; Replay recording history is an explicit opt-in.
- Add verified backup creation/download, restore confirmation, compatibility preflight and protected pre-restore rollback snapshots; offer CLI backup, verify and restore operations.
- Enforce authenticated administrator HTTPS sessions and CSRF checks for backup actions. Reject symlinks and unmanaged external certificate/private-key dependencies rather than generating incomplete archives.
- Preserve existing i214 AIS WebSocket source behavior and all Gateway application data during an in-place upgrade. i214 remains the unchanged rollback package.

## v1.1.0 i214
- Dual AIS WebSocket sources (AISstream + Open Waters AIScast)
- Timed/Continuous collection setting
- Stable MMSI deduplication and per-provider health
- Class B position report support
- Backward-compatible state preservation

## v1.1.0 i213

- Split the Playback card's Available replay data list into up-to-24-hour recording entries anchored at each recording's start, aligned to compressed chunk boundaries for safe deletion.
- Expand the scrollable entry list from 152 to 456 pixels on desktop; preserve a viewport-aware smaller-screen height.
- Display full-year date ranges consistently as `Jan 01 2026 19:32 - Jan 02 2026 19:32`, including both years across year boundaries.
- Keep selected-day playback, seeking, speed calculations, selection, and scroll position synchronized during automatic refresh, with authentic recording gaps visible.
- Allow individual day renames without modifying canonical Replay API period identities; delete selected daily chunks only, rejecting stale or unsafe selections so neighboring data is preserved.
- Require selection of all day entries from exactly two original recordings to enable the existing recording-merge operation; preserve original merge validation and 2-hour gap limit.
- Preserve the existing Replay API period IDs, manifests, search, state checkpoints and recordings, plus Gateway Data, certificate management, and i212 NHC current-storm circle behavior.
- Add regression tests for 14-day/24-hour split, year-spanning timestamps, chunk-aligned boundaries, safe daily deletion, rename, and API isolation. i212 remains the rollback package.

## v1.1.0 i212

- Restore the missing NOAA NHC current-storm (0-hour) circular footprint as a separately published filled polygon centered on the current storm position.
- Derive the current footprint from the same official forecast position / 34-kt wind-radius inputs as the existing arrival bands, retaining established fill transparency, styling, stable CoT identity, and cleanup lifecycle.
- Preserve the existing +12h/+24h/+36h and later forecast band and contour calculations; the current circle fills the previously unrendered center without changing downstream band geometry.
- Add Shapely and dependency-safe fallback regressions for current circle presence, valid nonoverlapping geometry, stable CoT publication, and forecast geometry preservation.
- Preserve all i211 gateway security, certificate revocation, Gateway Data, Replay API, Direct Feed, and source features. i211 remains the validated rollback package.

## v1.1.0 i211

- Replace the lengthy iteration-history README with the concise TAK Map-style feature overview, including integrations, security guidance, and install commands.
- Preserve the full historical release notes in CHANGELOG.md and existing technical documentation.
- Carry forward all v1.1.0-i210 application functionality, including the certificate-management form authorization fix, Gateway Data, Replay API, and source integrations. No behavior or API changes.
- Advance release identity to i211; retain i210 unchanged as a validated rollback package.

## v1.1.0 i210

- Fix Configure Security certificate revocation returning 403 Forbidden after an authenticated Web Portal login. Revocation and TAK Rig certificate bundle generation now use a strong per-session CSRF token instead of the independently rotating short setup PIN.
- Bind certificate-management form tokens to the logged-in Linux administrator session. Require HTTPS via the trusted local nginx reverse proxy and reject empty/invalid/expired session tokens without performing any certificate operation.
- Preserve existing certificate issuance, individual revocation, Web Portal authentication, client-certificate requirement settings, Gateway Data/Replay scopes, and state/configuration during upgrades. i209 remains unchanged for rollback.
- Add regression tests for session isolation, bootstrap PIN rotation, incorrect/missing tokens, invalid proxy context, and successful authenticated certificate bundle creation and revocation.

## v1.1.0 i209

- Add TAK Rig read-only certificate issuance to Configure Security: one password-protected PKCS#12 per device, with Gateway CA and reference connection JSON in a one-time downloadable ZIP.
- Add issued client certificate registry for Web Portal, TAK Map, TAK Rig, Replay and Controller identities, with individually confirmed revocation and expiration/fingerprint metadata.
- Harden certificate verification against revoked/impersonated identities: require the presented certificate fingerprint to match the recorded fingerprint; retain legacy browser SHA-1 TLS proxy compatibility.
- Preserve i208 certificate security settings, existing authentication, Replay archive, configuration, certificate material and trusted-network certificate-free read behavior. No automated TAK Rig bundle import is added in this release.

## v1.1.0 i208

- Rename the Web Portal's Configure TAK Map Enrollment card to Configure Security; offer configurable client-certificate requirements for Portal, Gateway Data, Replay and Controller APIs.
- Make portal browser client certificates optional by default while requiring Linux/PAM login. Allow trusted LAN/VPN certificate-free Gateway Data GET reads by default.
- Preserve read-only Replay mTLS by default with optional trusted-network GET access; preserve Controller mTLS by default with optional authenticated administrator session access.
- Retain original certificate enrollment and SSH service enrollment under Advanced, existing gateway configuration and Replay history. Stabilize an inherited Replay test against date-based retention. Keep i207 unchanged for rollback.

## v1.1.0 i207

- Fixes Replay **Delete Selected** returning an HTML 404 by registering `/replay-delete-periods` in the authenticated POST route allowlist.
- Adds a route-level regression that proves bulk delete reaches the JSON handler and removes only selected periods.
- Adds compact, differently shaded gap rows between newest-first Playback entries when actual recording timestamps contain a positive gap.
- Gap rows show human-friendly elapsed time, are informational only, and are excluded from selection/count/delete/rename/merge behavior.
- Hardens the bulk-delete UI against non-JSON HTTP responses so route failures surface as clear Replay request errors.
- Preserves i206 Replay management/ADS-B range behavior and all earlier Replay/Direct EUD Feed protections.

## v1.1.0 i206

- Adds Replay **Select All / Clear All** and a confirmed **Delete Selected** action to the left of **Rebuild Index** for exact multi-period deletion.
- Deletes only selected Replay entries and cleans their chunks, persistent period/search index rows, period-local metadata, and matching checkpoint/period-identity records without spilling into adjacent unselected periods.
- Automatically names newly-created Replay entries from the current server-local date/time while preserving pre-i206 entries and keeping manual Rename support.
- Adds a regression proving Airplanes.live ↔ ADSB.lol fallback/failback transitions do not split a healthy continuous Replay recording.
- Replaces the ADS-B Range dropdown with an editable 1–288 mile numeric field and a separate Auto/profile-default mode; custom values are shared by both public ADS-B providers.
- Preserves i205 strict wall-clock retention and genuine-gap boundaries, i204 recorder continuity, and all earlier Replay/Direct EUD Feed protections.

## v1.1.0 i205

- Enforces Replay retention as strict wall-clock history instead of accumulated recorded duration. A `14D` setting can no longer retain sparse chunks spread across more than 14 calendar days.
- Rounds the retention cutoff forward to the next 15-minute chunk boundary so retained data never exceeds the configured age.
- Removes expired chunks from the persistent period/search index and runs the existing fail-safe checkpoint pruning after retention changes.
- Changes period grouping so an actually missing 15-minute recorder interval creates a new Playback entry even when the durable recording-session flag remained active.
- Keeps quiet/source-outage intervals continuous through the i204 zero-event watchdog chunks; no fake TAK events are introduced.
- Keeps Stop/Start as a hard period boundary and assigns distinct stable identities to genuine split segments from the same recording session.
- Adds i205 regressions for 30-day sparse-history pruning to 14 wall-clock days, strict cutoff rounding, genuine-gap splitting, quiet-chunk continuity, and distinct split-period IDs.
- Preserves i204 recorder continuity, i203 ADS-B fallback/filter behavior, and all earlier Replay/Direct EUD Feed safety protections.

## v1.1.0 i204

- Adds a dedicated always-on Replay continuity watchdog service (`tak-replay-recorder.service`).
- Guarantees a valid current 15-minute Replay chunk while recording is enabled, even when every enabled source is quiet; empty continuity chunks contain no fabricated CoT events.
- Keeps the recorder timeline advancing independently from ADS-B/NIFC/USGS event arrival and triggers checkpoint extension on newly-created quiet intervals.
- Never backfills intervals missed during a real watchdog/server outage, preserving truthful coverage-gap evidence.
- Makes durable recording-session identity authoritative for Replay period grouping: an uninterrupted session remains one Select Period entry regardless of quiet/source-outage gaps.
- Splits periods when recording truly stops and a new session starts, even if the underlying 15-minute chunks are adjacent.
- Adds i204 regressions for quiet multi-hour continuity, historical missing intervals within one active session, true stop/start separation, no-outage-backfill behavior, service hardening, and installer/service registration.
- Preserves i203 ADS-B provider fallback/filter behavior and all earlier Direct EUD Feed, Replay, Priority Chain, Source Extension, and external-source behavior.

## v1.1.0 i203

- Adds automatic Airplanes.live -> ADSB.lol public ADS-B provider fallback with a 10-minute Airplanes.live recovery probe interval and automatic failback.
- Treats transport/TLS/timeout, non-2xx, invalid JSON, and unrecognized responses as provider failures while preserving valid empty responses as success.
- Exposes active ADS-B provider and fallback state in the existing WebGUI runtime status.
- Adds TAK Map-style altitude and CIV/GOV/MIL/UNK publishing filters to the existing ADS-B Source card; all filters default permissive.
- Applies the explicit filters after the existing ADS-B Profile and keeps rows excluded only by those controls eligible for Replay recording.
- Stores ADS-B provider provenance in `takgateway_adsb` CoT metadata.
- Preserves i202 Direct EUD Feed Runtime status tables and all earlier Replay, Priority Chain, Source Extension, and external-source behavior.

## v1.1.0 i202

- Reworks the Direct EUD Feed Runtime status presentation into the approved three-group **Service / PLI Relay / OTS Observer** table.
- Preserves the current TAK Gateway theme and adds responsive single-column stacking on narrow screens.
- Keeps i201 OTS-aware PLI failover, counters, Direct Feed relay behavior, Replay integration, Priority Chain behavior, and security boundaries unchanged.

## v1.1.0 i201

- Adds explicit OTS-aware failover coordination to the i200 bidirectional Direct EUD Feed PLI relay.
- Maintains a lightweight read-only observation session to the configured TAK Server / OpenTAKServer and learns recently visible live EUD UIDs.
- Suppresses a duplicate 4242 PLI delivery only when both the source EUD and that specific Direct Feed recipient are recently visible on OTS; mere host/port reachability is never sufficient.
- Keeps Direct-Feed-only recipients fully served even while OTS is healthy, and keeps relaying sources that are not proven present on OTS.
- Uses a 20-second live OTS UID evidence window and a 20-second failback Transition window; OTS loss activates Direct Feed fallback immediately.
- Exposes `OTS Primary`, `Transition`, and `Direct Feed Fallback` status plus OTS observer state, observed EUD count, and duplicate-suppression counters in Web/CLI status.
- Preserves i200 sender exclusion, cache seeding, 10-second relay refresh, 180-second source expiry, Replay suppression/recording, Priority Chain behavior, and the general-inbound CoT security boundary.

## v1.1.0 i200

- Makes Direct EUD Feed port 4242 bidirectional for validated EUD PLI while keeping general inbound CoT disabled and command-free.
- Relays accepted ground EUD PLI immediately to all other connected EUDs without echoing it to the sender.
- Adds a UID-keyed live PLI cache, immediate new-client seeding, 10-second live replay, and 180-second source expiry.
- Supports normal ATAK PLI and TAK Rig selectable MIL-STD-2525C ground vehicle PLI such as `a-f-G-E-V-C-J-M`.
- Records accepted PLI through the existing Replay EUD source and suppresses live PLI relay during Replay playback.
- Preserves the existing Priority Callsign validation/center path without double-applying position validation.
- Adds Direct Feed relay status/diagnostics and regression tests for sender exclusion, cache replay, heartbeat/non-EUD rejection, stale expiry, and the general-inbound security boundary.

## v1.1.0 i199

- Fixes the live-confirmed i198 rolling-retention defect that pruned all 1,249 Replay state checkpoints and then falsely reported READY.
- Makes checkpoint pruning fail-safe when current period bounds are missing, ambiguous, stale, or would erase an active period's complete checkpoint set.
- Reassociates legacy/unassigned checkpoints to the durable current recording identity by safe retained-time containment instead of deleting them because an old rolling start anchor changed.
- Derives State Checkpoints READY from actual per-period usable coverage; zero checkpoints for an active recording now reports COVERAGE GAP.
- Builds full checkpoint repairs into a shadow SQLite generation and atomically publishes only a complete validated replacement, preserving the prior live checkpoint set on any rebuild failure.
- Validates the shadow generation against the latest retained period bounds immediately before publish so recording/retention may continue during a long rebuild.
- Keeps Jump read-only: Jump never starts a full checkpoint rebuild and returns an explicit coverage-gap response when repair is genuinely required.
- Adds destructive-prune, false-READY, legacy-anchor migration, shadow-rebuild failure, atomic publish, and Jump-no-rebuild regressions.

## v1.1.0 i198

- Preserves Replay state checkpoints across retention-driven start-boundary changes by binding checkpoints to durable recording identity.
- Stops Jump/Search state-at-time requests from starting full checkpoint rebuilds.
- Retention now prunes only expired checkpoints and keeps all retained-window checkpoints available.
- Adds incremental `EXTENDING` / `PRUNING` checkpoint maintenance states.
- Resets rebuild progress to 0% and reports granular checkpoint-count progress.
- Adds a rolling-retention regression matching the observed READY -> REBUILDING -> 0 checkpoints Jump failure.

## v1.1.0 i197

- Adds the auto-refreshing Replay Index Status panel to the Replay Mode Playback card.
- Shows Period Index, Search Index, and State Checkpoint readiness independently.
- Shows Search rebuild progress/chunk coverage, indexed identity/alias counts, checkpoint count, and last successful Search-index completion time.
- Keeps the panel informational only; status polling never initiates Replay maintenance.
- Preserves i196 non-blocking Replay maintenance and persistent recording identity behavior.

## v1.1.0 i196

- Decouples lightweight Replay period-index readiness from Search and state-checkpoint maintenance so `/periods` remains responsive while large archives are prepared.
- Runs Search and checkpoint rebuilds independently in singleton background workers.
- Makes `/state` return a bounded rebuilding response instead of blocking behind checkpoint maintenance.
- Moves checkpoint compression outside the shared Replay index lock and shortens SQLite write transactions.
- Upgrades Replay period identity persistence to schema v6 with durable recording/session lineage and aliases that survive index boundary reconciliation.
- Adds regression coverage for checkpoint lock contention, duplicate maintenance ownership, fast period listing, and period-ID survival after a rebuilt start-boundary shift.

## v1.1.0 i195

- Added persistent Replay state checkpoints and the read-only `/api/replay/v1/state` endpoint.
- Arbitrary state-at-time requests resolve from the nearest 15-minute checkpoint plus a bounded event delta.
- Existing recordings receive checkpoints during Replay index rebuild/repair; active recordings extend checkpoints asynchronously.
- State snapshots honor CoT delete/stale semantics and preserve i194 stable period identity.
- Replay index validation now requires state-checkpoint readiness for non-empty recording storage.

## v1.1.0 i194

- Adds persistent stable Replay period identities in the Replay SQLite index.
- Fixes `Replay period not found` when a selected recording grows or its indexed end boundary changes.
- Keeps i193 legacy start/end period IDs compatible and prevents cross-period fallback leakage.
- Returns current period bounds with Replay Search results for TAK Map i623 targeted loading.
- Adds stable-ID growth, reconciliation, merge, malformed-ID, and no-cross-period regression coverage.

## v1.1.0 i193

- Adds whole-recording Replay Search backed by the persistent Replay SQLite index.
- Search fields are limited to ADS-B flight/callsign, ICAO/hex, registration, owner/operator, aircraft type/model, EUD callsign/UID, vessel name, and AIS callsign.
- Preserves historical identity aliases, ranks exact/prefix/contains matches, and returns seekable appearance windows without scanning compressed Replay chunks on each query.
- Replay index repair/rebuild now repairs search coverage, and recording/deletion/clear operations update the search index incrementally.

# i192

- Enforces NIFC stale time against authoritative WFIGS perimeter timestamps instead of renewing old records on every TAK Gateway refresh.
- Uses `poly_PolygonDateTime`, then `poly_DateCurrent`, then `attr_ModifiedOnDateTime_dt`; discovery time is excluded from perimeter freshness.
- Publishes source-based CoT/Gateway Data event time and absolute stale time, and filters expired records before all geometry, grouping, labeling, limits, and publication work.
- Sends explicit cleanup delete CoTs for expired transport children and produces Gateway Data tombstones for removed incident objects after a validated successful refresh.
- Prevents failed/incomplete cycles and suspicious timestamp coverage from extending last-known-good stale times.
- Adds detailed NIFC freshness/expiry/cleanup diagnostics and ten lifecycle regression tests.
- Preserves all validated i191 Source Extension discovery and prior TAK Gateway behavior.

# i191

- Adds dynamic Gateway Data source discovery for enabled Source Extensions whose publication target includes Gateway Data/TAK Map.
- Publishes stable Source Extension source keys, display names, status, counts, geometry types, and last-success metadata, including zero-object sources.
- Removes disabled, deleted, and non-targeted Source Extensions from the active Gateway Data registry without deleting their stored configuration or last-known-good data.
- Refreshes the dynamic source registry immediately after Source Extension administration changes.
- Extends Gateway Data capabilities and snapshot responses with Source Extension registry metadata for TAK Map i611 local-ingest controls.
- Preserves the validated i190 Source Extension Builder/runtime and all existing built-in Gateway Data source behavior.

# i190

- Replaces the fixed-size Source Extension preview renderer with a responsive interactive Web Mercator map whose basemap tiles, geometry, labels, and viewport always use the same measured pixel coordinate space.
- Fixes polygon overlays moving independently of the basemap when the browser or builder modal is resized.
- Adds read-only mouse/touch panning, scroll-wheel zoom, pinch zoom, double-click zoom, keyboard navigation, and visible plus/minus zoom controls to Appearance and final Preview maps.
- Automatically fits source geometry only on initial preview load; no Fit to data button is added.
- Preserves the operator's current pan and zoom while colors, opacity, labels, outline width, and other Appearance settings are changed.
- Recalculates tiles and overlays with ResizeObserver on responsive width changes and modal resizing.
- Adds detected CRS and geographic-bounds diagnostics under the existing advanced preview details.
- Renames the Source Extensions import action to **Import** and keeps **Import** and **New Source** compact on one row, with clean wrapping only at narrow widths.
- Preserves all validated i189 installed-source edit recovery, conservative reanalysis, p6 manual Run, i187 Priority Chain, i185 Replay index, and i184 NIFC behavior.

# i189

- Keeps drafts exclusive to new, not-yet-installed Source Extensions.
- Stores unsaved changes to installed sources in hidden per-source recovery sessions instead of displaying a duplicate Draft card.
- Migrates legacy accidental drafts that match installed source IDs into hidden edit recovery sessions and removes the duplicate visible draft.
- Marks installed-source cards with **Unsaved edit**, changes **Edit** to **Resume Edit**, and offers resume or discard when reopening the source.
- Adds **Discard Changes** for installed-source edits without changing the installed definition.
- Preserves the complete installed-source configuration and completed-step state when **Connect and Analyze** is rerun during Edit.
- Refreshes only analyzer-derived samples, metadata, categories, evidence, and recommendations; mappings, filters, appearance, updates, lifecycle, publication, activation, and advanced operator overrides remain intact.
- Clears only the prior Preview after successful reanalysis and marks only schema-, field-, or geometry-dependent steps for review.
- Restores the complete pre-analysis edit state when a reanalysis attempt fails.
- Adds protected edit-session API routes, isolated secret storage, migration, recovery, lifecycle, browser, and regression tests.
- Preserves all validated i188 Source Extension runtime, i187 Priority Chain, i185 Replay index, and i184 NIFC behavior.

# i188

- Integrates the complete Source Extension Builder/runtime feature set through p6 into the full TAK Gateway package and standard installer.
- Adds a guided seven-step URL-first source workflow with evidence-scored analysis, ArcGIS metadata/category detection, field confirmation, filtering, preview, activation, and credential-free package export.
- Adds geometry-aware point/line/polygon styling, live basemap previews, shared TAK icon selection, color pickers, separate opacity controls, and optional outline/fill.
- Adds resumable per-step draft saving, completed-step checkmarks, backward-value preservation, and step-scoped Reset to Recommended controls.
- Replaces oversized update interval cards with a compact dropdown, synchronized dynamic recommendation, direct Custom interval controls, compact outage choices, and subdued last-known-good guidance.
- Adds side-effect-free in-memory Export that does not save, install, enable, alter credentials, remove drafts, or add an audit event.
- Adds a Run action before Edit for installed sources, including immediate one-off cycles, schedule preservation, overlap prevention, live Running state, completion polling, record counts, concise errors, audit history, and interrupted-worker recovery.
- Adds the hardened Source Extension systemd service, persistent state directories, runtime-directory/tmpfiles handling, clean-install startup, upgrade restart, and installer health checks.
- Preserves existing Source Extension definitions, credentials, drafts, samples, schedules, status, audit history, and last-known-good data during upgrades.
- Preserves all validated i187 Priority Chain, i185 Replay index, and i184 NIFC behavior.

# i187

- Normalizes Priority Callsign text-field display to lowercase while retaining case-insensitive matching against ATAK PLI callsigns.
- Adds drag-and-drop reordering for the five Priority Callsign rows and preserves the reordered form names when saved.
- Moves Fallback Copy/Map controls below the coordinate field, keeps numeric steppers visible without padding, and slightly reduces Current Active Center / Resolved Center value text.
- Replaces full map tile-layer rebuilds with persistent keyed tile reuse, animation-frame throttling, in-flight request deduplication, and settled cleanup.
- Adds separate in-memory Fallback and Resolved Center map views that reset on refresh, logout, or tab closure.
- Adds an approximately 20 MB in-memory LRU tile cache and default-zoom-only post-load precaching for Fallback and Resolved Center with bounded concurrency.
- Keeps map requests through TAK Gateway and removes unnecessary per-tile fsync calls from disposable basemap cache writes while retaining atomic replacement.
- Preserves i186 resolver behavior, i185 Replay index repair, i184 NIFC processing, and all existing publication modes.

# i186

- Added one full-width, two-column Priority Chain Web GUI card with a chain name, combined fallback coordinate, five ordered Priority Callsigns, inline live status, all source selectors, freshness policy, position validation, live center status, and daily downloadable resolution history.
- Added Copy and card-width map controls for confirmed fallback selection and view-only resolved-center display.
- Added migration-compatible Priority Chain state, cross-process locking, source-aware center resolution, invalid/jump validation, and daily transition history.
- Switches downward immediately when the active callsign becomes ineligible and requires three consecutive valid PLI updates before switching upward.
- Added a narrowly scoped Direct Feed PLI intake path for configured Priority Callsigns while keeping general inbound CoT disabled and command-free.
- Preserved TAK Server/OpenTAKServer connection and publication capabilities, Direct Feed output, Replay, basemaps, External Sources, and the validated i185/i184 behavior.

# i185

- Replaces Replay index generation cleanup with a transactionally staged repair that keeps the previous index intact until every physical chunk path is represented.
- Adds a cross-process exclusive rebuild lock so setup-web, Direct Feed, API, startup validation, and operator actions cannot run competing Replay index rebuilds.
- A second rebuild request is not queued and returns `Rebuild already in progress.`
- Adds live Replay index progress, path-coverage validation, and automatic repair of incomplete indexes while recording continues.
- Adds a **Rebuild Index** Web GUI action immediately to the left of **Merge Selected**, including confirmation, disabled-in-progress behavior, and completion/error status.
- Preserves normal incremental index updates and continues preserving the existing index during package upgrades.

# i184

- Fills every NIFC Polygon/MultiPolygon interior ring before Gateway Data, TAK Map, or Direct Feed publication.
- Measures disconnected NIFC components geodesically after repair/dissolve and filters components smaller than 10 acres.
- Omits incidents that have no component remaining after the 10-acre filter.
- Suppresses duplicate labels across same normalized fire names and assigns the sole label to the incident containing the largest remaining polygon.
- Adds diagnostics and regression coverage for hole removal, minimum-area filtering, omitted incidents, same-name label grouping, and duplicate-label suppression.
- Preserves the persistent Replay period index during upgrades; clean installations initialize an empty index and recovery rebuilds remain startup-only.

# i183

- Fixed the NWS `candidate` NameError in the successful polygon publication path and added end-to-end regression coverage.
- Replaced one-connection-per-CoT Direct Feed publication with persistent newline-framed publisher connections.
- Added bounded queued local ingest with ordered batch processing, concurrent connection handling, backpressure diagnostics, and debounced status writes.
- Replaced NIFC hole triangulation with a bounded outer-shell ATAK transport fallback while preserving exact holes in Gateway Data.
- Added strict NIFC component and vertex budgets that abort safely and retain last-known-good objects before any partial flood.
- Added detailed NIFC progress phases and publication counters.
- Added worker deadlines, termination/reaping, and next-cycle scheduling from completion time.
- Added WFIGS 429 Retry-After handling and exponential jittered retry backoff.
- Added persistent-ingest stress tests, transport-budget tests, 429 tests, and release-contract coverage.

# i182

- Replaced the single serial external-source execution loop with a responsive coordinator and isolated no-overlap process worker for USGS, NWS, NIFC, NASA FIRMS, AIS, and NHC.
- Preserves each source's last completed status while refresh work is active and reports queue, fetch, processing, publication, and total-cycle timing separately.
- Added interprocess locking and merge-on-commit behavior for the shared UID registry and Gateway Data snapshot.
- Added WFIGS response validation, bounded retries, transfer-limit rejection, count verification, three independent empty-response confirmations, and consecutive-cycle empty protection.
- Added NIFC last-known-good retention after fetch-validation failure or partial publication. Registry cleanup and Gateway Data replacement occur only after a complete successful cycle.
- Added bounded NIFC child-polygon send retries; failed cleanup UIDs remain registered for retry instead of disappearing from lifecycle state.
- Rebuilt NIFC grouping around repaired complete Polygon/MultiPolygon geometry with interior-ring preservation, range-based feature selection without geometry clipping, authoritative incident identity, cautious fallback matching, and dissolve of overlapping/touching/contained/duplicate geometry.
- Gateway Data now accepts strict MultiPolygon geometry and publishes one logical object and one label per NIFC incident. ATAK/Direct Feed uses deterministic shared-identity, hole-free child polygons without duplicate labels.
- Applies the NIFC maximum to incidents and adds detailed incident/source-part/component/label diagnostics.
- Updated setup UI, operator documentation, tests, version markers, and release manifest for i182.

# i181

- Enforces the Direct Feed inbound-CoT disable switch before any XML parsing or inbound processing.
- Removes text-channel command execution from Direct Feed and Meshtastic, along with the command registry and command-reference surfaces.
- Restores the Meshtastic serial/TCP MeshChat bridge as a command-free two-way ATAK text relay with durable spooling, channel/node filtering, reconnect behavior, and status reporting.
- Adds a dedicated pinned Meshtastic Python virtual environment to installation.
- Adds an absolute one-hour authenticated Web GUI session lifetime.
- Applies consistent systemd sandboxing and filesystem protections to all applicable services.
- Groups NIFC perimeters by authoritative incident identity, dissolves overlapping/touching/contained same-fire geometry, and suppresses duplicate labels for components within 300 meters without filling the space between separate polygons.
- Removes test caches, retired command artifacts, and stale manifest/version references.

# i180

- Adds fixed upright AIS vessel icon metadata and lightweight native PNG assets.
- Uses a light-green badge for standard vessels and a purple badge for law-enforcement vessels.
- Preserves course information in metadata and remarks while leaving the CoT track course empty so clients do not rotate the icon.
- Adds compact per-source full-cycle timing notes and persists total fetch-plus-prepare duration fields.
- Adds focused AIS icon, asset-size, timing-state, and release-contract tests.

# i179

- Adds a persisted NWS **Polygon Extent** selector with `Clip to Range - Recommended` and `Full Original Shape` options.
- Keeps configured-range alert selection in both modes; Full Original Shape removes only the range-circle clipping step.
- Places Polygon Extent on a compact second row beneath Range Radius, Minimum Severity, Max Alerts, and Raster Cell Size.
- Changes the Raster Cell Size helper text to `Smaller cells can require a lot of CPU/RAM.`
- Auto-applies polygon-extent changes through an NWS-only rebuild request without restarting unrelated external-source adapters.
- Adds a 12,000,000-fine-cell full-shape pre-allocation safety limit with validated vector fallback for oversized clusters.
- Records extent mode, safety limit, fallback details, and dynamic range/full-shape pipeline status in runtime diagnostics and object metadata.
- Makes the last-known-good NWS cache extent-mode specific and advances it to `nws-coverage-v12`.
- Adds focused UI, persistence, range/full-extent, cache-compatibility, and safety-fallback tests.

# i178

- Replaces the NWS raster fabric row-run rectangle polygonizer with continuous marching-squares contour extraction.
- Preserves Gaussian boundary rounding and non-axis-aligned boundaries at all cell-size presets, including 500 m / sigma 1.5.
- Partitions each land/marine domain exclusively so adjacent display classes share one boundary and remain within the existing one-square-meter overlap tolerance.
- Applies the exact vector range-plus-halo mask after contour extraction, eliminating raster-mask stair steps along the outer processing boundary.
- Adds vectorization-mode and contour diagnostics and advances the cache schema to `nws-coverage-v11`.
- Adds diagonal and curved-boundary regression coverage for every raster-cell preset.

# i177

- Changes the default NWS raster output from 125 m to 300 m, using a 600 m base grid, 2x supersampling, and sigma 1.25 while preserving an approximately 750 m physical smoothing sigma.
- Adds validated 125/200/250/300/500 m presets and automatically derives compatible raster parameters for each selection.
- Places Raster Cell Size to the right of Max Alerts in a four-column equal-width NWS settings row with responsive two-column and one-column layouts.
- Auto-applies the cell-size dropdown and writes an NWS-only rebuild request instead of restarting unrelated source adapters.
- Reports active cell size, profile label, physical sigma, relative workload, and cell size in NWS build/publish status.
- Rejects last-known-good geometry generated with a different cell-size profile and advances the NWS cache schema to `nws-coverage-v10`.
- Preserves i176 range clipping, circular masking, absorbed-source metadata retention, exclusive-owner-grid validation, and lightweight-source-first startup ordering.

# i176

- Clips selected NWS polygons to the configured EUD range plus a 3 km Gaussian halo before partitioning, clustering, and rasterization.
- Applies an exact circular processing mask and reports allocated, masked, occupied, original-area, clipped-area, and percentage-reduction diagnostics.
- Vectorizes 4x bilinear supersampling and restricts fine-grid hole traversal to active mask cells, removing the main single-core Python bottlenecks.
- Preserves full alert/zone/provenance metadata after clipping and deterministically reassigns metadata for small source partitions absorbed by smoothing.
- Accepts valid shared raster output through exclusive-owner-grid invariants while keeping private GEOS coverage results as diagnostics and preserving strict CoT-ring validation.
- Runs USGS, NIFC, FIRMS, AIS, and NHC before the long NWS startup build and records per-source fetch reason/start/completion timestamps.
- Keeps the approved 500 m, sigma 1.5, 4x, 125 m display profile with strict land/marine separation.
- Publishes `TAKGATE-NWS-V45-POLY-*`, retires V39-V44 objects, and advances the NWS cache schema to `nws-coverage-v9`.
- Adds focused range-clipping, circular-mask, cell-reduction, absorbed-metadata, startup-order, and release-contract tests.

# i175

- Projects each live WGS84 NWS spatial cluster into a local meter coordinate system before applying the shared Gaussian raster fabric.
- Preserves the approved 500 m, sigma 1.5, 4x, 125 m smoothing profile and transforms results back to WGS84 for validation and CoT publication.
- Preserves source alert/zone/timing/provenance metadata through both transforms.
- Keeps cleaner-collapse bypass, spatial clustering, cluster-local fallback, strict land/marine separation, zero same-domain overlap, and one-owner output cells.
- Publishes `TAKGATE-NWS-V44-POLY-*`, retires V39-V43 objects, and advances the NWS cache schema to `nws-coverage-v8`.
- Adds realistic WGS84 end-to-end regression coverage.

# i174

- Decouples final NWS raster publication from one-to-one `CoverageCleaner` survival, fixing the confirmed terrestrial membership-collapse fallback in i173.
- Retains validated membership partitions as authoritative raster/provenance input and records cleaner collapse as a nonfatal diagnostic.
- Adds spatially clustered raster processing with a Gaussian halo so distant alerts and disconnected multipolygon parts do not allocate one national grid.
- Restricts any exceptional raster fallback to the affected cluster and preserves successful fabric output elsewhere.
- Preserves specific fallback-stage status instead of overwriting it with `validated-source-geometry`.
- Keeps the approved 500 m, sigma 1.5, 4x, 125 m smoothing profile and strict land/marine separation.
- Publishes NWS objects under `TAKGATE-NWS-V43-POLY-*`, retires V39-V42 objects, and advances the last-known-good cache to `nws-coverage-v7`.
- Adds focused end-to-end tests for cleaner collapse, regional clustering, disconnected multipolygons, source metadata retention, and V43 lifecycle behavior.

# i173

- Replaces the final NWS vector display dissolve with a shared Gaussian raster classification fabric.
- Uses the approved strong smoothing profile: 500 m base grid, sigma 1.5, 4x supersampling, and 125 m output cells.
- Merges connected same-severity/style land polygons across differing hazard names while preserving every contributing alert and zone in metadata and popup notes.
- Closes one-cell seams, fills bounded enclosed gaps, and vectorizes one-owner cells so adjacent same-domain products have exact shared boundaries with no gaps or overlaps.
- Keeps terrestrial and marine coverage mutually exclusive throughout smoothing and vectorization.
- Adds NumPy installation/fallback handling, fine-grid memory limits, unassigned-cell checks, source-retention checks, geometry validity checks, and same-domain overlap checks.
- Publishes NWS display objects under `TAKGATE-NWS-V42-POLY-*`, retires V39/V40/V41 objects automatically, and advances the last-known-good cache to `nws-coverage-v6`.
- Adds focused regression coverage for combined Heat Advisory + Wind Advisory display, severity boundary ownership, land/marine separation, metadata retention, and V42 CoT fields.

# i172

- Dissolves connected NWS polygons with the same normalized hazard/event, CAP severity, and coverage domain before alert-membership partitioning.
- Treats alert IDs and affected-zone IDs as retained provenance rather than visual merge barriers.
- Removes internal seams across adjacent same-hazard zones, keeps disconnected components separate, and preserves strict marine/terrestrial isolation.
- Retains i171 bounded near-boundary tolerance and i170 80%-of-smaller-polygon cross-hazard full-union behavior.
- Adds focused regression coverage for multi-alert terrestrial Heat Advisory and marine Gale Warning dissolves, disconnected components, severity isolation, domain isolation, and post-dissolve cross-hazard membership partitioning.
- Advances the NWS last-known-good cache schema to `nws-coverage-v5`.

# i171

- Adds bounded tolerant common-boundary merging for NWS polygons with the same hazard, severity, and coverage domain.
- Treats long near-coincident edges within 100 meters as one shared boundary only when at least 500 meters of edge aligns symmetrically.
- Closes the qualifying tiny seam, preserves the full union of all source polygons, and removes the internal line from the published component.
- Keeps marine and terrestrial coverage strictly separate, leaves true gaps and disconnected components unchanged, and retains the i170 80% cross-hazard overlap rule.
- Advances the NWS last-known-good cache schema to `nws-coverage-v4`.

# i170

- Adds domain-safe NWS display consolidation: same hazard/severity polygons merge when touching or overlapping, while different hazards merge only at 80% or greater overlap of the smaller polygon.
- Uses the full union for overlap merges, applies the most severe hazard color, and emits deterministic severity-first combined labels.
- Keeps all marine and terrestrial coverage separate and preserves contributing alert IDs, zone IDs, provenance, and timing.
- Reduces NWS styling to a 2 px stroke, 0.8 stroke opacity in TAK Map, and 0.05 fill opacity.
- Advances the NWS coverage cache schema to `nws-coverage-v3`.
- Adds focused regression tests for same-hazard merges, 80% overlap behavior, dominant styling, stable labels, and land/marine separation.

# i169

- Separates NWS marine/offshore forecast zones from terrestrial and coastal-land zones before CoverageCleaner, overlap reconciliation, or union. Shoreline contact can no longer create one mixed ocean/land coverage object.
- Replaces connected-component-wide alert ownership with an exact geographic membership overlay. Each final polygon carries only the active NWS products whose source geometry covers that polygon.
- Combines duplicate products on the same exact NWS zone, partitions partial overlaps into the correct product combinations, and merges adjacent output only when both coverage domain and exact alert membership are identical.
- Generates event text, rank, color, provenance, member IDs, and label anchors from each output part's actual products, preventing Beach Hazards labels inland and keeping Gale/Small Craft products on marine geometry.
- Publishes corrected NWS objects under `TAKGATE-NWS-V41-POLY-*`, automatically retires V39/V40 objects, and writes durable pre-V41 Gateway Data tombstones during installation.
- Advances the NWS last-known-good cache to `nws-coverage-v2` and refuses incompatible i165-i168 cache content that may contain flattened component membership.
- Adds regression coverage for shoreline-touching land/marine zones, exact-zone multi-product combinations, partial-overlap membership partitioning, same-membership union, V41 lifecycle, and all existing private GEOS safeguards.
- Preserves the configured NWS range policy, private GEOS 3.14.1 WKB isolation, strict GeoJSON validation, full-snapshot tombstones, and all non-NWS Gateway behavior.

# i168

- Fixes stale malformed Gateway Data objects surviving a full TAK Map refresh: full snapshots now include retained deletion tombstones for non-active UIDs, deduplicated and sorted, instead of returning an empty `deleted_uids` list.
- Sanitizes preserved Gateway Data during installation and flushes invalid-object tombstones before services restart.
- Publishes NWS polygons under the new stable V40 generation and automatically retires V39 objects discovered in the UID registry or persisted snapshot.
- Explicitly retires the two confirmed malformed V39 UIDs that caused Leaflet `Invalid LatLng object: (., .)` and aborted rendering of later Gateway Data objects.
- Adds status fields for NWS UID generation and V39 cleanup results.
- Preserves i167 private GEOS 3.14.1 CoverageCleaner/validator/simplifier integration, strict WKB isolation, canonical coverage invariants, and all non-NWS functionality.

# i167

- Separates private coverage-runtime reporting from system Shapely reporting: `coverage_geos_version` now reports private GEOS 3.14.1 and `shapely_geos_version` reports the system GEOS used by Shapely.
- Probes private CoverageCleaner, validator, and simplifier support directly from the loaded GEOS 3.14.1 C library and adds `GEOSCoverageIsValid_r` output validation.
- Retains WKB as the only interchange boundary between system and private GEOS runtimes and destroys all private objects with the allocating private context.
- Replaces build-specific NWS last-known-good cache names with `nws-coverage-last-good.json`; upgrades migrate compatible i165/i166 cache content automatically.
- Stops the external-source worker during module/cache replacement, removes stale prior-build status, and emits current private-GEOS capability status before the first potentially long NWS cycle completes.
- Preserves i166 strict geometry publication safeguards, canonical NWS coverage behavior, and all existing non-NWS functionality.

# i166

- Adds a pinned private GEOS 3.14.1 runtime for the NWS external source and calls `GEOSCoverageCleanWithParams_r` through an isolated WKB/C API bridge.
- Makes CoverageCleaner installation verifiable: the installer checks the official source checksum, builds outside the system library path, and runs a real overlap-priority plus coverage-simplification self-test before accepting the runtime.
- Sorts NWS coverage members by CAP severity, event rank, urgency, certainty, event, and alert ID, then uses `GEOS_MERGE_MIN_INDEX` so higher-priority hazards own overlap.
- Removes the coarse adaptive raster fallback introduced in i165; failed cleaning retains valid last-known-good or validated source geometry rather than reshaping coverage at kilometer resolution.
- Enforces exact Polygon dimensionality and ring validity before CoT and Gateway Data publication, decomposes polygonal multipart/hole output deterministically, and rejects malformed output.
- Repairs malformed persisted Gateway Data objects at runtime and records individual delete revisions so TAK Map no longer receives structurally invalid polygon rings.
- Keeps the CoverageCleaner path and canonical-zone reconstruction strictly scoped to NWS. Non-NWS source geometry behavior is unchanged.
- Preserves i161 AIS diagnostics/backoff, i160 Replay indexing/NHC lifecycle, direct/composite basemaps, and TAK Map enrollment.

# i165

- Replaces the i162-i164 custom NWS seam-repair stack with an NWS-only hybrid canonical-coverage pipeline.
- Classifies alert geometry by provenance. County/zone-based alerts are rebuilt from the authoritative NWS `affectedZones` fabric even when generalized direct geometry is also present; genuine storm/freeform warning polygons retain their direct CAP geometry.
- Preserves the 80% same-area overlap merge, then unions connected same-CAP-severity hazards and gives disputed area to the deterministic higher-priority hazard.
- Detects and uses GEOS/Shapely coverage cleaning when the installed binding exposes it, with safe fallback when unavailable.
- Applies coverage-aware simplification to shared seams as one coverage, using a larger internal-edge tolerance and a smaller true-exterior tolerance.
- Adds an adaptive raster ownership fallback for vector sets that still fail coverage validation or contain enclosed unexplained gaps. Each raster cell has one owner, enclosed cells are assigned to the highest-priority adjacent hazard, and the result is vectorized and coverage-simplified once.
- Preserves single-ring CoT compatibility through deterministic hole-safe decomposition and validates final serialized rings for overlap, crossings, invalid geometry, and unexplained internal gaps before publishing.
- Retains the last-known-good NWS set and suppresses UID cleanup when a new coverage set fails validation.
- Removes obsolete NWS pairwise snapping, broad custom gap-closing, custom planar polygonization/face ownership, tiny-face workaround layers, and diagnostics used only by the discarded i162-i164 algorithms.
- Keeps all hybrid coverage logic strictly scoped to NWS. NIFC, NHC, USGS, FIRMS, AIS, Replay, TAK Map objects, and all other sources are unchanged.

# i164

- Keeps the NWS planar atomic faces authoritative through final CoT ring serialization; original independently sampled source boundaries are never reintroduced after ownership.
- Classifies every polygonized face as hazard-owned or true exterior. Enclosed/interstitial faces are assigned deterministically, while tiny sliver faces are absorbed into a neighboring owner or explicitly removed before dissolve.
- Preserves polygon interior holes by decomposing hole-bearing NWS owner geometry into deterministic hole-free simple polygon parts instead of dropping interior rings and refilling territory owned by another alert.
- Disables independent per-polygon vertex downsampling for validated planar NWS rings, preventing final CoT serialization from moving shared seam vertices differently on each adjacent polygon.
- Adds final metric and serialized-ring invariants for pairwise overlap area, crossing boundaries, invalid geometry, interstitial unowned faces, hole decomposition, and near-but-mismatched shared-edge length.
- Blocks a failed reconciled NWS set from publishing or deleting current UIDs. A persisted last-known-good NWS topology set is reused when valid; otherwise existing NWS objects and registry state are retained.
- Keeps the entire planar overlay, face ownership, hole decomposition, invariant validation, and fallback cache strictly scoped to the NWS external source. All non-NWS geometry paths remain unchanged.
- Preserves i163 NWS planar ownership, i162 same-severity/gap reconciliation, i161 AIS diagnostics and 80% overlap clustering, and i160 Replay/NHC lifecycle behavior.

# i163

- Replaces pairwise NWS seam snapping as the final authority with an NWS-only planar-overlay ownership model.
- Quantizes active NWS working geometry to one deterministic 5-meter metric grid, nodes all intersections, polygonizes the combined boundary linework into atomic faces, and assigns every covered face to exactly one hazard/cluster.
- Dissolves owned faces into final canonical polygons so neighboring NWS polygons share exact coordinate-identical seams with no crossing, doubled, or independently sampled borders.
- Preserves CAP-severity priority, same-severity connected-group union, 80% same-area clustering, interstitial-gap healing, combined alert provenance, highest-severity coloring, and automatic retirement of superseded UIDs.
- Keeps fully covered lower-priority alerts in the dominant polygon’s details and records planar-face/grid/scope diagnostics in NWS status and CoT metadata.
- Restricts all planar polygonization, face ownership, overlap reconciliation, gap healing, and seam rebuilding to the NWS external source; all non-NWS source geometry remains unchanged.
- Preserves i161 AIS diagnostics/backoff, i160 Replay indexing/NHC lifecycle, direct composite basemaps, and TAK Map enrollment.

# i162

- Adds deterministic NWS topology reconciliation after the existing 80% same-area overlap clustering.
- Snaps near-coincident borders to one shared seam, assigning close-border disputed area to the higher-priority hazard.
- Clips lower-severity overlap against the occupied higher-severity union so visible polygon interiors never overlap and crossing borders become exact shared boundaries.
- Detects qualifying interstitial gap faces by neighboring-boundary contact and topology rather than a fixed 0.25-mile limit, allowing large bounded wedges to be healed without broadly buffering unrelated open areas.
- Merges connected same-CAP-severity hazards into one canonical polygon when they overlap, share a meaningful edge, or surround a qualifying gap; combines alert details and removes internal borders.
- Preserves point-only separation, filters tiny geometry fragments, records topology provenance in CoT/status output, and keeps the existing external UID registry responsible for retiring superseded polygons.
- Preserves i161 AIS diagnostics/backoff and NWS 80% overlap behavior, i160 Replay indexing/NHC lifecycle, and all existing basemap/enrollment behavior.

# i161

- Adds a dedicated AIS connection-status panel below Area / Limits while retaining the concise `ERROR` header badge.
- Classifies AISStream HTTP 503 and no-handshake-response failures, records last success/attempt/next retry, and uses persisted exponential retry backoff with jitter.
- Reports whether cached vessel data remains within its configured stale window without logging or displaying the AISStream API key.
- Adds 80% same-area-coverage NWS polygon clustering across matching or different hazards.
- Publishes the geometric union, combines distinct labels/headlines/descriptions/instructions/source IDs, and suppresses the overlapping originals.
- Styles merged NWS polygons using the highest-severity active member with deterministic tie-breaking.
- Uses stable cluster membership identities and external-source lifecycle cleanup so changed or expired clusters retire superseded shapes.
- Preserves the i160 Replay period index, NHC advisory lifecycle, direct basemap delivery, and TAK Map enrollment behavior.

# i160

- Adds a persistent, schema-versioned SQLite Replay period index and builds it automatically from preserved recordings during install/startup.
- Updates Replay chunk metadata incrementally as events are recorded and synchronizes retention, period deletion, and storage clearing with the index.
- Makes `/api/replay/v1/periods` read only the persistent index; normal requests no longer scan compressed chunks or enumerate the recording archive.
- Adds automatic startup validation, stale-entry cleanup, unindexed-chunk discovery, locking, and controlled rebuild recovery without extending Replay proxy timeouts.
- Gives NOAA NHC centers, forecast points, arrival bands, contours, and wind-radius products stable semantic UIDs based on storm identity and forecast-hour role.
- Rebuilds each updated storm advisory as one coordinated rounded geometry set, validates ring closure, forecast order, seams, overlap, and self-intersection repairs before publishing.
- Retires child polygons no longer present in the latest advisory and performs automatic cleanup of prior advisory/geometry-dependent NHC UID patterns.
- Keeps NHC source counts based on active storms rather than polygon component count.
- Adds focused Replay-index and NHC advisory-lifecycle regression tests while preserving i159 basemap/enrollment behavior.
- Suppresses expected browser/tile client disconnect `BrokenPipeError` response-write noise without changing tile delivery.

# i159

- Splits TAK Map composite delivery into a browser-direct Esri base layer and a transparent TAK Gateway dynamic overlay layer, avoiding server-side base-image compositing for TAK Map.
- Adds dedicated transparent overlay endpoints for NOAA Radar, RainViewer, NASA IMERG, GOES-18, and GOES-19 while preserving all existing ATAK-compatible server-composited tile URLs.
- Standardizes dynamic overlay generation/freshness at 10 minutes and keeps Esri base tiles on the compatibility path cached for 30 days.
- Adds pooled persistent upstream HTTP, adaptive 12–16 download workers, 2–4 process render workers, parallel base/overlay fetches, per-tile single-flight locking, atomic writes, bounded neighbor prefetch, and pressure-aware prefetch suppression.
- Adds final overlay and ATAK composite caches keyed by source generation, retains prior completed generations during refresh, and prunes old generations.
- Replaces GOES per-output-pixel Python reprojection with process-worker coarse-mesh reprojection and cached final Web Mercator tiles.
- Adds HTTP/2 to the Gateway HTTPS listener, ETag/304 support, browser cache headers, and tile cache/render/upstream/generation diagnostics.
- Fixes Configure TAK Map Enrollment browser interruptions by validating and saving first, returning the redirect, then scheduling a delayed graceful nginx reload only when configuration or certificates changed.
- Preserves protected Replay/Gateway Data mTLS, durable TAK Map enrollment migration, and all Android Controller recording/playback endpoints.
- Adds i159 cache concurrency, stale-generation switching, GOES render, catalog metadata, HTTP/2, enrollment reload, and Controller compatibility regression tests.

# i158

- Renames **Configure Replay Enrollment** to **Configure TAK Map Enrollment** and broadens it into one automated TAK Map-to-Gateway setup workflow.
- Creates a durable `tak-map-service` identity for Replay, Gateway Data, and future protected TAK Map services.
- Migrates an existing valid same-label Replay enrollment in place, preserving its certificate, private key, fingerprint, CA trust, and server identity; a new certificate is generated only when the old enrollment cannot be reused.
- Installs the service credential, Gateway CA, endpoint manifest, and compatibility aliases on the TAK Map server over SSH, then validates protected Replay and Gateway Data access.
- Adds a restricted HTTPS browser path for `/tiles/`, `/basemaps/xml/`, `/basemaps/catalog`, and `/basemaps/catalog.json`; these basemap resources use the Gateway server certificate and do not require a browser client certificate.
- Keeps every other secure Web GUI/API path behind client-certificate authentication.
- Extends the public basemap catalog to all ten Gateway Street/Imagery composite definitions and emits direct HTTPS XML/tile URLs.
- Preserves Android TAK Gateway Controller API authentication and all existing recording and playback endpoints unchanged.
- Adds enrollment migration, direct-basemap security, catalog, and Controller API regression coverage.

# i157

- Adds authoritative NOAA NHC forecast lead-hour metadata (`forecast_hour` and `forecast_label`) to Gateway Data forecast-point objects.
- Adds logical source counts to Gateway Data source metadata; NOAA NHC now reports the number of distinct active storms separately from geometry-component count.
- Advertises logical source counts and NHC forecast-hour metadata through the Gateway Data capabilities endpoint.
- Preserves the existing read-only Replay-enrolled TAK Map mTLS authorization, normalized geometry, incremental revisions, and stale handling.

## v1.1.0 - i155

- Starting or stopping Replay recording from the ATAK Controller no longer restarts Direct Feed, so connected ATAK clients remain online.
- The Replay card now synchronizes its visible Recording On/Off toggle with controller-driven changes during normal status polling; no page refresh is required.
- Improved Replay prebuffering with a larger bounded event queue and a speed-aware initial buffer target.
- Replay now reports actual unplayed time buffered ahead plus the number of ready events, instead of presenting loaded chunk count as the buffered amount.
- Preserved the existing replay controls, controller API synchronization, composite basemaps, and all i153 behavior.

## v1.1.0 - i153

- Removes the long technical delivery and layout paragraph from the TAK Basemaps card, while retaining the concise explanation that each grouped ESRI weather selection pushes one Street and one Imagery basemap.
- Preserves all i152 grouped NOAA, RainViewer, NASA IMERG, GOES-18, and GOES-19 basemap options and behavior.

## v1.1.0 - i152

- Redesigns the TAK Basemaps card around source-level weather checkboxes. Each ESRI weather source pushes two ATAK basemaps: Street and Imagery.
- Adds grouped entries for ESRI + NOAA Radar, ESRI + RainViewer, ESRI + NASA IMERG, ESRI + GOES-18 Pacific, and ESRI + GOES-19 Atlantic.
- Separates the prior combined NOAA/RainViewer composites so each source can be selected and pushed independently. Existing NOAA tile paths remain available for previously distributed XML files.
- Adds NASA IMERG Early Run precipitation through NASA Earthdata's live ArcGIS ImageServer discovery, providing global satellite-estimated precipitation coverage.
- Adds GOES-18 GOES-West and GOES-19 GOES-East full-disk GeoColor composites, projected into ATAK Web Mercator tiles and blended over ESRI Street or Imagery.
- Changes the checkbox area to a responsive two-column CSS grid filled row-first; it collapses to one column on narrow screens and includes future built-ins and user-added entries in the same ordering.
- Preserves the approved i150 NHC palette and all i151 runtime behavior.

## v1.1.0 - i151

- Expands the existing `TG-ESRI-Img+Radar` and `TG-ESRI-Strt+Radar` composite basemaps with international radar coverage from RainViewer.
- Preserves the existing hosted XML names, URLs, ports, zoom declarations, and tile endpoints, so previously distributed EUD basemap XML files do not need to be redistributed.
- Draws RainViewer global radar beneath the existing NOAA radar layer; NOAA remains visually preferred wherever its U.S. radar service returns pixels.
- Uses the latest RainViewer past-radar frame, a five-minute manifest/tile cache, and z7 512-pixel source tiles with server-side overzoom cropping for ATAK requests above RainViewer's native personal-use zoom limit.
- Keeps independent graceful fallback: RainViewer failure still permits NOAA radar, NOAA failure still permits global radar, and failure of both returns the plain Esri base tile.
- Notes that RainViewer's public service is intended for personal/educational use and can change availability; operators are responsible for confirming suitability for their deployment.

# TAK Gateway v1.1.0 i150

- Fixes the active rounded NHC arrival-band renderer so it uses the approved palette instead of its old hardcoded purple/green colors.
- Applies the palette in core-to-outer order: dark red, red, red-orange, orange, yellow, light blue, medium blue, and dark blue.
- Preserves the i148/i149 rounded circular-buffer geometry, 80% transparent fills, curved timing contours, existing storm-center point, canonical UIDs, Direct Feed socket protection, and 10-second heartbeat.
- Does not add a storm-center icon or iconset.

# TAK Gateway v1.1.0 i149

- Keeps the i148 rounded circular-buffer NHC arrival-time geometry and 80% transparent fills unchanged.
- Replaces the purple innermost arrival band with dark red.
- Replaces the three green-family outer bands with dark, medium, and light blue shades.
- Preserves the yellow, orange, red-orange, and red intermediate bands, curved timing contours, official forecast placement, Direct Feed socket protection, and 10-second heartbeat.
- Retains the existing canonical NHC arrival-band and contour UIDs so the palette updates existing objects instead of creating overlapping duplicates.

# TAK Gateway v1.1.0 i148

- Replaces the i147 straight-edged NHC arrival cells with smooth circular-buffer bands built from official NHC forecast positions and 34-kt wind radii.
- Uses overlapping sampled circles and cumulative geometry differences to create rounded ends and curved sides instead of trapezoids or rectangular cells.
- Keeps the approved purple, red, orange, yellow, yellow-green, and green progression with 80% transparent fills and visible outlines.
- Curves each +12h through +120h transverse timing contour to better resemble the NHC arrival-time presentation.
- Corrects local tangent-plane Shapely coordinate extraction so rounded NHC geometry remains geographically aligned with the official forecast points.
- Uses the rounded renderer consistently when official forecast points are available, including Simulation Mode.
- Preserves canonical arrival-band and contour UIDs so existing i147 objects are updated in place rather than overlapping until stale.
- Preserves i145 Direct Feed socket-retirement protection and the 10-second heartbeat.

# TAK Gateway v1.1.0 i147

- Fixes the live NHC arrival-time display when the official earliest-reasonable-arrival KMZ contains no usable vector polygons (for example, image-overlay-only products).
- Fetches official NHC forecast-track points and forecast 34-kt wind-radii geometry as internal inputs even when the visible Forecast Points and Wind Radii toggles are off.
- Builds a fallback arrival-time swath from official NHC forecast positions and official 34-kt radii, without publishing the old track line, trapezoid, or future-point wind-radius shapes.
- Publishes non-overlapping purple/red/orange/yellow/green time bands with 80% transparent fills and transverse time-contour lines.
- Keeps the official vector arrival-time product preferred whenever usable Polygon/LineString geometry is present.
- Updates Simulation Mode to exercise the same arrival-swath fallback and publish a center, colored bands, and time contours instead of only one point.
- Replaces the misleading “no products matched basin/range” status with a specific no-publishable-arrival-geometry status.
- Uses canonical v148 arrival-band and contour UIDs while preserving i145 Direct Feed socket-retirement protection and the 10-second heartbeat.

# TAK Gateway v1.1.0 i146

- Replaces the custom NHC trapezoid and legacy wind-radius display with the official NHC Earliest Reasonable Arrival of Tropical-Storm-Force Winds GIS product.
- Publishes nested arrival-time swath polygons using the source KML colors with 80% transparency and visible outlines.
- Publishes official arrival-time contour lines and labels from the same NHC product.
- Keeps forecast track lines suppressed and does not publish future wind-radius polygons around forecast points.
- Uses canonical v146 arrival-band and contour UIDs so prior geometry expires without overlapping the new product.
- Preserves i145 Direct Feed socket-retirement protection and 10-second heartbeat behavior.


- Hardens Direct Feed client socket ownership to prevent duplicate close/disconnect races and `Errno 9: Bad file descriptor` during concurrent heartbeat/broadcast activity.
- Heartbeat and broadcast senders now verify that a client is still registered before writing, retire failed sockets atomically, and leave final close ownership to the client handler thread.
- Keeps NHC trapezoid and wind-radius shapes outline-only with fully transparent fills for maximum basemap visibility.
- Shows only the current/initial NHC wind-radius geometry; forecast-radius polygons around future forecast points are suppressed.
- Sizes the trapezoid rear edge from the innermost available current wind band (64, then 50, then 34 kt), preventing tropical-storm trapezoids from collapsing into a narrow wedge.
- Preserves the true four-sided trapezoid, official forecast points, and 24/48/72-hour timing crossbars.

# TAK Gateway v1.1.0 i144

- Corrects live NHC geometry placement by enforcing strict product-family isolation. Track points, cone polygons, and wind-radius polygons can no longer be mixed.
- Limits forecast points to one official point per supported NHC lead hour (0/12/24/36/48/60/72/96/120).
- Selects the official cone ring geographically tied to the advisory track and rejects unrelated support/global polygons.
- Measures the four-sided trapezoid front width locally at the selected forecast horizon instead of using distant vertices elsewhere in the cone.
- Preserves the true four-sided trapezoid, 24/48/72-hour crossbars, Tactical Minimal wind styling, and replay transition status.

## i143 — Live NHC GIS polygon correction

- Correctly classifies NHC initial/forecast wind-radius products before generic forecast-track matching.
- Parses official cone LineString or Polygon geometry and builds the approved true four-sided wide-front trapezoid.
- Recovers storm-center coordinates from the earliest official forecast point when CurrentStorms.json omits them.
- Publishes one current/earliest official polygon for each available 34/50/64-knot wind band.
- Deduplicates forecast points across overlapping NHC ZIP/KMZ products.
- Reports actual center, forecast-point, trapezoid, and wind-radius counts.
- Preserves i142 replay Back 30 seconds / Seek processing presentation and all prior v1.1.0 behavior.

# TAK Gateway v1.1.0 - i142

## i142 Replay transition status and NHC Tactical Minimal forecast geometry

- Replay Back 30 seconds now remains visibly in active playback mode while repositioning and displays exactly `Moving back 30 seconds…`.
- Replay Seek now preserves the last known timeline/progress while displaying `Seeking…`; neither action temporarily presents a stopped/empty playback state.
- Added explicit pending-control state fields that clear automatically when playback returns to Playing or Paused.
- Reworked NHC wind-radius polygons to the approved Tactical Minimal outline-first style for 39 mph, 58 mph, and 74 mph thresholds.
- Replaced the displayed NHC cone polygon with one true four-sided trapezoid derived from official NHC forecast-track points and official cone geometry.
- The trapezoid rear width follows the current official 64-kt wind field when available; the far edge uses the official cone width at the selected forecast horizon and is intentionally broader to communicate possible future movement.
- Added separate labeled 24h, 48h, and 72h timing crossbars when those official forecast leads are available.
- The CoT remarks explicitly identify the trapezoid as a TAK Gateway simplified forecast movement area based on official NHC data, not the official NHC cone geometry.

# TAK Gateway v1.1.0 - i141

## i141 Controller recordings list performance and disconnect handling

- Added a lightweight cached recordings-list path for the authenticated ATAK Controller API.
- The Controller recordings dropdown no longer decompresses and scans every replay chunk merely to list recording names, times, durations, and sizes.
- Cache validity follows replay chunk-directory, recording-session, and replay-period metadata changes.
- Recording start and stop actions invalidate the Controller recordings cache immediately.
- Client disconnects while an API response is being written no longer trigger a second failed HTTP 500 response or duplicate BrokenPipe traceback.
- Preserved the full Replay API period scan behavior for clients that require event and source totals.

# TAK Gateway v1.1.0 - i140

## i140 authenticated Controller API

- Added HTTPS Controller API v1 for ATAK recording and replay control.
- Added dedicated `replay-control` client certificates with create/list/revoke commands.
- Controller certificates can also read Replay API v1; existing `replay-read` certificates remain unable to issue control actions.
- Added health, status, recordings, recording start/stop, and replay start/pause/resume/back/stop endpoints.
- Controller API remains blocked on direct HTTP port 8090 and is available only through the client-certificate nginx frontend on 9443.

## i139 completed-recording rename persistence fix

- Fixed completed recording names reverting after **Save**.
- Renaming a merged replay period now updates the canonical merge metadata record rather than writing an ineffective generic rename overlay.
- The rename endpoint reloads and verifies the logical replay period before returning success, so the browser exits edit mode only after persistence is confirmed.
- Failed verification leaves the rename draft open and returns an error instead of silently reverting.


## i138 Replay interaction-state polling fix

- Fixed automatic Replay polling canceling an active completed-recording rename.
- Preserves the inline rename draft, focus, and cursor/selection position when period data refreshes.
- Fixed checked Merge selections being cleared after a few seconds by the same polling refresh.
- Preserves Replay-list scroll position and refreshes selection-status text after rows are rebuilt.
- Normal polling resumes without losing UI state; Save and Cancel continue to end rename mode explicitly.

## i137 compact Replay rows and merge controls

- Replaced oversized Replay period rows with the approved compact two-line layout: merge checkbox at left, recording name and condensed time/duration in the center, and file size plus compact rename/delete controls at right.
- Removed the per-row chunk-count text.
- Added inline completed-recording rename with compact **Save** and **Cancel** controls.
- Removed the visible **Custom Start/End** button.
- Moved a medium **Merge Selected** button below the Replay list, right-aligned beside selection status text, using the standard system font for readability.
- Increased the maximum merge gap for two chronologically adjacent recordings from 15 minutes to 2 hours.
- Over-limit merge attempts now show an in-card message with the detected gap and the 2-hour maximum.

## i136 authenticated dashboard and installer reliability hotfix

- Fixed an authenticated setup-page crash caused by unescaped CSS braces in the i135 recording rename/merge styles. The crash produced `NameError: name 'display' is not defined` and an HTTPS 502 immediately after login.
- Added a render-time regression check target by keeping the new CSS escaped inside the Python formatted HTML template.
- The installer now skips all PAM package work when `import pam` already succeeds and removes the duplicate unconditional `python3-pam` install attempt.
- The installer explicitly enables and starts `tak-gateway-setup-web`, then waits for local port 8090 readiness before reporting completion.

## Recording management

- Recording names remain editable while recording; the adjacent button is labeled **Save**.
- Default and blank-fallback names use gateway-local `MM-DD-YYYY HH:MM` 24-hour time.
- Completed replay periods can be renamed without changing chunks, timestamps, or playback contents.
- Exactly two chronologically adjacent periods can be merged when their gap is 15 minutes or less; overlaps are accepted and gaps remain empty playback time.
- Active recording session identity, name, and original start time persist across service restarts and upgrades.

## Recording names and live duration

- Added a Recording name field to Replay Mode, prefilled with the current date-based name.
- Custom names appear in Replay period lists and API metadata; blank names use the date.
- `takgate record status` now reports the active recording name and elapsed length.
- `takgate record on [name]` optionally starts a named recording.
- Recording session metadata persists across service restarts.


## Fixed

- Reimplements the documented ATAK All Chat recording and Replay commands from the confirmed-stable i131 baseline.
- Runs GeoChat command work outside the EUD socket receive loop, so storage scans and Replay control cannot interrupt continuous inbound data reception.
- Serializes Direct Feed socket writes to prevent heartbeat, source, Replay, and command-reply CoT XML from interleaving on the same client connection.
- Preserves the existing single receive-loop owner and independent 10-second heartbeat behavior.

## Added

- `takgate record status|on|off`.
- `takgate replay status|list|latest [speed]|last 15m|30m|1h [speed]|pause|resume|back [seconds]|stop`.
- Supported Replay speeds: `1x`, `2x`, `5x`, `10x`, `15x`, `30x`, and `50x`.

## Preserved

- Retains all confirmed v1.1.0/i131 basemap delivery, secure setup-web, Replay, external-source, authentication, and packaging behavior.

---

# TAK Gateway v1.1.0 - i131

## Fixed

- Restores ATAK EUD access to generated basemap data packages, XML files, and composite tile endpoints on port `8090` after secure Web GUI enrollment is complete.
- The setup-web service now listens on the configured network bind address while restricting direct non-loopback HTTP access to `/tiles/`, `/basemaps/xml/`, and `/basemaps/package/` only.
- The Web GUI, login, setup actions, documentation, certificate tools, and Replay API remain unavailable through direct plain HTTP and continue to require the authenticated nginx HTTPS frontend on port `9443`.
- Preserves the i130 EUD-reachable URL generation fix, so All Chat and fileshare notices continue to advertise the active gateway LAN/VPN address on port `8090`.

## Preserved

- Retains all v1.1.0/i130 basemap URL, setup-web, Replay, external-source, authentication, documentation, and packaging behavior.

---

# TAK Gateway v1.1.0 - i130

## Fixed

- Generated TAK Gateway radar basemap XML no longer embeds `127.0.0.1`, `localhost`, wildcard, or IPv6 loopback addresses from local requests.
- Loopback XML requests now fall back to an active non-loopback TAK Gateway LAN/VPN address on public tile port `8090`, so imported ATAK basemaps resolve the gateway instead of the Android EUD itself.
- Valid non-loopback LAN IP addresses and hostnames remain preserved; host headers without an explicit port now use `8090`. An optional `TAK_GATEWAY_PUBLIC_HOST` environment override is supported for unusual routing/DNS environments.

## Preserved

- Retains all v1.1.0/i129 setup-web, Replay, external-source, authentication, documentation, and packaging behavior.

---

# TAK Gateway v1.1.0 - i129

- Fixes Replay Enrollment card state persistence so collapsed/expanded state survives refreshes.
- Reduces the top-right Log Out control size while preserving the TAK Gateway theme and responsive behavior.

- Replaces the corrupted i127 login-background WebP with the exact clean tactical world-map PNG supplied for the login screen.
- Serves the login background as a separate preloaded PNG with seven-day browser caching and a dark fallback.
- Changes the login footer label to `Reset Web GUI certificate setup:` and keeps the existing local SSH/console reset command.
- Adds a TAK Gateway-themed dark-gray **Log Out** control in the top-right header and securely clears the active Web GUI session.
- Adds `takgate source list`, `takgate source status`, and `takgate source on|off <usgs|nws|nifc|firms|nhc>` for ATAK All Chat.
- Source enable commands automatically enable the global External Sources runtime when needed and restart the external-source service only when configuration changes.
- Makes the complete Replay warning bold and adds: `To restore live data, you must click Stop Playback.`
- Replaces legacy Web GUI PDF links and packaged copies with the approved selectable-text v1.1.0 Getting Started, Chat Commands, and Linux Command Reference documents.
- Updates public release metadata and setup-web server iteration to i129.

# TAK Gateway v1.1.0 · i127

- Replaces the approximately 4 MB inline login-background PNG / 5.3 MB Base64 CSS payload with a separately served optimized WebP asset.
- Preloads and caches the login background while retaining a dark full-screen fallback and cover positioning.
- Converts Replay action controls to non-submitting buttons handled through same-origin asynchronous POST requests.
- Prevents Replay Start, Stop, Play/Pause, Back 30s, Seek, Clear, custom-window, and period-delete actions from navigating or scrolling the browser to the top.
- Preserves and restores the exact browser scroll position across Replay action requests and status refreshes.
- Preserves all i126 Replay preparation, first-event timeline, combined Play/Pause, and real-time Back 30s behavior.

# TAK Gateway v1.1.0 · i126

- Public release of the TAK Gateway Replay API and Replay Mode Web GUI improvements.
- Parallelizes Replay preparation so initial chunk decompression/buffering runs while live markers are cleared.
- Batches live-marker and replay-marker cleanup over one persistent Direct Feed TCP connection.
- Reuses a cached replay chunk-path index instead of recursively rescanning storage for every status refresh and playback start.
- Starts playback at the first actual recorded event in the selected range rather than the nominal period boundary.
- Combines Play and Pause into one state-aware transport button that changes icon only when playback is actually running or paused.
- Fixes Back 30s to rewind 30 seconds of real playback time, scaled by the current speed, clamped at the first actual event, while preserving play/pause state.
- Keeps the actual playback cursor when playback is stopped manually instead of incorrectly jumping progress to the end of the selected period.
- Adds explicit `Clearing live markers...`, `Clearing replay markers...`, and `Buffering playback...` preparation phases.
- Removes the duplicate Playback Off/On status chip from inside the Playback column; playback status remains in the Replay Mode header.
- Replaces Replay Pause, Play, and Back 30 seconds controls with the TAK Map segmented transport design and matching action icons.
- Keeps MB/GB and D/H button backgrounds while changing their labels to mid-dark gray.
- Uses a bright green glowing indicator for the selected MB/GB or D/H option and a dull gray indicator for unselected options.
- Changes the Custom Start/End button label to mid-dark gray.
- Centers and slightly enlarges the Custom Replay Window close X.
- Adds centered release information at the bottom of the setup page: v1.1.0 and i126.
- Cleans Python bytecode/cache files and public-package build artifacts.
- Preserves v124 Replay status, progressive buffering, Replay API, secure Web GUI authentication, and runtime behavior.

# TAK Gateway v124

- Fixed `/replay-status-json` 502 responses caused by `replay_status_for_ui()` recursively calling itself.
- Play/Resume now atomically sets `paused: false`, `phase: playing`, and `phase_display: Playing`.
- Pause now atomically sets the matching paused phase fields.
- Replay UI status normalization treats `paused` and `active` as authoritative, preventing stale phase text from leaving the chip stuck on Paused.
- Preserves v123 replay playback, progressive buffering, canonical `/setup/`, and POST/Redirect/GET behavior.

# v123

- Reset Replay card transient progress and buffer fields whenever playback is inactive.
- Keep completed/stopped session details available internally without displaying them as the current session.
- Preserve the selected recording duration while showing idle progress as 00:00:00 and 0%.
- Prevent impossible mixed-session displays such as 100% played with only 7% buffered.
- Enforce current-session-only state in both initial server rendering and one-second browser polling.

# v122

- Fix Replay Web GUI status races between the progressive loader and playback worker.
- Atomically merge Replay state updates so stale loader snapshots cannot restore old phases such as `Preparing seek...`.
- Refresh active Replay status every second with cache-busting/no-store responses.
- Reject older browser polling responses from overwriting newer status.
- Drive the purple buffer layer from the actual buffered recording timestamp, while green continues to show played progress.
- Update buffer coverage during chunk streaming instead of only after an entire chunk is queued.

# Changelog

## i140
- Added client-certificate-authenticated Controller API v1 for ATAK recording and replay controls.
- Added dedicated replay-control certificate creation, listing, and revocation commands.
- Controller certificates can read Replay API data but read-only Replay certificates cannot issue control actions.


## v121
- Added canonical `/setup/` routing.
- Converted setup-page actions to POST/Redirect/GET so refreshing does not trigger browser form-resubmission warnings.
- Preserved Replay and basemap status messages after redirects.
- Kept AJAX toggle and card-state actions non-navigating.

## v119
- Redesigned Direct Feed Replay playback to start asynchronously without blocking the setup-web request.
- Added bounded, progressive chunk loading instead of loading and sorting an entire recording in memory.
- Playback begins after the first usable queued event while later chunks load ahead.
- Added Replay loading progress, chunk counts, Preparing/Playing/Buffering/Paused/Completed states, and automatic buffering behavior.
- Preserved responsive Pause, Resume, Stop, Back, and Seek control-state handling during progressive playback.
- Prevented overlapping Replay workers and reduced memory growth for long recordings.

## v118

- Allows configured one-second ADS-B polling.
- Retains recently observed aircraft across temporary incomplete snapshots.
- Uses source observation age for ADS-B CoT and Replay timestamps when available.