#!/usr/bin/env python3
"""TAK Gateway Direct EUD Feed runtime.

Listens for ATAK/EUD TCP clients on DIRECT_FEED_PORT and broadcasts CoT messages
received on a localhost-only persistent ingest port. i202 preserves the i201 full inbound CoT
processing disabled by default while adding OTS-aware, per-recipient EUD PLI failover and
Priority Callsign tracking. No chat-command control surface is present.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import queue
import socket
import ssl
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from tak_gateway_runtime_common import (
    CORE_ENV, DIRECT_ENV, DIRECT_STATUS, MESH_ENV, STATE_DIR,
    ensure_runtime_dirs, parse_env, bool_env, atomic_write_json,
    now_iso, extract_cot_position, update_eud_position,
)

from tak_gateway_replay import (
    record_cot, record_cot_bytes, playback_active, is_replay_cot,
)

from tak_gateway_priority_chain import priority_callsign_configured

clients: Set[socket.socket] = set()
client_peers: Dict[socket.socket, str] = {}
clients_lock = threading.Lock()
socket_send_lock = threading.RLock()
stats_lock = threading.Lock()
INGEST_QUEUE_MAX = 4096
INGEST_PROCESSOR_THREADS = 1
ingest_queue: "queue.Queue[bytes]" = queue.Queue(maxsize=INGEST_QUEUE_MAX)
ingest_workers_started = False
ingest_workers_lock = threading.Lock()
status_write_lock = threading.Lock()
last_status_write_monotonic = 0.0

EUD_PLI_RELAY_REPLAY_SECONDS = 10
EUD_PLI_RELAY_STALE_SECONDS = 180
EUD_PLI_OTS_EVIDENCE_SECONDS_DEFAULT = 20
EUD_PLI_FAILBACK_GRACE_SECONDS_DEFAULT = 20
OTS_OBSERVER_HEARTBEAT_SECONDS = 10
OTS_OBSERVER_RECONNECT_SECONDS = 5
eud_pli_cache: Dict[str, Dict[str, object]] = {}
eud_pli_cache_lock = threading.RLock()

# i201 OTS-aware PLI failover state. Direct Feed clients identify themselves by
# sending their own PLI on 4242. A separate read-only OTS observation session
# learns which EUD UIDs are currently visible on the configured TAK server.
# Duplicate suppression is per recipient and evidence based: a 4242 delivery is
# suppressed only when both source and recipient UIDs are recently visible on
# OTS. Direct-Feed-only clients remain fully served.
direct_client_uids: Dict[socket.socket, str] = {}
direct_client_uids_lock = threading.RLock()
ots_seen_uids: Dict[str, float] = {}
ots_seen_uids_lock = threading.RLock()
pli_failover_lock = threading.RLock()
pli_failover_enabled = True
pli_failover_ots_connected = False
pli_failover_failback_ready_at = 0.0
pli_failover_evidence_seconds = EUD_PLI_OTS_EVIDENCE_SECONDS_DEFAULT
pli_failover_grace_seconds = EUD_PLI_FAILBACK_GRACE_SECONDS_DEFAULT

stats = {
    "started": now_iso(),
    "state": "starting",
    "client_count": 0,
    "last_client": "",
    "last_disconnect": "",
    "last_disconnect_peer": "",
    "last_disconnect_reason": "",
    "disconnect_count": 0,
    "last_broadcast": "",
    "broadcast_count": 0,
    "last_error": "",
    "last_inbound_cot": "",
    "last_inbound_type": "",
    "last_inbound_peer": "",
    "inbound_cot_count": 0,
    "last_position": "",
    "last_position_callsign": "",
    "inbound_cot_enabled": False,
    "priority_pli_ingest_enabled": False,
    "priority_pli_accepted_count": 0,
    "priority_pli_rejected_count": 0,
    "priority_pli_ignored_count": 0,
    "last_priority_pli": "",
    "last_priority_callsign": "",
    "eud_pli_relay_enabled": False,
    "eud_pli_cache_count": 0,
    "eud_pli_learned_count": 0,
    "eud_pli_relay_count": 0,
    "eud_pli_replay_count": 0,
    "eud_pli_expired_count": 0,
    "eud_pli_rejected_count": 0,
    "eud_pli_playback_suppressed_count": 0,
    "eud_pli_ots_duplicate_suppressed_count": 0,
    "eud_pli_failover_enabled": True,
    "eud_pli_failover_mode": "Direct Feed Fallback",
    "eud_pli_failback_grace_seconds": EUD_PLI_FAILBACK_GRACE_SECONDS_DEFAULT,
    "eud_pli_ots_evidence_seconds": EUD_PLI_OTS_EVIDENCE_SECONDS_DEFAULT,
    "ots_observer_state": "starting",
    "ots_observer_connected": False,
    "ots_observer_host": "",
    "ots_observer_last_connected": "",
    "ots_observer_last_disconnected": "",
    "ots_observer_last_rx": "",
    "ots_observer_last_error": "",
    "ots_observer_eud_count": 0,
    "last_eud_pli": "",
    "last_eud_pli_uid": "",
    "last_eud_pli_callsign": "",
    "inbound_chunks_discarded": 0,
    "inbound_bytes_discarded": 0,
    "last_inbound_discarded": "",
    "meshchat_queued_count": 0,
    "last_meshchat_queued": "",
    "heartbeat_enable": False,
    "heartbeat_seconds": 10,
    "heartbeat_count": 0,
    "last_heartbeat": "",
    "last_heartbeat_clients": 0,
    "eud_listen": "",
    "ingest_listen": "127.0.0.1:4243",
    "ingest_state": "starting",
    "ingest_connections_accepted": 0,
    "ingest_connections_active": 0,
    "ingest_events_queued": 0,
    "ingest_events_processed": 0,
    "ingest_queue_depth": 0,
    "ingest_queue_high_water": 0,
    "ingest_backpressure_count": 0,
    "replay_recorded_count": 0,
    "replay_live_suppressed_count": 0,
    "replay_playback_active": False,
}



def log(msg: str):
    print(f"{now_iso()} {msg}", flush=True)


def write_status(force: bool = False):
    """Write status at most twice per second unless an immediate write is required."""
    global last_status_write_monotonic
    now_mono = time.monotonic()
    with status_write_lock:
        if not force and now_mono - last_status_write_monotonic < 0.5:
            return
        last_status_write_monotonic = now_mono
    with clients_lock:
        client_count = len(clients)
    with stats_lock:
        snapshot = dict(stats)
        snapshot["client_count"] = client_count
        snapshot["ingest_queue_depth"] = ingest_queue.qsize()
        snapshot["updated"] = now_iso()
    atomic_write_json(DIRECT_STATUS, snapshot)


def set_stat(**kwargs):
    with stats_lock:
        stats.update(kwargs)
    try:
        write_status(force=True)
    except Exception as exc:
        log(f"status write failed but listener remains alive: {exc}")


def enable_tcp_keepalive(conn: socket.socket):
    try:
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except Exception:
        pass
    for opt_name, value in (("TCP_KEEPIDLE", 10), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3)):
        opt = getattr(socket, opt_name, None)
        if opt is not None:
            try:
                conn.setsockopt(socket.IPPROTO_TCP, opt, value)
            except Exception:
                pass




def _prune_ots_uid_evidence(now_mono: Optional[float] = None) -> int:
    now_mono = time.monotonic() if now_mono is None else float(now_mono)
    cutoff = now_mono - max(10, int(pli_failover_evidence_seconds))
    with ots_seen_uids_lock:
        for uid, seen_at in list(ots_seen_uids.items()):
            if float(seen_at or 0.0) < cutoff:
                ots_seen_uids.pop(uid, None)
        count = len(ots_seen_uids)
    with stats_lock:
        stats["ots_observer_eud_count"] = count
    return count


def note_ots_uid(uid: str, now_mono: Optional[float] = None) -> None:
    uid = str(uid or "").strip()
    if not uid:
        return
    now_mono = time.monotonic() if now_mono is None else float(now_mono)
    with ots_seen_uids_lock:
        ots_seen_uids[uid] = now_mono
    _prune_ots_uid_evidence(now_mono)


def note_direct_client_uid(conn: socket.socket, uid: str) -> None:
    uid = str(uid or "").strip()
    if not uid:
        return
    with direct_client_uids_lock:
        direct_client_uids[conn] = uid


def forget_direct_client_uid(conn: socket.socket) -> None:
    with direct_client_uids_lock:
        direct_client_uids.pop(conn, None)


def _ots_uid_recent(uid: str, now_mono: Optional[float] = None) -> bool:
    uid = str(uid or "").strip()
    if not uid:
        return False
    now_mono = time.monotonic() if now_mono is None else float(now_mono)
    with ots_seen_uids_lock:
        seen_at = float(ots_seen_uids.get(uid) or 0.0)
    return seen_at > 0.0 and (now_mono - seen_at) <= max(10, int(pli_failover_evidence_seconds))


def eud_pli_failover_mode(now_mono: Optional[float] = None) -> str:
    now_mono = time.monotonic() if now_mono is None else float(now_mono)
    with pli_failover_lock:
        enabled = bool(pli_failover_enabled)
        connected = bool(pli_failover_ots_connected)
        ready_at = float(pli_failover_failback_ready_at or 0.0)
    if not enabled or not connected:
        return "Direct Feed Fallback"
    if now_mono < ready_at:
        return "Transition"
    return "OTS Primary"


def _sync_failover_status() -> str:
    mode = eud_pli_failover_mode()
    with stats_lock:
        stats["eud_pli_failover_mode"] = mode
    return mode


def set_ots_observer_connection(connected: bool, *, host: str = "", state: str = "", error: str = "") -> None:
    global pli_failover_ots_connected, pli_failover_failback_ready_at
    now_mono = time.monotonic()
    with pli_failover_lock:
        was_connected = bool(pli_failover_ots_connected)
        pli_failover_ots_connected = bool(connected)
        if connected and not was_connected:
            pli_failover_failback_ready_at = now_mono + max(0, int(pli_failover_grace_seconds))
        elif not connected:
            pli_failover_failback_ready_at = 0.0
    if not connected:
        with ots_seen_uids_lock:
            ots_seen_uids.clear()
    with stats_lock:
        stats["ots_observer_connected"] = bool(connected)
        stats["ots_observer_state"] = state or ("connected" if connected else "disconnected")
        if host:
            stats["ots_observer_host"] = host
        if connected and not was_connected:
            stats["ots_observer_last_connected"] = now_iso()
        if not connected and was_connected:
            stats["ots_observer_last_disconnected"] = now_iso()
        if error:
            stats["ots_observer_last_error"] = str(error)
        elif connected:
            stats["ots_observer_last_error"] = ""
        stats["ots_observer_eud_count"] = 0 if not connected else stats.get("ots_observer_eud_count", 0)
    _sync_failover_status()
    write_status()


def should_suppress_eud_pli_for_recipient(source_uid: str, conn: socket.socket, now_mono: Optional[float] = None) -> bool:
    """Suppress only when OTS is proven to carry source PLI to this recipient."""
    now_mono = time.monotonic() if now_mono is None else float(now_mono)
    if eud_pli_failover_mode(now_mono) != "OTS Primary":
        return False
    with direct_client_uids_lock:
        recipient_uid = str(direct_client_uids.get(conn) or "").strip()
    if not recipient_uid:
        return False
    return _ots_uid_recent(source_uid, now_mono) and _ots_uid_recent(recipient_uid, now_mono)


def make_ots_observer_heartbeat() -> bytes:
    t = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    stale = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 45))
    cot = (
        f'<event version="2.0" uid="TAKGATE-OTS-OBSERVER" type="t-x-c-t" how="m-g" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/>'
        f'<detail><contact callsign="TAKGATE-OTS-Observer"/>'
        f'<takv device="TAK Gateway" platform="TAK Gateway" os="Linux" version="i215"/>'
        f'<remarks>TAK Gateway OTS path observer heartbeat</remarks></detail></event>'
    )
    return cot.encode("utf-8") + b"\n"


def _open_ots_observer_socket(core: Dict[str, str]) -> Tuple[socket.socket, str]:
    host = str(core.get("TAK_SERVER_HOST") or "").strip()
    port_text = str(core.get("TAK_SERVER_PORT") or "").strip()
    proto = str(core.get("TAK_SERVER_PROTOCOL") or "tls").strip().lower()
    if not host or not port_text:
        raise ValueError("TAK Server / OTS host or port is not configured")
    port = int(port_text)
    raw = socket.create_connection((host, port), timeout=5.0)
    enable_tcp_keepalive(raw)
    if proto != "tls":
        raw.settimeout(1.0)
        return raw, f"{host}:{port}/tcp"
    ca = str(core.get("TAK_CA_CERT") or "").strip()
    cert = str(core.get("TAK_CLIENT_CERT") or "").strip()
    key = str(core.get("TAK_CLIENT_KEY") or "").strip()
    ctx = ssl.create_default_context(cafile=ca if ca and Path(ca).exists() else None)
    ctx.check_hostname = False
    if cert and key and Path(cert).exists() and Path(key).exists():
        ctx.load_cert_chain(certfile=cert, keyfile=key)
    wrapped = ctx.wrap_socket(raw, server_hostname=host)
    enable_tcp_keepalive(wrapped)
    wrapped.settimeout(1.0)
    return wrapped, f"{host}:{port}/tls"


def observe_ots_event(xml_bytes: bytes) -> Optional[str]:
    root = parse_event(xml_bytes)
    if root is None:
        return None
    stale_text = str(root.attrib.get("stale") or "").strip()
    if stale_text:
        try:
            stale_dt = dt.datetime.fromisoformat(stale_text.replace("Z", "+00:00"))
            if stale_dt.tzinfo is None:
                stale_dt = stale_dt.replace(tzinfo=dt.timezone.utc)
            if stale_dt <= dt.datetime.now(dt.timezone.utc):
                return None
        except Exception:
            pass
    pos = extract_valid_eud_pli(root, xml_bytes)
    if pos is None:
        return None
    uid = str(pos.get("uid") or "").strip()
    if not uid:
        return None
    note_ots_uid(uid)
    with stats_lock:
        stats["ots_observer_last_rx"] = now_iso()
    return uid


def ots_pli_observer_loop(enabled: bool, evidence_seconds: int, grace_seconds: int) -> None:
    global pli_failover_enabled, pli_failover_evidence_seconds, pli_failover_grace_seconds
    with pli_failover_lock:
        pli_failover_enabled = bool(enabled)
        pli_failover_evidence_seconds = max(15, int(evidence_seconds or EUD_PLI_OTS_EVIDENCE_SECONDS_DEFAULT))
        pli_failover_grace_seconds = max(0, int(grace_seconds or EUD_PLI_FAILBACK_GRACE_SECONDS_DEFAULT))
    with stats_lock:
        stats["eud_pli_failover_enabled"] = bool(enabled)
        stats["eud_pli_ots_evidence_seconds"] = int(pli_failover_evidence_seconds)
        stats["eud_pli_failback_grace_seconds"] = int(pli_failover_grace_seconds)
    if not enabled:
        set_ots_observer_connection(False, state="disabled")
        log("Direct EUD PLI OTS-aware failover disabled by config.")
        return
    log(f"Direct EUD PLI OTS-aware failover enabled; evidence={pli_failover_evidence_seconds}s failback-grace={pli_failover_grace_seconds}s.")
    backoff = OTS_OBSERVER_RECONNECT_SECONDS
    while True:
        core = parse_env(CORE_ENV)
        host = str(core.get("TAK_SERVER_HOST") or "").strip()
        port = str(core.get("TAK_SERVER_PORT") or "").strip()
        if not host or not port:
            set_ots_observer_connection(False, state="not-configured")
            time.sleep(10)
            continue
        sock: Optional[socket.socket] = None
        endpoint = f"{host}:{port}"
        try:
            set_ots_observer_connection(False, host=endpoint, state="connecting")
            sock, endpoint = _open_ots_observer_socket(core)
            set_ots_observer_connection(True, host=endpoint, state="connected")
            log(f"OTS PLI observer connected to {endpoint}; entering failback Transition.")
            backoff = OTS_OBSERVER_RECONNECT_SECONDS
            try:
                sock.sendall(make_ots_observer_heartbeat())
            except Exception:
                pass
            last_ping = time.monotonic()
            buffer = b""
            while True:
                now_mono = time.monotonic()
                if now_mono - last_ping >= OTS_OBSERVER_HEARTBEAT_SECONDS:
                    sock.sendall(make_ots_observer_heartbeat())
                    last_ping = now_mono
                try:
                    chunk = sock.recv(65536)
                    if not chunk:
                        raise ConnectionError("OTS closed observation session")
                    buffer += chunk
                    events, buffer = extract_complete_cot_events(buffer)
                    for event in events:
                        observe_ots_event(event)
                    if len(buffer) > 2_000_000:
                        buffer = b""
                except socket.timeout:
                    pass
                _prune_ots_uid_evidence(now_mono)
                _sync_failover_status()
        except Exception as exc:
            set_ots_observer_connection(False, host=endpoint, state="disconnected", error=str(exc))
            log(f"OTS PLI observer unavailable ({endpoint}): {exc}; Direct Feed fallback active.")
            time.sleep(backoff)
            backoff = min(30, max(OTS_OBSERVER_RECONNECT_SECONDS, backoff * 2))
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


def client_is_registered(conn: socket.socket) -> bool:
    with clients_lock:
        return conn in clients


def retire_client(conn: socket.socket, reason: str, *, peer: str = "", duration: Optional[float] = None) -> bool:
    """Atomically remove a client once and wake its owner thread.

    The handle_client thread remains the sole owner that closes the socket.
    Heartbeat/broadcast paths only retire + shutdown it, preventing duplicate
    close/disconnect accounting and EBADF races.
    """
    with clients_lock:
        if conn not in clients:
            return False
        clients.discard(conn)
        known_peer = client_peers.pop(conn, "")
    forget_direct_client_uid(conn)
    try:
        conn.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    final_peer = peer or known_peer
    with stats_lock:
        stats["last_disconnect"] = now_iso()
        if final_peer:
            stats["last_disconnect_peer"] = final_peer
        stats["last_disconnect_reason"] = reason
        if duration is not None:
            stats["last_connection_duration_seconds"] = round(max(0.0, duration), 1)
        stats["disconnect_count"] += 1
    return True

def broadcast(data: bytes):
    if not data:
        return
    if not data.endswith(b"\n"):
        data += b"\n"
    dead = []
    with clients_lock:
        current = list(clients)
    for c in current:
        try:
            with socket_send_lock:
                if not client_is_registered(c):
                    continue
                c.sendall(data)
        except OSError as exc:
            dead.append((c, f"broadcast send failed: {exc}"))
        except Exception as exc:
            dead.append((c, f"broadcast send failed: {exc}"))
    for c, reason in dead:
        retire_client(c, reason)
    with stats_lock:
        stats["broadcast_count"] += 1
        stats["last_broadcast"] = now_iso()
    write_status()


def extract_complete_cot_events(buffer: bytes) -> Tuple[List[bytes], bytes]:
    """Extract complete <event>...</event> XML chunks from a TCP stream.

    ATAK direct TCP streams are not guaranteed to newline-delimit each CoT event.
    v14-v17 only parsed newline-separated CoT, so EUD PLI/GPS and GeoChat could
    be missed. This parser uses the closing event tag instead.
    """
    events: List[bytes] = []
    while True:
        start = buffer.find(b"<event")
        if start < 0:
            # Keep a tiny tail in case '<event' is split across recv calls.
            return events, buffer[-16:]
        if start > 0:
            buffer = buffer[start:]
        end = buffer.find(b"</event>")
        if end < 0:
            return events, buffer
        end += len(b"</event>")
        events.append(buffer[:end].strip())
        buffer = buffer[end:]


def parse_event(xml_bytes: bytes) -> Optional[ET.Element]:
    try:
        text = xml_bytes.decode("utf-8", errors="replace").strip()
        if not text.startswith("<"):
            return None
        return ET.fromstring(text)
    except Exception:
        return None


def local_name(tag: str) -> str:
    return tag.split("}")[-1]


def find_detail(root: ET.Element) -> Optional[ET.Element]:
    for child in list(root):
        if local_name(child.tag) == "detail":
            return child
    return None


def extract_contact_callsign(root: ET.Element) -> str:
    detail = find_detail(root)
    if detail is not None:
        for d in detail.iter():
            if local_name(d.tag) == "contact" and d.attrib.get("callsign"):
                return d.attrib.get("callsign", "")
    return root.attrib.get("uid", "")


def extract_chat_text(root: ET.Element) -> Tuple[str, str]:
    """Return (message, chatroom) from a GeoChat-style CoT event."""
    detail = find_detail(root)
    if detail is None:
        return "", ""
    message = ""
    chatroom = ""
    for d in detail.iter():
        name = local_name(d.tag)
        if name == "remarks" and d.text:
            message = d.text.strip()
        elif name == "__chat":
            chatroom = d.attrib.get("chatroom") or d.attrib.get("id") or chatroom
    return message, chatroom


def make_direct_feed_heartbeat() -> bytes:
    """Build a lightweight app-level Direct Feed heartbeat for ATAK clients.

    ATAK may close a direct TCP feed when it receives no application CoT data
    for its configured timeout window. This t-x-c-t contact/ping style event
    intentionally uses 0,0 and very poor CE/LE so TAK Gateway does not expose
    or imply a physical server location. It is meant as a socket/application
    keepalive, not a map marker.
    """
    t = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    stale = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 45))
    uid = "TAKGATE-DIRECT-FEED-HEARTBEAT"
    cot = (
        f'<event version="2.0" uid="{uid}" type="t-x-c-t" how="m-g" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'<contact callsign="TAKGATE-DirectFeed"/>'
        f'<takv device="TAK Gateway" platform="TAK Gateway" os="Linux" version="i215"/>'
        f'<remarks>TAK Gateway Direct Feed heartbeat</remarks>'
        f'</detail></event>'
    )
    return cot.encode("utf-8") + b"\n"



MESHCHAT_OUTBOX = STATE_DIR / "meshtastic-outbox"


def _meshchat_enabled_for_room(room: str) -> bool:
    env = parse_env(MESH_ENV)
    if not bool_env(env.get("MESHTASTIC_ENABLE", "false")):
        return False
    if not bool_env(env.get("MESHCHAT_ENABLE", "false")):
        return False
    configured = str(env.get("MESHCHAT_CHANNEL_NAME", "MeshChat") or "MeshChat").strip()
    return bool(configured and str(room or "").strip().casefold() == configured.casefold())


def queue_meshchat_from_cot(root: ET.Element, peer: str) -> bool:
    """Queue ATAK GeoChat for the Meshtastic bridge without executing commands."""
    message, room = extract_chat_text(root)
    if not message or not _meshchat_enabled_for_room(room):
        return False
    sender = extract_contact_callsign(root) or root.attrib.get("uid", "ATAK") or "ATAK"
    uid = str(root.attrib.get("uid") or "")
    # Messages produced by the bridge carry this UID prefix. Never send them
    # back to the radio, which prevents ATAK <-> MeshChat relay loops.
    if uid.startswith("GeoChat.MESHCHAT.") or sender.upper().startswith("MESH-"):
        return False
    MESHCHAT_OUTBOX.mkdir(parents=True, exist_ok=True)
    payload = {
        "created": now_iso(),
        "sender": sender,
        "room": room,
        "message": message,
        "source_uid": uid,
        "source_peer": peer,
    }
    name = f"{time.time_ns():020d}-{uuid.uuid4().hex}.json"
    tmp = MESHCHAT_OUTBOX / (name + ".tmp")
    final = MESHCHAT_OUTBOX / name
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(final)
    with stats_lock:
        stats["meshchat_queued_count"] += 1
        stats["last_meshchat_queued"] = now_iso()
    return True


def _eud_pli_identity_markers(root: ET.Element) -> Tuple[bool, bool, bool, bool]:
    detail = find_detail(root)
    if detail is None:
        return False, False, False, False
    has_takv = False
    has_droid_uid = False
    has_group = False
    has_track = False
    for d in detail.iter():
        name = local_name(d.tag)
        if name == "takv":
            has_takv = True
        elif name == "uid" and str(d.attrib.get("Droid") or "").strip():
            has_droid_uid = True
        elif name in ("__group", "group"):
            has_group = True
        elif name == "track":
            has_track = True
    return has_takv, has_droid_uid, has_group, has_track


def extract_valid_eud_pli(root: ET.Element, xml_bytes: bytes) -> Optional[Dict[str, object]]:
    """Return validated EUD PLI metadata or None for non-EUD/non-PLI CoT.

    The Direct Feed remains command-free.  Only atom/ground PLI with a real UID,
    callsign, valid coordinates, and normal EUD identity metadata is eligible.
    This accepts ATAK-style PLI as well as TAK Rig's selectable ground-vehicle
    MIL-STD-2525C types such as a-f-G-E-V-C-J-M, while excluding heartbeats,
    routes, shapes, chat, and ordinary static tactical points.
    """
    if local_name(root.tag) != "event":
        return None
    uid = str(root.attrib.get("uid") or "").strip()
    cot_type = str(root.attrib.get("type") or "").strip()
    parts = cot_type.split("-")
    if not uid or len(parts) < 3 or parts[0].lower() != "a" or parts[2].upper() != "G":
        return None
    pos = extract_cot_position(xml_bytes)
    if not pos:
        return None
    try:
        lat = float(pos.get("lat"))
        lon = float(pos.get("lon"))
    except Exception:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    callsign = extract_contact_callsign(root).strip()
    if not callsign:
        return None
    has_takv, has_droid_uid, has_group, has_track = _eud_pli_identity_markers(root)
    if not (has_takv or has_droid_uid or (has_group and has_track)):
        return None
    pos["uid"] = uid
    pos["callsign"] = callsign
    pos["type"] = cot_type
    return pos


def _cot_zulu(epoch_seconds: float) -> str:
    return dt.datetime.fromtimestamp(epoch_seconds, tz=dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def refresh_eud_pli_for_relay(raw: bytes, stale_seconds: int = EUD_PLI_RELAY_STALE_SECONDS) -> bytes:
    """Refresh only volatile CoT timing before replaying cached live PLI."""
    root = parse_event(raw)
    if root is None:
        return raw if raw.endswith(b"\n") else raw + b"\n"
    now = time.time()
    root.set("time", _cot_zulu(now))
    root.set("start", _cot_zulu(now))
    root.set("stale", _cot_zulu(now + max(30, int(stale_seconds))))
    out = ET.tostring(root, encoding="utf-8", short_empty_elements=True)
    return out + (b"" if out.endswith(b"\n") else b"\n")


def send_eud_pli_to_clients(
    data: bytes,
    *,
    exclude_conn: Optional[socket.socket] = None,
    only_conn: Optional[socket.socket] = None,
    source_uid: str = "",
) -> int:
    if not data:
        return 0
    if not data.endswith(b"\n"):
        data += b"\n"
    if only_conn is not None:
        current = [only_conn]
    else:
        with clients_lock:
            current = list(clients)
    sent = 0
    suppressed = 0
    dead = []
    for conn in current:
        if exclude_conn is not None and conn is exclude_conn:
            continue
        if source_uid and should_suppress_eud_pli_for_recipient(source_uid, conn):
            suppressed += 1
            continue
        try:
            with socket_send_lock:
                if not client_is_registered(conn):
                    continue
                conn.sendall(data)
            sent += 1
        except Exception as exc:
            dead.append((conn, f"EUD PLI relay send failed: {exc}"))
    for conn, reason in dead:
        retire_client(conn, reason)
    if suppressed:
        with stats_lock:
            stats["eud_pli_ots_duplicate_suppressed_count"] += suppressed
    return sent


def process_eud_pli_relay(
    xml_bytes: bytes,
    peer: str,
    sender_conn: socket.socket,
    *,
    priority_position_ingest: bool = False,
) -> Optional[bool]:
    """Process one narrowly scoped inbound EUD PLI event.

    Returns None when the CoT is not EUD PLI. Returns True/False when it was an
    EUD PLI candidate and was accepted/rejected. Recognized PLI is never passed
    into the general inbound CoT path, preserving the i199 command-free boundary.
    """
    root = parse_event(xml_bytes)
    if root is None:
        return None
    pos = extract_valid_eud_pli(root, xml_bytes)
    if pos is None:
        return None

    uid = str(pos.get("uid") or "").strip()
    callsign = str(pos.get("callsign") or uid).strip()
    cot_type = str(pos.get("type") or "").strip()

    # Preserve the Priority Chain's existing validation/statistics without
    # applying the same position update twice.
    if priority_position_ingest and priority_callsign_configured(callsign):
        accepted = process_priority_position_cot(xml_bytes, peer)
    else:
        result = update_eud_position(pos) or {}
        accepted = bool(result.get("accepted"))

    if not accepted:
        with stats_lock:
            stats["eud_pli_rejected_count"] += 1
            stats["last_error"] = f"EUD PLI rejected for {callsign}: position validation failed"
        return False

    try:
        if record_cot(xml_bytes, source_hint="eud_pli"):
            with stats_lock:
                stats["replay_recorded_count"] += 1
    except Exception:
        pass

    note_direct_client_uid(sender_conn, uid)
    now_mono = time.monotonic()
    with eud_pli_cache_lock:
        learned = uid not in eud_pli_cache
        eud_pli_cache[uid] = {
            "raw": bytes(xml_bytes),
            "uid": uid,
            "callsign": callsign,
            "type": cot_type,
            "last_seen": now_mono,
            "sender_conn": sender_conn,
            "peer": peer,
        }
        cache_count = len(eud_pli_cache)

    with stats_lock:
        stats["eud_pli_cache_count"] = cache_count
        if learned:
            stats["eud_pli_learned_count"] += 1
        stats["last_eud_pli"] = now_iso()
        stats["last_eud_pli_uid"] = uid
        stats["last_eud_pli_callsign"] = callsign
        stats["last_position"] = f"{pos.get('lat')},{pos.get('lon')}"
        stats["last_position_callsign"] = callsign

    try:
        active = playback_active()
    except Exception:
        active = False
    if active:
        with stats_lock:
            stats["eud_pli_playback_suppressed_count"] += 1
        return True

    sent = send_eud_pli_to_clients(xml_bytes, exclude_conn=sender_conn, source_uid=uid)
    with stats_lock:
        stats["eud_pli_relay_count"] += sent
    if learned:
        log(f"Direct EUD PLI Relay learned: callsign={callsign} uid={uid} type={cot_type} peer={peer}")
    write_status()
    return True


def replay_cached_eud_pli_to_client(conn: socket.socket) -> int:
    """Immediately seed a newly connected EUD with current cached PLI."""
    if playback_active():
        return 0
    now_mono = time.monotonic()
    with eud_pli_cache_lock:
        current = [dict(item) for item in eud_pli_cache.values() if now_mono - float(item.get("last_seen") or 0.0) <= EUD_PLI_RELAY_STALE_SECONDS]
    sent = 0
    for item in current:
        try:
            sent += send_eud_pli_to_clients(
                refresh_eud_pli_for_relay(bytes(item.get("raw") or b"")),
                exclude_conn=item.get("sender_conn") if item.get("sender_conn") is conn else None,
                only_conn=conn,
                source_uid=str(item.get("uid") or ""),
            )
        except Exception:
            continue
    if sent:
        with stats_lock:
            stats["eud_pli_replay_count"] += sent
    return sent


def eud_pli_relay_loop(enabled: bool) -> None:
    with stats_lock:
        stats["eud_pli_relay_enabled"] = bool(enabled)
    write_status()
    if not enabled:
        log("Direct EUD PLI Relay disabled by config.")
        return
    log(f"Direct EUD PLI Relay enabled; replay={EUD_PLI_RELAY_REPLAY_SECONDS}s stale={EUD_PLI_RELAY_STALE_SECONDS}s.")
    tick = 0
    while True:
        time.sleep(EUD_PLI_RELAY_REPLAY_SECONDS)
        now_mono = time.monotonic()
        expired = []
        with eud_pli_cache_lock:
            for uid, item in list(eud_pli_cache.items()):
                if now_mono - float(item.get("last_seen") or 0.0) > EUD_PLI_RELAY_STALE_SECONDS:
                    expired.append((uid, item))
                    eud_pli_cache.pop(uid, None)
            current = [dict(item) for item in eud_pli_cache.values()]
            cache_count = len(eud_pli_cache)
        if expired:
            with stats_lock:
                stats["eud_pli_expired_count"] += len(expired)
            for uid, item in expired:
                log(f"Direct EUD PLI Relay expired: callsign={item.get('callsign', uid)} uid={uid}")
        with stats_lock:
            stats["eud_pli_cache_count"] = cache_count
        try:
            active = playback_active()
        except Exception:
            active = False
        replayed = 0
        if not active:
            for item in current:
                raw = bytes(item.get("raw") or b"")
                if not raw:
                    continue
                replayed += send_eud_pli_to_clients(
                    refresh_eud_pli_for_relay(raw),
                    exclude_conn=item.get("sender_conn"),
                    source_uid=str(item.get("uid") or ""),
                )
        if replayed:
            with stats_lock:
                stats["eud_pli_replay_count"] += replayed
        if tick % 6 == 0 and current:
            names = ",".join(str(item.get("callsign") or item.get("uid") or "") for item in current)
            log(f"Direct EUD PLI Relay replay: euds={len(current)} clients={len(clients)} sent={replayed} callsigns={names}")
        tick += 1
        write_status()


def process_inbound_cot(xml_bytes: bytes, peer: str):
    root = parse_event(xml_bytes)
    if root is None:
        return
    event_type = root.attrib.get("type", "")
    with stats_lock:
        stats["inbound_cot_count"] += 1
        stats["last_inbound_cot"] = now_iso()
        stats["last_inbound_type"] = event_type
        stats["last_inbound_peer"] = peer

    pos = extract_cot_position(xml_bytes)
    if pos:
        update_eud_position(pos)
        try:
            if record_cot(xml_bytes, source_hint="eud_pli"):
                with stats_lock:
                    stats["replay_recorded_count"] += 1
        except Exception:
            pass
        with stats_lock:
            stats["last_position"] = f"{pos.get('lat')},{pos.get('lon')}"
            stats["last_position_callsign"] = pos.get("callsign", "")

    try:
        queue_meshchat_from_cot(root, peer)
    except Exception as exc:
        log(f"MeshChat relay queue failed for {peer}: {exc}")
        with stats_lock:
            stats["last_error"] = f"meshchat queue: {exc}"


def process_priority_position_cot(xml_bytes: bytes, peer: str) -> bool:
    """Accept only PLI for configured Priority Callsigns.

    This path never records, relays, executes, or queues arbitrary inbound CoT.
    It exists solely so the single Priority Chain can resolve a live center while
    DIRECT_FEED_ALLOW_INBOUND_COT remains disabled.
    """
    pos = extract_cot_position(xml_bytes)
    if not pos:
        with stats_lock:
            stats["priority_pli_ignored_count"] += 1
        return False
    callsign = str(pos.get("callsign") or pos.get("uid") or "").strip()
    event_type = str(pos.get("type") or "")
    if not event_type.startswith("a-") or not priority_callsign_configured(callsign):
        with stats_lock:
            stats["priority_pli_ignored_count"] += 1
        return False
    result = update_eud_position(pos) or {}
    accepted = bool(result.get("accepted"))
    with stats_lock:
        stats["last_priority_pli"] = now_iso()
        stats["last_priority_callsign"] = callsign
        if accepted:
            stats["priority_pli_accepted_count"] += 1
            stats["last_position"] = f"{pos.get('lat')},{pos.get('lon')}"
            stats["last_position_callsign"] = callsign
        else:
            stats["priority_pli_rejected_count"] += 1
            stats["last_error"] = f"priority PLI rejected for {callsign}: {result.get('reason','validation failed')}"
    return accepted


def handle_client(conn: socket.socket, addr, allow_inbound: bool, priority_position_ingest: bool = False, eud_pli_relay: bool = False):
    peer = f"{addr[0]}:{addr[1]}"
    connected_at = time.monotonic()
    log(f"EUD connected: {peer}")
    enable_tcp_keepalive(conn)
    with clients_lock:
        clients.add(conn)
        client_peers[conn] = peer
    set_stat(last_client=peer)
    if eud_pli_relay:
        try:
            replay_cached_eud_pli_to_client(conn)
        except Exception as exc:
            log(f"EUD PLI initial replay failed for {peer}: {exc}")
    reason = "client closed connection"
    try:
        conn.settimeout(1.0)
        buffer = b""
        while True:
            try:
                chunk = conn.recv(65536)
                if not chunk:
                    reason = "client closed connection"
                    break
                if not allow_inbound and not priority_position_ingest and not eud_pli_relay:
                    # Keep the TCP connection healthy, but deliberately discard
                    # every inbound byte before XML framing or parsing.
                    with stats_lock:
                        stats["inbound_chunks_discarded"] += 1
                        stats["inbound_bytes_discarded"] += len(chunk)
                        stats["last_inbound_discarded"] = now_iso()
                    continue
                buffer += chunk
                events, buffer = extract_complete_cot_events(buffer)
                for event in events:
                    if eud_pli_relay:
                        relay_result = process_eud_pli_relay(
                            event, peer, conn, priority_position_ingest=priority_position_ingest
                        )
                        if relay_result is not None:
                            continue
                    if allow_inbound:
                        process_inbound_cot(event, peer)
                    elif priority_position_ingest:
                        process_priority_position_cot(event, peer)
                if len(buffer) > 2_000_000:
                    buffer = b""
            except socket.timeout:
                continue
    except Exception as exc:
        reason = f"socket error: {exc}"
        with stats_lock:
            stats["last_error"] = f"client {peer}: {exc}"
    finally:
        duration = max(0.0, time.monotonic() - connected_at)
        recorded = retire_client(conn, reason, peer=peer, duration=duration)
        try:
            conn.close()
        except OSError:
            pass
        if recorded:
            log(f"EUD disconnected: {peer} after {duration:.1f}s ({reason})")
            write_status()


def eud_listener(bind: str, port: int, allow_inbound: bool, priority_position_ingest: bool = False, eud_pli_relay: bool = False):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((bind, port))
        s.listen(50)
        set_stat(
            state="listening",
            eud_listen=f"{bind}:{port}",
            inbound_cot_enabled=bool(allow_inbound),
            priority_pli_ingest_enabled=bool(priority_position_ingest),
            eud_pli_relay_enabled=bool(eud_pli_relay),
        )
        log(
            f"Direct EUD Feed listening on {bind}:{port}; "
            f"inbound CoT processing={'enabled' if allow_inbound else 'disabled'}; "
            f"EUD PLI relay={'enabled' if eud_pli_relay else 'disabled'}; "
            f"Priority Callsign PLI tracking={'enabled' if priority_position_ingest else 'disabled'}"
        )
        while True:
            conn, addr = s.accept()
            t = threading.Thread(target=handle_client, args=(conn, addr, allow_inbound, priority_position_ingest, eud_pli_relay), daemon=True)
            t.start()


def send_heartbeat_to_clients() -> None:
    data = make_direct_feed_heartbeat()
    dead = []
    sent = 0
    with clients_lock:
        current = list(clients)
    for c in current:
        try:
            with socket_send_lock:
                if not client_is_registered(c):
                    continue
                c.sendall(data)
            sent += 1
        except OSError as exc:
            dead.append((c, f"heartbeat send failed: {exc}"))
        except Exception as exc:
            dead.append((c, f"heartbeat send failed: {exc}"))
    for c, reason in dead:
        retire_client(c, reason)
    with stats_lock:
        stats["heartbeat_count"] += 1
        stats["last_heartbeat"] = now_iso()
        stats["last_heartbeat_clients"] = sent
    write_status()


def heartbeat_loop(enabled: bool, seconds: int) -> None:
    with stats_lock:
        stats["heartbeat_enable"] = bool(enabled)
        stats["heartbeat_seconds"] = int(seconds)
    write_status()
    if not enabled:
        log("Direct Feed heartbeat disabled by config.")
        return
    seconds = max(5, min(300, int(seconds or 10)))
    log(f"Direct Feed heartbeat enabled every {seconds}s.")
    while True:
        time.sleep(seconds)
        try:
            with clients_lock:
                has_clients = bool(clients)
            if has_clients:
                send_heartbeat_to_clients()
        except Exception as exc:
            set_stat(last_error=f"heartbeat failed: {exc}")


def process_ingest_payload(payload: bytes) -> None:
    if not payload:
        return
    try:
        active = playback_active()
    except Exception:
        active = False
    with stats_lock:
        stats["replay_playback_active"] = bool(active)
    if active and not is_replay_cot(payload):
        with stats_lock:
            stats["replay_live_suppressed_count"] += 1
            stats["ingest_events_processed"] += 1
        return
    if not is_replay_cot(payload):
        try:
            recorded = record_cot_bytes(payload, source_hint="gateway")
            if recorded:
                with stats_lock:
                    stats["replay_recorded_count"] += recorded
        except Exception:
            pass
    broadcast(payload)
    with stats_lock:
        stats["ingest_events_processed"] += 1
        stats["ingest_queue_depth"] = ingest_queue.qsize()


def ingest_processor_loop() -> None:
    """Drain bounded batches in arrival order and write status once per batch."""
    while True:
        batch = [ingest_queue.get()]
        for _ in range(63):
            try:
                batch.append(ingest_queue.get_nowait())
            except queue.Empty:
                break
        for payload in batch:
            try:
                process_ingest_payload(payload)
            except Exception as exc:
                with stats_lock:
                    stats["last_error"] = f"local ingest processing failed: {exc}"
            finally:
                ingest_queue.task_done()
        write_status(force=True)


def start_ingest_processors() -> None:
    global ingest_workers_started
    with ingest_workers_lock:
        if ingest_workers_started:
            return
        for index in range(INGEST_PROCESSOR_THREADS):
            threading.Thread(target=ingest_processor_loop, name=f"direct-ingest-{index + 1}", daemon=True).start()
        ingest_workers_started = True


def queue_ingest_event(payload: bytes) -> None:
    while True:
        try:
            ingest_queue.put(payload, timeout=1.0)
            depth = ingest_queue.qsize()
            with stats_lock:
                stats["ingest_events_queued"] += 1
                stats["ingest_queue_depth"] = depth
                stats["ingest_queue_high_water"] = max(int(stats.get("ingest_queue_high_water") or 0), depth)
            return
        except queue.Full:
            with stats_lock:
                stats["ingest_backpressure_count"] += 1
                stats["ingest_queue_depth"] = ingest_queue.qsize()
            write_status()


def handle_ingest_connection(conn: socket.socket, addr) -> None:
    peer = f"{addr[0]}:{addr[1]}"
    enable_tcp_keepalive(conn)
    try:
        conn.settimeout(5.0)
        with stats_lock:
            stats["ingest_connections_active"] += 1
        buffer = b""
        while True:
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                break
            buffer += chunk
            events, buffer = extract_complete_cot_events(buffer)
            for event in events:
                if event:
                    queue_ingest_event(event)
            if len(buffer) > 5_000_000:
                raise ValueError("local ingest frame exceeded 5 MB")
    except Exception as exc:
        with stats_lock:
            stats["last_error"] = f"local ingest {peer}: {exc}"
    finally:
        try:
            conn.close()
        except OSError:
            pass
        with stats_lock:
            stats["ingest_connections_active"] = max(0, int(stats.get("ingest_connections_active") or 0) - 1)
        write_status()


def ingest_listener(bind: str = "127.0.0.1", port: int = 4243):
    start_ingest_processors()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((bind, port))
        s.listen(64)
        set_stat(ingest_listen=f"{bind}:{port}", ingest_state="listening-persistent-framed")
        log(f"Direct Feed persistent local ingest listening on {bind}:{port}")
        while True:
            conn, addr = s.accept()
            with stats_lock:
                stats["ingest_connections_accepted"] += 1
            threading.Thread(target=handle_ingest_connection, args=(conn, addr), daemon=True).start()


def ingest_forever(port: int):
    while True:
        try:
            ingest_listener("127.0.0.1", port)
        except Exception as exc:
            msg = f"local ingest listener failed: {exc}; retrying in 2s"
            log(msg)
            set_stat(ingest_state="failed-retrying", last_error=msg)
            time.sleep(2)


def main():
    ensure_runtime_dirs()
    env = parse_env(DIRECT_ENV)
    enabled = bool_env(env.get("DIRECT_FEED_ENABLE", "false"))
    bind = env.get("DIRECT_FEED_BIND", "0.0.0.0") or "0.0.0.0"
    port = int(env.get("DIRECT_FEED_PORT", "4242") or 4242)
    ingest_port = int(env.get("DIRECT_FEED_INGEST_PORT", "4243") or 4243)
    allow_inbound = bool_env(env.get("DIRECT_FEED_ALLOW_INBOUND_COT", "false"))
    priority_position_ingest = bool_env(env.get("DIRECT_FEED_PRIORITY_PLI_ENABLE", "true"), True)
    eud_pli_relay = bool_env(env.get("DIRECT_FEED_EUD_PLI_RELAY_ENABLE", "true"), True)
    eud_pli_failover = bool_env(env.get("DIRECT_FEED_EUD_PLI_FAILOVER_ENABLE", "true"), True)
    try:
        eud_pli_ots_evidence_seconds = max(15, min(300, int(float(env.get("DIRECT_FEED_EUD_PLI_OTS_EVIDENCE_SECONDS", "20") or 20))))
    except Exception:
        eud_pli_ots_evidence_seconds = EUD_PLI_OTS_EVIDENCE_SECONDS_DEFAULT
    try:
        eud_pli_failback_grace_seconds = max(0, min(120, int(float(env.get("DIRECT_FEED_EUD_PLI_FAILBACK_GRACE_SECONDS", "20") or 20))))
    except Exception:
        eud_pli_failback_grace_seconds = EUD_PLI_FAILBACK_GRACE_SECONDS_DEFAULT
    heartbeat_enable = bool_env(env.get("DIRECT_FEED_HEARTBEAT_ENABLE", "true"))
    try:
        heartbeat_seconds = max(5, min(300, int(float(env.get("DIRECT_FEED_HEARTBEAT_SECONDS", "10") or 10))))
    except Exception:
        heartbeat_seconds = 10
    if not enabled:
        set_stat(state="disabled", eud_listen=f"{bind}:{port}")
        log("Direct EUD Feed disabled by config. Rechecking every 10 seconds.")
        while True:
            time.sleep(10)
            env = parse_env(DIRECT_ENV)
            if bool_env(env.get("DIRECT_FEED_ENABLE", "false")):
                log("Direct EUD Feed enabled by config. Starting listener.")
                bind = env.get("DIRECT_FEED_BIND", "0.0.0.0") or "0.0.0.0"
                port = int(env.get("DIRECT_FEED_PORT", "4242") or 4242)
                ingest_port = int(env.get("DIRECT_FEED_INGEST_PORT", "4243") or 4243)
                allow_inbound = bool_env(env.get("DIRECT_FEED_ALLOW_INBOUND_COT", "false"))
                priority_position_ingest = bool_env(env.get("DIRECT_FEED_PRIORITY_PLI_ENABLE", "true"), True)
                eud_pli_relay = bool_env(env.get("DIRECT_FEED_EUD_PLI_RELAY_ENABLE", "true"), True)
                eud_pli_failover = bool_env(env.get("DIRECT_FEED_EUD_PLI_FAILOVER_ENABLE", "true"), True)
                try:
                    eud_pli_ots_evidence_seconds = max(15, min(300, int(float(env.get("DIRECT_FEED_EUD_PLI_OTS_EVIDENCE_SECONDS", "20") or 20))))
                except Exception:
                    eud_pli_ots_evidence_seconds = EUD_PLI_OTS_EVIDENCE_SECONDS_DEFAULT
                try:
                    eud_pli_failback_grace_seconds = max(0, min(120, int(float(env.get("DIRECT_FEED_EUD_PLI_FAILBACK_GRACE_SECONDS", "20") or 20))))
                except Exception:
                    eud_pli_failback_grace_seconds = EUD_PLI_FAILBACK_GRACE_SECONDS_DEFAULT
                heartbeat_enable = bool_env(env.get("DIRECT_FEED_HEARTBEAT_ENABLE", "true"))
                try:
                    heartbeat_seconds = max(5, min(300, int(float(env.get("DIRECT_FEED_HEARTBEAT_SECONDS", "10") or 10))))
                except Exception:
                    heartbeat_seconds = 10
                break

    threading.Thread(target=ingest_forever, args=(ingest_port,), daemon=True).start()
    threading.Thread(target=heartbeat_loop, args=(heartbeat_enable, heartbeat_seconds), daemon=True).start()
    threading.Thread(target=eud_pli_relay_loop, args=(eud_pli_relay,), daemon=True).start()
    threading.Thread(
        target=ots_pli_observer_loop,
        args=(eud_pli_relay and eud_pli_failover, eud_pli_ots_evidence_seconds, eud_pli_failback_grace_seconds),
        daemon=True,
    ).start()
    try:
        eud_listener(bind, port, allow_inbound, priority_position_ingest, eud_pli_relay)
    except Exception as exc:
        set_stat(state="failed", last_error=str(exc))
        raise


if __name__ == "__main__":
    main()
