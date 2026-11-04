# TAK Gateway v1.1.0

TAK Gateway is a Linux-hosted data aggregation, tactical feed, and historical recording service for TAK-compatible clients. It can operate with TAK Map, TAK Rig, ATAK, XTAK, and configured TAK Server / OpenTAKServer deployments.

> **Version availability:** This overview covers validated features through **v1.1.0-i211** (a README refresh of i210). The GitHub `main` source tree and its existing GitHub Release are currently at **i192**; the i211 installation ZIP is supplied separately and has **not been published to GitHub**. Do not confuse the older GitHub release asset with i211.

## Features

- **Web Portal** – Browser-based setup and operational controls, protected by Linux/PAM administrator authentication.
- **Configure Security** – Independently require or allow optional client certificates for the Web Portal, Gateway Data API, Replay API, and Controller API.
- **Certificate-Free Data Reception** – Permit read-only Gateway Data access from trusted LAN/VPN networks without client certificates, using HTTP on port `8090` or HTTPS on port `9443`.
- **Certificate-Authenticated Connections** – Retain mutual-TLS client certificate authentication for supported APIs, with HTTPS server-certificate verification.
- **TAK Map Enrollment** – Optional SSH-based setup for the TAK Map service certificate, trust configuration, and protected Gateway integrations.
- **TAK Rig Certificate Enrollment** – Generate device-specific, password-protected PKCS#12 (`.p12`) certificate bundles with the Gateway CA certificate and reference connection settings. Manual TAK Rig import is supported; automatic ZIP enrollment is not yet implemented.
- **Issued Certificate Management** – View managed certificate identities, fingerprints, expiration and revocation status, and revoke certificates individually.
- **Gateway Data API** – Expose health, capabilities, source metadata, incremental snapshots, object revisions, and deletion tombstones for compatible clients.
- **Dynamic Source Discovery** – Automatically advertise active Source Extensions and their source status to TAK Map.
- **Direct EUD Feed** – Distribute tactical Cursor on Target (CoT) data to compatible clients over the configurable direct-feed service, including TCP port `4242`.
- **EUD Position Relay** – Relay validated device position reports among direct-feed clients while excluding the sender and enforcing a narrow inbound-CoT security policy.
- **OpenTAKServer-Aware Position Failover** – Suppress duplicate direct-feed position delivery only when a recipient is verifiably active on OpenTAKServer; restore direct-feed delivery when the OTS path is unavailable.
- **TAK Server / OpenTAKServer Integration** – Forward supported sources and tactical data to configured TAK infrastructure.
- **Priority Chain** – Resolve a dynamic geographic center from up to five ordered callsigns, with fallback coordinates, validation, and recovery controls.
- **External Source Management** – Individually configure data-source ranges, filters, refresh behavior, runtime status, and publishing destinations.
- **USGS Earthquake Monitoring** – Ingest and publish earthquake location, magnitude, and event details.
- **National Weather Service Alerts** – Process weather-alert polygons with configurable coverage, range, severity, raster resolution, and extent behavior.
- **NIFC Wildfire Perimeters** – Track wildfire perimeter geometry, incident grouping, authoritative timestamps, expiration, and removal of stale objects.
- **NASA FIRMS Fire Detections** – Publish supported satellite fire detections.
- **NOAA National Hurricane Center** – Track tropical cyclone activity and forecast-related geographic objects.
- **AIS Maritime Tracking** – Receive and publish supported maritime vessel positions and metadata.
- **ADS-B Aircraft Tracking** – Track aircraft with configurable range, altitude, and CIV/GOV/MIL/UNK publishing filters.
- **ADS-B Provider Failover** – Use Airplanes.live as the primary source and ADSB.lol as an automatic fallback, with recovery probing.
- **Source Extension Builder** – Configure additional HTTP/HTTPS, JSON, GeoJSON, and ArcGIS FeatureServer/MapServer sources without writing provider-specific code.
- **Source Extension Preview & Scheduling** – Analyze fields, filter data, style geometry, preview mapped objects, schedule updates, run sources manually, and retain last-known-good results.
- **Basemap & Weather Overlays** – Distribute supported imagery and overlays including Esri, NOAA Radar, RainViewer, NASA IMERG, and GOES satellite sources to compatible clients.
- **Historical Replay** – Record CoT activity in compressed, time-windowed chunks and browse historical periods without affecting the live source configuration.
- **Replay Search & Seek** – Search recorded object identifiers, callsigns, and metadata; seek within a selected period and reconstruct active object state at a timestamp.
- **Replay Recording Management** – Start/stop recording, rename or merge compatible periods, bulk-delete selected periods, and display actual recording gaps.
- **Replay Continuity & Retention** – Maintain quiet-interval recording chunks via a dedicated watchdog and enforce wall-clock retention while preserving genuine service outages.
- **Replay API** – Provide period, manifest, event, search, state, and compressed-chunk endpoints for compatible playback clients. Read-only certificate-free Replay access is optional and disabled by default.
- **Operational Diagnostics** – Expose source health, current connection and provider status, counts, warnings, and service-management information.

## Integrations

- **TAK Map** – Independently deployed browser-based tactical map. Uses Gateway Data for live external sources and the Replay API for historical playback. Recent TAK Map versions can use optional client-certificate authentication for these connections.
- **TAK Rig / XTAK / ATAK** – Compatible tactical clients can receive supported direct CoT feeds; use of Gateway Data or Replay APIs depends on client-specific integration.
- **TAK Server / OpenTAKServer** – Optional upstream/downstream TAK connectivity; existing certificate requirements for these services are independent of Gateway's client-facing security settings.

## Security notes

Certificate-free Gateway Data and, if enabled, Replay are **read-only** and restricted to trusted private-network address ranges. Every client on an allowed LAN/VPN segment may be able to read that data, even if an individual certificate has been revoked. Revocation blocks **certificate-authenticated** access, not deliberately certificate-free access.

The Web Portal still requires an authorized Linux username/password session. Disabling a *client* certificate requirement for HTTPS does **not** disable the Gateway's HTTPS server certificate or encryption. Plain HTTP and unencrypted direct CoT TCP should be used only on networks you control.

## Install

Download `tak-gateway-v1.1.0-i211.zip` into `~/Downloads`, then run:

```bash
cd ~/Downloads
unzip -o tak-gateway-v1.1.0-i211.zip -d tak-gateway-v1.1.0-i211
cd tak-gateway-v1.1.0-i211/tak-gateway-public-setup-v211
sudo ./install.sh
```

The installer is intended to update the existing Gateway deployment in place while preserving configured sources, security state, certificates, and recorded Replay data.

For deeper technical details, refer to `docs/SECURITY-POLICY.md`, `docs/CERTIFICATE-FREE-RECEIVING.md`, `docs/REPLAY-API.md`, and `docs/SOURCE-EXTENSIONS.md` in this source package. Release history is retained in `CHANGELOG.md`.
