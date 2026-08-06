#!/usr/bin/env python3
"""TAK Gateway Direct EUD Feed runtime.

Listens for ATAK/EUD TCP clients on DIRECT_FEED_PORT and broadcasts CoT messages
received on a localhost-only persistent ingest port. i192 keeps full inbound CoT
processing disabled by default while allowing narrowly scoped PLI tracking for
configured Priority Callsigns. No chat-command control surface is present.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import queue
import socket
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from tak_gateway_runtime_common import (
    DIRECT_ENV, DIRECT_STATUS, MESH_ENV, STATE_DIR,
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
        f'<takv device="TAK Gateway" platform="TAK Gateway" os="Linux" version="i192"/>'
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


def handle_client(conn: socket.socket, addr, allow_inbound: bool, priority_position_ingest: bool = False):
    peer = f"{addr[0]}:{addr[1]}"
    connected_at = time.monotonic()
    log(f"EUD connected: {peer}")
    enable_tcp_keepalive(conn)
    with clients_lock:
        clients.add(conn)
        client_peers[conn] = peer
    set_stat(last_client=peer)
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
                if not allow_inbound and not priority_position_ingest:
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


def eud_listener(bind: str, port: int, allow_inbound: bool, priority_position_ingest: bool = False):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((bind, port))
        s.listen(50)
        set_stat(state="listening", eud_listen=f"{bind}:{port}", inbound_cot_enabled=bool(allow_inbound), priority_pli_ingest_enabled=bool(priority_position_ingest))
        log(f"Direct EUD Feed listening on {bind}:{port}; inbound CoT processing={'enabled' if allow_inbound else 'disabled'}; Priority Callsign PLI tracking={'enabled' if priority_position_ingest else 'disabled'}")
        while True:
            conn, addr = s.accept()
            t = threading.Thread(target=handle_client, args=(conn, addr, allow_inbound, priority_position_ingest), daemon=True)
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
                heartbeat_enable = bool_env(env.get("DIRECT_FEED_HEARTBEAT_ENABLE", "true"))
                try:
                    heartbeat_seconds = max(5, min(300, int(float(env.get("DIRECT_FEED_HEARTBEAT_SECONDS", "10") or 10))))
                except Exception:
                    heartbeat_seconds = 10
                break

    threading.Thread(target=ingest_forever, args=(ingest_port,), daemon=True).start()
    threading.Thread(target=heartbeat_loop, args=(heartbeat_enable, heartbeat_seconds), daemon=True).start()
    try:
        eud_listener(bind, port, allow_inbound, priority_position_ingest)
    except Exception as exc:
        set_stat(state="failed", last_error=str(exc))
        raise


if __name__ == "__main__":
    main()
