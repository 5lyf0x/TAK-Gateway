# TAK Gateway v1.1.0-i214 — AIS dual-source and connection modes

- Source baseline: v1.1.0-i213. No unrelated changes to normal Gateway services.
- External Sources > AIS: connection mode selector. Existing installs default to Timed (WebSocket collection window + update interval); Continuous keeps sockets alive and reconnects with bounded backoff.
- Independent AISstream.io and Open Waters AIScast native-v1 WebSocket receivers; second feed may run without a token within published anonymous limits.
- Shared MMSI-indexed registry with per-vessel position timestamps, provider provenance and static-data enrichment; no clearing a vessel merely because one collection window missed it.
- Class A and Class B position messages and static/voyage records included; advertised limit configurable. AIS public features remain one marker per MMSI.
- Source status captures per-provider states/received messages; persistence under Gateway state directory.
- i213 configuration and application state remain in place; no secrets embedded in source ZIP.
- Safety: provider runtime comparison uses actual report timestamps when available; AISstream UTC timestamps parsed where possible. More recent positions take priority; old replay positions cannot move a vessel backwards.
- Not yet tested live on deployed Raspberry Pi with both WebSocket providers; verify provider coverage and external service limits there. No SLA implied.
