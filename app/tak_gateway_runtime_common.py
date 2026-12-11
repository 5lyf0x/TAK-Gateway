#!/usr/bin/env python3
"""Shared helpers for TAK Gateway runtime services."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import ssl
import subprocess
import threading
import uuid
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from tak_gateway_priority_chain import (
    EUD_POSITIONS_FILE as PRIORITY_EUD_POSITIONS_FILE,
    PRIORITY_CHAIN_FILE,
    resolve_priority_center,
    update_eud_position as priority_update_eud_position,
)

ETC_DIR = Path("/etc/tak-gateway")
STATE_DIR = Path("/var/lib/tak-gateway")
LOG_DIR = Path("/var/log/tak-gateway")
CORE_ENV = ETC_DIR / "tak-gateway.env"
DIRECT_ENV = ETC_DIR / "direct-feed.env"
ADSB_ENV = ETC_DIR / "adsb.env"
MESH_ENV = ETC_DIR / "meshtastic.env"
EXTERNAL_ENV = ETC_DIR / "external-sources.env"

DIRECT_STATUS = STATE_DIR / "direct-feed-status.json"
ADSB_STATUS = STATE_DIR / "adsb-status.json"
EUD_POSITIONS = PRIORITY_EUD_POSITIONS_FILE
ADSB_CENTER = PRIORITY_CHAIN_FILE
ADSB_WATCHLIST = STATE_DIR / "adsb-watchlist.txt"
ADSB_WATCHLIST_LEGACY_JSON = STATE_DIR / "adsb-watchlist.json"
AIS_WATCHLIST = STATE_DIR / "ais-watchlist.txt"
FAILOVER_STATUS = STATE_DIR / "failover-status.json"
EXTERNAL_STATUS = STATE_DIR / "external-sources-status.json"

def ensure_runtime_dirs() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def parse_env(path: Path) -> Dict[str, str]:
    data: Dict[str, str] = {}
    if not path.exists():
        return data
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
            v = v[1:-1]
        data[k.strip()] = v
    return data

def bool_env(value: str, default: bool = False) -> bool:
    if value is None:
        return float(default)
    return str(value).strip().lower() in ("1", "true", "yes", "on", "y")

_json_write_lock = threading.RLock()

def atomic_write_json(path: Path, data: Any) -> None:
    """Thread-safe atomic JSON writer.

    v14-v16 used one shared .tmp filename per status file. When the EUD
    listener thread and local-ingest thread wrote status at the same time, one
    thread could replace/delete the other's temp file and crash the ingest
    listener. Use a process/thread/UUID-specific temp file plus a lock.
    """
    ensure_runtime_dirs()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
    with _json_write_lock:
        tmp.write_text(text)
        os.replace(tmp, path)

def read_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(errors="replace"))
    except Exception:
        return default


def normalize_adsb_watchlist_entry(value: Any) -> str:
    """Normalize one ADS-B watchlist entry for the GUI and runtime matching."""
    text = re.sub(r"\s+", "", str(value or "").strip()).upper()
    return text


def read_adsb_watchlist() -> list[str]:
    """Read ADS-B watchlist entries, preserving order and ignoring duplicates.

    v82 uses a simple one-aircraft-per-line text file. For compatibility with
    older packages, fall back to the prior JSON state file when the text file has
    not been created yet.
    """
    raw_entries: list[Any] = []
    try:
        if ADSB_WATCHLIST.exists():
            raw_entries = ADSB_WATCHLIST.read_text(errors="replace").splitlines()
        elif ADSB_WATCHLIST_LEGACY_JSON.exists():
            js = read_json(ADSB_WATCHLIST_LEGACY_JSON, {"aircraft": []})
            if isinstance(js, dict):
                raw_entries = js.get("aircraft", []) or []
            elif isinstance(js, list):
                raw_entries = js
    except Exception:
        raw_entries = []

    seen: set[str] = set()
    out: list[str] = []
    for item in raw_entries:
        # Allow manual text-file edits that use comma-separated chunks on a line.
        for piece in str(item or "").replace(",", "\n").splitlines():
            norm = normalize_adsb_watchlist_entry(piece)
            if norm and norm not in seen:
                seen.add(norm)
                out.append(norm)
    return out


def write_adsb_watchlist(entries: Any) -> list[str]:
    """Write normalized ADS-B watchlist text and return saved entries."""
    ensure_runtime_dirs()
    if isinstance(entries, str):
        raw_entries = entries.replace(",", "\n").splitlines()
    else:
        raw_entries = list(entries or [])
    seen: set[str] = set()
    out: list[str] = []
    for item in raw_entries:
        norm = normalize_adsb_watchlist_entry(item)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    ADSB_WATCHLIST.parent.mkdir(parents=True, exist_ok=True)
    ADSB_WATCHLIST.write_text("\n".join(out) + ("\n" if out else ""))
    try:
        os.chmod(ADSB_WATCHLIST, 0o640)
    except Exception:
        pass
    return out


def append_adsb_watchlist_entry(value: Any) -> tuple[str, bool, int]:
    """Append an aircraft to the watchlist if missing.

    Returns (normalized_value, added, total_count).
    """
    norm = normalize_adsb_watchlist_entry(value)
    if not norm:
        return "", False, len(read_adsb_watchlist())
    entries = read_adsb_watchlist()
    if norm in entries:
        return norm, False, len(entries)
    entries.append(norm)
    saved = write_adsb_watchlist(entries)
    return norm, True, len(saved)


def remove_adsb_watchlist_entry(value: Any) -> tuple[str, bool, int]:
    norm = normalize_adsb_watchlist_entry(value)
    entries = read_adsb_watchlist()
    if not norm:
        return "", False, len(entries)
    new_entries = [x for x in entries if x != norm]
    if len(new_entries) == len(entries):
        return norm, False, len(entries)
    saved = write_adsb_watchlist(new_entries)
    return norm, True, len(saved)


def normalize_ais_watchlist_entry(value: Any) -> str:
    """Normalize one AIS vessel watchlist entry for GUI and matching."""
    text = re.sub(r"\s+", "", str(value or "").strip()).upper()
    return text


def read_ais_watchlist() -> list[str]:
    """Read AIS vessel watchlist entries, preserving order and ignoring duplicates."""
    raw_entries: list[Any] = []
    try:
        if AIS_WATCHLIST.exists():
            raw_entries = AIS_WATCHLIST.read_text(errors="replace").splitlines()
    except Exception:
        raw_entries = []

    seen: set[str] = set()
    out: list[str] = []
    for item in raw_entries:
        for piece in str(item or "").replace(",", "\n").splitlines():
            norm = normalize_ais_watchlist_entry(piece)
            if norm and norm not in seen:
                seen.add(norm)
                out.append(norm)
    return out


def write_ais_watchlist(entries: Any) -> list[str]:
    """Write normalized AIS vessel watchlist text and return saved entries."""
    ensure_runtime_dirs()
    if isinstance(entries, str):
        raw_entries = entries.replace(",", "\n").splitlines()
    else:
        raw_entries = list(entries or [])
    seen: set[str] = set()
    out: list[str] = []
    for item in raw_entries:
        norm = normalize_ais_watchlist_entry(item)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    AIS_WATCHLIST.parent.mkdir(parents=True, exist_ok=True)
    AIS_WATCHLIST.write_text("\n".join(out) + ("\n" if out else ""))
    try:
        os.chmod(AIS_WATCHLIST, 0o640)
    except Exception:
        pass
    return out


def service_is_active(name: str) -> bool:
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", name], check=False).returncode == 0
    except Exception:
        return False

def port_listening(port: int, host: str = "") -> bool:
    try:
        out = subprocess.check_output(["ss", "-lnt"], text=True, timeout=3)
        needle = f":{port}"
        return any(needle in line for line in out.splitlines())
    except Exception:
        return False

def cot_stale_time(seconds: int = 60) -> Tuple[str, str]:
    now = dt.datetime.now(dt.timezone.utc)
    stale = now + dt.timedelta(seconds=seconds)
    return now.isoformat(timespec="milliseconds").replace("+00:00", "Z"), stale.isoformat(timespec="milliseconds").replace("+00:00", "Z")

def normalize_callsign(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).upper()

def parse_float(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        if isinstance(value, str) and value.lower() == "ground":
            return 0.0
        return float(value)
    except Exception:
        return None

def extract_cot_position(xml_bytes: bytes) -> Optional[Dict[str, Any]]:
    """Best-effort extraction of callsign/uid/lat/lon from inbound EUD CoT."""
    try:
        text = xml_bytes.decode("utf-8", errors="replace").strip()
        if not text.startswith("<"):
            return None
        root = ET.fromstring(text)
        if root.tag.split("}")[-1] != "event":
            return None
        uid = root.attrib.get("uid", "")
        point = None
        detail = None
        for child in list(root):
            tag = child.tag.split("}")[-1]
            if tag == "point":
                point = child
            elif tag == "detail":
                detail = child
        if point is None:
            return None
        lat = parse_float(point.attrib.get("lat"))
        lon = parse_float(point.attrib.get("lon"))
        if lat is None or lon is None:
            return None
        callsign = ""
        if detail is not None:
            for d in detail.iter():
                if d.tag.split("}")[-1] == "contact":
                    callsign = d.attrib.get("callsign", "") or callsign
        return {"uid": uid, "callsign": callsign or uid, "lat": lat, "lon": lon, "type": root.attrib.get("type", ""), "updated": now_iso()}
    except Exception:
        return None

def update_eud_position(pos: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and persist an inbound EUD position through Priority Chain policy."""
    return priority_update_eud_position(pos)


def resolve_adsb_center(
    max_live_age_seconds: int = 90,
    source_id: Optional[str] = None,
) -> Tuple[Optional[float], Optional[float], str]:
    """Resolve the shared Priority Chain center.

    ``max_live_age_seconds`` remains in the signature for compatibility with
    older callers.  The Web GUI's persisted Priority Chain freshness policy is
    authoritative in i192.  ``source_id`` applies the source checkbox: selected
    sources follow live/last-known callsigns, while unselected sources retain
    the fixed fallback center.
    """
    _ = max_live_age_seconds
    return resolve_priority_center(source_id=source_id)

def miles_to_nm(miles: float) -> int:
    # Airplanes.live point radius is NM; UI/user commands are miles.
    nm = round(float(miles) * 0.868976)
    return max(1, min(250, int(nm)))

ADSB_PROFILE_ALIASES = {
    "": "all",
    "all": "all",
    "normal": "all",
    "quiet": "quiet",
    "mil": "mil",
    "military": "mil",
    "heli": "heli",
    "helicopter": "heli",
    "helicopters": "heli",
    "tactical": "tactical",
    "watch": "watch",
    "watchlist": "watch",
    "watchlist-only": "watch",
    "watchlist_only": "watch",
}


def normalize_adsb_profile(profile: str) -> str:
    text = str(profile or "all").strip().lower().replace("_", "-")
    return ADSB_PROFILE_ALIASES.get(text, text if text in {"all", "quiet", "mil", "heli", "tactical", "watch"} else "all")


def get_profile_default_miles(profile: str) -> Optional[int]:
    profile = normalize_adsb_profile(profile)
    return {
        "all": 10,
        "quiet": 10,
        "mil": 200,
        "heli": 50,
        "tactical": 10,
        "watch": None,
    }.get(profile, 10)

def current_adsb_range_miles(adsb_env: Dict[str, str]) -> float:
    # Runtime command implementation can set ADSB_RANGE_MODE=manual/default and ADSB_RANGE_MILES.
    profile = normalize_adsb_profile(adsb_env.get("ADSB_PROFILE", "all"))
    mode = adsb_env.get("ADSB_RANGE_MODE", "default").lower()
    if mode == "manual":
        val = parse_float(adsb_env.get("ADSB_RANGE_MILES"))
        if val is not None:
            return max(1.0, min(288.0, float(val)))  # 250 NM ~= 288 mi
    default = get_profile_default_miles(profile)
    if default is None:
        val = parse_float(adsb_env.get("ADSB_RANGE_MILES"))
        return max(1.0, min(288.0, float(val or 10)))
    return default

_direct_feed_publisher_lock = threading.RLock()
_direct_feed_publisher_socket: Optional[socket.socket] = None
_direct_feed_publisher_endpoint: Optional[Tuple[str, int]] = None


def _close_direct_feed_publisher() -> None:
    """Close the process-local persistent Direct Feed publisher connection."""
    global _direct_feed_publisher_socket, _direct_feed_publisher_endpoint
    sock = _direct_feed_publisher_socket
    _direct_feed_publisher_socket = None
    _direct_feed_publisher_endpoint = None
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass


def _open_direct_feed_publisher(host: str, port: int, timeout: float) -> socket.socket:
    sock = socket.create_connection((host, port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass
    return sock


def send_to_direct_feed(cot: str, host: str = "127.0.0.1", port: int = 4243, timeout: float = 2.0) -> Tuple[bool, str]:
    """Publish newline-framed CoT over one persistent process-local connection.

    Earlier releases opened a new TCP connection for every event. Large NIFC
    perimeter cycles could therefore fill the localhost accept backlog with
    thousands of CLOSE-WAIT/FIN-WAIT sockets. Each source worker now reuses one
    connection and reconnects once when the listener has restarted.
    """
    global _direct_feed_publisher_socket, _direct_feed_publisher_endpoint
    endpoint = (str(host), int(port))
    data = cot.encode("utf-8")
    if not data.endswith(b"\n"):
        data += b"\n"
    errors = []
    with _direct_feed_publisher_lock:
        if _direct_feed_publisher_endpoint != endpoint:
            _close_direct_feed_publisher()
        for _attempt in range(2):
            try:
                if _direct_feed_publisher_socket is None:
                    _direct_feed_publisher_socket = _open_direct_feed_publisher(endpoint[0], endpoint[1], timeout)
                    _direct_feed_publisher_endpoint = endpoint
                _direct_feed_publisher_socket.sendall(data)
                return True, "sent-persistent"
            except ConnectionRefusedError:
                errors.append(f"direct-feed ingest unavailable on {host}:{port}")
                _close_direct_feed_publisher()
            except Exception as exc:
                errors.append(str(exc))
                _close_direct_feed_publisher()
        return False, "; ".join(errors[-2:]) or f"direct-feed ingest unavailable on {host}:{port}"

def send_to_tak_server(cot: str, core: Dict[str, str], timeout: float = 5.0) -> Tuple[bool, str]:
    host = core.get("TAK_SERVER_HOST", "").strip()
    port_s = core.get("TAK_SERVER_PORT", "").strip()
    proto = core.get("TAK_SERVER_PROTOCOL", "tls").strip().lower()
    if not host or not port_s:
        return False, "TAK server host/port not configured"
    try:
        port = int(port_s)
    except Exception:
        return False, "TAK server port invalid"
    try:
        raw = socket.create_connection((host, port), timeout=timeout)
        if proto == "tls":
            ca = core.get("TAK_CA_CERT", "")
            cert = core.get("TAK_CLIENT_CERT", "")
            key = core.get("TAK_CLIENT_KEY", "")
            ctx = ssl.create_default_context(cafile=ca if ca else None)
            ctx.check_hostname = False
            if cert and key:
                ctx.load_cert_chain(certfile=cert, keyfile=key)
            with ctx.wrap_socket(raw, server_hostname=host) as s:
                data = cot.encode("utf-8")
                if not data.endswith(b"\n"):
                    data += b"\n"
                s.sendall(data)
        else:
            data = cot.encode("utf-8")
            if not data.endswith(b"\n"):
                data += b"\n"
            raw.sendall(data)
            raw.close()
        # Direct-to-TAK-server publishers bypass the Direct Feed ingest recorder.
        # Record only after a successful send. Direct Feed output remains recorded
        # by tak_direct_feed.py, avoiding duplicate writes in the normal path.
        try:
            from tak_gateway_replay import record_cot
            record_cot(cot, source_hint="gateway")
        except Exception:
            pass
        return True, "sent"
    except Exception as exc:
        return False, str(exc)

def xml_attr(value: Any) -> str:
    """Escape XML attribute values for CoT detail fields."""
    s = str(value or "")
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")

def xml_text(value: Any) -> str:
    """Escape XML text content while preserving newlines."""
    s = str(value or "")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")



def is_drone(ac: Dict[str, Any]) -> bool:
    """Best-effort ADS-B/readsb drone/RPV detection."""
    cat = str(ac.get("category") or "").upper()
    blob = text_blob(ac)
    return cat == "B6" or any(k in blob for k in ("UAV", "UAS", "RPV", "DRONE"))


def aircraft_platform(ac: Dict[str, Any]) -> str:
    """Return fixed-wing, helicopter, or drone for icon selection."""
    if is_heli(ac):
        return "helicopter"
    if is_drone(ac):
        return "drone"
    return "fixed-wing"


def aircraft_owner_class(ac: Dict[str, Any]) -> str:
    """Return civilian, government, or military as a display/icon class."""
    owner, _reason = aircraft_owner_class_reason(ac)
    return owner


def aircraft_owner_class_reason(ac: Dict[str, Any]) -> Tuple[str, str]:
    """Return (class, reason) for ADS-B ownership classification.

    No manual classification commands are used. The classifier is automatic and
    intentionally conservative: explicit military flags and strong military
    strings win first, then government/public-safety terms, then civilian.
    """
    mil, mil_reason = military_match_reason(ac)
    if mil:
        return "military", mil_reason
    gov, gov_reason = government_match_reason(ac)
    if gov:
        return "government", gov_reason
    return "civilian", "default-civilian"


ADSB_CLASS_STYLE = {
    # Colors are driven primarily by CoT affiliation/icon family in ATAK, not
    # just overlay style: neutral=green, friendly=blue, hostile=red.
    "civilian": {"label": "CIV", "color_name": "neutral-green", "argb": "-16711936", "hex": "#00FF00"},
    "military": {"label": "MIL", "color_name": "friendly-blue", "argb": "-16776961", "hex": "#0000FF"},
    "government": {"label": "GOV", "color_name": "hostile-red-icon", "argb": "-65536", "hex": "#FF0000"},
}


def aircraft_symbol(ac: Dict[str, Any]) -> Tuple[str, str, str, Dict[str, str]]:
    """Return (CoT type, platform, owner class, style) for ATAK ADS-B rendering.

    Function-family mapping:
      * civilian aircraft -> Air/Civilian function branch: a-n-A-C-*
      * military aircraft -> Air/Military function branch: a-f-A-M-*
      * government/public-safety -> Air/Civilian function branch with hostile/red
        affiliation for requested visual separation: a-h-A-C-*

    The military branch is intentionally A-M-* rather than A-C-* so ATAK can use
    its built-in friendly MIL-STD aircraft symbols for military tracks.
    """
    platform = aircraft_platform(ac)
    owner = aircraft_owner_class(ac)
    style = ADSB_CLASS_STYLE.get(owner, ADSB_CLASS_STYLE["civilian"])

    if platform == "helicopter":
        branch = "H"
    elif platform == "drone":
        # Keep Q for UAS/RPV until we validate a better ATAK-native unmanned
        # aircraft function branch in the built-in icon set.
        branch = "Q"
    else:
        branch = "F"

    if owner == "military":
        cot_type = f"a-f-A-M-{branch}"
    elif owner == "government":
        cot_type = f"a-h-A-C-{branch}"
    else:
        cot_type = f"a-n-A-C-{branch}"
    return cot_type, platform, owner, style


KNOT_TO_MPS = 0.514444444444
KNOT_TO_MPH = 1.15077944802

def adsb_groundspeed_values(ac: Dict[str, Any]) -> Tuple[float, float, float, str]:
    """Return ADS-B ground speed as (m/s for CoT, knots, mph, source field).

    readsb/Airplanes.live `gs` is ground speed in knots. CoT `<track speed>`
    is expected as meters per second by TAK clients. Earlier builds passed knots
    through directly, which made ATAK display speeds roughly 1.94x too high.
    """
    source = "gs"
    gs_kt = parse_float(ac.get("gs"))
    if gs_kt is None:
        # Keep these fallbacks conservative. Many feeds expose IAS/TAS in knots,
        # but ground speed is preferred for map tracks.
        for key in ("tas", "ias"):
            val = parse_float(ac.get(key))
            if val is not None:
                gs_kt = val
                source = key
                break
    if gs_kt is None:
        gs_kt = 0.0
        source = "missing"
    gs_mps = gs_kt * KNOT_TO_MPS
    gs_mph = gs_kt * KNOT_TO_MPH
    return gs_mps, gs_kt, gs_mph, source


TAKGATE_ADSB_ICONSET_UID = "0b44d313-fc48-4d14-91fc-7f6c03f9e48d"

def takgate_adsb_usericon_detail(owner: str, platform: str) -> str:
    """Return usericon detail for non-military ADS-B tracks.

    Military tracks intentionally omit usericon so ATAK renders the built-in
    friendly MIL-STD air/military symbol from the CoT type (a-f-A-M-*).
    Civilian and GOV/public-safety tracks continue to use the imported TAK
    Gateway iconset because ATAK did not reliably honor built-in civilian/government
    aviation icon paths during testing.
    """
    if owner == "military":
        return ""
    owner_key = "gov" if owner == "government" else "civ"
    platform_key = "heli" if platform == "helicopter" else "drone" if platform == "drone" else "plane"
    return f'<usericon iconsetpath="{xml_attr(TAKGATE_ADSB_ICONSET_UID + "/" + owner_key + "_" + platform_key + ".png")}"/>'


def adsb_first_text(ac: Dict[str, Any], *keys: str) -> str:
    """Return first non-empty ADS-B field as a stripped string."""
    for key in keys:
        val = ac.get(key)
        if val is None:
            continue
        s = str(val).strip()
        if s:
            return s
    return ""


def adsb_altitude_ft_value(ac: Dict[str, Any]) -> Tuple[Optional[float], str]:
    """Return best altitude in feet plus source field name."""
    alt = parse_float(ac.get("alt_baro"))
    if alt is not None:
        return alt, "alt_baro"
    alt = parse_float(ac.get("alt_geom"))
    if alt is not None:
        return alt, "alt_geom"
    return None, ""


def adsb_emergency_value(ac: Dict[str, Any]) -> str:
    """Return true/false for emergency metadata.

    ADS-B/readsb style feeds may expose `emergency`; emergency squawks are also
    treated as true: 7500, 7600, 7700.
    """
    squawk = str(ac.get("squawk") or "").strip()
    emergency = str(ac.get("emergency") or "").strip().lower()
    if squawk in ("7500", "7600", "7700"):
        return "true"
    if emergency and emergency not in ("none", "false", "0", "no", "normal"):
        return "true"
    return "false"


def adsb_remarks(
    callsign: str,
    aircraft_type: str,
    aircraft_desc: str,
    registration: str,
    operator_name: str,
    altitude_ft: Optional[float],
    speed_kt: float,
    speed_mph: float,
    track: float,
    owner: str,
    classification_reason: str,
    emergency: str = "false",
) -> str:
    """Build concise multi-line ADS-B marker remarks."""
    type_text = aircraft_type
    if aircraft_type and aircraft_desc:
        type_text = f"{aircraft_type} / {aircraft_desc}"
    elif aircraft_desc:
        type_text = aircraft_desc
    lines = [f"ADS-B: {callsign or 'Unknown'}"]
    if type_text:
        lines.append(f"Type: {type_text}")
    if registration:
        lines.append(f"Registration: {registration}")
    if operator_name:
        lines.append(f"Operator: {operator_name}")
    if altitude_ft is not None:
        lines.append(f"Alt: {altitude_ft:.0f} ft")
    lines.append(f"GS: {speed_kt:.0f} kt / {speed_mph:.0f} mph")
    lines.append(f"Track: {track:.0f}°")
    lines.append(f"Class: {owner}")
    if str(emergency).lower() == "true":
        lines.append("Emergency: YES")
    return "\n".join(lines)



def emergency_overlay_cot(emergency: str) -> str:
    """Return true-red CoT overlay tags only for aircraft broadcasting emergency."""
    if str(emergency).strip().lower() != "true":
        return ""
    # True red. Used only for emergency indication, not normal GOV/public-safety classification.
    return '<color argb="-65536" value="#FF0000"/><strokeColor value="#FF0000"/><fillColor value="#FF0000"/>'


def aircraft_to_cot(ac: Dict[str, Any], stale_seconds: int = 70) -> Optional[str]:
    hexid = str(ac.get("hex") or ac.get("icao") or "").strip().upper()
    if not hexid:
        return None
    lat = parse_float(ac.get("lat"))
    lon = parse_float(ac.get("lon"))
    # readsb/Airplanes.live may provide recent fallback in lastPosition.
    if (lat is None or lon is None) and isinstance(ac.get("lastPosition"), dict):
        lat = parse_float(ac["lastPosition"].get("lat"))
        lon = parse_float(ac["lastPosition"].get("lon"))
    if lat is None or lon is None:
        return None

    altitude_ft, _alt_source = adsb_altitude_ft_value(ac)
    hae = (altitude_ft or 0.0) * 0.3048
    speed_mps, speed_kt, speed_mph, _speed_source = adsb_groundspeed_values(ac)
    track = parse_float(ac.get("track")) or 0.0

    flight = adsb_first_text(ac, "flight")
    registration = adsb_first_text(ac, "r", "registration")
    aircraft_type = adsb_first_text(ac, "t", "type")
    aircraft_desc = adsb_first_text(ac, "desc", "description")
    operator_name = adsb_first_text(ac, "operator", "ownOp")
    owner_operator = adsb_first_text(ac, "ownOp", "operator")
    category = adsb_first_text(ac, "category")
    emergency = adsb_emergency_value(ac)

    raw_callsign = flight or registration or hexid
    uid = f"TAKGATE-ADSB-V31-{hexid}"
    cot_type, platform, owner, _style = aircraft_symbol(ac)
    _owner_check, classification_reason = aircraft_owner_class_reason(ac)

    remarks = adsb_remarks(
        raw_callsign,
        aircraft_type,
        aircraft_desc,
        registration,
        operator_name,
        altitude_ft,
        speed_kt,
        speed_mph,
        track,
        owner,
        classification_reason,
        emergency,
    )
    altitude_meta = "" if altitude_ft is None else f"{altitude_ft:.0f}"

    # Prefer source observation age where available so Replay does not stamp an
    # entire delayed snapshot as if every aircraft was observed simultaneously.
    seen_age = parse_float(ac.get("seen_pos"))
    if seen_age is None:
        seen_age = parse_float(ac.get("seen"))
    observed = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=max(0.0, seen_age or 0.0))
    t = observed.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    stale = (observed + dt.timedelta(seconds=max(10, stale_seconds))).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="{xml_attr(cot_type)}" how="m-g" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="{hae:.1f}" ce="9999999" le="9999999"/>'
        f'<detail><contact callsign="{xml_attr(raw_callsign)}"/>'
        f'{takgate_adsb_usericon_detail(owner, platform)}'
        f'{emergency_overlay_cot(emergency)}'
        f'<track speed="{speed_mps:.2f}" course="{track:.1f}"/>'
        f'<remarks>{xml_text(remarks)}</remarks>'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i215"/>'
        f'<takgateway_adsb '
        f'hex="{xml_attr(hexid)}" '
        f'flight="{xml_attr(flight)}" '
        f'registration="{xml_attr(registration)}" '
        f'aircraft_type="{xml_attr(aircraft_type)}" '
        f'aircraft_desc="{xml_attr(aircraft_desc)}" '
        f'operator="{xml_attr(operator_name)}" '
        f'owner_operator="{xml_attr(owner_operator)}" '
        f'category="{xml_attr(category)}" '
        f'emergency="{xml_attr(emergency)}" '
        f'provider="{xml_attr(adsb_first_text(ac, "_takgateway_provider", "provider"))}" '
        f'altitude_ft="{xml_attr(altitude_meta)}" '
        f'groundspeed_mph="{speed_mph:.0f}" '
        f'classification="{xml_attr(owner)}" '
        f'classification_reason="{xml_attr(classification_reason)}"'
        f'/></detail></event>'
    )

def ac_altitude_ft(ac: Dict[str, Any]) -> Optional[float]:
    raw = ac.get("alt_baro")
    if isinstance(raw, str) and raw.strip().lower() == "ground":
        return 0.0
    alt = parse_float(raw)
    if alt is None:
        raw = ac.get("alt_geom")
        if isinstance(raw, str) and raw.strip().lower() == "ground":
            return 0.0
        alt = parse_float(raw)
    return alt


def adsb_filter_class(ac: Dict[str, Any]) -> str:
    """Return the operator-facing ADS-B filter class.

    This classification is intentionally separate from the CoT affiliation/icon
    classifier so adding an Unknown filter cannot change existing ATAK symbols.
    Strong military and government/public-safety evidence wins first. Aircraft
    with no descriptive identity beyond a Mode-S address are Unknown; remaining
    tracks are treated as Civil for publishing-filter purposes.
    """
    if is_military(ac):
        return "military"
    if government_match_reason(ac)[0]:
        return "government"
    descriptive = adsb_first_text(
        ac, "flight", "r", "registration", "t", "type", "desc", "description",
        "ownOp", "operator", "category",
    )
    return "civilian" if descriptive else "unknown"


def adsb_operator_filter_match(ac: Dict[str, Any], cfg: Dict[str, str]) -> Tuple[bool, str]:
    """Apply explicit WebGUI ADS-B publishing filters after profile selection.

    The new controls affect publication only. Callers may still record rejected
    rows to Replay before omitting them from live TAK output.
    """
    cls = adsb_filter_class(ac)
    class_key = {
        "civilian": "ADSB_FILTER_CIVIL",
        "government": "ADSB_FILTER_GOVERNMENT",
        "military": "ADSB_FILTER_MILITARY",
        "unknown": "ADSB_FILTER_UNKNOWN",
    }[cls]
    if not bool_env(cfg.get(class_key), True):
        return False, f"class:{cls}"

    mode = str(cfg.get("ADSB_FILTER_ALTITUDE_MODE") or "all").strip().lower()
    if mode not in ("all", "above", "below"):
        mode = "all"
    if mode == "all":
        return True, "matched"

    threshold = parse_float(cfg.get("ADSB_FILTER_ALTITUDE_FT"))
    if threshold is None or threshold < 0:
        return True, "matched"
    altitude = ac_altitude_ft(ac)
    if altitude is None:
        return False, "altitude:unknown"
    if mode == "above" and altitude < threshold:
        return False, "altitude:below-threshold"
    if mode == "below" and altitude > threshold:
        return False, "altitude:above-threshold"
    return True, "matched"

# Automatic ADS-B ownership classifier. No runtime classification commands.
# Military matches are evaluated before government/public-safety matches so
# "United States Air Force" is military, not government because it contains STATE.
MILITARY_WORDS = (
    "USAF", "ARMY", "NAVY", "USMC", "MARINE", "MARINES", "MIL", "MILITARY",
    "NATO", "COAST GUARD", "USCG", "AIR FORCE",
    "UNITED STATES MARINE CORP", "UNITED STATES MARINE CORPS",
    "UNITED STATES AIR FORCE", "UNITED STATES NAVY", "UNITED STATES ARMY",
    "UNITED STATES COAST GUARD", "US MARINE CORPS", "US AIR FORCE", "US NAVY",
    "US ARMY", "US COAST GUARD",
)

MILITARY_CALLSIGN_PREFIXES = (
    "RCH", "REACH", "PAT", "SAM", "SPAR", "VV", "VM", "CNV", "CFC",
)

GOVERNMENT_WORDS = (
    "GOV", "GOVERNMENT",
    "POLICE", "SHERIFF", "FIRE", "CALFIRE", "CAL FIRE", "CHP", "LAPD", "LASD",
    "CBP", "DHS", "FBI", "DEA", "FEMA",
    "CITY OF", "COUNTY", "COUNTY OF", "DISTRICT OF", "STATE OF", "DEPT OF", "DEPARTMENT OF",
    "STATE", "CITY", "RESCUE", "MEDEVAC", "AIR AMBULANCE", "MEDICAL",
)

# Public-safety-style callsign prefixes. Keep this list conservative to avoid
# classifying ordinary airline/private callsigns as government.
GOVERNMENT_CALLSIGN_PREFIXES = (
    "LAPD", "LASD", "CHP", "CALFIRE", "CBP", "FBI", "DEA", "FEMA",
    "SHERIFF", "POLICE", "RESCUE", "MEDEVAC", "MED", "AIRMED", "LIFEFLIGHT",
)

# Conservative known military ICAO heuristic. US military Mode-S addresses
# commonly appear in the AE**** range in public ADS-B datasets.
MILITARY_HEX_PREFIXES = ("AE",)


def normalize_blob_text(value: Any) -> str:
    raw = str(value or "").upper()
    # Keep alphanumeric, spaces, and a few separators; normalize the rest to spaces.
    cleaned = re.sub(r"[^A-Z0-9]+", " ", raw)
    return re.sub(r"\s+", " ", cleaned).strip()


def text_blob(ac: Dict[str, Any]) -> str:
    vals = []
    # Airplanes.live/readsb fields that may expose callsign, registration, type,
    # description, owner, operator, or database tags.
    for k in (
        "flight", "r", "t", "desc", "ownOp", "operator", "type", "category",
        "icaoType", "year", "messages", "dbFlags", "nav_modes", "emergency",
    ):
        v = ac.get(k)
        if v is not None:
            vals.append(str(v))
    return normalize_blob_text(" ".join(vals))


def flight_text(ac: Dict[str, Any]) -> str:
    return normalize_blob_text(ac.get("flight") or ac.get("call") or "")


def hex_text(ac: Dict[str, Any]) -> str:
    return re.sub(r"[^A-F0-9]", "", str(ac.get("hex") or ac.get("icao") or "").upper())


def phrase_in_blob(blob: str, phrase: str) -> bool:
    phrase_norm = normalize_blob_text(phrase)
    if not phrase_norm:
        return False
    # Word-boundary matching avoids CITY matching VELOCITY, etc.
    return re.search(r"(?<![A-Z0-9])" + re.escape(phrase_norm) + r"(?![A-Z0-9])", blob) is not None


def callsign_prefix_match(flight: str, prefixes: Tuple[str, ...]) -> Optional[str]:
    if not flight:
        return None
    compact = flight.replace(" ", "")
    for prefix in prefixes:
        p = normalize_blob_text(prefix).replace(" ", "")
        if compact.startswith(p):
            return prefix
    return None


def military_match_reason(ac: Dict[str, Any]) -> Tuple[bool, str]:
    if bool(ac.get("military")):
        return True, "explicit-military-flag"
    try:
        if int(ac.get("dbFlags", 0)) & 1:
            return True, "dbFlags-military-bit"
    except Exception:
        pass
    hx = hex_text(ac)
    if hx and any(hx.startswith(prefix) for prefix in MILITARY_HEX_PREFIXES):
        return True, f"military-hex-prefix:{hx[:2]}"
    flight = flight_text(ac)
    prefix = callsign_prefix_match(flight, MILITARY_CALLSIGN_PREFIXES)
    if prefix:
        return True, f"military-callsign-prefix:{prefix}"
    blob = text_blob(ac)
    for phrase in sorted(MILITARY_WORDS, key=len, reverse=True):
        if phrase_in_blob(blob, phrase):
            return True, f"military-keyword:{phrase}"
    return False, "no-military-match"


def government_match_reason(ac: Dict[str, Any]) -> Tuple[bool, str]:
    flight = flight_text(ac)
    prefix = callsign_prefix_match(flight, GOVERNMENT_CALLSIGN_PREFIXES)
    if prefix:
        return True, f"government-callsign-prefix:{prefix}"
    blob = text_blob(ac)
    for phrase in sorted(GOVERNMENT_WORDS, key=len, reverse=True):
        if phrase_in_blob(blob, phrase):
            return True, f"government-keyword:{phrase}"
    return False, "no-government-match"


def is_military(ac: Dict[str, Any]) -> bool:
    return military_match_reason(ac)[0]


def is_government(ac: Dict[str, Any]) -> bool:
    # Tactical profile should include military and government/public-safety.
    if is_military(ac):
        return True
    return government_match_reason(ac)[0]

def is_heli(ac: Dict[str, Any]) -> bool:
    cat = str(ac.get("category") or "").upper()
    t = str(ac.get("t") or "").upper()
    desc = str(ac.get("desc") or "").upper()
    return cat == "A7" or t.startswith("H") or "HELI" in desc or "ROTOR" in desc

def aircraft_matches_profile(ac: Dict[str, Any], profile: str, watchlist: set[str]) -> bool:
    profile = normalize_adsb_profile(profile)
    ident = {
        normalize_adsb_watchlist_entry(ac.get("hex")),
        normalize_adsb_watchlist_entry(ac.get("flight")),
        normalize_adsb_watchlist_entry(ac.get("r")),
    }
    ident.discard("")
    if profile == "all":
        return True
    if profile == "tactical":
        return is_government(ac)
    if profile == "mil":
        return is_military(ac)
    if profile == "heli":
        return is_heli(ac)
    if profile == "quiet":
        alt = ac_altitude_ft(ac)
        return alt is not None and alt < 3000
    if profile == "watch":
        return bool(ident & watchlist)
    return True
