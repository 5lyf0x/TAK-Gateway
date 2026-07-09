# TAK Gateway

**TAK Gateway** is a headless Linux gateway for TAK / ATAK environments. It is designed to connect OpenTAKServer, ATAK end-user devices, external situational awareness sources, replay recordings, basemap packages, and optional Meshtastic integration through one deployable gateway service.

TAK Gateway is intended for small-team, mobile, field, lab, and self-hosted TAK deployments where a lightweight Linux server or Raspberry Pi-style system needs to bridge multiple feeds into TAK clients.

---

## Key Features

### OpenTAKServer Integration

TAK Gateway can connect to an existing OpenTAKServer deployment and publish supported data sources into the TAK environment.

Useful for:

- Centralizing external feed publishing
- Keeping gateway automation separate from normal user accounts
- Running TAK-related integrations from a headless Linux server
- Supporting mobile or self-hosted TAK deployments

### Direct EUD Feed

TAK Gateway includes a Direct EUD Feed so ATAK clients can receive CoT data directly from the gateway.

Useful for:

- Sending gateway-generated CoT directly to ATAK devices
- Supporting deployments where some feeds should bypass the TAK server
- Providing a direct distribution path for selected data
- Supporting replay playback to connected EUDs

### External Sources

TAK Gateway can ingest and publish external situational awareness sources as TAK CoT.

Supported source categories include:

- USGS Earthquakes
- NWS Weather Alerts
- NIFC Fire Perimeters
- NASA FIRMS Active Fires
- NHC Storms
- AIS Vessels
- ADS-B Aircraft

External source publishing can be configured with options such as source enable/disable, refresh timing, range radius, stale time, output mode, and source-specific filters.

Useful for:

- Adding live hazard and awareness data to ATAK
- Publishing weather, fire, earthquake, aircraft, and vessel data
- Supporting mobile-area monitoring based on configured range
- Separating source behavior by output path

### AIS Vessel Tracking

TAK Gateway supports AIS vessel publishing with configurable vessel filtering.

Useful for:

- Displaying maritime traffic in TAK clients
- Filtering vessel types by category
- Reducing map clutter
- Supporting coastal, harbor, river, and maritime monitoring use cases

### ADS-B Aircraft Publishing

TAK Gateway supports ADS-B aircraft publishing using supported aircraft data feeds.

Useful for:

- Displaying aircraft on ATAK clients
- Monitoring aircraft near a configured center/range
- Supporting tactical, quiet, military, helicopter, or watchlist-focused profiles
- Reducing unnecessary aircraft clutter on the map

### Replay Mode

TAK Gateway includes Replay Mode for recording and replaying gateway CoT traffic.

Replay Mode supports:

- Recording supported gateway traffic
- Retaining replay data by configured recorded-duration and storage limits
- Listing available replay periods
- Playback from recorded periods
- Custom replay windows
- Playback speed controls
- Play, pause, back, stop, and clear controls
- Source selection for recorded data
- Replay output through Direct EUD Feed

Useful for:

- Reviewing previous operational activity
- Replaying gateway-generated TAK data to ATAK clients
- Training and after-action review workflows
- Testing feed behavior without waiting for new live events
- Preserving recent situational awareness history

### TAK Basemap Package Tools

TAK Gateway includes tools for preparing and distributing TAK basemap packages.

Useful for:

- Distributing ATAK-compatible basemap packages
- Managing built-in and custom basemap sources
- Supporting offline or field map workflows

### Meshtastic Support

TAK Gateway includes optional Meshtastic integration support.

Useful for:

- Bridging selected TAK-related communication or data workflows with Meshtastic
- Supporting field communications where mesh radios are part of the deployment
- Keeping Meshtastic integration configurable from the gateway

### Secure Web GUI Access

TAK Gateway includes a secure browser-based setup interface for configuration and management.

Security model:

- HTTPS access
- Browser client certificate requirement
- Linux username/password authentication
- Linux group-based authorization
- SSH/console recovery command support

Useful for:

- Managing the gateway from another computer, phone, or tablet
- Avoiding the need for a desktop environment on the server
- Restricting access to authorized operators
- Keeping setup and runtime configuration manageable on headless Linux systems

### Headless Linux Deployment

TAK Gateway is designed to run on Linux without a desktop environment.

Useful for:

- Raspberry Pi-style deployments
- Small mobile TAK servers
- Vehicle-mounted gateway systems
- Remote/headless servers
- Low-power field hardware

---

## Common Use Cases

TAK Gateway can be used for:

- Mobile TAK / ATAK gateway deployments
- OpenTAKServer companion services
- Direct feed publishing to ATAK clients
- External source monitoring and TAK publishing
- Aircraft and vessel awareness
- Weather, fire, earthquake, and storm awareness
- Replay recording and playback
- Training and after-action review
- Headless TAK server support infrastructure

---

## Accessing the Web GUI

After installation, access the secure Web GUI from another device on the same network:

```text
https://<server-ip>:9443/setup
```

The Web GUI requires:

1. A trusted TAK Gateway browser/client certificate
2. A valid Linux username and password
3. The Linux user must be authorized for TAK Gateway Web GUI access

---

## Runtime Services

TAK Gateway installs and manages gateway services for configured functions such as:

- Setup Web GUI
- Direct EUD Feed
- External source publishing
- Replay recording/playback support
- Optional integration services depending on enabled features

---

## Configuration

Most configuration is handled through the TAK Gateway Web GUI.

Typical configuration areas include:

- OpenTAKServer connection
- Direct EUD Feed
- External Sources
- AIS
- ADS-B
- Replay Mode
- TAK Basemaps
- Meshtastic
- Web GUI authentication

---

## Replay-to-TAK Map Planning

TAK Gateway replay data is planned to support future TAK Map integration through a read-only replay API.

Planned direction:

- TAK Gateway exposes authenticated replay period and replay data endpoints
- TAK Map connects directly to TAK Gateway over HTTPS
- Replay data is rendered client-side in TAK Map
- Replay objects stay separate from live TAK objects
- No replay write-back to OTS
- EUD replay remains Direct Feed

This is planned for a future release.

---

## Notes

- TAK Gateway is intended for authorized TAK / ATAK environments.
- External data source availability depends on the upstream providers.
- Replay output to EUDs is handled through Direct EUD Feed.
- Secure Web GUI access requires proper certificate and Linux user setup.
- For best separation, use a dedicated OpenTAKServer account for gateway automation.

---

## Project Status

Initial public release: **v1.0.0**
