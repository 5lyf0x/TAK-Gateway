# TAK Gateway Replay API

TAK Gateway Replay API v1 exposes recorded Replay Mode data for future TAK Map integration and testing.

The API is read-only. It does not write replay data back to OpenTAKServer and does not grant Web GUI admin access.

## Authentication

Replay API access is account-less and certificate-based.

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

Short missing-chunk gaps are stitched into one logical replay period so a service restart while recording can still appear as one recording to TAK Map. The default gap stitching tolerance is controlled by `TAKGW_REPLAY_PERIOD_GAP_TOLERANCE_SECONDS`.

## Persistent period index (i160)

TAK Gateway maintains `/var/lib/tak-gateway/replay-period-index.sqlite3` as the authoritative period/chunk metadata index. Upgrades preserve the existing index and do not rebuild it during installation. A clean installation initializes an empty index. Service startup performs recovery validation and rebuilds only when the index is missing or inconsistent. Active recording writes, retention cleanup, explicit period deletion, and storage clearing update the index incrementally.

`GET /api/replay/v1/periods` reads the index directly and does not scan compressed JSONL chunks or enumerate the Replay archive. The health response includes `period_index` status, and capabilities advertise `period_index: true`. A controlled background rebuild is used only when recovery is required; normal API requests do not wait for it.
