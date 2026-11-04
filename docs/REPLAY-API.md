# TAK Gateway Replay API

TAK Gateway Replay API v1 exposes recorded Replay Mode data for future TAK Map integration and testing.

The API is read-only. It does not write replay data back to OpenTAKServer and does not grant Web GUI admin access.

## Authentication

Replay API access requires an authorized client certificate by default. **Configure Security** can alternatively allow read-only GET access without a client certificate from trusted LAN/VPN client addresses. HTTPS still uses the server certificate.

A Replay API client certificate is separate from a Web GUI admin certificate. The certificate is authorized only for the read-only Replay API scope:

```text
replay-read
```

Create a Replay API client certificate on the TAK Gateway host:

```bash
sudo tak-gateway-auth create-replay-client-cert tak-map-mobile-server --gateway-url https://<server-ip>:9443
```

Useful management commands:

```bash
sudo tak-gateway-auth list-replay-clients
sudo tak-gateway-auth revoke-replay-client tak-map-mobile-server
```

The generated `.p12` bundle must be imported into the browser or operating system certificate store used by the TAK Map client. The browser handles client-certificate presentation during HTTPS requests.

## Base URL

```text
https://<server-ip>:9443/api/replay/v1
```

## CORS

For TAK Map browser clients hosted on a different origin, set a comma-separated allowlist in `/etc/tak-gateway/replay.env`:

```bash
TAKGW_REPLAY_API_CORS_ORIGINS="https://192.0.2.50:9443,https://tak-map.local"
```

CORS is only used for `/api/replay/v1/*` and only supports read-only methods:

```text
GET, OPTIONS
```

## Endpoints

### Health

```text
GET /api/replay/v1/health
```

Returns basic API status, version, and authentication scope.

### Capabilities

```text
GET /api/replay/v1/capabilities
```

Returns supported Replay API features and source names.

### Periods

```text
GET /api/replay/v1/periods
```

Returns available replay periods with start/end time, duration, recorded sources, event count, chunk count, and size.

### Manifest

```text
GET /api/replay/v1/manifest?period_id=<period-id>
```

Returns chunk metadata for a selected replay period.

### Chunk

```text
GET /api/replay/v1/chunk?chunk_id=<chunk-id>
```

Returns one replay chunk as gzip-compressed JSONL.

Response headers include:

```text
Content-Type: application/x-ndjson; charset=utf-8
Content-Encoding: gzip
X-TAKGW-Chunk-ID: <chunk-id>
X-TAKGW-Chunk-Start: <start-utc>
X-TAKGW-Chunk-End: <end-utc>
X-TAKGW-Sources: <comma-separated-sources>
```

This endpoint is intended for client-side TAK Map replay workers. TAK Gateway serves the recorded chunk while the TAK Map browser client performs parsing, indexing, timeline playback, and map rendering.

### Events

```text
GET /api/replay/v1/events?start=<utc>&end=<utc>&sources=eud_pli,adsb,ais&limit=5000
```

Returns matching replay records as JSON. This endpoint is useful for testing and small selected windows. For TAK Map playback, prefer the manifest/chunk workflow so the browser client performs the heavy replay work.

## Design Notes

- Replay API is read-only.
- Replay API uses account-less client-certificate trust.
- Replay API clients do not receive Web GUI admin access.
- TAK Map should render replay data on a separate Replay layer.
- Replay objects should never be mixed with live TAK objects.
- Replay API data should not be written back into OpenTAKServer.
- EUD replay remains Direct Feed.


## i207 WebGUI bulk-delete route and gap presentation

The authenticated setup WebGUI now explicitly accepts `POST /replay-delete-periods`, fixing the i206 route-registration omission. The endpoint continues using the existing exact-period delete implementation and returns JSON success/error payloads. Playback gap rows are a WebGUI presentation feature derived from each adjacent period's actual UTC bounds; they do not create new Replay API objects or alter period identity.


## i206 Replay entry management

i206 keeps physical recorder continuity authoritative for period boundaries and explicitly treats ADS-B provider fallback/failback as source-state changes rather than recording boundaries. New post-upgrade Playback entries receive durable creation-time names. The Web GUI can delete multiple exact logical periods in one operation; the backend removes only the selected periods' chunks and related index/checkpoint/identity metadata.

## i205 strict retention and genuine-gap periods

`TAKGW_REPLAY_RETENTION` is enforced as wall-clock history. A `14D` configuration removes 15-minute chunks whose start boundary is older than the rounded-forward 14-day cutoff, updates the persistent Replay period/search index, and invokes the existing fail-safe state-checkpoint pruning path. The current retained period start therefore rolls forward with time even when the original recording session began earlier.

The i204 continuity watchdog remains responsible for explicit zero-event chunks during healthy quiet/source-outage intervals. If an interval is physically absent despite recording remaining enabled, i205 treats that as genuine recorder/server coverage loss and returns separate Replay periods. Separate segments from the same durable recording session receive distinct period identities.

## i204 recording-session continuity

i204 introduced persisted recording-session identity and the independent Replay continuity watchdog. Quiet intervals can exist as zero-event chunks without fabricated CoT records, and genuine watchdog/server outages are never backfilled. i205 supersedes i204 period grouping by treating those physically missing intervals as real Playback boundaries instead of merging them solely because the session flag stayed active.

## v111 period gap metadata

Replay API period and manifest responses may include:

```json
{
  "has_gaps": true,
  "gaps": [
    {
      "start_utc": "2026-07-10T09:44:12+00:00",
      "end_utc": "2026-07-10T09:44:20+00:00",
      "duration_seconds": 8,
      "reason": "recording_gap_or_service_restart"
    }
  ]
}
```

In i205, a missing 15-minute recorder chunk is not stitched across: it represents genuine recorder/server coverage loss and becomes a Playback boundary. `TAKGW_REPLAY_PERIOD_GAP_TOLERANCE_SECONDS` remains only a small adjacency/jitter tolerance for neighboring indexed windows; it does not bridge an absent chunk.

## Persistent period index (i160)

TAK Gateway maintains `/var/lib/tak-gateway/replay-period-index.sqlite3` as the authoritative period/chunk metadata index. Upgrades preserve the existing index and do not rebuild it during installation. A clean installation initializes an empty index. Service startup performs recovery validation and rebuilds only when the index is missing or inconsistent. Active recording writes, retention cleanup, explicit period deletion, and storage clearing update the index incrementally.

`GET /api/replay/v1/periods` reads the index directly and does not scan compressed JSONL chunks or enumerate the Replay archive. The health response includes `period_index` status, and capabilities advertise `period_index: true`. A controlled background rebuild is used only when recovery is required; normal API requests do not wait for it.


## Search (i193)

`GET /api/replay/v1/search?period_id=<period-id>&q=<query>&limit=50` searches the entire selected recording using the persistent Replay identity index. Enabled fields are ADS-B flight/callsign, ICAO/hex, registration, owner/operator, aircraft type/model, EUD callsign/UID, vessel name, and AIS callsign. Results include historical aliases and seekable appearance windows. Search is read-only and does not write back to TAK.


## Stable period identity (i194)

`GET /api/replay/v1/periods` now returns `id` / `stable_id` as a persistent `rp-...` identity stored in `replay-period-index.sqlite3`. The response also includes `legacy_id` for compatibility with i193 and older clients. The stable ID does not change when an active recording grows or its end boundary is reconciled. Search and manifest resolution accept either identity. Search responses include `period_start_utc` and `period_end_utc` with the current resolved bounds.


## State at time (i195)

`GET /api/replay/v1/state?period_id=<stable-id>&at=<UTC timestamp>` returns the authoritative active Replay object state at one timestamp. The endpoint is read-only and uses persistent 15-minute state checkpoints plus only the delta from the nearest checkpoint. Responses include the canonical period ID, period bounds, checkpoint timestamp/age, delta event count, object/source counts, and the active event records. Objects deleted before the target or whose CoT `stale` time has expired are omitted.


## Independent Replay maintenance and persistent lineage (i196)

The lightweight period/chunk index is independently usable before Replay Search and state-checkpoint maintenance finishes. `GET /api/replay/v1/periods` remains available during supplemental maintenance and includes separate `maintenance.search_index` and `maintenance.state_checkpoints` status.

`GET /api/replay/v1/state` never performs a large checkpoint rebuild synchronously. While checkpoints are unavailable it returns HTTP 503 with `rebuilding: true` and `reason: state_checkpoints_rebuilding`, allowing clients to show a non-fatal preparing state and retry later. Checkpoint serialization/compression occurs outside the shared period-index lock.

Replay schema v6 stores durable recording lineage and period identity aliases. Canonical `rp-...` IDs issued before an index rebuild remain resolvable when reconciliation adjusts the first or last chunk boundary of the same logical recording.
