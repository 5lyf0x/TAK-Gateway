# External Sources

## i192 NIFC absolute stale lifecycle

NIFC stale time is now an age limit on the authoritative WFIGS perimeter geometry, not a lease renewed by each TAK Gateway refresh. Timestamp priority is `poly_PolygonDateTime`, then `poly_DateCurrent`, then `attr_ModifiedOnDateTime_dt`. `attr_FireDiscoveryDateTime` is intentionally excluded because it identifies when the incident began rather than when the current perimeter was updated.

Each perimeter record receives one absolute expiry equal to its source timestamp plus the configured NIFC stale duration. Expired and undated records are excluded before incident grouping, geometry repair/dissolve, hole filling, 10-acre filtering, transport planning, labels, limits, Gateway Data assembly, and publication. A successfully validated refresh removes obsolete ATAK transport children with delete CoTs and removes incident-level Gateway Data objects with tombstones. Failed, incomplete, or timestamp-unsafe refreshes preserve prior state without rewriting its existing expiration; Gateway Data can still prune an already-expired object naturally.

Diagnostics include current/expired/undated record counts, timestamp field/fallback use, coverage ratio, oldest/newest source update, earliest/latest absolute expiry, expired incident candidates, registry cleanup deletes/retries, and planned Gateway Data tombstones.


## i185 NIFC solid-perimeter and minimum-area policy

TAK Gateway i185 uses persistent framed localhost publication rather than opening a new TCP connection for every CoT event. Direct Feed accepts persistent publishers concurrently, places complete CoT events into a bounded queue, and drains them in ordered batches. Backpressure is applied instead of allowing an unbounded socket backlog.

NIFC now fills every interior ring before publication so Gateway Data, TAK Map, and Direct Feed receive the same solid burned-area geometry. After same-incident repair and dissolve, each disconnected polygon component is measured geodesically and components under 10 acres are removed. A fire with no remaining component is omitted. Same-name records retain separate geometry when appropriate, but only the incident containing the largest remaining polygon carries a visible label. Per-incident component, per-cycle component, and total-vertex budgets continue to prevent a complex incident from flooding Direct Feed.

WFIGS HTTP or ArcGIS 429 responses honor Retry-After when available and otherwise use exponential backoff with jitter. Each isolated worker has a hard deadline, updates its active phase, and schedules the next cycle from completion time.


## Isolated source workers and cycle timing

TAK Gateway i185 runs USGS, NWS, NIFC, NASA FIRMS, AIS, and NHC in separate no-overlap worker processes. A slow NWS polygon/raster build cannot prevent other sources from starting, finishing, publishing, or updating their status. The coordinator remains responsive and refreshes the shared status/Gateway Data metadata every two seconds.

Each source keeps its last completed result visible while a new refresh is in progress. Status includes `refreshing`, `refresh_state`, `refresh_started_at`, `queue_delay_seconds`, `fetch_duration_seconds`, `processing_duration_seconds`, `publication_duration_seconds`, and `total_cycle_duration_seconds`.

## AIS vessel icons

TAK Gateway publishes fixed-upright icon metadata for standard and law-enforcement vessels. The matching TAK Map renderer uses `ais-civil.png` at 20x22 pixels and `ais-law.png` at 27x27 pixels. Course remains available in details but does not rotate the icon.

# TAK Gateway External Sources

v44 keeps **NWS Weather Alerts** and **NIFC/WFIGS Current Interagency Fire Perimeters** as live polygon sources and adds **NASA FIRMS Heat Detections** as a live point source.

The setup web GUI manages:

```bash
/etc/tak-gateway/external-sources.env
```

The runtime service reads that config, writes status, and logs here:

```bash
/var/lib/tak-gateway/external-sources-status.json
/var/log/tak-gateway/external-sources.log
```

Service:

```bash
tak-external-sources.service
```

## v44 live behavior

Live adapters in v44:

- NWS Weather Alerts: active alert geometry, affected-zone geometry resolver, Shapely same-hazard polygon merge/dissolve, ATAK polygon/freeform publishing, center-only labels, and 90 percent transparent fill.
- NIFC Fire Perimeters: WFIGS Current Interagency Fire Perimeters, wildfire-only default filter, prescribed-fire toggle, manual NIFC center override, 1000-mile range cap, Shapely validation/adaptive simplification, ATAK polygon/freeform publishing, and center-only labels.

USGS Earthquakes, NWS Weather Alerts, NIFC Fire Perimeters, NASA FIRMS Heat Detections, NOAA NHC Tropical Cyclones, and AIS Vessels are live external-source adapters in this package.

## Included source groups

All are Off by default:

- USGS Earthquakes
- NWS Weather Alerts - live active-alert adapter
- NIFC Fire Perimeters - live WFIGS current perimeter adapter
- NASA FIRMS Heat Detections - live FIRMS heat-detection point adapter
- AIS Vessels - live AISstream.io vessel point adapter

## Shared per-source settings

Each source has:

- On / Off
- Range in miles
- Update interval: days, hours, minutes, seconds
- Stale time: days, hours, minutes
- Max features/events

## NWS Weather Alerts

NWS uses the public `api.weather.gov` active alerts endpoint. TAK Gateway requests active alerts, filters them by severity threshold, derives or resolves polygon geometry, checks it against the EUD / Priority Chain center range, and publishes TAK drawing/freeform polygon CoT shapes.

Minimum Severity accepts:

- Advisory
- Watch
- Warning
- Emergency

The adapter also recognizes CAP-style NWS severity values when entered manually:

- Minor
- Moderate
- Severe
- Extreme

Display target:

- Emergency / Extreme: magenta
- Warning / Severe: red
- Watch: orange
- Advisory / Minor: yellow
- Statement / Unknown: gray

Resolved NWS zone geometry is cached under:

```bash
/var/lib/tak-gateway/nws-zone-cache
```

Raster Cell Size is available directly in the NWS WebUI settings row. Presets are 125 m, 200 m, 250 m, 300 m, and 500 m; 300 m is the recommended default. TAK Gateway derives compatible base-grid, supersampling, and Gaussian sigma parameters automatically so the physical smoothing distance remains approximately 750 m. The WebUI warning is: **Smaller cells can require a lot of CPU/RAM.** A changed preset is auto-applied and requests an NWS-only rebuild without restarting unrelated source adapters.

Polygon Extent appears on a compact second row beneath the main NWS controls. `Clip to Range` clips matching display geometry to the configured radius plus smoothing halo. `Full Original Shape` still uses the configured range to select relevant alerts, but retains their complete NWS geometry for smoothing and publication. Full-shape mode can process much larger forecast or marine zones, so a 12,000,000-fine-cell pre-allocation safety limit applies; oversized clusters use validated vector fallback rather than blocking other sources.

The final display boundary is extracted directly from the continuous Gaussian score surface with sub-cell marching-squares interpolation. This preserves slanted and curved Gaussian contours even at the 500 m / sigma 1.5 Fastest profile instead of unioning axis-aligned raster-cell rectangles. Adjacent classes are partitioned exclusively from one domain fabric. In Clip to Range mode, the outside boundary is clipped to the exact vector range-plus-halo mask; Full Original Shape mode keeps the complete selected NWS extent.

Advanced NWS settings:

```bash
EXTSRC_NWS_ALERTS_RASTER_CELL_METERS="300"
EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE="clip-range"
EXTSRC_NWS_ALERTS_MERGE_POLYGONS="true"
EXTSRC_NWS_ALERTS_MERGE_ACROSS_ALERTS="true"
EXTSRC_NWS_ALERTS_MAX_POLYGON_VERTICES="120"
EXTSRC_NWS_ALERTS_ZONE_CACHE_TTL_SECONDS="604800"
EXTSRC_NWS_ALERTS_ZONE_MAX_FETCHES="200"
```

## NIFC Fire Perimeters

NIFC uses the WFIGS Current Interagency Fire Perimeters ArcGIS FeatureServer layer. i192 validates every ArcGIS response, retries malformed or incomplete replies, independently confirms truly empty results, and requires consecutive empty scheduled cycles before removing a previously active incident set. For non-empty responses, source-based stale filtering is authoritative: expired records are removed immediately before grouping, while unsafe timestamp coverage retains the last-known-good registry and Gateway Data snapshot without extending any expiration.

The adapter repairs complete Polygon/MultiPolygon geometry, groups records by authoritative IRWIN/incident identity with a cautious name/date/state/proximity fallback, and dissolves overlapping, touching, contained, or duplicate same-incident geometry. Every interior ring is then filled. Each disconnected component is measured using geodesic area and any component under 10 acres is removed before final incident assembly, label selection, Gateway Data publication, or ATAK transport generation. If every component is removed, the incident is omitted. The configured radius selects a WFIGS feature but does not clip that feature. Disconnected components remain disconnected—TAK Gateway never fills the gap between them.

Gateway Data publishes one logical solid Polygon or MultiPolygon feature per incident. Across records with the same normalized fire name, exactly one visible label is assigned to the incident containing the largest remaining polygon. ATAK/Direct Feed receives deterministic child polygon events for multipart geometry; all children share one incident identity and only the selected representative child carries the label. `MAX_FEATURES` is applied to grouped fire incidents, not polygon components. If Shapely is unavailable or in-range geometry cannot be normalized safely, the prior incident set is retained and no cleanup deletions are sent.

NIFC-specific settings:

```bash
EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE="false"
EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES="200"
EXTSRC_NIFC_FIRE_PERIMETERS_CENTER_LATLON=""
EXTSRC_NIFC_FIRE_PERIMETERS_INCLUDE_PRESCRIBED="false"
EXTSRC_NIFC_FIRE_PERIMETERS_MAX_FEATURES="100"
EXTSRC_NIFC_FIRE_PERIMETERS_MAX_POLYGON_VERTICES="500"
EXTSRC_NIFC_FIRE_PERIMETERS_STALE_DAYS="1"
EXTSRC_NIFC_FIRE_PERIMETERS_STALE_HOURS="0"
EXTSRC_NIFC_FIRE_PERIMETERS_STALE_MINUTES="0"
```

The stale duration is added to the selected WFIGS perimeter-update timestamp. It is not added to the TAK Gateway refresh time. For example, a perimeter last updated ten days ago is immediately expired under a one-day stale policy even if WFIGS continues returning the record.

Manual center format:

```text
34.000000,-118.000000
```

If a valid manual center is configured, NIFC uses it only for the NIFC query/range filter. Otherwise it uses the EUD/Priority Chain center. The range is capped at 1000 miles, and the WFIGS query is guarded against the ArcGIS 2000-record transfer limit. Wildfire-only remains the default; prescribed fires are optional.

Incident ordering when more grouped incidents match than the configured maximum is: nearest to the selected center, largest/recent representative incident metadata, then stable incident identity. Refreshes use stable incident and child UIDs so existing objects update rather than duplicate.


## NOAA HMS Smoke / AirNow AQI composite basemaps

Removed in v69. TAK Gateway no longer advertises or deploys `TG-Smoke+ESRI Img` or `TG-Smoke+ESRI Street` because the source/tile behavior was not accurate enough for reliable field use. Existing EUD XMLs that still request the old Smoke+ESRI tile URLs receive plain Esri base tiles with no smoke overlay. Other External Sources remain available.


## NASA FIRMS Heat Detections

NASA FIRMS Heat Detections uses the FIRMS Area CSV API. TAK Gateway builds a bounding box around the EUD / Priority Chain center and configured range, queries FIRMS with the selected source and day range, then locally filters detections by exact lookback hours, confidence threshold, range, and max detections.

FIRMS-specific settings:

```bash
EXTSRC_NASA_FIRMS_ENABLE="false"
EXTSRC_NASA_FIRMS_RANGE_MILES="100"
EXTSRC_NASA_FIRMS_LOOKBACK_HOURS="24"
EXTSRC_NASA_FIRMS_SENSOR="VIIRS_NOAA20_NRT"
EXTSRC_NASA_FIRMS_CONFIDENCE="nominal"
EXTSRC_NASA_FIRMS_MAX_FEATURES="500"
EXTSRC_NASA_FIRMS_MAP_KEY=""
```

Sensor dropdown options:

- `VIIRS_NOAA20_NRT`
- `VIIRS_NOAA21_NRT`
- `VIIRS_SNPP_NRT`
- `MODIS_NRT`

Confidence dropdown options:

- Low: include low, nominal, and high.
- Nominal: include nominal and high.
- High: include high only.

VIIRS confidence is categorical. MODIS confidence is numeric 0-100%; TAK Gateway maps Nominal to 30%+ and High to 80%+.

Lookback hours controls how old a satellite detection can be and still publish to ATAK. NASA FIRMS requests are made in 1-5 day blocks, then TAK Gateway filters locally to the exact configured hour window.

NASA FIRMS range is capped by TAK Gateway at 1000 miles. The setup card warns that NASA FIRMS MAP_KEY usage is limited to 5000 transactions per 10-minute interval and larger requests may count as multiple transactions.

FIRMS publishes stable purple ATAK Spot Map dot markers using the same dot-style point rendering as the USGS Earthquake source. ATAK labels use `FIRMS: <Confidence> Confidence Heat Detected`. Remarks include sensor, satellite, confidence, acquisition time, day/night, distance, and `FRP: <value> MW, heat estimate`. FRP is Fire Radiative Power in megawatts.


## AIS Vessels

AIS Vessels uses AISstream.io and publishes matching vessels as TAK point CoT events. The adapter uses the current EUD / Priority Chain center, applies the configured range radius with a TAK Gateway cap of 500 miles, collects AIS messages for the configured collection window, deduplicates by MMSI, filters by minimum speed and range, then publishes up to the configured max vessels. When the optional AIS watchlist is populated, watchlisted vessels inside range are prioritized before the nearest non-watchlist vessels.

AIS-specific settings:

```bash
EXTSRC_AIS_VESSELS_ENABLE="false"
EXTSRC_AIS_VESSELS_API_KEY=""
EXTSRC_AIS_VESSELS_RANGE_MILES="100"
EXTSRC_AIS_VESSELS_MAX_FEATURES="100"
EXTSRC_AIS_VESSELS_MIN_SPEED_KN="0"
# AIS filter can be all, none, or a comma-separated list: merchant,cargo,oil,passenger,ferry,fishing,trawler,drifter,dredge,tug,towing,law,leisure,hovercraft
EXTSRC_AIS_VESSELS_FILTER="all"
EXTSRC_AIS_VESSELS_COLLECTION_WINDOW_SECONDS="45"
EXTSRC_AIS_VESSELS_UPDATE_HOURS="0"
EXTSRC_AIS_VESSELS_UPDATE_MINUTES="5"
EXTSRC_AIS_VESSELS_STALE_MINUTES="10"
```

Each vessel UID is stable by MMSI, so refreshes update the same object instead of creating duplicate vessel points. Remarks include available vessel name, MMSI, callsign, IMO, vessel type, destination, draught, speed, course, heading, navigation status, observed timestamp, distance from center, watchlist status when matched, and source.

v88 emits AIS vessels as neutral sea-surface MIL-STD vessel-role CoT and does not add a Spot Map usericon or blue color override. The default icon is neutral merchant vessel (`a-n-S-X-M`) when AIS data is missing or not more specific. When AIS static/voyage data or name hints are available, TAK Gateway maps vessels to more specific neutral symbols such as fishing (`a-n-S-X-F`), dredge (`a-n-S-X-F-D-R`), cargo (`a-n-S-X-M-C`), ferry (`a-n-S-X-M-F`), oil tanker (`a-n-S-X-M-O`), passenger (`a-n-S-X-M-P`), towing vessel (`a-n-S-X-M-T-O`), tug (`a-n-S-X-M-T-U`), law enforcement vessel (`a-n-S-X-L`), and leisure craft (`a-n-S-X-R`).

The AIS Vessels web card stores the watchlist in `/var/lib/tak-gateway/ais-watchlist.txt`. Enter one vessel per line. Entries are normalized to uppercase, blank lines are ignored, and duplicates are removed. Matching checks MMSI, vessel name, callsign, and IMO when those values are available from AISstream metadata.

## Shapely dependency behavior

The installer attempts to install `python3-shapely` automatically.

If Shapely is available:

- NWS can dissolve same-hazard adjacent alert polygons.
- NIFC can repair/dissolve complete incident Polygon/MultiPolygon geometry, fill all interior holes, and publish the same filtered solid geometry to Gateway Data and ATAK transport.

If Shapely is not available:

- The setup web GUI shows a warning in every Shapely-dependent source card.
- NWS falls back to separate polygons.
- NIFC retains the prior incident set and sends no cleanup deletions because safe incident normalization is unavailable.

## Status checks

```bash
sudo tak-gateway status
sudo systemctl status tak-external-sources.service --no-pager
sudo tail -n 80 /var/log/tak-gateway/external-sources.log
sudo cat /var/lib/tak-gateway/external-sources-status.json
```

Status counters are backend/debug information only. They are not published into ATAK operator remarks.

Useful NIFC status fields include:

- `features_received`, `features_after_type_filter`, `features_in_range`
- `incidents_grouped`, `incidents_published`, `gateway_data_incidents_published`
- `source_polygon_parts_received`, `dissolved_polygon_components`, `transport_child_components`
- `overlap_or_containment_parts_removed`, `interior_holes_removed`, `incident_multipolygons`
- `labels_planned`, `labels_published`, `duplicate_labels_suppressed`, `same_name_label_groups`
- `sub_10_acre_components_filtered`, `sub_10_acre_area_filtered_acres`, `incidents_omitted_under_10_acres`
- `identity_fallback_merges`, `distant_components_same_incident`
- `send_attempts`, `send_retries_used`, `send_errors`
- `last_known_good_retained`, `suspicious_empty_blocked`, `registry_cleanup_skipped`
- `queue_delay_seconds`, `fetch_duration_seconds`, `processing_duration_seconds`, `publication_duration_seconds`, `total_cycle_duration_seconds`

Useful NASA FIRMS status fields include:

- `features_received`
- `features_after_lookback`
- `features_after_confidence`
- `features_in_range`
- `features_published`
- `skipped_outside_lookback`
- `skipped_below_confidence`
- `skipped_outside_range`
- `sensor_used`
- `minimum_confidence_used`
- `range_miles_used`
- `range_capped`
- `firms_day_range_used`

## TAK polygon rendering details

NWS and NIFC transport polygons publish as TAK drawing/freeform CoT (`type="u-d-f"`) with one `<link point="lat,lon"/>` per exterior-ring vertex and standard stroke/fill detail. For NIFC multipart incidents, child polygons carry `gateway_data_component=true`, a shared `incident_uid`, and exactly one visible incident label. Gateway Data independently publishes the complete filtered incident Polygon/MultiPolygon with all interior holes filled.

## NOAA NHC Tropical Cyclones

Added in v70 as a normal External Hazard Source; v71 adds optional Simulation Mode; v72 adds optional wind radii polygons; v74 adds manual simulation center controls; v75 removes the custom hurricane iconset workflow; v76 finalized the cleaner NHC display by suppressing the forecast track line, keeping red forecast points and a light purple cone, changing the 39 mph wind-radii polygon to yellow, and converting user-facing wind-speed labels to mph only. This is not a basemap or raster overlay.

Primary source:

```text
https://www.nhc.noaa.gov/CurrentStorms.json
```

TAK Gateway reads active storms from `CurrentStorms.json`, then follows linked NHC KML/KMZ products for the core geometry set:

- storm center points with normal TAK fallback point styling
- red forecast advisory points; the forecast track line is intentionally suppressed for a cleaner ATAK display
- light purple cone of uncertainty polygons
- wind radii polygons using official NHC wind radii when available; user-facing wind-speed thresholds display in mph only

Runtime status is written to:

```text
/var/lib/tak-gateway/nhc-tropical/status.json
```

Environment settings:

```bash
EXTSRC_NHC_ENABLE="false"
EXTSRC_NHC_RANGE_MILES="1500"
EXTSRC_NHC_UPDATE_DAYS="0"
EXTSRC_NHC_UPDATE_HOURS="0"
EXTSRC_NHC_UPDATE_MINUTES="10"
EXTSRC_NHC_UPDATE_SECONDS="0"
EXTSRC_NHC_STALE_DAYS="0"
EXTSRC_NHC_STALE_HOURS="12"
EXTSRC_NHC_STALE_MINUTES="0"
EXTSRC_NHC_MAX_STORMS="10"
EXTSRC_NHC_MAX_FEATURES="500"
EXTSRC_NHC_TEST_MODE="false"
EXTSRC_NHC_TEST_CENTER_MODE="priority_center"
EXTSRC_NHC_TEST_CENTER_LAT="29.859597"
EXTSRC_NHC_TEST_CENTER_LON="-64.576780"
EXTSRC_NHC_BASIN_ATLANTIC="true"
EXTSRC_NHC_BASIN_EASTERN_PACIFIC="true"
EXTSRC_NHC_BASIN_CENTRAL_PACIFIC="true"
EXTSRC_NHC_PRODUCT_CENTER="true"
EXTSRC_NHC_PRODUCT_TRACK="true"
EXTSRC_NHC_PRODUCT_CONE="true"
EXTSRC_NHC_PRODUCT_WIND_RADII="true"
```

The setup web GUI renders Testing / Validation at the top of the NOAA NHC card with a combined Test Center Lat/Lon field beside Test Center Mode. Range Radius, Max Storms, and Max Features sit below the separator, followed by basin/product settings and compact Update Interval / Stale Time hour-minute controls. Multiple basins/products can be selected. v80 preserves the `Wind Radii Polygons` product checkbox. Wind radii use official NHC quadrant radii when present; TAK Gateway does not invent live wind fields if the source lacks official radii. The custom hurricane icon/iconset push workflow remains removed because the cone, forecast points, and wind-radii polygons provide the useful operational display without requiring ATAK iconset import.

The `Simulation Mode Enabled` checkbox bypasses live NHC data and publishes clearly marked synthetic TEST center/forecast-points/cone/wind-radii features near either the active Priority Chain/EUD center or a manual test center. The default manual test center is `29.859597,-64.576780`, offshore in the Atlantic, so validation can be done away from the live operating picture. Disable test mode after validation.

Deferred until after current NHC testing:

- watches/warnings
- wind speed probabilities
- storm surge products



## v79/v80 USGS Earthquakes

USGS Earthquakes is live again in v79. When enabled, TAK Gateway fetches recent USGS GeoJSON earthquake events around the EUD / Priority Chain center, filters by Range Radius, Minimum Magnitude, Timeframe Hours, and Max Features, then publishes matching earthquake points. The source header reports real runtime state such as `OK · No Results`, `OK · N Events`, or `ERROR` instead of the old ambiguous `Configured` state. `OK · No Results` is a healthy result and uses the green OK chip.


## v80 Status and GUI Cleanup

- NWS Weather Alerts Minimum Severity is a dropdown: Advisory, Watch, Warning, Emergency.
- NHC collapsed source status reports storm count instead of generic feature count.
- NASA FIRMS no-match states such as `ok-no-detections` are healthy and should render as green OK statuses with published/fetched counts when available.


## v81 GUI timing cleanup

External Hazard Source cards that include timing controls now use the same compact layout as the NOAA NHC Tropical Cyclones card: side-by-side `Update Interval` and `Stale Time` sections with Hours and Minutes fields only. Existing day-based stale defaults are shown as equivalent hours in the web GUI.

NWS Weather Alerts keeps the Minimum Severity dropdown and removes the extra severity-threshold helper text from the card.

## v111 automated duplicate cleanup

v111 adds automated external-source object lifecycle cleanup. TAK Gateway now tracks live external-source UIDs in `/var/lib/tak-gateway/external-sources-active-uids.json`, suppresses duplicate logical objects before publishing, and automatically sends stale/delete CoT for replaced or disappeared TAK Gateway external-source UIDs.

On first run after v111, TAK Gateway also performs a scoped legacy cleanup pass using recent replay records to stale/delete older TAK Gateway external-source objects that ATAK may still be holding. This is automated and does not require a separate user command.

Live external-source CoT is no longer marked `archive=true` by default. Replay recording is unaffected.


## ATAK All Chat source controls

Authorized ATAK users can enable, disable, list, and inspect the supported external sources through All Chat:

TAK Gateway i185 does not accept text-channel command control. Enable, disable, and configure external sources through the authenticated Web GUI or configuration file.

The commands update `/etc/tak-gateway/external-sources.env` and restart `tak-external-sources.service` only when a setting changes. Enabling any source also turns on the global External Sources runtime if it was disabled. API keys, coordinates, filters, ranges, and intervals are never returned in chat and remain managed through the secured Web GUI.


## NHC arrival-time swath (i147)

The NHC cone product is rendered from the official `earliestArrivalTimeTSWindsGIS` KMZ when available. TAK Gateway preserves the source band colors, applies 80% transparency, publishes the official timing contours, suppresses forecast track lines, and does not publish future wind-radius polygons.


### i147 vector/raster compatibility

TAK Gateway prefers official NHC vector arrival-time polygons and contours. When an NHC arrival-time KMZ contains only a raster/image overlay or otherwise has no usable vector geometry, the Gateway creates an ATAK-friendly arrival swath from the official advisory forecast points and official 34-knot forecast-radii geometry. The fallback uses 80% transparent, non-overlapping time bands and transverse time contours. It does not restore the legacy forecast track line, custom trapezoid, or future-point wind-radius display.

## NOAA NHC advisory lifecycle (i160)

NHC products use stable canonical identities based on storm ID, product role, and forecast hour. A newer advisory therefore modifies the existing center, forecast-point, arrival-band, contour, and wind-radius objects instead of creating advisory-specific duplicates. Obsolete child products are explicitly retired after a complete successful advisory publish.

The complete rounded arrival swath is rebuilt and reconciled as one coordinated geometry set before publication. Rings are closed and ordered, adjacent bands are clipped to shared seams, residual positive-area overlap and excessive seam gaps are rejected, and malformed geometry is withheld. Startup/upgrade cleanup automatically removes known legacy NHC UID patterns from earlier releases. NHC source counts represent active storms rather than geometry-piece totals.



## NWS private-runtime verification and cache migration (i167)

i167 makes runtime status explicit when both system and private GEOS libraries are mapped in one process. `coverage_geos_version` and the `coverage_*_supported` fields come from the private GEOS 3.14.1 library's own `GEOSversion()` result and exported C API symbols. `shapely_geos_version` separately reports the system GEOS used by Shapely. Private `GEOSCoverageIsValid_r` validates cleaned and simplified coverage before publication; WKB remains the only transfer format between runtimes.

The NWS last-known-good cache is now `/var/lib/tak-gateway/nws-coverage-last-good.json`. Installation and runtime loading migrate compatible `nws-coverage-last-good-i165.json` or `nws-coverage-last-good-i166.json` files automatically. The external-source worker is stopped during this migration, stale prior-build status is removed, and current private-GEOS capability status is written before the first long NWS fetch completes.

## NWS private CoverageCleaner coverage (i166)

i166 retains the authoritative `affectedZones` fabric for county/zone alerts and direct CAP geometry for genuine storm/freeform warnings, but replaces i165's unavailable Shapely cleaner path and coarse raster fallback with a pinned private GEOS 3.14.1 runtime. The installer builds it under `/opt/tak-gateway/vendor/geos-3.14.1`, verifies the source SHA-256, and requires a real CoverageCleaner and coverage-simplification self-test to pass before installation succeeds. System GEOS/Shapely libraries and every non-NWS source remain untouched.

NWS members are ordered by CAP severity, event rank, urgency, certainty, event, and alert ID. `GEOSCoverageCleanWithParams_r` uses minimum-input-index ownership so overlap is assigned to the highest-priority alert, snaps nearby edges, and fills qualifying enclosed gaps. `GEOSCoverageSimplifyVW_r` then simplifies shared edges as one coverage while preserving the exterior boundary. The 80% overlap rule, same-severity union, dominant severity color, combined alert provenance, stable UIDs, and last-known-good fallback remain.

The kilometer-scale raster fallback is removed. Strict metric, serialized CoT, and GeoJSON checks must pass before publication. Polygon rings must have the exact nesting depth, finite in-range coordinates, closure, at least four positions, and at least three unique vertices. Multipart and hole-bearing results are decomposed into deterministic single-ring CoT polygons. Invalid current output uses a valid last-known-good set or validated source geometry instead of publishing malformed or disappearing objects. Persisted Gateway Data is also sanitized during startup/flush so structurally invalid records are removed individually.

## AIS connection diagnostics and backoff (i161)

The AIS card keeps the compact header status (`ERROR`, `DEGRADED`, or `OK`) and shows detailed connection information below **Area / Limits**. The panel distinguishes AISStream HTTP 503 responses from silent WebSocket handshake failures and reports the last successful connection, last attempt, next retry, backoff attempt, and cached-vessel stale retention. The API key is never included in status or logs. Reconnect attempts use exponential backoff with jitter and recover automatically when AISStream becomes available.

## NWS 80% overlap clustering (i161)

After the existing same-hazard dissolve, active NWS polygons are compared by same-area coverage. When `intersection area / smaller polygon area >= 0.80`, the polygons are published as one union geometry even when the hazard types differ. The merged object contains all distinct alert labels, headlines, descriptions, instructions, severity/timing fields, and source alert IDs. The highest-severity active member controls the fill and outline color. Cluster membership is deterministic; when members update or expire, the existing UID lifecycle registry retires superseded shapes.


## NWS clustered raster publication and cleaner-collapse bypass (i174)

i174 fixes the confirmed i173 failure in which private GEOS `CoverageCleaner` collapsed one or more terrestrial exact-membership partitions and stopped the approved raster fabric before it ran. Cleaner output is now diagnostic only. The validated exact-membership partitions remain the authoritative geometry and provenance input, and the shared owner grid resolves overlap, seam, gap, and exclusive-class ownership during rasterization.

The raster stage splits disconnected multipolygon parts and geographically separated alerts into independent spatial clusters. The cluster join distance includes the sigma-1.5 Gaussian influence radius, seam-closing range, and safety margin, so polygons that can influence one another remain in one shared fabric while California, Alaska, East Coast, and other distant alert regions never allocate one mostly empty national grid. A failure is isolated to its cluster rather than replacing successful raster output from every region.

The approved profile remains a 500-meter base grid, Gaussian sigma 1.5, 4x supersampling, and 125-meter output cells. Every occupied cell receives exactly one display class and one domain. Terrestrial and marine processing remains exclusive, output geometry must be valid, all source records must survive in metadata, and same-domain overlap must remain zero. Status preserves the precise failure stage rather than overwriting it with a generic fallback reason.

The corrected display generation uses `TAKGATE-NWS-V43-POLY-*`. Installation and runtime cleanup retire V39 through V42 objects. The last-known-good schema is `nws-coverage-v7`.

## NWS shared Gaussian raster display fabric (i173)

i173 keeps the exact domain-separated alert-membership fabric as authoritative metadata, then generates a deliberately generalized display boundary from one shared raster classification. Terrestrial and marine coverage remain mutually exclusive. Connected polygons with the same CAP severity and dominant TAK Gateway display rank may share one combined display component even when their NWS event names differ; the popup notes retain every contributing alert ID, affected-zone ID, timing field, description, instruction, source UID, and provenance record.

The approved production profile is a 500-meter base grid with two bounded seam-closing passes, enclosed-gap filling up to 100 square kilometers, Gaussian sigma 1.5, 4x supersampling, and 125-meter output cells. Every occupied fine-grid location is assigned to exactly one class in exactly one domain before vectorization. The resulting polygons therefore have matching shared boundaries with no same-domain gap or overlap. The runtime blocks the generalized publication and falls back to validated source geometry or the last-known-good cache if NumPy is unavailable, the fine grid exceeds the safety limit, any occupied cell is unassigned, source metadata is lost, output geometry is invalid, or same-domain overlap is detected.

The display generation uses `TAKGATE-NWS-V42-POLY-*`. Installation and runtime cleanup retire V39, V40, and V41 NWS objects. The last-known-good schema is `nws-coverage-v6`. Required packages are `python3-shapely`, `python3-numpy`, and the private GEOS 3.14.1 coverage runtime installed by TAK Gateway.

## NWS pre-membership same-hazard dissolve (i172)

i172 dissolves connected source polygons before exact alert-membership overlay when they share the same normalized hazard/event, CAP severity, and coverage domain. Differing alert IDs and affected-zone IDs are retained in merged metadata but no longer prevent adjacent zones from becoming one visual component. Exact shared boundaries are removed by topology-safe union; long near-coincident boundaries continue to use the bounded i171 100-meter gap and 500-meter aligned-edge qualification. Disconnected components, real gaps, different severities, different hazards, and every land/marine boundary remain separate. The 80%-of-smaller-polygon cross-hazard merge executes after this same-hazard dissolve. The last-known-good cache schema is `nws-coverage-v5`.

## NWS tolerant shared-boundary merging (i171)

i171 extends same-hazard/same-severity merging to canonical zone polygons whose common edge is slightly non-identical. Within one coverage domain, two polygons may be treated as sharing a boundary when their gap is no more than 100 meters and at least 500 meters of each boundary runs symmetrically within that tolerance. Only those qualified same-hazard components receive the tiny seam-closing operation; the exact source union is retained in full. True gaps, short point proximity, disconnected components, and every land/marine boundary remain separate. The 80%-of-smaller-polygon rule for different hazards remains unchanged.

## NWS controlled hazard/overlap merging (i170)

i170 keeps marine and terrestrial NWS coverage in separate domains, then consolidates display polygons using two deterministic rules. Touching or overlapping polygons merge when their normalized hazard set and severity are identical. Different hazards merge only when their intersection covers at least 80% of the smaller polygon; the merged geometry is the full union and uses the most severe product's color. Combined labels list unique hazards in severity-first deterministic order.

The final renderer uses a 2 px stroke at 0.8 opacity and a 0.05 fill opacity. Alert IDs, affected-zone provenance, timing, and source membership remain attached to merged objects.

## NWS domain separation and exact product membership (i169)

i169 preserves useful polygon consolidation without flattening unrelated products across one connected component. NWS geometries are classified before reconciliation: marine/offshore forecast zones are processed independently from terrestrial and coastal-land zones, so touching at the shoreline cannot create one mixed ocean/land object.

Within each domain, the runtime overlays source polygons into disjoint regions keyed by the exact active-alert membership set. Products covering the same exact NWS zone are combined, partial overlaps become separate product-combination regions, and adjacent regions are unioned only when both domain and membership match. Titles, labels, color/rank, alert IDs, and provenance are generated from each region's own members. This prevents marine warnings from being attached to land polygons and prevents Beach Hazards labels from appearing inland.

Corrected objects use the `TAKGATE-NWS-V41-POLY-*` UID generation. Installation and runtime retire discoverable V39/V40 objects, and the last-known-good cache schema is `nws-coverage-v2`; incompatible earlier membership caches are discarded.

## Gateway Data full-refresh tombstones and NWS V40 retirement (i168)

i168 makes full Gateway Data snapshots self-healing for clients that merge rather than replace source state. The API returns retained `deleted_uids` tombstones for UIDs that are not currently active on a full response, while incremental responses return only deletions newer than `since_revision` that were not superseded by a later upsert. Installation sanitizes the preserved snapshot before restart so invalid geometry is converted into durable tombstones immediately.

NWS polygons use the `TAKGATE-NWS-V40-POLY-*` generation. The external-source worker automatically discovers and deletes V39 NWS objects from the active UID registry and persisted snapshot, including the two confirmed malformed V39 objects that caused TAK Map/Leaflet `Invalid LatLng` render-loop failures. Cleanup results appear in the NWS source status fields.


## AIS dual-source WebSocket collection (i214)

The AIS Vessels source accepts AISstream.io and Open Waters AIScast simultaneously. The
Gateway merges valid positions by 9-digit MMSI, retains vessel static data between
connections, and publishes one CoT marker per MMSI. Position freshness uses the source
message timestamp when available; old snapshots cannot move vessels backwards.

`EXTSRC_AIS_VESSELS_CONNECTION_MODE=timed` preserves the i213 WebSocket session
window (default 45 seconds) and update interval (default 5 minutes). Set it to
`continuous` to keep both WebSocket connections up and reconnect after failures.
The UI selector is under **External Sources > AIS Vessels > Connection**.
Open Waters `wss://ais.openwaters.io/v1/stream` supports anonymous subscriptions
subject to geographic coverage limits; an optional personal token is configured as
`EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN`. The AISstream API key remains separate.
Existing saved configuration values are not changed by the installer; an existing
Max Vessels setting of 100 is retained until changed in the UI. For better coverage,
increase the limit based on available CPU/network capacity. Both feeds may carry the
same upstream signals; coverage is not guaranteed.

Per-provider status and latest message timestamps appear in the AIS connection
status diagnostics. Cache is persisted in the Gateway state directory. Positions expire
using the configured vessel stale age, not the end of a collection window.
