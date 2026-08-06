# Direct EUD Feed

The Direct EUD Feed lets ATAK/EUD clients connect directly to TAK Gateway.

The Gateway does not scan for EUD IPs. Instead, the EUD opens a connection to the Gateway. The Gateway keeps that socket and can write CoT data back to connected clients.

## Typical flow

```text
ATAK/EUD connects to TAK Gateway direct-feed port
Gateway accepts the socket
Gateway adds the client to the connected-client list
Gateway broadcasts selected CoT data to connected clients
```

## Config

```bash
DIRECT_FEED_ENABLE="true"
DIRECT_FEED_BIND="0.0.0.0"
DIRECT_FEED_PORT="4242"
DIRECT_FEED_TLS="off"
DIRECT_FEED_ALLOW_INBOUND_COT="false"
DIRECT_FEED_PRIORITY_PLI_ENABLE="true"
```

## ATAK/EUD setup

Add a TAK server/input connection pointing to the Gateway IP and direct feed port.

Example:

```text
Host: <gateway-ip>
Port: 4242
Protocol: TCP
```

## Inbound CoT security boundary

`DIRECT_FEED_ALLOW_INBOUND_COT="false"` disables general inbound processing, recording, relay, MeshChat handling, and commands. With `DIRECT_FEED_PRIORITY_PLI_ENABLE="true"`, the listener applies one narrow exception: it frames inbound CoT only to identify PLI for one of the five configured Priority Callsigns. Matching PLI is validated and stored solely for Priority Chain center resolution; unrelated inbound CoT is ignored.

Set `DIRECT_FEED_PRIORITY_PLI_ENABLE="false"` to restore byte-discard behavior before XML framing whenever full inbound CoT is also disabled. When `DIRECT_FEED_ALLOW_INBOUND_COT="true"`, the Gateway may process EUD PLI and relay messages from the dedicated configured MeshChat room. No text-channel commands are implemented.
