# Meshtastic MeshChat Bridge

TAK Gateway i185 provides a two-way text relay between one configured Meshtastic channel and one dedicated ATAK GeoChat room. The bridge does not accept or execute commands.

## Requirements

The installer creates `/opt/tak-gateway/meshtastic-venv` and installs the pinned Meshtastic Python runtime. The bridge supports a USB serial radio or a Meshtastic TCP interface.

## Configuration

Configure the bridge in the Web GUI or `/etc/tak-gateway/meshtastic.env`:

```bash
MESHTASTIC_ENABLE="true"
MESHTASTIC_CONNECTION="serial"
MESHTASTIC_SERIAL_DEVICE="/dev/ttyUSB0"
MESHCHAT_ENABLE="true"
MESHCHAT_CHANNEL_NAME="MeshChat"
MESHCHAT_CHANNEL_INDEX="2"
MESHCHAT_IGNORE_LONGFAST="true"
MESHCHAT_TRUSTED_NODES=""
```

For TCP, set `MESHTASTIC_CONNECTION="tcp"`, `MESHTASTIC_TCP_HOST`, and `MESHTASTIC_TCP_PORT`.

## Relay behavior

- Meshtastic text received on the configured channel is published to ATAK in the dedicated room.
- ATAK text in that exact room is queued durably under `/var/lib/tak-gateway/meshtastic-outbox` and transmitted to the configured Meshtastic channel.
- The default LongFast channel can be ignored.
- When `MESHCHAT_TRUSTED_NODES` is non-empty, only the listed comma-separated node IDs are relayed into ATAK.
- Loop-prevention markers keep bridged messages from returning to their source transport.
- Long outbound text is split on UTF-8-safe boundaries.

ATAK-to-Meshtastic relay requires `DIRECT_FEED_ALLOW_INBOUND_COT="true"`. When inbound CoT is disabled, the Direct Feed listener discards incoming chat before parsing it.

## Status

Runtime status is written to `/var/lib/tak-gateway/meshtastic-status.json`. Logs are available with:

```bash
sudo journalctl -u tak-gateway-meshtastic-geochat.service -f -l
```
