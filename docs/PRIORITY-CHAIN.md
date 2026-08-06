# Priority Chain

TAK Gateway i192 provides one shared Priority Chain for the dynamic geographic center used by ADS-B and selected External Sources. The existing TAK Server/OpenTAKServer and Direct EUD Feed publication modes remain unchanged.

## Web GUI

The full-width, two-column **Priority Chain** card provides:

- A chain name and combined fallback `latitude, longitude` field.
- Up to five ordered, draggable Priority Callsigns displayed in lowercase, with live status and position age.
- Source selection for ADS-B, USGS, NWS, NIFC, NASA FIRMS, AIS, and NHC.
- Current Active Center and Resolved Center status, coordinate copy actions, and a card-width map for selecting or viewing a location. Map views and a bounded tile cache persist only for the current tab session.
- Configurable live and last-known freshness limits.
- Invalid-coordinate and sudden-movement validation.
- Daily resolution-history text files with Web GUI date selection and download.

A checked source follows the dynamic Priority Callsign center. An unchecked source retains its existing fixed-center behavior: most sources use the Priority Chain fallback, while a valid NIFC manual center remains available from the NIFC source card. Existing source output, filtering, range, refresh, and OpenTAKServer/Direct Feed settings remain authoritative.

## Resolution order

The resolver evaluates the five configured callsigns in order. A position is eligible when it has passed validation and is within the configured live age, or within the last-known age when last-known positions are allowed.

- Initial startup selects the highest eligible callsign immediately.
- When the active callsign becomes invalid, unavailable, or too old, the resolver switches downward immediately.
- Returning to a higher-priority callsign requires three consecutive valid PLI updates. This stability rule is fixed in the backend and is not exposed in the Web GUI.
- When no callsign is eligible, the configured fallback is used.
- When no callsign and no valid fallback are available, centered source collection waits without publishing a fabricated location.

## Position validation

Invalid latitude/longitude values can be rejected. Large movement jumps can also be rejected when the distance from the last accepted point exceeds the configured threshold. When **Require valid updates after a rejected jump** is enabled, a configurable number of mutually consistent updates is required before a rejected jump location becomes authoritative. When it is disabled, a jump outside the configured limit remains rejected until a later PLI returns within the allowed movement distance from the last accepted position. A rejected current PLI makes that callsign immediately ineligible; its prior accepted coordinates remain in state only for diagnostics and history.

## Direct Feed PLI intake

General inbound Direct Feed CoT remains disabled by default. `DIRECT_FEED_PRIORITY_PLI_ENABLE="true"` enables a narrow exception that examines inbound CoT only to identify PLI belonging to one of the five configured Priority Callsigns. Matching PLI is validated and stored for center resolution. Unrelated inbound CoT is ignored and is not recorded, relayed, executed, or sent to MeshChat.

The live Priority Callsign status therefore requires those EUDs to connect to the Direct EUD Feed. When no matching Direct Feed PLI is available, the resolver uses eligible last-known data or the fallback. OpenTAKServer publication remains available for the resulting Gateway source data, but i192 does not subscribe to OpenTAKServer as an inbound PLI source.

## State and history

Configuration remains in the existing migration-compatible state file:

```text
/var/lib/tak-gateway/adsb-center.json
```

Validated PLI and resolver status are stored under `/var/lib/tak-gateway`. Resolution history is written as one local-date text file per day:

```text
/var/log/tak-gateway/priority-chain-history/priority-chain-resolution-YYYY-MM-DD.txt
```

History records center activation, switching, rejected positions, and recovery events. The authenticated Web GUI can view and download these files.
