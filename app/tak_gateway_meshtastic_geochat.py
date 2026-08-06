#!/usr/bin/env python3
"""Two-way Meshtastic MeshChat bridge for TAK Gateway.

Relays a configured Meshtastic text channel into a dedicated ATAK GeoChat room
and relays that room back to Meshtastic through a durable local outbox. This
runtime intentionally implements no chat commands or administrative controls.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import signal
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from tak_gateway_runtime_common import (
    MESH_ENV,
    STATE_DIR,
    ensure_runtime_dirs,
    parse_env,
    bool_env,
    atomic_write_json,
    now_iso,
    send_to_direct_feed,
    xml_attr,
    xml_text,
)

STATUS = STATE_DIR / "meshtastic-status.json"
OUTBOX = STATE_DIR / "meshtastic-outbox"
DEFAULT_SERIAL_DEVICE = "/dev/serial/by-id/usb-Silicon_Labs_CP2102_USB_to_UART_Bridge_Controller_0001-if00-port0"
MAX_TEXT_BYTES = 180
RECONNECT_SECONDS = 5

running = True
interface = None
interface_lock = threading.RLock()
status_lock = threading.RLock()
status: Dict[str, Any] = {
    "started": now_iso(),
    "updated": now_iso(),
    "state": "starting",
    "connected": False,
    "commands_enabled": False,
    "rx_count": 0,
    "tx_count": 0,
    "rejected_node_count": 0,
    "ignored_channel_count": 0,
    "outbox_error_count": 0,
    "last_rx": "",
    "last_tx": "",
    "last_error": "",
    "heard_nodes": {},
}


def write_status(**updates: Any) -> None:
    with status_lock:
        status.update(updates)
        status["updated"] = now_iso()
        atomic_write_json(STATUS, dict(status))


def normalize_node_id(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if text.startswith("!"):
        return text
    try:
        return f"!{int(text):08x}"
    except Exception:
        return text


def packet_node_id(packet: Dict[str, Any]) -> str:
    value = packet.get("fromId")
    if value:
        return normalize_node_id(value)
    value = packet.get("from")
    if isinstance(value, int):
        return f"!{value:08x}"
    return normalize_node_id(value)


def packet_channel(packet: Dict[str, Any]) -> Optional[int]:
    value = packet.get("channel")
    if value is None:
        value = (packet.get("decoded") or {}).get("channel")
    try:
        return int(value)
    except Exception:
        return None


def decoded_text(packet: Dict[str, Any]) -> str:
    decoded = packet.get("decoded") or {}
    for value in (decoded.get("text"), decoded.get("payload"), (decoded.get("data") or {}).get("text"), (decoded.get("data") or {}).get("payload")):
        if isinstance(value, bytes):
            text = value.decode("utf-8", "ignore").strip()
        else:
            text = str(value or "").strip()
        if text:
            return text
    return ""


def trusted_node_set(env: Dict[str, str]) -> set[str]:
    raw = str(env.get("MESHCHAT_TRUSTED_NODES", "") or "")
    return {normalize_node_id(item) for item in raw.replace(";", ",").split(",") if normalize_node_id(item)}


def node_name(node_id: str) -> str:
    with interface_lock:
        iface = interface
    try:
        node = (getattr(iface, "nodes", {}) or {}).get(node_id, {}) if iface else {}
        user = node.get("user", {}) or {}
        return str(user.get("longName") or user.get("shortName") or node_id)
    except Exception:
        return node_id


def chunk_utf8_text(text: str, max_bytes: int = MAX_TEXT_BYTES) -> List[str]:
    """Split text without breaking UTF-8 characters."""
    words = str(text or "").split()
    if not words:
        return []
    chunks: List[str] = []
    current = ""
    for word in words:
        candidate = word if not current else f"{current} {word}"
        if len(candidate.encode("utf-8")) <= max_bytes:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        raw = word
        while len(raw.encode("utf-8")) > max_bytes:
            cut = len(raw)
            while cut > 1 and len(raw[:cut].encode("utf-8")) > max_bytes:
                cut -= 1
            chunks.append(raw[:cut])
            raw = raw[cut:]
        current = raw
    if current:
        chunks.append(current)
    return chunks


def build_meshchat_cot(node_id: str, display_name: str, message: str, room: str, stale_seconds: int = 300) -> str:
    now = dt.datetime.now(dt.timezone.utc)
    stale = now + dt.timedelta(seconds=max(60, stale_seconds))
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_stamp = stale.strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = hashlib.sha1(f"{node_id}|{message}|{time.time_ns()}".encode("utf-8", "replace")).hexdigest()[:20]
    uid = f"GeoChat.MESHCHAT.{digest}"
    callsign = f"MESH-{display_name}"[:64]
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="b-t-f" how="h-g-i-g-o" time="{stamp}" start="{stamp}" stale="{stale_stamp}">'
        f'<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'<__chat parent="RootContactGroup" groupOwner="false" messageId="{xml_attr(uid)}" chatroom="{xml_attr(room)}" id="{xml_attr(room)}" senderCallsign="{xml_attr(callsign)}">'
        f'<chatgrp uid0="{xml_attr(room)}" uid1="{xml_attr(node_id)}" id="{xml_attr(room)}"/>'
        f'</__chat>'
        f'<link uid="{xml_attr(node_id)}" type="a-f-G-U-C-I" relation="p-p"/>'
        f'<contact callsign="{xml_attr(callsign)}"/>'
        f'<remarks>{xml_text(message)}</remarks>'
        f'<takgateway_meshchat node_id="{xml_attr(node_id)}" channel="{xml_attr(room)}" commands="false"/>'
        f'<takv device="Meshtastic" platform="TAK Gateway" os="Linux" version="i192"/>'
        f'</detail></event>'
    )


def _remember_node(node_id: str, name: str, packet: Dict[str, Any]) -> None:
    with status_lock:
        heard = dict(status.get("heard_nodes") or {})
        heard[node_id] = {
            "name": name,
            "last_heard": now_iso(),
            "snr": packet.get("rxSnr"),
            "rssi": packet.get("rxRssi"),
        }
        # Bound status-file growth.
        if len(heard) > 100:
            heard = dict(list(heard.items())[-100:])
        status["heard_nodes"] = heard


def on_text_packet(packet: Dict[str, Any], _interface: Any = None, **_kwargs: Any) -> None:
    try:
        env = parse_env(MESH_ENV)
        if not bool_env(env.get("MESHTASTIC_ENABLE", "false")) or not bool_env(env.get("MESHCHAT_ENABLE", "false")):
            return
        channel = packet_channel(packet)
        wanted = int(env.get("MESHCHAT_CHANNEL_INDEX", "2") or 2)
        if bool_env(env.get("MESHCHAT_IGNORE_LONGFAST", "true")) and channel == 0:
            write_status(ignored_channel_count=int(status.get("ignored_channel_count", 0)) + 1)
            return
        if channel is not None and channel != wanted:
            write_status(ignored_channel_count=int(status.get("ignored_channel_count", 0)) + 1)
            return
        text = decoded_text(packet)
        if not text:
            return
        node_id = packet_node_id(packet)
        trusted = trusted_node_set(env)
        if trusted and node_id not in trusted:
            write_status(rejected_node_count=int(status.get("rejected_node_count", 0)) + 1, last_rejected_node=node_id)
            return
        name = node_name(node_id)
        _remember_node(node_id, name, packet)
        room = str(env.get("MESHCHAT_CHANNEL_NAME", "MeshChat") or "MeshChat").strip() or "MeshChat"
        cot = build_meshchat_cot(node_id, name, text, room)
        ok, detail = send_to_direct_feed(cot)
        if not ok:
            raise RuntimeError(detail)
        write_status(
            rx_count=int(status.get("rx_count", 0)) + 1,
            last_rx=now_iso(),
            last_rx_node=node_id,
            last_rx_name=name,
            last_rx_message=text[:240],
            last_error="",
        )
    except Exception as exc:
        write_status(last_error=f"receive: {exc}", state="degraded")


def send_text_to_mesh(text: str, channel_index: int) -> None:
    chunks = chunk_utf8_text(text)
    if not chunks:
        return
    with interface_lock:
        iface = interface
    if iface is None:
        raise RuntimeError("Meshtastic interface is not connected")
    for chunk in chunks:
        try:
            iface.sendText(chunk, channelIndex=channel_index)
        except TypeError:
            iface.sendText(chunk, channel_index)
        time.sleep(0.25)


def process_outbox_once(env: Dict[str, str]) -> int:
    if not bool_env(env.get("MESHCHAT_ENABLE", "false")):
        return 0
    OUTBOX.mkdir(parents=True, exist_ok=True)
    sent = 0
    channel_index = int(env.get("MESHCHAT_CHANNEL_INDEX", "2") or 2)
    for path in sorted(OUTBOX.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            sender = str(payload.get("sender") or "ATAK").strip()
            message = str(payload.get("message") or "").strip()
            if not message:
                path.unlink(missing_ok=True)
                continue
            send_text_to_mesh(f"{sender}: {message}", channel_index)
            path.unlink(missing_ok=True)
            sent += 1
            write_status(
                tx_count=int(status.get("tx_count", 0)) + 1,
                last_tx=now_iso(),
                last_tx_sender=sender,
                last_tx_message=message[:240],
                last_error="",
            )
        except Exception as exc:
            write_status(
                outbox_error_count=int(status.get("outbox_error_count", 0)) + 1,
                last_error=f"outbox {path.name}: {exc}",
                state="degraded",
            )
            break
    return sent


def load_runtime_modules() -> Tuple[Any, Any, Any]:
    from pubsub import pub
    import meshtastic.serial_interface
    import meshtastic.tcp_interface
    return pub, meshtastic.serial_interface, meshtastic.tcp_interface


def open_interface(env: Dict[str, str], serial_mod: Any, tcp_mod: Any) -> Any:
    connection = str(env.get("MESHTASTIC_CONNECTION", "serial") or "serial").strip().lower()
    if connection == "tcp":
        host = str(env.get("MESHTASTIC_TCP_HOST", "127.0.0.1") or "127.0.0.1").strip()
        port = int(env.get("MESHTASTIC_TCP_PORT", "4403") or 4403)
        return tcp_mod.TCPInterface(hostname=host, portNumber=port)
    device = str(env.get("MESHTASTIC_SERIAL_DEVICE", DEFAULT_SERIAL_DEVICE) or DEFAULT_SERIAL_DEVICE).strip()
    return serial_mod.SerialInterface(devPath=device)


def config_signature(env: Dict[str, str]) -> Tuple[str, ...]:
    return tuple(str(env.get(k, "")) for k in (
        "MESHTASTIC_ENABLE", "MESHTASTIC_CONNECTION", "MESHTASTIC_SERIAL_DEVICE",
        "MESHTASTIC_TCP_HOST", "MESHTASTIC_TCP_PORT", "MESHCHAT_ENABLE",
        "MESHCHAT_CHANNEL_NAME", "MESHCHAT_CHANNEL_INDEX", "MESHCHAT_IGNORE_LONGFAST",
        "MESHCHAT_TRUSTED_NODES",
    ))


def close_interface() -> None:
    global interface
    with interface_lock:
        old = interface
        interface = None
    try:
        if old is not None:
            old.close()
    except Exception:
        pass


def stop_handler(_signum: int, _frame: Any) -> None:
    global running
    running = False
    close_interface()


def run_connected(env: Dict[str, str]) -> None:
    global interface
    pub, serial_mod, tcp_mod = load_runtime_modules()
    # Subscribe to the text-specific topic and the generic topic for older
    # Meshtastic releases; duplicate packet IDs are suppressed locally.
    seen: Dict[str, float] = {}

    def callback(packet: Dict[str, Any], interface: Any = None, **kwargs: Any) -> None:
        decoded = packet.get("decoded") or {}
        key = str(packet.get("id") or decoded.get("requestId") or "")
        now_mono = time.monotonic()
        if key:
            if key in seen and now_mono - seen[key] < 30:
                return
            seen[key] = now_mono
            for old_key, old_time in list(seen.items()):
                if now_mono - old_time > 60:
                    seen.pop(old_key, None)
        on_text_packet(packet, interface, **kwargs)

    pub.subscribe(callback, "meshtastic.receive.text")
    pub.subscribe(callback, "meshtastic.receive")
    iface = open_interface(env, serial_mod, tcp_mod)
    with interface_lock:
        interface = iface
    connection = str(env.get("MESHTASTIC_CONNECTION", "serial") or "serial").lower()
    room = str(env.get("MESHCHAT_CHANNEL_NAME", "MeshChat") or "MeshChat")
    index = int(env.get("MESHCHAT_CHANNEL_INDEX", "2") or 2)
    write_status(state="connected", connected=True, connection=connection, channel_name=room, channel_index=index, commands_enabled=False, last_error="")
    sig = config_signature(env)
    try:
        while running:
            latest = parse_env(MESH_ENV)
            if not bool_env(latest.get("MESHTASTIC_ENABLE", "false")):
                return
            if config_signature(latest) != sig:
                write_status(state="reconfiguring", connected=False)
                return
            process_outbox_once(latest)
            time.sleep(0.5)
    finally:
        close_interface()
        try:
            pub.unsubscribe(callback, "meshtastic.receive.text")
            pub.unsubscribe(callback, "meshtastic.receive")
        except Exception:
            pass


def main() -> None:
    ensure_runtime_dirs()
    OUTBOX.mkdir(parents=True, exist_ok=True)
    os.chmod(OUTBOX, 0o700)
    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    while running:
        env = parse_env(MESH_ENV)
        enabled = bool_env(env.get("MESHTASTIC_ENABLE", "false"))
        if not enabled:
            write_status(state="disabled", connected=False, message="Meshtastic disabled by configuration", commands_enabled=False)
            time.sleep(5)
            continue
        if not bool_env(env.get("MESHCHAT_ENABLE", "false")):
            write_status(state="meshchat-disabled", connected=False, message="Meshtastic enabled; MeshChat relay disabled", commands_enabled=False)
            time.sleep(5)
            continue
        try:
            write_status(state="connecting", connected=False, message="Connecting to Meshtastic radio", commands_enabled=False)
            run_connected(env)
        except ModuleNotFoundError as exc:
            write_status(state="dependency-missing", connected=False, last_error=str(exc), message="Meshtastic Python dependency is not installed")
            time.sleep(30)
        except Exception as exc:
            write_status(state="connection-error", connected=False, last_error=str(exc), message="Meshtastic connection failed; retrying")
            time.sleep(RECONNECT_SECONDS)
    close_interface()
    write_status(state="stopped", connected=False)


if __name__ == "__main__":
    main()
