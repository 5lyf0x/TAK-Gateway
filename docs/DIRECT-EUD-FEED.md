# Direct EUD Feed

The Direct EUD Feed lets ATAK/EUD clients connect directly to TAK Gateway.

The Gateway does not scan for EUD IPs. Instead, the EUD opens a connection to the Gateway. The Gateway keeps that socket and can write CoT data back to connected clients.

## Typical flow

```text
ATAK/EUD connects to TAK Gateway direct-feed port
Gateway accepts the socket
Gateway adds the client to the connected-client list
Gateway broadcasts selected CoT data to connected clients
Validated EUD PLI received from one client is relayed to the other connected EUDs
```

## Config

```bash
DIRECT_FEED_ENABLE="true"
DIRECT_FEED_BIND="0.0.0.0"
DIRECT_FEED_PORT="4242"
DIRECT_FEED_TLS="off"
DIRECT_FEED_ALLOW_INBOUND_COT="false"
DIRECT_FEED_EUD_PLI_RELAY_ENABLE="true"
DIRECT_FEED_EUD_PLI_FAILOVER_ENABLE="true"
DIRECT_FEED_EUD_PLI_OTS_EVIDENCE_SECONDS="20"
DIRECT_FEED_EUD_PLI_FAILBACK_GRACE_SECONDS="20"
DIRECT_FEED_PRIORITY_PLI_ENABLE="true"
```

## OTS-aware PLI failover

When `DIRECT_FEED_EUD_PLI_FAILOVER_ENABLE="true"`, the Direct Feed runtime maintains a lightweight observation connection to the configured TAK Server / OpenTAKServer. The observer uses the existing `TAK_SERVER_HOST`, `TAK_SERVER_PORT`, protocol, CA, client certificate, and key settings. It does not make OTS reachability alone authoritative.

Each 4242 EUD identifies itself when it sends normal PLI. The observer independently learns live EUD UIDs visible on OTS. Gateway suppresses a duplicate 4242 PLI delivery only when **both** the source UID and that specific 4242 recipient UID have fresh OTS evidence. This preserves Direct Feed delivery to clients that are not connected to OTS and preserves delivery of sources whose OTS path is unavailable.

Failover states are:

- **OTS Primary** - observer connected and failback grace complete; evidence-based per-recipient duplicate suppression is active.
- **Transition** - OTS has reconnected, but Direct Feed continues relaying all PLI while the 20-second failback grace repopulates path evidence.
- **Direct Feed Fallback** - OTS observer is unavailable/not configured, or failover is disabled. 4242 PLI relay operates normally. OTS loss enters this mode immediately.

The default OTS UID evidence lifetime is 20 seconds. If either source or recipient evidence ages out, Gateway resumes the 4242 delivery rather than risking a missing PLI path.


## WebGUI runtime status

The Direct EUD Feed Runtime card presents live status in three compact groups:

- **Service** - Installed, Running, Listening, and connected Clients.
- **PLI Relay** - EUD PLI Relay, active PLI Failover mode, Cached EUDs, Direct Deliveries, and OTS Duplicates Suppressed.
- **OTS Observer** - observer connection state and recently observed OTS EUD count.

This is a presentation layer over the existing runtime status file and does not alter Direct Feed or failover behavior.


## ATAK/EUD setup

Add a TAK server/input connection pointing to the Gateway IP and direct feed port.

Example:

```text
Host: <gateway-ip>
Port: 4242
Protocol: TCP
```

## Inbound CoT security boundary

`DIRECT_FEED_ALLOW_INBOUND_COT="false"` continues to disable general inbound processing, MeshChat handling, routes, shapes, arbitrary CoT relay, and commands. Two narrow PLI exceptions are available:

- `DIRECT_FEED_EUD_PLI_RELAY_ENABLE="true"` validates normal ground EUD PLI, caches the latest accepted PLI by UID, immediately forwards it to the other connected EUDs, seeds newly connected EUDs from the live cache, refreshes cached PLI every 10 seconds, and expires it after 180 seconds without a source update. The sender socket is excluded from relay. Live PLI relay is suppressed during Replay playback so historical playback is not mixed with live markers.
- `DIRECT_FEED_PRIORITY_PLI_ENABLE="true"` feeds validated PLI for configured Priority Callsigns into Priority Chain center resolution.

Heartbeat (`t-x-c-t`), chat, routes, shapes, commands, and other unrelated inbound CoT are not relayed by the EUD PLI path. Set both narrow PLI options false to restore byte-discard behavior before XML framing whenever full inbound CoT is also disabled. When `DIRECT_FEED_ALLOW_INBOUND_COT="true"`, the Gateway may additionally process messages from the dedicated configured MeshChat room. No text-channel commands are implemented.
