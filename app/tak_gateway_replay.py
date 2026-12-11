#!/usr/bin/env python3
"""TAK Gateway Replay Mode helpers.

Records TAK Gateway Direct Feed CoT output and inbound EUD PLI into compressed
JSONL replay chunks, then can replay selected windows back into Direct Feed.
Replay is intentionally Direct Feed only and excludes destructive GeoChat data
management commands.
"""
from __future__ import annotations

import datetime as dt
import gzip
import fcntl
import hashlib
import json
import os
import queue
import re
import shutil
import socket
import sqlite3
import threading
import time
import uuid
import zlib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

ETC_DIR = Path("/etc/tak-gateway")
STATE_DIR = Path("/var/lib/tak-gateway")
REPLAY_ENV = ETC_DIR / "replay.env"
REPLAY_STATUS = STATE_DIR / "replay-status.json"
REPLAY_RECORDER_HEALTH = STATE_DIR / "replay-recorder-health.json"
REPLAY_CONTROL = STATE_DIR / "replay-control.json"
REPLAY_LIVE_UIDS = STATE_DIR / "replay-live-uids.json"
REPLAY_RECORDING_SESSIONS = STATE_DIR / "replay-recording-sessions.json"
REPLAY_PERIOD_METADATA = STATE_DIR / "replay-period-metadata.json"
REPLAY_PERIOD_INDEX_DB = STATE_DIR / "replay-period-index.sqlite3"
REPLAY_PERIOD_INDEX_LOCK_FILE = STATE_DIR / "replay-period-index.rebuild.lock"
REPLAY_PERIOD_INDEX_SCHEMA_VERSION = 8
DEFAULT_REPLAY_DIR = STATE_DIR / "replay"
DEFAULT_DIRECT_INGEST_HOST = "127.0.0.1"
DEFAULT_DIRECT_INGEST_PORT = 4243
REPLAY_DETAIL_TAG = "takgateway_replay"
REPLAY_TICK_SECONDS = 1.0
REPLAY_SOURCE_KEYS = {
    "eud_pli": "TAKGW_REPLAY_RECORD_EUD_PLI",
    "adsb": "TAKGW_REPLAY_RECORD_ADSB",
    "ais": "TAKGW_REPLAY_RECORD_AIS",
    "usgs": "TAKGW_REPLAY_RECORD_USGS",
    "nws": "TAKGW_REPLAY_RECORD_NWS",
    "nifc": "TAKGW_REPLAY_RECORD_NIFC",
    "firms": "TAKGW_REPLAY_RECORD_FIRMS",
    "nhc": "TAKGW_REPLAY_RECORD_NHC",
}
REPLAY_SOURCE_ALIASES = {
    "eud": "eud_pli",
    "eud_pli": "eud_pli",
    "pli": "eud_pli",
    "adsb": "adsb",
    "ad_s_b": "adsb",
    "ais": "ais",
    "ais_vessels": "ais",
    "usgs": "usgs",
    "usgs_earthquakes": "usgs",
    "nws": "nws",
    "nws_alerts": "nws",
    "nifc": "nifc",
    "wfigs": "nifc",
    "nifc_fire_perimeters": "nifc",
    "firms": "firms",
    "nasa_firms": "firms",
    "nhc": "nhc",
    "tropical": "nhc",
}

_write_lock = threading.RLock()
_chunk_index_lock = threading.RLock()
_chunk_index_cache: Dict[str, Dict[str, Any]] = {}
_replay_period_index_lock = threading.RLock()
_replay_period_index_validation: Dict[str, Dict[str, Any]] = {}
_replay_period_index_threads: Dict[str, threading.Thread] = {}
_replay_period_index_schema_ready = False
_replay_period_index_progress_write_interval = 1.0
_recent_hashes: Dict[str, str] = {}
_last_cleanup = 0.0
REPLAY_INITIAL_BUFFER_EVENTS = 100
REPLAY_INITIAL_BUFFER_MIN_EVENTS = 10
REPLAY_QUEUE_MAX_EVENTS = 50000
REPLAY_INITIAL_BUFFER_WALL_SECONDS = 15.0
REPLAY_INITIAL_BUFFER_MIN_TIMELINE_SECONDS = 30.0
REPLAY_INITIAL_BUFFER_MAX_TIMELINE_SECONDS = 900.0
REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS = 15 * 60
REPLAY_CONTINUITY_INTERVAL_SECONDS = 15 * 60
_replay_state_checkpoint_threads: Dict[str, threading.Thread] = {}
_replay_search_index_threads: Dict[str, threading.Thread] = {}
_replay_maintenance_lock = threading.RLock()
_replay_search_metrics_cache: Dict[str, Dict[str, Any]] = {}


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def now_iso() -> str:
    return utc_now().isoformat(timespec="seconds")


def ensure_dirs() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def server_local_tz() -> dt.tzinfo:
    try:
        return dt.datetime.now().astimezone().tzinfo or dt.timezone.utc
    except Exception:
        return dt.timezone.utc


def ensure_utc(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def server_local_datetime(value: dt.datetime) -> dt.datetime:
    return ensure_utc(value).astimezone(server_local_tz())


def fmt_server_local(value: dt.datetime | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ""
        try:
            value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except Exception:
            return text
    return server_local_datetime(value).strftime("%Y-%m-%d %H:%M")



def parse_env(path: Path = REPLAY_ENV) -> Dict[str, str]:
    data: Dict[str, str] = {}
    if not path.exists():
        return data
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and ((value[0] == value[-1] == '"') or (value[0] == value[-1] == "'")):
            value = value[1:-1]
        data[key.strip()] = value
    return data


def bool_env(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on", "y")


def write_env(values: Dict[str, str]) -> None:
    ETC_DIR.mkdir(parents=True, exist_ok=True)
    lines = ["# TAK Gateway Replay Mode configuration", "# Generated by TAK Gateway setup web UI", ""]
    for key in sorted(values):
        val = str(values[key]).replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{key}="{val}"')
    REPLAY_ENV.write_text("\n".join(lines) + "\n")
    try:
        os.chmod(REPLAY_ENV, 0o640)
    except Exception:
        pass


def default_env() -> Dict[str, str]:
    return {
        "TAKGW_REPLAY_RECORDING_ENABLE": "false",
        "TAKGW_REPLAY_RECORDING_NAME": "",
        "TAKGW_REPLAY_PLAYBACK_ENABLE": "false",
        "TAKGW_REPLAY_DIR": str(DEFAULT_REPLAY_DIR),
        "TAKGW_REPLAY_RETENTION": "6h",
        "TAKGW_REPLAY_MAX_DISK": "500MB",
        "TAKGW_REPLAY_MIN_FREE": "1GB",
        "TAKGW_REPLAY_COMPRESS": "true",
        "TAKGW_REPLAY_RECORD_EUD_PLI": "true",
        "TAKGW_REPLAY_RECORD_ADSB": "true",
        "TAKGW_REPLAY_RECORD_AIS": "true",
        "TAKGW_REPLAY_RECORD_USGS": "true",
        "TAKGW_REPLAY_RECORD_NWS": "true",
        "TAKGW_REPLAY_RECORD_NIFC": "true",
        "TAKGW_REPLAY_RECORD_FIRMS": "true",
        "TAKGW_REPLAY_RECORD_NHC": "true",
        "TAKGW_REPLAY_DIRECT_INGEST_HOST": DEFAULT_DIRECT_INGEST_HOST,
        "TAKGW_REPLAY_DIRECT_INGEST_PORT": str(DEFAULT_DIRECT_INGEST_PORT),
        "TAKGW_REPLAY_API_CORS_ORIGINS": "",
        "TAKGW_REPLAY_PERIOD_GAP_TOLERANCE_SECONDS": "120",
    }


def merged_env() -> Dict[str, str]:
    env = default_env()
    env.update(parse_env(REPLAY_ENV))
    return env


def parse_size_bytes(value: Any, default: int = 0) -> int:
    text = str(value or "").strip().lower()
    if not text:
        return default
    if text in ("0", "none", "no limit", "unlimited"):
        return 0
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([kmgt]?i?b?|bytes?)?$", text)
    if not m:
        return default
    num = float(m.group(1))
    unit = (m.group(2) or "b").lower()
    mult = 1
    if unit in ("k", "kb", "kib"):
        mult = 1024
    elif unit in ("m", "mb", "mib"):
        mult = 1024 ** 2
    elif unit in ("g", "gb", "gib"):
        mult = 1024 ** 3
    elif unit in ("t", "tb", "tib"):
        mult = 1024 ** 4
    return int(num * mult)


def parse_duration_seconds(value: Any, default: int = 6 * 3600) -> int:
    text = str(value or "").strip().lower()
    if not text:
        return default
    total = 0.0
    matched = False
    for num, unit in re.findall(r"([0-9]+(?:\.[0-9]+)?)\s*([wdhms])", text):
        matched = True
        n = float(num)
        if unit == "w":
            total += n * 7 * 86400
        elif unit == "d":
            total += n * 86400
        elif unit == "h":
            total += n * 3600
        elif unit == "m":
            total += n * 60
        elif unit == "s":
            total += n
    if matched:
        return max(60, int(total))
    try:
        return max(60, int(float(text) * 3600))
    except Exception:
        return default


def fmt_bytes(num: int) -> str:
    n = float(max(0, int(num)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(n)} B"
            if n < 10:
                return f"{n:.1f} {unit}"
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{int(num)} B"


def replay_dir(env: Optional[Dict[str, str]] = None) -> Path:
    env = env or merged_env()
    return Path(env.get("TAKGW_REPLAY_DIR") or str(DEFAULT_REPLAY_DIR)).expanduser()


def recording_enabled(env: Optional[Dict[str, str]] = None) -> bool:
    env = env or merged_env()
    return bool_env(env.get("TAKGW_REPLAY_RECORDING_ENABLE"), False)




def default_recording_name(when: Optional[dt.datetime] = None) -> str:
    local = (when or utc_now()).astimezone(server_local_tz())
    return local.strftime("%m-%d-%Y %H:%M")


def normalize_recording_name(value: Any, when: Optional[dt.datetime] = None) -> str:
    text = " ".join(str(value or "").strip().split())
    text = "".join(ch for ch in text if ch >= " " and ch not in ("/", "\\", "\x00"))[:100].strip(" .")
    return text or default_recording_name(when)


def recording_sessions() -> List[Dict[str, Any]]:
    data = read_json(REPLAY_RECORDING_SESSIONS, [])
    return data if isinstance(data, list) else []


def current_recording_session(create_if_missing: bool = True) -> Dict[str, Any]:
    env = merged_env()
    sessions = recording_sessions()
    for item in reversed(sessions):
        if isinstance(item, dict) and item.get("active"):
            return item
    if not recording_enabled(env) or not create_if_missing:
        return {}
    now = utc_now()
    chosen = default_recording_name(now)
    item = {
        "id": uuid.uuid4().hex,
        "name": chosen,
        "start_utc": now.isoformat(),
        "end_utc": "",
        "active": True,
    }
    sessions.append(item)
    write_json(REPLAY_RECORDING_SESSIONS, sessions[-500:])
    env["TAKGW_REPLAY_RECORDING_NAME"] = chosen
    write_env(env)
    return item


def set_recording_enabled(enabled: bool, name: Any = "") -> Dict[str, Any]:
    env = merged_env()
    sessions = recording_sessions()
    now = utc_now()
    active = next((item for item in reversed(sessions) if isinstance(item, dict) and item.get("active")), None)
    if enabled:
        # i206: a newly-created recording entry always begins with the current
        # server-local date/time. A user can rename it afterward, but stale or
        # previously-entered names must not carry into a new recording session.
        if active is None:
            chosen = default_recording_name(now)
            active = {"id": uuid.uuid4().hex, "name": chosen, "start_utc": now.isoformat(), "end_utc": "", "active": True}
            sessions.append(active)
        else:
            chosen = normalize_recording_name(active.get("name"), now)
        env["TAKGW_REPLAY_RECORDING_ENABLE"] = "true"
        env["TAKGW_REPLAY_RECORDING_NAME"] = chosen
        write_env(env)
        write_json(REPLAY_RECORDING_SESSIONS, sessions[-500:])
        return active
    env["TAKGW_REPLAY_RECORDING_ENABLE"] = "false"
    write_env(env)
    if active is not None:
        active["active"] = False
        active["end_utc"] = now.isoformat()
        write_json(REPLAY_RECORDING_SESSIONS, sessions[-500:])
    return active or {}




def update_active_recording_name(name: Any) -> Dict[str, Any]:
    """Rename the active recording without creating a new session."""
    sessions = recording_sessions()
    active = next((item for item in reversed(sessions) if isinstance(item, dict) and item.get("active")), None)
    if active is None:
        raise ValueError("Recording is not active.")
    try:
        started = ensure_utc(dt.datetime.fromisoformat(str(active.get("start_utc", "")).replace("Z", "+00:00")))
    except Exception:
        started = utc_now()
    chosen = normalize_recording_name(name, started)
    active["name"] = chosen
    write_json(REPLAY_RECORDING_SESSIONS, sessions[-500:])
    env = merged_env()
    env["TAKGW_REPLAY_RECORDING_NAME"] = chosen
    write_env(env)
    return active


def period_metadata() -> Dict[str, Any]:
    data = read_json(REPLAY_PERIOD_METADATA, {"renames": [], "merges": [], "entry_names": []})
    if not isinstance(data, dict):
        return {"renames": [], "merges": [], "entry_names": []}
    data.setdefault("renames", [])
    data.setdefault("merges", [])
    data.setdefault("entry_names", [])
    return data


def _replay_i206_entry_name(session_id: str, segment_anchor: dt.datetime, legacy_name: str = "") -> str:
    """Return the durable automatic name for a newly-created Playback entry.

    i206 starts tracking entry creation time without renaming entries that already
    existed before the upgrade.  Once the feature activation timestamp has been
    established, each newly observed segment gets a durable MM-DD-YYYY HH:MM
    name based on the server-local time when that entry was first created.
    Manual period renames still override this automatic name.
    """
    anchor = ensure_utc(segment_anchor)
    key = f"{str(session_id or '').strip()}|{anchor.isoformat()}"
    with _write_lock:
        data = period_metadata()
        started_text = str(data.get("entry_naming_i206_started_utc") or "").strip()
        started: Optional[dt.datetime] = None
        if started_text:
            try:
                started = ensure_utc(dt.datetime.fromisoformat(started_text.replace("Z", "+00:00")))
            except Exception:
                started = None
        if started is None:
            started = utc_now()
            data["entry_naming_i206_started_utc"] = started.isoformat()
            write_json(REPLAY_PERIOD_METADATA, data)

        # Preserve names of entries whose segment already existed when i206 was
        # first activated. This avoids an upgrade-time mass rename.
        if anchor < started:
            return normalize_recording_name(legacy_name, anchor) if legacy_name else default_recording_name(anchor)

        rows = [x for x in data.get("entry_names", []) if isinstance(x, dict)]
        for item in rows:
            if str(item.get("key") or "") == key:
                return normalize_recording_name(item.get("name"), anchor)

        created = utc_now()
        chosen = default_recording_name(created)
        rows.append({
            "key": key,
            "session_id": str(session_id or ""),
            "segment_anchor_utc": anchor.isoformat(),
            "created_utc": created.isoformat(),
            "name": chosen,
        })
        data["entry_names"] = rows[-2000:]
        write_json(REPLAY_PERIOD_METADATA, data)
        replay_period_index_touch(metadata_reason="entry-created")
        return chosen


def _same_period(item: Dict[str, Any], start: dt.datetime, end: dt.datetime, tolerance: int = 2) -> bool:
    try:
        a = ensure_utc(dt.datetime.fromisoformat(str(item.get("start_utc", "")).replace("Z", "+00:00")))
        b = ensure_utc(dt.datetime.fromisoformat(str(item.get("end_utc", "")).replace("Z", "+00:00")))
        return abs((a-start).total_seconds()) <= tolerance and abs((b-end).total_seconds()) <= tolerance
    except Exception:
        return False


def rename_replay_period(start: dt.datetime, end: dt.datetime, name: Any) -> Dict[str, Any]:
    """Persist a user-facing name for a logical replay period.

    Merged periods are materialized after ordinary rename metadata is applied, so
    their canonical name lives on the merge record itself.  Updating only the
    generic rename list would appear to succeed and then revert on the next UI
    refresh.  Detect that case and update the matching merge metadata in place.
    """
    start, end = ensure_utc(start), ensure_utc(end)
    chosen = normalize_recording_name(name, start)
    data = period_metadata()

    merge_updated = False
    merges = []
    for item in data.get("merges", []):
        if not isinstance(item, dict):
            continue
        current = dict(item)
        if _same_period(current, start, end):
            current["name"] = chosen
            merge_updated = True
        merges.append(current)
    data["merges"] = merges[-500:]

    rows = [x for x in data.get("renames", []) if isinstance(x, dict) and not _same_period(x, start, end)]
    if not merge_updated:
        rows.append({"start_utc": start.isoformat(), "end_utc": end.isoformat(), "name": chosen})
    data["renames"] = rows[-1000:]
    write_json(REPLAY_PERIOD_METADATA, data)
    replay_period_index_touch(metadata_reason="rename")

    # Verify the canonical logical period now resolves to the saved name before
    # telling the browser to exit edit mode.
    saved = next((p for p in replay_periods() if _same_period(p, start, end)), None)
    if saved is None:
        raise RuntimeError("The recording name was written, but the replay period could not be reloaded.")
    canonical = normalize_recording_name(saved.get("name"), start)
    if canonical != chosen:
        raise RuntimeError("The recording name could not be confirmed after saving.")
    return {"ok": True, "name": canonical, "start_utc": start.isoformat(), "end_utc": end.isoformat()}


def _format_gap(seconds: int) -> str:
    seconds = max(0, int(seconds or 0))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))
    if minutes:
        parts.append(f"{minutes} minute" + ("s" if minutes != 1 else ""))
    if secs or not parts:
        parts.append(f"{secs} second" + ("s" if secs != 1 else ""))
    return " ".join(parts)


def merge_replay_periods(first_start: dt.datetime, first_end: dt.datetime, second_start: dt.datetime, second_end: dt.datetime, name: Any = "", max_gap_seconds: int = 7200) -> Dict[str, Any]:
    first_start, first_end = ensure_utc(first_start), ensure_utc(first_end)
    second_start, second_end = ensure_utc(second_start), ensure_utc(second_end)
    if second_start < first_start:
        first_start, second_start = second_start, first_start
        first_end, second_end = second_end, first_end
    gap = max(0, int((second_start-first_end).total_seconds()))
    if gap > max_gap_seconds:
        raise ValueError(f"These recordings cannot be merged. The gap is {_format_gap(gap)}; the maximum allowed gap is 2 hours.")
    periods = replay_periods(apply_metadata=False)
    matches = [i for i,p in enumerate(periods) if _same_period(p, first_start, first_end) or _same_period(p, second_start, second_end)]
    if len(matches) != 2 or abs(matches[0]-matches[1]) != 1:
        raise ValueError("Only adjacent recordings can be merged.")
    chosen = normalize_recording_name(name or periods[matches[0]].get("name"), first_start)
    data = period_metadata()
    merges = [x for x in data.get("merges", []) if not (isinstance(x, dict) and _same_period(x, first_start, second_end))]
    merges.append({"start_utc": first_start.isoformat(), "end_utc": second_end.isoformat(), "name": chosen, "gap_seconds": gap})
    data["merges"] = merges[-500:]
    write_json(REPLAY_PERIOD_METADATA, data)
    replay_period_index_touch(metadata_reason="merge")
    return {"ok": True, "name": chosen, "gap_seconds": gap}


def recording_session_status() -> Dict[str, Any]:
    active = current_recording_session(create_if_missing=True)
    if not active:
        sessions = recording_sessions()
        active = sessions[-1] if sessions else {}
    if not active:
        return {"name": "", "elapsed_seconds": 0, "elapsed_display": "00:00:00", "active": False}
    try:
        start = ensure_utc(dt.datetime.fromisoformat(str(active.get("start_utc", "")).replace("Z", "+00:00")))
        end_text = str(active.get("end_utc") or "")
        end = utc_now() if active.get("active") else ensure_utc(dt.datetime.fromisoformat(end_text.replace("Z", "+00:00")))
        elapsed = max(0, int((end - start).total_seconds()))
    except Exception:
        elapsed = 0
    hours, rem = divmod(elapsed, 3600)
    minutes, seconds = divmod(rem, 60)
    return {**active, "elapsed_seconds": elapsed, "elapsed_display": f"{hours:02d}:{minutes:02d}:{seconds:02d}"}


def recording_name_for_period(start: dt.datetime, end: dt.datetime) -> str:
    best: Tuple[float, str] = (0.0, "")
    for item in recording_sessions():
        if not isinstance(item, dict):
            continue
        try:
            session_start = ensure_utc(dt.datetime.fromisoformat(str(item.get("start_utc", "")).replace("Z", "+00:00")))
            end_text = str(item.get("end_utc") or "")
            session_end = utc_now() if item.get("active") or not end_text else ensure_utc(dt.datetime.fromisoformat(end_text.replace("Z", "+00:00")))
        except Exception:
            continue
        overlap = max(0.0, (min(end, session_end) - max(start, session_start)).total_seconds())
        if overlap > best[0]:
            best = (overlap, normalize_recording_name(item.get("name"), session_start))
    return best[1] or default_recording_name(start)


def playback_toggle_enabled(env: Optional[Dict[str, str]] = None) -> bool:
    env = env or merged_env()
    return bool_env(env.get("TAKGW_REPLAY_PLAYBACK_ENABLE"), False)


def normalize_replay_source(source: Any) -> str:
    text = str(source or "").strip().lower().replace("-", "_").replace(" ", "_")
    return REPLAY_SOURCE_ALIASES.get(text, text)



REPLAY_SEARCH_FIELDS = {
    "flight": "Flight / ADS-B callsign",
    "icao": "Aircraft ICAO / hex",
    "registration": "Aircraft registration",
    "owner_operator": "Aircraft owner / operator",
    "aircraft_type": "Aircraft type",
    "aircraft_model": "Aircraft model",
    "eud_callsign": "EUD callsign",
    "eud_uid": "EUD UID",
    "vessel_name": "Vessel name",
    "ais_callsign": "AIS callsign",
}
REPLAY_SEARCH_SOURCES = {"adsb", "eud_pli", "ais"}


def replay_search_normalize(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())


def _replay_search_detail(root: ET.Element) -> Optional[ET.Element]:
    for child in list(root):
        if child.tag.split("}")[-1] == "detail":
            return child
    return None


def _replay_search_child(detail: Optional[ET.Element], name: str) -> Optional[ET.Element]:
    if detail is None:
        return None
    for node in detail.iter():
        if node.tag.split("}")[-1] == name:
            return node
    return None


def _replay_search_remark_value(text: str, label: str) -> str:
    wanted = str(label or "").strip().lower() + ":"
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if line.lower().startswith(wanted):
            return line[len(wanted):].strip()
    return ""


def replay_search_identities(record: Dict[str, Any]) -> List[Dict[str, str]]:
    """Extract only the approved Replay-search identities from one recorded CoT."""
    src = normalize_replay_source(record.get("source") or "gateway")
    if src not in REPLAY_SEARCH_SOURCES:
        return []
    root = event_root(record.get("cot") or "")
    if root is None:
        return []
    uid = str(record.get("uid") or event_uid(root) or "").strip()
    if not uid:
        return []
    detail = _replay_search_detail(root)
    contact = _replay_search_child(detail, "contact")
    remarks = _replay_search_child(detail, "remarks")
    callsign = str((contact.attrib.get("callsign") if contact is not None else "") or "").strip()
    remark_text = str((remarks.text if remarks is not None else "") or "")
    values: List[Tuple[str, str]] = []
    if src == "adsb":
        meta = _replay_search_child(detail, "takgateway_adsb")
        attrs = meta.attrib if meta is not None else {}
        values.extend([
            ("flight", str(attrs.get("flight") or callsign or "").strip()),
            ("icao", str(attrs.get("hex") or "").strip().upper()),
            ("registration", str(attrs.get("registration") or "").strip()),
            ("owner_operator", str(attrs.get("owner_operator") or attrs.get("operator") or "").strip()),
            ("aircraft_type", str(attrs.get("aircraft_type") or "").strip()),
            ("aircraft_model", str(attrs.get("aircraft_desc") or "").strip()),
        ])
    elif src == "eud_pli":
        values.extend([("eud_callsign", callsign), ("eud_uid", uid)])
    elif src == "ais":
        vessel_name = _replay_search_remark_value(remark_text, "Name")
        ais_callsign = _replay_search_remark_value(remark_text, "Callsign")
        if not vessel_name and callsign and not re.fullmatch(r"AIS\s+\d+", callsign, flags=re.I):
            vessel_name = callsign
        values.extend([("vessel_name", vessel_name), ("ais_callsign", ais_callsign)])
    out: List[Dict[str, str]] = []
    seen = set()
    entity_key = f"{src}:{uid}"
    for field, value in values:
        value = str(value or "").strip()
        normalized = replay_search_normalize(value)
        key = (field, normalized)
        if field not in REPLAY_SEARCH_FIELDS or not normalized or key in seen:
            continue
        seen.add(key)
        out.append({"entity_key": entity_key, "source": src, "uid": uid, "field": field, "value": value, "normalized": normalized})
    return out



def _replay_search_collect_chunk(path: Path) -> Tuple[List[Tuple[Any, ...]], int]:
    aggregates: Dict[Tuple[str, str, str, str, str, str], Dict[str, Any]] = {}
    try:
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except Exception:
                    continue
                stamp = str(record.get("recorded_at") or "").strip()
                if not stamp:
                    continue
                for ident in replay_search_identities(record):
                    key = (ident["entity_key"], ident["source"], ident["uid"], ident["field"], ident["normalized"], ident["value"])
                    row = aggregates.get(key)
                    if row is None:
                        aggregates[key] = {"first": stamp, "last": stamp, "count": 1}
                    else:
                        row["first"] = min(str(row["first"]), stamp)
                        row["last"] = max(str(row["last"]), stamp)
                        row["count"] = int(row["count"]) + 1
    except Exception:
        pass
    try:
        mtime_ns = int(path.stat().st_mtime_ns)
    except Exception:
        mtime_ns = 0
    rows: List[Tuple[Any, ...]] = []
    for key, row in aggregates.items():
        entity_key, source, uid, field, normalized, value = key
        rows.append((entity_key, source, uid, field, value, normalized, str(row["first"]), str(row["last"]), int(row["count"])))
    return rows, mtime_ns


def _replay_search_replace_chunk(conn: sqlite3.Connection, path: Path, base: Path, collected: Optional[Tuple[List[Tuple[Any, ...]], int]] = None) -> None:
    base_key = _replay_period_index_base_key(base)
    relative = _replay_period_index_relative_path(path, base)
    rows, mtime_ns = collected if collected is not None else _replay_search_collect_chunk(path)
    conn.execute("DELETE FROM replay_search_aliases WHERE base_path=? AND relative_path=?", (base_key, relative))
    for entity_key, source, uid, field, value, normalized, first_seen, last_seen, count in rows:
        conn.execute(
            """INSERT OR REPLACE INTO replay_search_aliases(
                base_path,relative_path,entity_key,source,uid,field,value,normalized,
                first_seen_utc,last_seen_utc,occurrence_count
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (base_key, relative, entity_key, source, uid, field, value, normalized, first_seen, last_seen, count),
        )
    conn.execute(
        "INSERT OR REPLACE INTO replay_search_chunks(base_path,relative_path,mtime_ns,indexed_at) VALUES(?,?,?,?)",
        (base_key, relative, mtime_ns, now_iso()),
    )


def replay_search_index_record_event(path: Path, base: Path, record: Dict[str, Any]) -> None:
    base_key = _replay_period_index_base_key(base)
    relative = _replay_period_index_relative_path(path, base)
    stamp = str(record.get("recorded_at") or "").strip()
    try:
        mtime_ns = int(path.stat().st_mtime_ns)
    except Exception:
        mtime_ns = 0
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for ident in replay_search_identities(record):
                conn.execute(
                    """INSERT INTO replay_search_aliases(
                        base_path,relative_path,entity_key,source,uid,field,value,normalized,
                        first_seen_utc,last_seen_utc,occurrence_count
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,1)
                    ON CONFLICT(base_path,relative_path,entity_key,field,normalized,value) DO UPDATE SET
                        first_seen_utc=MIN(replay_search_aliases.first_seen_utc,excluded.first_seen_utc),
                        last_seen_utc=MAX(replay_search_aliases.last_seen_utc,excluded.last_seen_utc),
                        occurrence_count=replay_search_aliases.occurrence_count+1""",
                    (base_key, relative, ident["entity_key"], ident["source"], ident["uid"], ident["field"], ident["value"], ident["normalized"], stamp, stamp),
                )
            conn.execute(
                "INSERT OR REPLACE INTO replay_search_chunks(base_path,relative_path,mtime_ns,indexed_at) VALUES(?,?,?,?)",
                (base_key, relative, mtime_ns, now_iso()),
            )
            conn.commit()
        finally:
            conn.close()



def rebuild_replay_search_index(base: Optional[Path] = None) -> Dict[str, Any]:
    base = base or replay_dir()
    base.mkdir(parents=True, exist_ok=True)
    base_key = _replay_period_index_base_key(base)
    files = {_replay_period_index_relative_path(p, base): p for p in all_chunk_files(base, force=True) if p.is_file()}
    _replay_maintenance_set_state(base, "search", "rebuilding", message="Preparing Replay search index...", progress_percent=0.0)
    try:
        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM replay_search_aliases WHERE base_path=?", (base_key,))
                conn.execute("DELETE FROM replay_search_chunks WHERE base_path=?", (base_key,))
                conn.commit()
            finally:
                conn.close()
        total = max(1, len(files))
        for index, (relative, path) in enumerate(sorted(files.items()), 1):
            # Gzip scan happens outside the shared Replay SQLite/Python lock.
            collected = _replay_search_collect_chunk(path)
            with _replay_period_index_lock:
                conn = _replay_period_index_connect()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    _replay_search_replace_chunk(conn, path, base, collected)
                    conn.commit()
                finally:
                    conn.close()
            if index == total or index % 20 == 0:
                _replay_maintenance_set_state(
                    base, "search", "rebuilding",
                    message=f"Preparing Replay search index: {index} of {len(files)} chunks",
                    progress_percent=round(index * 100.0 / total, 1),
                )

        # Bounded reconcile for chunks that changed while scanning.
        for _pass in range(3):
            physical = {_replay_period_index_relative_path(p, base): p for p in all_chunk_files(base, force=True) if p.is_file()}
            with _replay_period_index_lock:
                conn = _replay_period_index_connect()
                try:
                    rows = {str(r["relative_path"]): int(r["mtime_ns"] or 0) for r in conn.execute(
                        "SELECT relative_path,mtime_ns FROM replay_search_chunks WHERE base_path=?", (base_key,)
                    ).fetchall()}
                finally:
                    conn.close()
            changed = [rel for rel,pth in physical.items() if rel not in rows or int(pth.stat().st_mtime_ns) != rows.get(rel, -1)]
            removed = [rel for rel in rows if rel not in physical]
            if not changed and not removed:
                break
            collected_changed = {rel: _replay_search_collect_chunk(physical[rel]) for rel in changed}
            with _replay_period_index_lock:
                conn = _replay_period_index_connect()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    for rel in removed:
                        conn.execute("DELETE FROM replay_search_aliases WHERE base_path=? AND relative_path=?", (base_key, rel))
                        conn.execute("DELETE FROM replay_search_chunks WHERE base_path=? AND relative_path=?", (base_key, rel))
                    for rel in changed:
                        _replay_search_replace_chunk(conn, physical[rel], base, collected_changed[rel])
                    conn.commit()
                finally:
                    conn.close()
        _replay_maintenance_set_state(
            base, "search", "ready",
            message=f"Replay search index ready: {len(files)} chunks.",
            progress_percent=100.0,
        )
        return {"ok": True, "chunks_indexed": len(files), "fields": sorted(REPLAY_SEARCH_FIELDS)}
    except Exception as exc:
        _replay_maintenance_set_state(base, "search", "error", message=str(exc))
        raise


def _start_replay_search_index_rebuild(base: Path) -> Dict[str, Any]:
    key = _replay_period_index_base_key(base)
    with _replay_maintenance_lock:
        existing = _replay_search_index_threads.get(key)
        if existing and existing.is_alive():
            return {"ok": True, "started": False, "already_in_progress": True}
        _replay_maintenance_set_state(base, "search", "queued", message="Replay search index queued.")
        def worker() -> None:
            try:
                rebuild_replay_search_index(base)
            except Exception:
                pass
            finally:
                with _replay_maintenance_lock:
                    current = _replay_search_index_threads.get(key)
                    if current is threading.current_thread():
                        _replay_search_index_threads.pop(key, None)
        thread = threading.Thread(target=worker, name="tak-gateway-replay-search-index", daemon=True)
        _replay_search_index_threads[key] = thread
        thread.start()
        return {"ok": True, "started": True, "already_in_progress": False}


def _start_replay_post_index_maintenance(base: Path) -> Dict[str, Any]:
    return {
        "search": _start_replay_search_index_rebuild(base),
        "state_checkpoints": _start_replay_state_checkpoint_rebuild(base),
    }


def _replay_state_dt(value: Any) -> Optional[dt.datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return ensure_utc(parsed)
    except Exception:
        return None


def _replay_state_record(record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    root = event_root(record.get("cot") or "")
    if root is None:
        return None
    uid = str(record.get("uid") or event_uid(root) or "").strip()
    if not uid:
        return None
    source = normalize_replay_source(record.get("source") or cot_source(root, "gateway"))
    recorded_at = str(record.get("recorded_at") or "").strip()
    if not recorded_at:
        return None
    stale = str(root.attrib.get("stale") or "").strip()
    return {
        "recorded_at": recorded_at,
        "source": source,
        "uid": uid,
        "cot_type": str(record.get("cot_type") or event_type(root) or ""),
        "cot": str(record.get("cot") or ""),
        "stale_utc": stale,
    }


def _replay_state_apply(state: Dict[str, Dict[str, Any]], record: Dict[str, Any]) -> None:
    item = _replay_state_record(record)
    if not item:
        return
    key = f"{item['source']}:{item['uid']}"
    if str(item.get("cot_type") or "") == "t-x-d-d":
        state.pop(key, None)
        return
    state[key] = item


def _replay_state_purge(state: Dict[str, Dict[str, Any]], at: dt.datetime) -> None:
    dead: List[str] = []
    for key, item in state.items():
        stale = _replay_state_dt(item.get("stale_utc"))
        if stale is not None and stale <= at:
            dead.append(key)
    for key in dead:
        state.pop(key, None)


def _replay_state_blob(state: Dict[str, Dict[str, Any]]) -> bytes:
    raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return zlib.compress(raw, 6)


def _replay_state_unblob(blob: Any) -> Dict[str, Dict[str, Any]]:
    try:
        raw = zlib.decompress(bytes(blob))
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}



def _replay_state_period_id(period: Dict[str, Any], base: Path) -> str:
    return str(period.get("stable_id") or period.get("id") or _replay_period_stable_id_readonly(period, base))


def _replay_state_prepare_checkpoint(
    period_id: str,
    anchor: dt.datetime,
    checkpoint: dt.datetime,
    state: Dict[str, Dict[str, Any]],
) -> Tuple[str, str, str, bytes, int, str]:
    snap = dict(state)
    _replay_state_purge(snap, checkpoint)
    blob = _replay_state_blob(snap)
    return str(period_id or ""), api_iso(anchor), api_iso(checkpoint), blob, len(snap), now_iso()


def _replay_state_store_prebuilt_checkpoint(
    conn: sqlite3.Connection,
    base_key: str,
    prepared: Tuple[str, str, str, bytes, int, str],
) -> None:
    period_id, anchor_utc, checkpoint_utc, blob, object_count, generated_at = prepared
    conn.execute(
        """INSERT OR REPLACE INTO replay_state_checkpoints(
               base_path,period_anchor_utc,period_id,checkpoint_utc,state_blob,object_count,generated_at
           ) VALUES(?,?,?,?,?,?,?)""",
        (
            base_key,
            anchor_utc,
            period_id,
            checkpoint_utc,
            sqlite3.Binary(blob),
            int(object_count),
            generated_at,
        ),
    )


def _replay_state_store_checkpoint(
    conn: sqlite3.Connection,
    base_key: str,
    period_id: str,
    anchor: dt.datetime,
    checkpoint: dt.datetime,
    state: Dict[str, Dict[str, Any]],
) -> None:
    _replay_state_store_prebuilt_checkpoint(
        conn, base_key, _replay_state_prepare_checkpoint(period_id, anchor, checkpoint, state)
    )


def _replay_state_store_staging_checkpoint(
    conn: sqlite3.Connection,
    base_key: str,
    build_id: str,
    prepared: Tuple[str, str, str, bytes, int, str],
) -> None:
    period_id, anchor_utc, checkpoint_utc, blob, object_count, generated_at = prepared
    conn.execute(
        """INSERT OR REPLACE INTO replay_state_checkpoints_staging(
               base_path,build_id,period_anchor_utc,period_id,checkpoint_utc,state_blob,object_count,generated_at
           ) VALUES(?,?,?,?,?,?,?,?)""",
        (
            base_key,
            str(build_id),
            anchor_utc,
            period_id,
            checkpoint_utc,
            sqlite3.Binary(blob),
            int(object_count),
            generated_at,
        ),
    )


def _replay_state_adopt_legacy_checkpoints(period: Dict[str, Any], base: Path) -> int:
    """Attach pre-i198 start-anchored checkpoints to the durable period identity."""
    stable_id = _replay_state_period_id(period, base)
    if not stable_id:
        return 0
    base_key = _replay_period_index_base_key(base)
    anchors = {api_iso(period.get("start_utc"))}
    identity = _replay_period_identity_row(stable_id, base)
    if identity is not None:
        anchors.update(
            str(identity[key] or "")
            for key in ("anchor_start_utc", "last_start_utc")
            if key in identity.keys()
        )
    anchors = {a for a in anchors if a}
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            changed = 0
            for anchor in anchors:
                cur = conn.execute(
                    """UPDATE replay_state_checkpoints
                       SET period_id=?
                       WHERE base_path=? AND (period_id='' OR period_id IS NULL)
                         AND period_anchor_utc=?""",
                    (stable_id, base_key, anchor),
                )
                changed += int(cur.rowcount or 0)
            # i199 upgrade safety: a rolling recording may have legacy rows whose
            # start anchor predates creation of the durable identity. Timestamp
            # containment is unambiguous for a specific non-overlapping period
            # and preserves those retained snapshots instead of treating them as
            # orphaned/expired solely because their old anchor moved.
            start_utc = api_iso(period.get("start_utc"))
            end_utc = api_iso(period.get("end_utc"))
            if start_utc and end_utc:
                cur = conn.execute(
                    """UPDATE replay_state_checkpoints
                       SET period_id=?
                       WHERE base_path=? AND (period_id='' OR period_id IS NULL)
                         AND checkpoint_utc>=? AND checkpoint_utc<=?""",
                    (stable_id, base_key, start_utc, end_utc),
                )
                changed += int(cur.rowcount or 0)
            conn.commit()
            return changed
        finally:
            conn.close()


def _replay_state_period_ranges(periods: List[Dict[str, Any]], base: Path) -> Dict[str, Tuple[str, str]]:
    ranges: Dict[str, Tuple[str, str]] = {}
    for period in periods:
        stable_id = _replay_state_period_id(period, base)
        start_utc = api_iso(period.get("start_utc"))
        end_utc = api_iso(period.get("end_utc"))
        if stable_id and start_utc and end_utc:
            ranges[stable_id] = (start_utc, end_utc)
    return ranges


def _replay_state_checkpoint_coverage(
    base: Path,
    periods: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Measure whether retained checkpoints can actually serve every active period.

    i199 intentionally derives READY from usable coverage, never from the last
    maintenance flag alone.  A checkpoint may be used for a Jump only if the
    current durable period identity owns a sufficiently recent snapshot.
    """
    base_key = _replay_period_index_base_key(base)
    if periods is None:
        try:
            periods = replay_periods(base)
        except Exception:
            periods = []
    ranges = _replay_state_period_ranges(list(periods or []), base)
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            chunk_count = int(conn.execute(
                "SELECT COUNT(*) FROM replay_chunks WHERE base_path=?", (base_key,)
            ).fetchone()[0] or 0)
            rows = conn.execute(
                "SELECT period_id,checkpoint_utc FROM replay_state_checkpoints WHERE base_path=? ORDER BY period_id,checkpoint_utc",
                (base_key,),
            ).fetchall()
            alias_rows = conn.execute(
                "SELECT alias_id,stable_id FROM replay_period_identity_aliases WHERE base_path=?",
                (base_key,),
            ).fetchall()
        finally:
            conn.close()

    alias_map = {str(r["alias_id"] or ""): str(r["stable_id"] or "") for r in alias_rows}
    by_period: Dict[str, List[dt.datetime]] = {pid: [] for pid in ranges}
    orphan_count = 0
    for row in rows:
        pid = str(row["period_id"] or "")
        canonical = alias_map.get(pid, pid)
        stamp = _replay_state_dt(row["checkpoint_utc"])
        if canonical in by_period and stamp is not None:
            by_period[canonical].append(ensure_utc(stamp))
        else:
            orphan_count += 1

    tolerance = REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS * 2
    period_rows: List[Dict[str, Any]] = []
    issues: List[str] = []
    global_first = ""
    global_last = ""
    largest_gap_seconds = 0
    for pid, (start_text, end_text) in ranges.items():
        start = _replay_state_dt(start_text)
        end = _replay_state_dt(end_text)
        stamps = sorted(by_period.get(pid) or [])
        first_text = api_iso(stamps[0]) if stamps else ""
        last_text = api_iso(stamps[-1]) if stamps else ""
        if first_text and (not global_first or first_text < global_first):
            global_first = first_text
        if last_text and (not global_last or last_text > global_last):
            global_last = last_text
        largest = 0
        for a, b in zip(stamps, stamps[1:]):
            largest = max(largest, int((b - a).total_seconds()))
        largest_gap_seconds = max(largest_gap_seconds, largest)
        start_gap = None if not stamps or start is None else max(0, int((stamps[0] - start).total_seconds()))
        tail_gap = None if not stamps or end is None else max(0, int((end - stamps[-1]).total_seconds()))
        period_issue = ""
        if not stamps:
            period_issue = "missing"
        elif start_gap is not None and start_gap > tolerance:
            period_issue = "start-gap"
        elif tail_gap is not None and tail_gap > tolerance:
            period_issue = "tail-gap"
        elif largest > tolerance:
            period_issue = "internal-gap"
        if period_issue:
            issues.append(f"{pid}:{period_issue}")
        period_rows.append({
            "period_id": pid,
            "start_utc": start_text,
            "end_utc": end_text,
            "checkpoint_count": len(stamps),
            "first_checkpoint_utc": first_text,
            "last_checkpoint_utc": last_text,
            "start_gap_seconds": start_gap,
            "tail_gap_seconds": tail_gap,
            "largest_gap_seconds": largest,
            "issue": period_issue,
        })

    checkpoint_count = len(rows)
    if ranges:
        ready = not issues
    else:
        # Zero checkpoints is healthy only when there is no indexed recording.
        ready = chunk_count == 0 and checkpoint_count == 0
        if chunk_count > 0:
            issues.append("active-recording-periods-unavailable")
        elif checkpoint_count > 0:
            issues.append("orphaned-checkpoints-without-active-period")
    return {
        "ready": bool(ready),
        "checkpoint_count": checkpoint_count,
        "period_count": len(ranges),
        "usable_period_count": sum(1 for row in period_rows if not row["issue"]),
        "orphan_count": orphan_count,
        "first_checkpoint_utc": global_first,
        "last_checkpoint_utc": global_last,
        "largest_gap_seconds": largest_gap_seconds,
        "issues": issues,
        "periods": period_rows,
        "chunk_count": chunk_count,
    }


def _replay_state_staging_coverage(
    base: Path,
    build_id: str,
    periods: List[Dict[str, Any]],
    chunk_count: int,
) -> Dict[str, Any]:
    """Validate a shadow checkpoint generation before it can replace live data."""
    base_key = _replay_period_index_base_key(base)
    ranges = _replay_state_period_ranges(periods, base)
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            rows = conn.execute(
                """SELECT period_id,checkpoint_utc
                   FROM replay_state_checkpoints_staging
                   WHERE base_path=? AND build_id=?
                   ORDER BY period_id,checkpoint_utc""",
                (base_key, build_id),
            ).fetchall()
        finally:
            conn.close()
    by_period: Dict[str, List[dt.datetime]] = {pid: [] for pid in ranges}
    for row in rows:
        pid = str(row["period_id"] or "")
        stamp = _replay_state_dt(row["checkpoint_utc"])
        if pid in by_period and stamp is not None:
            by_period[pid].append(ensure_utc(stamp))
    tolerance = REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS * 2
    issues: List[str] = []
    period_rows: List[Dict[str, Any]] = []
    for pid, (start_text, end_text) in ranges.items():
        start = _replay_state_dt(start_text)
        end = _replay_state_dt(end_text)
        stamps = sorted(by_period.get(pid) or [])
        largest = 0
        for a, b in zip(stamps, stamps[1:]):
            largest = max(largest, int((b - a).total_seconds()))
        start_gap = None if not stamps or start is None else max(0, int((stamps[0] - start).total_seconds()))
        tail_gap = None if not stamps or end is None else max(0, int((end - stamps[-1]).total_seconds()))
        issue = ""
        if not stamps:
            issue = "missing"
        elif start_gap is not None and start_gap > tolerance:
            issue = "start-gap"
        elif tail_gap is not None and tail_gap > tolerance:
            issue = "tail-gap"
        elif largest > tolerance:
            issue = "internal-gap"
        if issue:
            issues.append(f"{pid}:{issue}")
        period_rows.append({
            "period_id": pid,
            "checkpoint_count": len(stamps),
            "first_checkpoint_utc": api_iso(stamps[0]) if stamps else "",
            "last_checkpoint_utc": api_iso(stamps[-1]) if stamps else "",
            "start_gap_seconds": start_gap,
            "tail_gap_seconds": tail_gap,
            "largest_gap_seconds": largest,
            "issue": issue,
        })
    ready = (not issues) if ranges else (chunk_count == 0 and not rows)
    if chunk_count > 0 and not ranges:
        issues.append("active-recording-periods-unavailable")
        ready = False
    return {
        "ready": bool(ready),
        "checkpoint_count": len(rows),
        "period_count": len(ranges),
        "issues": issues,
        "periods": period_rows,
    }


def _replay_state_prune_checkpoints(base: Path) -> Dict[str, Any]:
    """Safely prune only snapshots proven outside current retained windows.

    A transient empty/partial period view must never be interpreted as evidence
    that every checkpoint expired. Unknown/orphaned checkpoint ownership is kept
    fail-safe and repaired by alias/time containment or an explicit rebuild.
    """
    base_key = _replay_period_index_base_key(base)

    # Never let retention rewrite state or maintenance metadata while a true
    # checkpoint rebuild is constructing its shadow generation.
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            meta = _replay_period_index_get_meta(conn, base_key)
        finally:
            conn.close()
    if str(meta.get("state_checkpoints_state") or "").lower() in ("queued", "rebuilding"):
        return {"ok": True, "pruned": 0, "skipped": True, "reason": "checkpoint_rebuild_in_progress"}

    periods = replay_periods(base)
    if periods:
        _replay_period_identity_reconcile(base, periods)
        # First attach any unassigned pre-i198 rows using all known current anchors.
        for period in periods:
            _replay_state_adopt_legacy_checkpoints(period, base)
    ranges = _replay_state_period_ranges(periods, base)

    # Critical i199 fail-safe: if indexed recording chunks exist but the period
    # snapshot is temporarily empty, pruning has no authoritative bounds. Do
    # nothing. i198 treated "no bounds" as "expired" and deleted all 1,249 rows.
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            chunk_count = int(conn.execute(
                "SELECT COUNT(*) FROM replay_chunks WHERE base_path=?", (base_key,)
            ).fetchone()[0] or 0)
            existing_count = int(conn.execute(
                "SELECT COUNT(*) FROM replay_state_checkpoints WHERE base_path=?", (base_key,)
            ).fetchone()[0] or 0)
        finally:
            conn.close()
    if not ranges and chunk_count > 0:
        return {
            "ok": False,
            "pruned": 0,
            "skipped": True,
            "reason": "active_period_bounds_unavailable",
            "checkpoint_count": existing_count,
        }

    _replay_maintenance_set_state(
        base, "state_checkpoint", "pruning",
        message="Pruning expired Replay state checkpoints...",
    )
    removed = 0
    reassociated = 0
    guarded = False
    orphaned = 0
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT rowid,period_id,checkpoint_utc FROM replay_state_checkpoints WHERE base_path=?",
                (base_key,),
            ).fetchall()
            alias_rows = conn.execute(
                "SELECT alias_id,stable_id FROM replay_period_identity_aliases WHERE base_path=?",
                (base_key,),
            ).fetchall()
            alias_map = {str(r["alias_id"] or ""): str(r["stable_id"] or "") for r in alias_rows}
            dead: List[Tuple[int]] = []
            updates: List[Tuple[str, int]] = []
            surviving_by_pid: Dict[str, int] = {pid: 0 for pid in ranges}
            seen_by_pid: Dict[str, int] = {pid: 0 for pid in ranges}

            for row in rows:
                rowid = int(row["rowid"])
                pid = str(row["period_id"] or "")
                cp = str(row["checkpoint_utc"] or "")
                canonical = alias_map.get(pid, pid)
                if canonical not in ranges:
                    # Safe recovery for obsolete/unassigned ownership: Replay
                    # periods do not overlap, so timestamp containment can adopt
                    # a row only when exactly one active period contains it.
                    matches = [rid for rid, bounds in ranges.items() if bounds[0] <= cp <= bounds[1]]
                    if len(matches) == 1:
                        canonical = matches[0]
                        if canonical != pid:
                            updates.append((canonical, rowid))
                    else:
                        orphaned += 1
                        continue
                seen_by_pid[canonical] = seen_by_pid.get(canonical, 0) + 1
                bounds = ranges[canonical]
                if cp < bounds[0] or cp > bounds[1]:
                    dead.append((rowid,))
                else:
                    surviving_by_pid[canonical] = surviving_by_pid.get(canonical, 0) + 1

            # Never commit a prune that would erase the complete checkpoint set
            # for an active retained period. Keep the prior data and surface a
            # coverage error so an explicit coordinated rebuild can repair it.
            for pid, seen in seen_by_pid.items():
                if seen > 0 and surviving_by_pid.get(pid, 0) == 0:
                    guarded = True
                    break
            if ranges and rows and len(dead) >= len(rows):
                guarded = True

            if guarded:
                conn.rollback()
            else:
                if updates:
                    conn.executemany("UPDATE replay_state_checkpoints SET period_id=? WHERE rowid=?", updates)
                    reassociated = len(updates)
                if dead:
                    conn.executemany("DELETE FROM replay_state_checkpoints WHERE rowid=?", dead)
                    removed = len(dead)
                conn.commit()
        finally:
            conn.close()

    coverage = _replay_state_checkpoint_coverage(base, periods=periods)
    if guarded or not coverage.get("ready"):
        _replay_maintenance_set_state(
            base, "state_checkpoint", "coverage-gap",
            message=(
                "Replay state checkpoint coverage needs repair; retention preserved the existing checkpoint set. "
                "Use Rebuild Index."
            ),
            progress_percent=100.0,
        )
        return {
            "ok": False,
            "pruned": 0 if guarded else removed,
            "reassociated": 0 if guarded else reassociated,
            "guarded": guarded,
            "coverage": coverage,
            "reason": "coverage_guard" if guarded else "coverage_gap",
        }

    _replay_maintenance_set_state(
        base, "state_checkpoint", "ready",
        message=(
            f"Replay state checkpoints ready. Pruned {removed} expired checkpoint"
            f"{'' if removed == 1 else 's'}"
            + (f"; reassociated {reassociated}." if reassociated else ".")
        ),
        progress_percent=100.0,
    )
    return {
        "ok": True,
        "pruned": removed,
        "reassociated": reassociated,
        "orphaned": orphaned,
        "coverage": coverage,
    }


def rebuild_replay_state_checkpoints(base: Optional[Path] = None) -> Dict[str, Any]:
    """Explicit/repair rebuild using a shadow generation and atomic publish.

    Existing usable checkpoints stay in the live table for the entire rebuild.
    A failed/cancelled build cannot destroy the last known-good checkpoint set.
    """
    base = base or replay_dir()
    base_key = _replay_period_index_base_key(base)
    periods = replay_periods(base)
    if periods:
        _replay_period_identity_reconcile(base, periods)

    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            indexed_chunks = int(conn.execute(
                "SELECT COUNT(*) FROM replay_chunks WHERE base_path=?", (base_key,)
            ).fetchone()[0] or 0)
        finally:
            conn.close()
    if indexed_chunks > 0 and not periods:
        msg = "Replay checkpoint rebuild refused: active recording chunks have no authoritative period bounds. Existing checkpoints were preserved."
        _replay_maintenance_set_state(base, "state_checkpoint", "coverage-gap", message=msg, progress_percent=0.0)
        return {"ok": False, "error": msg, "checkpoint_count": 0, "preserved_existing": True}

    interval = dt.timedelta(seconds=REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS)
    total_expected = 0
    for period in periods:
        start = _replay_state_dt(period.get("start_utc"))
        end = _replay_state_dt(period.get("end_utc"))
        if start is not None and end is not None and end >= start:
            total_expected += int((end - start).total_seconds() // REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS) + 1
    if indexed_chunks > 0:
        total_expected = max(1, total_expected)
    build_id = uuid.uuid4().hex
    created = 0
    _replay_maintenance_set_state(
        base, "state_checkpoint", "rebuilding",
        message=f"Preparing Replay state checkpoints: 0 / {total_expected}",
        progress_percent=0.0,
    )

    try:
        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "DELETE FROM replay_state_checkpoints_staging WHERE base_path=?",
                    (base_key,),
                )
                conn.commit()
            finally:
                conn.close()

        for period in periods:
            start = _replay_state_dt(period.get("start_utc"))
            end = _replay_state_dt(period.get("end_utc"))
            if start is None or end is None or end < start:
                continue
            stable_id = _replay_state_period_id(period, base)
            state: Dict[str, Dict[str, Any]] = {}
            next_checkpoint = start
            prepared_batch: List[Tuple[str, str, str, bytes, int, str]] = []
            period_created_before = created

            def flush_batch() -> None:
                nonlocal created, prepared_batch
                if not prepared_batch:
                    return
                with _replay_period_index_lock:
                    conn = _replay_period_index_connect()
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        for prepared in prepared_batch:
                            _replay_state_store_staging_checkpoint(conn, base_key, build_id, prepared)
                        conn.commit()
                    finally:
                        conn.close()
                created += len(prepared_batch)
                prepared_batch = []
                pct = 100.0 if total_expected <= 0 else min(100.0, created * 100.0 / total_expected)
                _replay_maintenance_set_state(
                    base, "state_checkpoint", "rebuilding",
                    message=f"Preparing Replay state checkpoints: {created} / {total_expected}",
                    progress_percent=round(pct, 1),
                )

            for record in iter_records(start, end, base):
                stamp = record.get("_ts") or _replay_state_dt(record.get("recorded_at"))
                if not isinstance(stamp, dt.datetime):
                    continue
                stamp = ensure_utc(stamp)
                while next_checkpoint <= stamp:
                    prepared_batch.append(
                        _replay_state_prepare_checkpoint(stable_id, start, next_checkpoint, state)
                    )
                    next_checkpoint += interval
                    if len(prepared_batch) >= 16:
                        flush_batch()
                _replay_state_apply(state, record)

            while next_checkpoint <= end:
                prepared_batch.append(
                    _replay_state_prepare_checkpoint(stable_id, start, next_checkpoint, state)
                )
                next_checkpoint += interval
                if len(prepared_batch) >= 16:
                    flush_batch()
            if not prepared_batch and end >= start and created == period_created_before:
                prepared_batch.append(_replay_state_prepare_checkpoint(stable_id, start, start, state))
            flush_batch()

        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                staging_count = int(conn.execute(
                    "SELECT COUNT(*) FROM replay_state_checkpoints_staging WHERE base_path=? AND build_id=?",
                    (base_key, build_id),
                ).fetchone()[0] or 0)
            finally:
                conn.close()
        if indexed_chunks > 0 and staging_count <= 0:
            raise RuntimeError("Replay checkpoint rebuild produced zero checkpoints; existing checkpoints were preserved.")
        if staging_count != created:
            raise RuntimeError(
                f"Replay checkpoint staging validation failed: expected {created}, found {staging_count}; existing checkpoints were preserved."
            )

        # Re-read current retained bounds immediately before publication. Recording
        # can continue and retention can advance while a long rebuild is running.
        current_periods = replay_periods(base)
        if current_periods:
            _replay_period_identity_reconcile(base, current_periods)
        staging_coverage = _replay_state_staging_coverage(base, build_id, current_periods, indexed_chunks)
        if indexed_chunks > 0 and not staging_coverage.get("ready"):
            raise RuntimeError(
                "Replay checkpoint shadow generation does not cover the current retained recording; existing checkpoints were preserved."
            )

        # Atomic generation swap. Readers see either the complete old set or the
        # complete validated replacement, never an empty/partial rebuild.
        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM replay_state_checkpoints WHERE base_path=?", (base_key,))
                conn.execute(
                    """INSERT INTO replay_state_checkpoints(
                           base_path,period_anchor_utc,period_id,checkpoint_utc,state_blob,object_count,generated_at
                       )
                       SELECT base_path,period_anchor_utc,period_id,checkpoint_utc,state_blob,object_count,generated_at
                       FROM replay_state_checkpoints_staging
                       WHERE base_path=? AND build_id=?""",
                    (base_key, build_id),
                )
                published = int(conn.execute(
                    "SELECT COUNT(*) FROM replay_state_checkpoints WHERE base_path=?", (base_key,)
                ).fetchone()[0] or 0)
                if published != staging_count:
                    raise RuntimeError(
                        f"Replay checkpoint publish validation failed: staged {staging_count}, published {published}."
                    )
                conn.execute(
                    "DELETE FROM replay_state_checkpoints_staging WHERE base_path=? AND build_id=?",
                    (base_key, build_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

        coverage = _replay_state_checkpoint_coverage(base, periods=current_periods)
        if indexed_chunks > 0 and not coverage.get("ready"):
            # The replacement has already been atomically published, but do not
            # falsely certify it. Surface the exact coverage defect immediately.
            _replay_maintenance_set_state(
                base, "state_checkpoint", "coverage-gap",
                message="Replay state checkpoint rebuild completed but usable coverage validation failed. Use Rebuild Index after correcting the recording/index condition.",
                progress_percent=100.0,
            )
            return {
                "ok": False,
                "checkpoint_count": staging_count,
                "interval_seconds": REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS,
                "coverage": coverage,
                "reason": "coverage_gap",
            }

        _replay_maintenance_set_state(
            base, "state_checkpoint", "ready",
            message=f"Replay state checkpoints ready: {staging_count} checkpoints.",
            progress_percent=100.0,
        )
        return {
            "ok": True,
            "checkpoint_count": staging_count,
            "interval_seconds": REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS,
            "coverage": coverage,
            "atomic_publish": True,
        }
    except Exception as exc:
        # Best-effort cleanup of only this failed shadow generation. Never touch
        # the live checkpoint table on rebuild failure.
        try:
            with _replay_period_index_lock:
                conn = _replay_period_index_connect()
                try:
                    conn.execute(
                        "DELETE FROM replay_state_checkpoints_staging WHERE base_path=? AND build_id=?",
                        (base_key, build_id),
                    )
                    conn.commit()
                finally:
                    conn.close()
        except Exception:
            pass
        _replay_maintenance_set_state(
            base, "state_checkpoint", "error",
            message=f"{exc} Existing checkpoints were preserved.",
        )
        raise


def _replay_state_checkpoint_at(period: Dict[str, Any], at: dt.datetime, base: Path) -> Optional[sqlite3.Row]:
    stable_id = _replay_state_period_id(period, base)
    if not stable_id:
        return None
    _replay_state_adopt_legacy_checkpoints(period, base)
    base_key = _replay_period_index_base_key(base)
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            return conn.execute(
                """SELECT * FROM replay_state_checkpoints
                   WHERE base_path=? AND period_id=? AND checkpoint_utc<=?
                   ORDER BY checkpoint_utc DESC LIMIT 1""",
                (base_key, stable_id, api_iso(at)),
            ).fetchone()
        finally:
            conn.close()



def replay_api_state(period_id: str, at: dt.datetime | str, base: Optional[Path] = None) -> Dict[str, Any]:
    """Return authoritative Replay state quickly, or a bounded rebuilding response."""
    base = base or replay_dir()
    idx = replay_period_index_status(base)
    if not idx.get("ready"):
        _start_replay_period_index_rebuild(base)
        return {
            "ok": False,
            "error": "Replay period index is preparing. Try again shortly.",
            "rebuilding": True,
            "reason": "period_index_rebuilding",
            "index": idx,
        }

    maintenance = replay_maintenance_status(base)
    checkpoint_state = str(maintenance.get("state_checkpoints", {}).get("state") or "missing")
    if checkpoint_state == "coverage-gap":
        return {
            "ok": False,
            "error": "Replay state checkpoint coverage is unavailable. Use Rebuild Index to repair it.",
            "rebuilding": False,
            "reason": "state_checkpoints_coverage_gap",
            "maintenance": maintenance,
        }
    if checkpoint_state not in ("ready", "extending", "pruning"):
        return {
            "ok": False,
            "error": "Replay state index preparing. Try again shortly.",
            "rebuilding": True,
            "reason": "state_checkpoints_rebuilding",
            "maintenance": maintenance,
        }

    period = _replay_period_resolve(period_id, base)
    if period is None:
        return {
            "ok": False,
            "error": "Replay period not found.",
            "period_id": str(period_id or ""),
            "reason": "period_not_found",
        }
    target = _replay_state_dt(at)
    start = _replay_state_dt(period.get("start_utc"))
    end = _replay_state_dt(period.get("end_utc"))
    if target is None or start is None or end is None:
        return {"ok": False, "error": "A valid UTC 'at' timestamp is required."}
    if target < start or target > end:
        return {
            "ok": False,
            "error": "That time is outside the selected Replay period.",
            "period_start_utc": api_iso(start),
            "period_end_utc": api_iso(end),
        }

    row = _replay_state_checkpoint_at(period, target, base)
    if row is None:
        # Jump is read-only with respect to full checkpoint maintenance. A missing
        # retained checkpoint must never erase/rebuild the entire rolling archive.
        if (target - start).total_seconds() <= REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS * 2:
            state: Dict[str, Dict[str, Any]] = {}
            scanned = 0
            for record in iter_records(start, target, base):
                _replay_state_apply(state, record)
                scanned += 1
            _replay_state_purge(state, target)
            events = []
            source_counts: Dict[str, int] = {}
            for item in state.values():
                out = {k: v for k, v in item.items() if k != "stale_utc"}
                events.append(out)
                src = str(out.get("source") or "gateway")
                source_counts[src] = source_counts.get(src, 0) + 1
            events.sort(key=lambda x: (str(x.get("source") or ""), str(x.get("uid") or "")))
            stable_id = str(period.get("stable_id") or period.get("id") or period_id)
            return {
                "ok": True,
                "api_version": "replay-v1",
                "period_id": stable_id,
                "stable_id": stable_id,
                "legacy_id": str(period.get("legacy_id") or replay_api_period_id(period.get("start_utc"), period.get("end_utc"))),
                "period_aliases": list(period.get("aliases") or []),
                "period_start_utc": api_iso(start),
                "period_end_utc": api_iso(end),
                "at_utc": api_iso(target),
                "checkpoint_utc": api_iso(start),
                "checkpoint_age_seconds": max(0, int((target - start).total_seconds())),
                "checkpoint_interval_seconds": REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS,
                "delta_events_scanned": scanned,
                "object_count": len(events),
                "source_counts": source_counts,
                "events": events,
                "read_only": True,
                "checkpoint_fallback": "period_start",
            }
        return {
            "ok": False,
            "error": "No retained Replay state checkpoint is available near that time. Use Rebuild Index to repair checkpoint coverage.",
            "rebuilding": False,
            "reason": "state_checkpoint_unavailable",
            "maintenance": replay_maintenance_status(base),
        }
    checkpoint = _replay_state_dt(row["checkpoint_utc"]) or start
    if (target - checkpoint).total_seconds() > REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS * 2:
        replay_state_maybe_checkpoint_async(base, api_iso(target))
        return {
            "ok": False,
            "error": "Replay state index preparing. Try again shortly.",
            "rebuilding": True,
            "reason": "state_checkpoint_too_old",
            "checkpoint_utc": api_iso(checkpoint),
            "maintenance": replay_maintenance_status(base),
        }

    state = _replay_state_unblob(row["state_blob"])
    scanned = 0
    for record in iter_records(checkpoint, target, base):
        _replay_state_apply(state, record)
        scanned += 1
    _replay_state_purge(state, target)
    events = []
    source_counts: Dict[str, int] = {}
    for item in state.values():
        out = {k: v for k, v in item.items() if k != "stale_utc"}
        events.append(out)
        src = str(out.get("source") or "gateway")
        source_counts[src] = source_counts.get(src, 0) + 1
    events.sort(key=lambda x: (str(x.get("source") or ""), str(x.get("uid") or "")))
    stable_id = str(period.get("stable_id") or period.get("id") or period_id)
    return {
        "ok": True,
        "api_version": "replay-v1",
        "period_id": stable_id,
        "stable_id": stable_id,
        "legacy_id": str(period.get("legacy_id") or replay_api_period_id(period.get("start_utc"), period.get("end_utc"))),
        "period_aliases": list(period.get("aliases") or []),
        "period_start_utc": api_iso(start),
        "period_end_utc": api_iso(end),
        "at_utc": api_iso(target),
        "checkpoint_utc": api_iso(checkpoint),
        "checkpoint_age_seconds": max(0, int((target - checkpoint).total_seconds())),
        "checkpoint_interval_seconds": REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS,
        "delta_events_scanned": scanned,
        "object_count": len(events),
        "source_counts": source_counts,
        "events": events,
        "read_only": True,
    }



def _start_replay_state_checkpoint_rebuild(base: Path) -> Dict[str, Any]:
    key = _replay_period_index_base_key(base)
    with _replay_maintenance_lock:
        existing = _replay_state_checkpoint_threads.get(key)
        if existing and existing.is_alive():
            return {"ok": True, "started": False, "already_in_progress": True}
        _replay_maintenance_set_state(base, "state_checkpoint", "queued", message="Replay state checkpoints queued.")
        def worker() -> None:
            try:
                rebuild_replay_state_checkpoints(base)
            except Exception:
                pass
            finally:
                with _replay_maintenance_lock:
                    current = _replay_state_checkpoint_threads.get(key)
                    if current is threading.current_thread():
                        _replay_state_checkpoint_threads.pop(key, None)
        thread = threading.Thread(target=worker, name="tak-gateway-replay-state-checkpoints", daemon=True)
        _replay_state_checkpoint_threads[key] = thread
        thread.start()
        return {"ok": True, "started": True, "already_in_progress": False}



def _replay_state_extend_checkpoints(base: Path, target: dt.datetime) -> Dict[str, Any]:
    """Incrementally extend only the tail of an existing durable checkpoint lineage."""
    periods = replay_periods(base)
    period = None
    for candidate in periods:
        ps = _replay_state_dt(candidate.get("start_utc"))
        pe = _replay_state_dt(candidate.get("end_utc"))
        if ps is not None and pe is not None and ps <= target <= pe + dt.timedelta(seconds=REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS):
            period = candidate
            break
    if not period:
        return {"ok": False, "reason": "period_not_found"}

    start = _replay_state_dt(period.get("start_utc"))
    if start is None:
        return {"ok": False, "reason": "invalid_period"}
    stable_id = _replay_state_period_id(period, base)
    _replay_state_adopt_legacy_checkpoints(period, base)
    base_key = _replay_period_index_base_key(base)

    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            row = conn.execute(
                """SELECT * FROM replay_state_checkpoints
                   WHERE base_path=? AND period_id=?
                   ORDER BY checkpoint_utc DESC LIMIT 1""",
                (base_key, stable_id),
            ).fetchone()
        finally:
            conn.close()

    if not row:
        # Missing/corrupt coverage is repaired only by explicit coordinated rebuild.
        return {"ok": False, "reason": "checkpoint_missing"}

    cursor = _replay_state_dt(row["checkpoint_utc"]) or start
    if target <= cursor:
        return {"ok": True, "extended": 0}
    gap_seconds = max(0.0, (target - cursor).total_seconds())
    # Live tail extension should remain bounded; a large hole is a repair condition.
    if gap_seconds > REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS * 8:
        return {"ok": False, "reason": "checkpoint_gap_too_large", "gap_seconds": int(gap_seconds)}

    state = _replay_state_unblob(row["state_blob"])
    next_checkpoint = cursor + dt.timedelta(seconds=REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS)
    if target < next_checkpoint:
        return {"ok": True, "extended": 0}

    _replay_maintenance_set_state(
        base, "state_checkpoint", "extending",
        message="Extending Replay state checkpoints...",
    )
    pending: List[Tuple[str, str, str, bytes, int, str]] = []
    for record in iter_records(cursor, target, base):
        stamp = record.get("_ts") or _replay_state_dt(record.get("recorded_at"))
        if not isinstance(stamp, dt.datetime):
            continue
        stamp = ensure_utc(stamp)
        while next_checkpoint <= stamp and next_checkpoint <= target:
            pending.append(_replay_state_prepare_checkpoint(stable_id, start, next_checkpoint, state))
            next_checkpoint += dt.timedelta(seconds=REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS)
        _replay_state_apply(state, record)

    while next_checkpoint <= target:
        pending.append(_replay_state_prepare_checkpoint(stable_id, start, next_checkpoint, state))
        next_checkpoint += dt.timedelta(seconds=REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS)

    if pending:
        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                for prepared in pending:
                    _replay_state_store_prebuilt_checkpoint(conn, base_key, prepared)
                conn.commit()
            finally:
                conn.close()

    _replay_maintenance_set_state(
        base, "state_checkpoint", "ready",
        message=f"Replay state checkpoints ready. Extended {len(pending)} checkpoint{'' if len(pending) == 1 else 's'}.",
        progress_percent=100.0,
    )
    return {"ok": True, "extended": len(pending)}


def replay_state_maybe_checkpoint_async(base: Path, recorded_at: str) -> None:
    """Incrementally extend the active Replay lineage; never start a full rebuild."""
    target = _replay_state_dt(recorded_at)
    if target is None:
        return
    key = _replay_period_index_base_key(base)
    with _replay_maintenance_lock:
        existing = _replay_state_checkpoint_threads.get(key)
        if existing and existing.is_alive():
            return

        def worker() -> None:
            try:
                _replay_state_extend_checkpoints(base, target)
            except Exception:
                pass
            finally:
                with _replay_maintenance_lock:
                    current = _replay_state_checkpoint_threads.get(key)
                    if current is threading.current_thread():
                        _replay_state_checkpoint_threads.pop(key, None)

        thread = threading.Thread(target=worker, name="tak-gateway-replay-state-live-checkpoint", daemon=True)
        _replay_state_checkpoint_threads[key] = thread
        thread.start()



def _replay_period_parse_legacy_id(period_id: str) -> Optional[Tuple[dt.datetime, dt.datetime]]:
    text = str(period_id or "").strip()
    m = re.match(r"^(\d{8}T\d{6}Z)_(\d{8}T\d{6}Z)$", text)
    if not m:
        return None
    try:
        start = dt.datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
        end = dt.datetime.strptime(m.group(2), "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None
    if end <= start:
        return None
    return start, end



def _replay_period_identity_row(stable_id: str, base: Path) -> Optional[sqlite3.Row]:
    wanted = str(stable_id or "").strip()
    if not wanted:
        return None
    base_key = _replay_period_index_base_key(base)
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            row = conn.execute(
                "SELECT * FROM replay_period_identities WHERE base_path=? AND stable_id=?",
                (base_key, wanted),
            ).fetchone()
            if row is not None:
                return row
            alias = conn.execute(
                "SELECT stable_id FROM replay_period_identity_aliases WHERE base_path=? AND alias_id=?",
                (base_key, wanted),
            ).fetchone()
            if alias is None:
                return None
            return conn.execute(
                "SELECT * FROM replay_period_identities WHERE base_path=? AND stable_id=?",
                (base_key, str(alias["stable_id"])),
            ).fetchone()
        finally:
            conn.close()


def _replay_period_lineage_key(period: Dict[str, Any], base: Path) -> str:
    try:
        start = _replay_search_dt(str(period.get("start_utc") or ""))
        end = _replay_search_dt(str(period.get("end_utc") or ""))
    except Exception:
        start = end = None
    if start is not None and end is not None:
        best: Tuple[float, str] = (0.0, "")
        for item in recording_sessions():
            if not isinstance(item, dict) or not item.get("id"):
                continue
            try:
                ss = _replay_search_dt(str(item.get("start_utc") or ""))
                end_text = str(item.get("end_utc") or "")
                se = utc_now() if item.get("active") or not end_text else _replay_search_dt(end_text)
            except Exception:
                continue
            overlap = max(0.0, (min(end, se) - max(start, ss)).total_seconds())
            if overlap > best[0]:
                best = (overlap, str(item.get("id") or ""))
        if best[1] and best[0] > 0:
            segment_anchor = api_iso(period.get("segment_anchor_utc") or period.get("start_utc"))
            return "session:" + best[1] + ("|segment:" + segment_anchor if segment_anchor else "")
    paths = sorted(str(p) for p in (period.get("paths") or []) if str(p))
    if paths:
        first = paths[0]
        try:
            first = _replay_period_index_relative_path(Path(first), base)
        except Exception:
            pass
        return "chunk:" + first
    return "bounds:" + api_iso(period.get("start_utc")) + ":" + api_iso(period.get("end_utc"))


def _replay_period_deterministic_id(period: Dict[str, Any], base: Path) -> str:
    key = _replay_period_index_base_key(base) + "|" + _replay_period_lineage_key(period, base)
    return "rp-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def _replay_period_stable_id_readonly(period: Dict[str, Any], base: Path) -> str:
    base_key = _replay_period_index_base_key(base)
    lineage = _replay_period_lineage_key(period, base)
    start_iso = api_iso(period.get("start_utc"))
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            if lineage:
                row = conn.execute(
                    "SELECT stable_id FROM replay_period_identities WHERE base_path=? AND lineage_key=? ORDER BY updated_at DESC LIMIT 1",
                    (base_key, lineage),
                ).fetchone()
                if row is not None:
                    return str(row["stable_id"])
            if start_iso:
                row = conn.execute(
                    "SELECT stable_id FROM replay_period_identities WHERE base_path=? AND anchor_start_utc=?",
                    (base_key, start_iso),
                ).fetchone()
                if row is not None:
                    return str(row["stable_id"])
        finally:
            conn.close()
    return _replay_period_deterministic_id(period, base)


def _replay_period_identity_aliases(stable_id: str, base: Path) -> List[str]:
    base_key = _replay_period_index_base_key(base)
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            rows = conn.execute(
                "SELECT alias_id FROM replay_period_identity_aliases WHERE base_path=? AND stable_id=? ORDER BY alias_id",
                (base_key, stable_id),
            ).fetchall()
        finally:
            conn.close()
    return [str(row["alias_id"]) for row in rows if str(row["alias_id"] or "").strip()]


def _replay_period_identity_reconcile(base: Path, periods: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    periods = periods if periods is not None else replay_periods(base, apply_metadata=True)
    base_key = _replay_period_index_base_key(base)
    now = api_iso(utc_now())
    reconciled = 0
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM replay_period_identities WHERE base_path=?",
                (base_key,),
            ).fetchall()
            used: set[str] = set()
            for period in periods:
                lineage = _replay_period_lineage_key(period, base)
                start_iso = api_iso(period.get("start_utc"))
                end_iso = api_iso(period.get("end_utc"))
                if not start_iso or not end_iso:
                    continue
                chosen = None
                # Strongest mapping: durable recording/chunk lineage.
                for row in existing:
                    if str(row["stable_id"]) in used:
                        continue
                    if lineage and str(row["lineage_key"] or "") == lineage:
                        chosen = row
                        break
                # Upgrade mapping for i194/i195 rows that predate lineage_key.
                if chosen is None:
                    try:
                        ps = _replay_search_dt(start_iso); pe = _replay_search_dt(end_iso)
                    except Exception:
                        ps = pe = None
                    candidates = []
                    if ps is not None and pe is not None:
                        for row in existing:
                            if str(row["stable_id"]) in used:
                                continue
                            try:
                                rs = _replay_search_dt(str(row["last_start_utc"] or row["anchor_start_utc"]))
                                re_ = _replay_search_dt(str(row["last_end_utc"] or row["anchor_start_utc"]))
                            except Exception:
                                continue
                            overlap = max(0.0, (min(pe, re_) - max(ps, rs)).total_seconds())
                            span = max(1.0, min((pe-ps).total_seconds(), max(1.0, (re_-rs).total_seconds())))
                            if overlap / span >= 0.80 or abs((ps-rs).total_seconds()) <= 15*60:
                                candidates.append((overlap / span, row))
                    if len(candidates) == 1 or candidates:
                        candidates.sort(key=lambda item: item[0], reverse=True)
                        if len(candidates) == 1 or candidates[0][0] > candidates[1][0] + 0.20:
                            chosen = candidates[0][1]
                stable_id = str(chosen["stable_id"]) if chosen is not None else _replay_period_deterministic_id(period, base)
                old_aliases: List[str] = [stable_id]
                if chosen is not None:
                    used.add(stable_id)
                    old_start = str(chosen["last_start_utc"] or "")
                    old_end = str(chosen["last_end_utc"] or "")
                    if old_start and old_end:
                        try:
                            old_aliases.append(replay_api_period_id(old_start, old_end))
                        except Exception:
                            pass
                    conn.execute(
                        """UPDATE replay_period_identities
                           SET lineage_key=?,last_start_utc=?,last_end_utc=?,updated_at=?
                           WHERE base_path=? AND stable_id=?""",
                        (lineage, start_iso, end_iso, now, base_key, stable_id),
                    )
                else:
                    conn.execute(
                        """INSERT OR REPLACE INTO replay_period_identities(
                               base_path,stable_id,anchor_start_utc,last_start_utc,last_end_utc,created_at,updated_at,lineage_key
                           ) VALUES(?,?,?,?,?,?,?,?)""",
                        (base_key, stable_id, start_iso, start_iso, end_iso, now, now, lineage),
                    )
                old_aliases.append(replay_api_period_id(period.get("start_utc"), period.get("end_utc")))
                for alias in {a for a in old_aliases if a}:
                    conn.execute(
                        """INSERT INTO replay_period_identity_aliases(base_path,alias_id,stable_id,created_at,last_seen_at)
                           VALUES(?,?,?,?,?)
                           ON CONFLICT(base_path,alias_id) DO UPDATE SET
                              stable_id=excluded.stable_id,last_seen_at=excluded.last_seen_at""",
                        (base_key, alias, stable_id, now, now),
                    )
                reconciled += 1
            conn.commit()
        finally:
            conn.close()
    return {"ok": True, "periods_reconciled": reconciled}


def _replay_period_stable_id(period: Dict[str, Any], base: Path) -> str:
    """Backward-compatible wrapper; request paths are read-only in i196."""
    return _replay_period_stable_id_readonly(period, base)


def _replay_period_is_explicit_merge(period: Dict[str, Any]) -> bool:
    try:
        ps = ensure_utc(dt.datetime.fromisoformat(str(period.get("start_utc", "")).replace("Z", "+00:00")))
        pe = ensure_utc(dt.datetime.fromisoformat(str(period.get("end_utc", "")).replace("Z", "+00:00")))
    except Exception:
        return False
    return any(isinstance(item, dict) and _same_period(item, ps, pe) for item in period_metadata().get("merges", []))


def _replay_period_resolve(period_id: str, base: Path) -> Optional[Dict[str, Any]]:
    """Resolve persistent lineage IDs, aliases, and legacy IDs without mutating request state."""
    wanted = str(period_id or "").strip()
    if not wanted:
        return None
    periods = replay_periods(base, apply_metadata=True)

    # Current canonical IDs / current legacy IDs / stored aliases.
    alias_target = None
    base_key = _replay_period_index_base_key(base)
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            alias = conn.execute(
                "SELECT stable_id FROM replay_period_identity_aliases WHERE base_path=? AND alias_id=?",
                (base_key, wanted),
            ).fetchone()
            if alias is not None:
                alias_target = str(alias["stable_id"])
        finally:
            conn.close()

    for period in periods:
        stable_id = _replay_period_stable_id_readonly(period, base)
        legacy_id = replay_api_period_id(period.get("start_utc"), period.get("end_utc"))
        aliases = _replay_period_identity_aliases(stable_id, base)
        if wanted in (stable_id, legacy_id) or wanted in aliases or (alias_target and alias_target == stable_id):
            out = dict(period)
            out.update({"id": stable_id, "stable_id": stable_id, "legacy_id": legacy_id, "aliases": aliases})
            return out

    identity = _replay_period_identity_row(wanted, base)
    if identity is not None:
        lineage = str(identity["lineage_key"] or "")
        if lineage:
            candidates = [p for p in periods if _replay_period_lineage_key(p, base) == lineage]
            if len(candidates) == 1:
                period = dict(candidates[0])
                stable_id = str(identity["stable_id"])
                period.update({
                    "id": stable_id,
                    "stable_id": stable_id,
                    "legacy_id": replay_api_period_id(period.get("start_utc"), period.get("end_utc")),
                    "aliases": _replay_period_identity_aliases(stable_id, base),
                })
                return period
        # Migration safety: use strong overlap with the identity's last known bounds.
        try:
            old_start = _replay_search_dt(str(identity["last_start_utc"] or identity["anchor_start_utc"]))
            old_end = _replay_search_dt(str(identity["last_end_utc"] or identity["anchor_start_utc"]))
        except Exception:
            old_start = old_end = None
        candidates = []
        if old_start is not None and old_end is not None:
            for period in periods:
                try:
                    ps = _replay_search_dt(str(period.get("start_utc")))
                    pe = _replay_search_dt(str(period.get("end_utc")))
                except Exception:
                    continue
                overlap = max(0.0, (min(pe, old_end) - max(ps, old_start)).total_seconds())
                span = max(1.0, min((pe-ps).total_seconds(), max(1.0, (old_end-old_start).total_seconds())))
                score = overlap / span
                if score >= 0.80 or abs((ps-old_start).total_seconds()) <= 15*60:
                    candidates.append((score, period))
        candidates.sort(key=lambda item: item[0], reverse=True)
        if candidates and (len(candidates) == 1 or candidates[0][0] > candidates[1][0] + 0.20):
            period = dict(candidates[0][1])
            stable_id = str(identity["stable_id"])
            period.update({
                "id": stable_id,
                "stable_id": stable_id,
                "legacy_id": replay_api_period_id(period.get("start_utc"), period.get("end_utc")),
                "aliases": _replay_period_identity_aliases(stable_id, base),
            })
            return period

    legacy = _replay_period_parse_legacy_id(wanted)
    if legacy is None:
        return None
    old_start, old_end = legacy
    same_start = []
    merged = []
    for period in periods:
        try:
            ps = _replay_search_dt(str(period.get("start_utc")))
            pe = _replay_search_dt(str(period.get("end_utc")))
        except Exception:
            continue
        if abs((ps-old_start).total_seconds()) <= 2:
            same_start.append(period)
        elif _replay_period_is_explicit_merge(period) and ps-dt.timedelta(seconds=2) <= old_start and old_end <= pe+dt.timedelta(seconds=2):
            merged.append(period)
    candidates = same_start if same_start else merged
    if len(candidates) != 1:
        return None
    period = dict(candidates[0])
    stable_id = _replay_period_stable_id_readonly(period, base)
    period.update({
        "id": stable_id,
        "stable_id": stable_id,
        "legacy_id": replay_api_period_id(period.get("start_utc"), period.get("end_utc")),
        "aliases": _replay_period_identity_aliases(stable_id, base),
    })
    return period


def _replay_search_period(period_id: str, base: Path) -> Optional[Dict[str, Any]]:
    return _replay_period_resolve(period_id, base)


def _replay_search_dt(text: str) -> dt.datetime:
    return ensure_utc(dt.datetime.fromisoformat(str(text or "").replace("Z", "+00:00")))


def _replay_search_spans(rows: List[sqlite3.Row], start: dt.datetime, end: dt.datetime) -> List[Dict[str, Any]]:
    spans: List[Dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: str(r["first_seen_utc"])):
        try:
            first = max(start, _replay_search_dt(str(row["first_seen_utc"])))
            last = min(end, _replay_search_dt(str(row["last_seen_utc"])))
        except Exception:
            continue
        if last < first:
            continue
        count = int(row["occurrence_count"] or 0)
        if spans and first <= _replay_search_dt(spans[-1]["end_utc"]) + dt.timedelta(seconds=120):
            prev = spans[-1]
            prev["end_utc"] = api_iso(max(_replay_search_dt(prev["end_utc"]), last))
            prev["count"] = int(prev["count"]) + count
        else:
            spans.append({"start_utc": api_iso(first), "end_utc": api_iso(last), "seek_utc": api_iso(first), "count": count})
    return spans


def replay_api_search(period_id: str, query: str, limit: int = 50, base: Optional[Path] = None) -> Dict[str, Any]:
    base = base or replay_dir()
    period = _replay_search_period(period_id, base)
    if not period:
        return {"ok": False, "error": "Replay period not found.", "period_id": str(period_id or ""), "reason": "period_not_found"}
    normalized = replay_search_normalize(query)
    if len(normalized) < 2:
        return {"ok": False, "error": "Enter at least two letters or numbers to search this recording."}
    validation = ensure_replay_period_index(base, background=True, force_validate=False)
    if not validation.get("valid"):
        return {"ok": False, "error": "Replay period index is preparing. Try again shortly.", "index": replay_period_index_status(base), "rebuilding": True, "reason": "period_index_rebuilding"}
    maintenance = replay_maintenance_status(base)
    if str(maintenance.get("search_index", {}).get("state") or "") != "ready":
        _start_replay_search_index_rebuild(base)
        return {"ok": False, "error": "Replay search index preparing. Try again shortly.", "maintenance": maintenance, "rebuilding": True, "reason": "search_index_rebuilding"}
    start = ensure_utc(period["start_utc"] if isinstance(period["start_utc"], dt.datetime) else dt.datetime.fromisoformat(str(period["start_utc"]).replace("Z", "+00:00")))
    end = ensure_utc(period["end_utc"] if isinstance(period["end_utc"], dt.datetime) else dt.datetime.fromisoformat(str(period["end_utc"]).replace("Z", "+00:00")))
    start_iso, end_iso = api_iso(start), api_iso(end)
    max_limit = max(1, min(100, int(limit or 50)))
    base_key = _replay_period_index_base_key(base)
    exact = normalized
    prefix = normalized + "%"
    contains = "%" + normalized + "%"
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            rows = conn.execute(
                """SELECT entity_key,source,uid,field,value,normalized,first_seen_utc,last_seen_utc,occurrence_count,
                          CASE WHEN normalized=? THEN 0 WHEN normalized LIKE ? THEN 1 ELSE 2 END AS match_rank
                   FROM replay_search_aliases
                   WHERE base_path=? AND first_seen_utc<=? AND last_seen_utc>=? AND normalized LIKE ?
                   ORDER BY match_rank, first_seen_utc, value LIMIT ?""",
                (exact, prefix, base_key, end_iso, start_iso, contains, max_limit * 8),
            ).fetchall()
            by_entity: Dict[str, sqlite3.Row] = {}
            for row in rows:
                key = str(row["entity_key"])
                if key not in by_entity or int(row["match_rank"]) < int(by_entity[key]["match_rank"]):
                    by_entity[key] = row
            results = []
            field_priority = {
                "adsb": ["flight", "registration", "icao", "owner_operator", "aircraft_type", "aircraft_model"],
                "eud_pli": ["eud_callsign", "eud_uid"],
                "ais": ["vessel_name", "ais_callsign"],
            }
            for best in sorted(by_entity.values(), key=lambda r: (int(r["match_rank"]), str(r["first_seen_utc"])))[:max_limit]:
                entity = str(best["entity_key"])
                all_rows = conn.execute(
                    """SELECT field,value,normalized,first_seen_utc,last_seen_utc,occurrence_count
                       FROM replay_search_aliases
                       WHERE base_path=? AND entity_key=? AND first_seen_utc<=? AND last_seen_utc>=?
                       ORDER BY first_seen_utc""",
                    (base_key, entity, end_iso, start_iso),
                ).fetchall()
                identifiers: Dict[str, List[str]] = {}
                first_seen = None; last_seen = None
                for row in all_rows:
                    identifiers.setdefault(str(row["field"]), [])
                    value = str(row["value"])
                    if value not in identifiers[str(row["field"])] and len(identifiers[str(row["field"])]) < 12:
                        identifiers[str(row["field"])].append(value)
                    try:
                        a=max(start,_replay_search_dt(str(row["first_seen_utc"]))); b=min(end,_replay_search_dt(str(row["last_seen_utc"])))
                        first_seen=a if first_seen is None else min(first_seen,a); last_seen=b if last_seen is None else max(last_seen,b)
                    except Exception:
                        pass
                source = str(best["source"])
                display = str(best["value"])
                for field in field_priority.get(source, []):
                    vals = identifiers.get(field) or []
                    if vals:
                        display = vals[0]; break
                matched_rows = [r for r in all_rows if str(r["field"]) == str(best["field"]) and str(r["normalized"]) == str(best["normalized"])]
                spans = _replay_search_spans(matched_rows, start, end)
                match_rank = int(best["match_rank"])
                results.append({
                    "entity_key": entity, "source": source, "uid": str(best["uid"]),
                    "display_identity": display,
                    "matched_field": str(best["field"]), "matched_field_label": REPLAY_SEARCH_FIELDS.get(str(best["field"]), str(best["field"])),
                    "matched_value": str(best["value"]), "match_type": ("exact" if match_rank == 0 else "prefix" if match_rank == 1 else "contains"),
                    "first_seen_utc": api_iso(first_seen) if first_seen else str(best["first_seen_utc"]),
                    "last_seen_utc": api_iso(last_seen) if last_seen else str(best["last_seen_utc"]),
                    "occurrence_count": sum(int(r["occurrence_count"] or 0) for r in matched_rows),
                    "appearance_count": len(spans), "occurrences": spans,
                    "identifiers": identifiers,
                })
        finally:
            conn.close()
    canonical_period_id = str(period.get("stable_id") or period.get("id") or period_id)
    return {"ok": True, "api_version": "replay-v1", "period_id": canonical_period_id, "stable_id": canonical_period_id, "legacy_id": str(period.get("legacy_id") or replay_api_period_id(period.get("start_utc"), period.get("end_utc"))), "period_aliases": list(period.get("aliases") or []), "requested_period_id": str(period_id), "period_start_utc": api_iso(period.get("start_utc")), "period_end_utc": api_iso(period.get("end_utc")), "query": str(query), "normalized_query": normalized, "result_count": len(results), "limit": max_limit, "fields": REPLAY_SEARCH_FIELDS, "results": results}


def source_recording_enabled(source: Any, env: Optional[Dict[str, str]] = None) -> bool:
    env = env or merged_env()
    src = normalize_replay_source(source)
    key = REPLAY_SOURCE_KEYS.get(src)
    if not key:
        return False
    return bool_env(env.get(key), True)


def read_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(errors="replace") or "")
    except Exception:
        return default


def write_json(path: Path, data: Any) -> None:
    ensure_dirs()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    try:
        os.chmod(tmp, 0o640)
    except Exception:
        pass
    os.replace(tmp, path)



def _replay_period_index_connect() -> sqlite3.Connection:
    """Open the persistent Replay chunk/period metadata index.

    SQLite provides atomic cross-process updates for the recorder, setup web,
    installer migration, and maintenance tasks without introducing a new service.
    Schema creation is performed once per process; normal event appends only open
    a short SQLite transaction.
    """
    global _replay_period_index_schema_ready
    ensure_dirs()
    REPLAY_PERIOD_INDEX_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(REPLAY_PERIOD_INDEX_DB), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA synchronous=NORMAL")
    if not _replay_period_index_schema_ready:
        with _replay_period_index_lock:
            if not _replay_period_index_schema_ready:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS replay_index_meta (
                        base_path TEXT NOT NULL,
                        key TEXT NOT NULL,
                        value TEXT NOT NULL,
                        PRIMARY KEY (base_path, key)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS replay_chunks (
                        base_path TEXT NOT NULL,
                        relative_path TEXT NOT NULL,
                        start_utc TEXT NOT NULL,
                        end_utc TEXT NOT NULL,
                        size_bytes INTEGER NOT NULL DEFAULT 0,
                        event_count INTEGER NOT NULL DEFAULT 0,
                        sources_json TEXT NOT NULL DEFAULT '[]',
                        first_event_utc TEXT NOT NULL DEFAULT '',
                        last_event_utc TEXT NOT NULL DEFAULT '',
                        mtime_ns INTEGER NOT NULL DEFAULT 0,
                        generation TEXT NOT NULL DEFAULT '',
                        indexed_at TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (base_path, relative_path)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS replay_chunks_start_idx ON replay_chunks(base_path, start_utc)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS replay_chunks_rebuild (
                        base_path TEXT NOT NULL,
                        rebuild_id TEXT NOT NULL,
                        relative_path TEXT NOT NULL,
                        start_utc TEXT NOT NULL,
                        end_utc TEXT NOT NULL,
                        size_bytes INTEGER NOT NULL DEFAULT 0,
                        event_count INTEGER NOT NULL DEFAULT 0,
                        sources_json TEXT NOT NULL DEFAULT '[]',
                        first_event_utc TEXT NOT NULL DEFAULT '',
                        last_event_utc TEXT NOT NULL DEFAULT '',
                        mtime_ns INTEGER NOT NULL DEFAULT 0,
                        indexed_at TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (base_path, rebuild_id, relative_path)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS replay_chunks_rebuild_idx ON replay_chunks_rebuild(base_path, rebuild_id)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS replay_search_aliases (
                        base_path TEXT NOT NULL,
                        relative_path TEXT NOT NULL,
                        entity_key TEXT NOT NULL,
                        source TEXT NOT NULL,
                        uid TEXT NOT NULL,
                        field TEXT NOT NULL,
                        value TEXT NOT NULL,
                        normalized TEXT NOT NULL,
                        first_seen_utc TEXT NOT NULL,
                        last_seen_utc TEXT NOT NULL,
                        occurrence_count INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (base_path, relative_path, entity_key, field, normalized, value)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS replay_search_normalized_idx ON replay_search_aliases(base_path, normalized, first_seen_utc, last_seen_utc)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS replay_search_entity_idx ON replay_search_aliases(base_path, entity_key, first_seen_utc, last_seen_utc)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS replay_search_chunks (
                        base_path TEXT NOT NULL,
                        relative_path TEXT NOT NULL,
                        mtime_ns INTEGER NOT NULL DEFAULT 0,
                        indexed_at TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (base_path, relative_path)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS replay_period_identities (
                        base_path TEXT NOT NULL,
                        stable_id TEXT NOT NULL,
                        anchor_start_utc TEXT NOT NULL,
                        last_start_utc TEXT NOT NULL,
                        last_end_utc TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT '',
                        updated_at TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (base_path, stable_id),
                        UNIQUE (base_path, anchor_start_utc)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS replay_period_identity_anchor_idx ON replay_period_identities(base_path, anchor_start_utc)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS replay_state_checkpoints (
                        base_path TEXT NOT NULL,
                        period_anchor_utc TEXT NOT NULL,
                        checkpoint_utc TEXT NOT NULL,
                        state_blob BLOB NOT NULL,
                        object_count INTEGER NOT NULL DEFAULT 0,
                        generated_at TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (base_path, period_anchor_utc, checkpoint_utc)
                    )
                    """
                )
                checkpoint_columns = {
                    str(row["name"]) for row in conn.execute("PRAGMA table_info(replay_state_checkpoints)").fetchall()
                }
                if "period_id" not in checkpoint_columns:
                    conn.execute("ALTER TABLE replay_state_checkpoints ADD COLUMN period_id TEXT NOT NULL DEFAULT ''")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS replay_state_checkpoint_lookup_idx ON replay_state_checkpoints(base_path, period_anchor_utc, checkpoint_utc)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS replay_state_checkpoint_period_idx ON replay_state_checkpoints(base_path, period_id, checkpoint_utc)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS replay_state_checkpoints_staging (
                        base_path TEXT NOT NULL,
                        build_id TEXT NOT NULL,
                        period_anchor_utc TEXT NOT NULL,
                        period_id TEXT NOT NULL DEFAULT '',
                        checkpoint_utc TEXT NOT NULL,
                        state_blob BLOB NOT NULL,
                        object_count INTEGER NOT NULL DEFAULT 0,
                        generated_at TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (base_path, build_id, period_anchor_utc, checkpoint_utc)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS replay_state_checkpoint_staging_period_idx ON replay_state_checkpoints_staging(base_path,build_id,period_id,checkpoint_utc)"
                )
                identity_columns = {
                    str(row["name"]) for row in conn.execute("PRAGMA table_info(replay_period_identities)").fetchall()
                }
                if "lineage_key" not in identity_columns:
                    conn.execute("ALTER TABLE replay_period_identities ADD COLUMN lineage_key TEXT NOT NULL DEFAULT ''")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS replay_period_identity_lineage_idx ON replay_period_identities(base_path, lineage_key)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS replay_period_identity_aliases (
                        base_path TEXT NOT NULL,
                        alias_id TEXT NOT NULL,
                        stable_id TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT '',
                        last_seen_at TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (base_path, alias_id)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS replay_period_identity_alias_stable_idx ON replay_period_identity_aliases(base_path, stable_id)"
                )
                conn.execute(f"PRAGMA user_version={REPLAY_PERIOD_INDEX_SCHEMA_VERSION}")
                conn.execute(
                    "INSERT OR REPLACE INTO replay_index_meta(base_path,key,value) VALUES(?,?,?)",
                    ("__global__", "schema_version", str(REPLAY_PERIOD_INDEX_SCHEMA_VERSION)),
                )
                conn.commit()
                _replay_period_index_schema_ready = True
                try:
                    os.chmod(REPLAY_PERIOD_INDEX_DB, 0o640)
                except Exception:
                    pass
    return conn


def _replay_period_index_base_key(base: Path) -> str:
    try:
        return str(base.resolve())
    except Exception:
        return str(base)


def _replay_period_index_relative_path(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except Exception:
        return path.name


def _replay_period_index_set_meta(conn: sqlite3.Connection, base_key: str, **values: Any) -> None:
    for key, value in values.items():
        conn.execute(
            "INSERT OR REPLACE INTO replay_index_meta(base_path,key,value) VALUES(?,?,?)",
            (base_key, str(key), json.dumps(value, separators=(",", ":")) if not isinstance(value, str) else value),
        )


def _replay_period_index_get_meta(conn: sqlite3.Connection, base_key: str) -> Dict[str, str]:
    rows = conn.execute(
        "SELECT key,value FROM replay_index_meta WHERE base_path=?", (base_key,)
    ).fetchall()
    return {str(row["key"]): str(row["value"]) for row in rows}



def _replay_period_index_lock_payload(lock_file: Any) -> Dict[str, Any]:
    try:
        lock_file.seek(0)
        raw = lock_file.read().strip()
        data = json.loads(raw) if raw else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _try_acquire_replay_period_index_rebuild_lock(
    base: Path,
    requested_by: str = "automatic",
) -> Optional[Any]:
    """Acquire the one cross-process Replay-index rebuild lease.

    The returned open file object owns the flock and must remain open for the
    entire rebuild. A failed nonblocking acquisition means another process is
    already rebuilding; callers must not queue a second rebuild.
    """
    ensure_dirs()
    REPLAY_PERIOD_INDEX_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    lock_file = REPLAY_PERIOD_INDEX_LOCK_FILE.open("a+", encoding="utf-8")
    try:
        os.chmod(REPLAY_PERIOD_INDEX_LOCK_FILE, 0o640)
    except Exception:
        pass
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None
    payload = {
        "pid": os.getpid(),
        "thread_id": threading.get_ident(),
        "base_path": _replay_period_index_base_key(base),
        "requested_by": str(requested_by or "automatic"),
        "started_at": now_iso(),
    }
    try:
        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(json.dumps(payload, sort_keys=True) + "\n")
        lock_file.flush()
        os.fsync(lock_file.fileno())
    except Exception:
        pass
    return lock_file


def _release_replay_period_index_rebuild_lock(lock_file: Any) -> None:
    if lock_file is None:
        return
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        lock_file.close()
    except Exception:
        pass


def replay_period_index_rebuild_lock_status() -> Dict[str, Any]:
    """Return authoritative lock state without trusting stale SQLite metadata."""
    ensure_dirs()
    REPLAY_PERIOD_INDEX_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    lock_file = REPLAY_PERIOD_INDEX_LOCK_FILE.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"in_progress": True, **_replay_period_index_lock_payload(lock_file)}
        try:
            payload = _replay_period_index_lock_payload(lock_file)
            return {"in_progress": False, "last_owner": payload}
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        lock_file.close()


def _meta_int(meta: Dict[str, str], key: str, default: int = 0) -> int:
    try:
        return int(float(str(meta.get(key, default) or default)))
    except Exception:
        return int(default)


def _meta_float(meta: Dict[str, str], key: str, default: float = 0.0) -> float:
    try:
        return float(str(meta.get(key, default) or default))
    except Exception:
        return float(default)


def _replay_maintenance_set_state(
    base: Path,
    kind: str,
    state: str,
    *,
    message: str = "",
    progress_percent: Optional[float] = None,
) -> None:
    base_key = _replay_period_index_base_key(base)
    prefix = "search_index" if kind == "search" else "state_checkpoints"
    stamp = now_iso()
    values: Dict[str, str] = {
        f"{prefix}_state": str(state or "unknown"),
        f"{prefix}_message": str(message or ""),
        f"{prefix}_updated_at": stamp,
    }
    normalized_state = str(state or "").strip().lower()
    if normalized_state == "ready":
        values[f"{prefix}_last_successful_at"] = stamp
    if progress_percent is not None:
        values[f"{prefix}_progress_percent"] = str(max(0.0, min(100.0, float(progress_percent))))
    elif normalized_state in ("queued", "rebuilding"):
        # Never carry a previous completed 100% into a new rebuild.
        values[f"{prefix}_progress_percent"] = "0.0"
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            _replay_period_index_set_meta(conn, base_key, **values)
            conn.commit()
        finally:
            conn.close()


def replay_maintenance_status(base: Optional[Path] = None) -> Dict[str, Any]:
    base = base or replay_dir()
    base_key = _replay_period_index_base_key(base)
    # Keep lock ordering consistent with maintenance starters: maintenance -> period DB.
    with _replay_maintenance_lock:
        search_thread = _replay_search_index_threads.get(base_key)
        checkpoint_thread = _replay_state_checkpoint_threads.get(base_key)
        search_running = bool(search_thread and search_thread.is_alive())
        checkpoint_running = bool(checkpoint_thread and checkpoint_thread.is_alive())
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            meta = _replay_period_index_get_meta(conn, base_key)
            search_count = int(conn.execute(
                "SELECT COUNT(*) FROM replay_search_chunks WHERE base_path=?", (base_key,)
            ).fetchone()[0] or 0)
            total_chunk_count = int(conn.execute(
                "SELECT COUNT(*) FROM replay_chunks WHERE base_path=?", (base_key,)
            ).fetchone()[0] or 0)
            checkpoint_count = int(conn.execute(
                "SELECT COUNT(*) FROM replay_state_checkpoints WHERE base_path=?", (base_key,)
            ).fetchone()[0] or 0)
            now_mono = time.monotonic()
            cached_metrics = _replay_search_metrics_cache.get(base_key) or {}
            if now_mono - float(cached_metrics.get("at") or 0.0) >= 15.0:
                metric_row = conn.execute(
                    "SELECT COUNT(*) AS alias_count, COUNT(DISTINCT entity_key) AS identity_count "
                    "FROM replay_search_aliases WHERE base_path=?",
                    (base_key,),
                ).fetchone()
                cached_metrics = {
                    "at": now_mono,
                    "alias_count": int(metric_row["alias_count"] if metric_row else 0),
                    "identity_count": int(metric_row["identity_count"] if metric_row else 0),
                }
                _replay_search_metrics_cache[base_key] = cached_metrics
        finally:
            conn.close()
    search_state = str(meta.get("search_index_state") or ("rebuilding" if search_running else "missing"))
    checkpoint_state = str(meta.get("state_checkpoints_state") or ("rebuilding" if checkpoint_running else "missing"))
    if search_running and search_state not in ("queued", "rebuilding"):
        search_state = "rebuilding"
    if checkpoint_running and checkpoint_state not in ("queued", "rebuilding", "extending", "pruning"):
        checkpoint_state = "extending"
    # i199: a stored READY flag is advisory only. Prove actual retained coverage
    # before exposing a green status or allowing state-at-time reads.
    try:
        checkpoint_coverage = _replay_state_checkpoint_coverage(base)
    except Exception as exc:
        checkpoint_coverage = {
            "ready": False, "checkpoint_count": checkpoint_count, "period_count": 0,
            "usable_period_count": 0, "orphan_count": 0, "issues": [f"coverage-check-error:{exc}"],
            "periods": [], "first_checkpoint_utc": "", "last_checkpoint_utc": "",
            "largest_gap_seconds": 0, "chunk_count": total_chunk_count,
        }
    checkpoint_count = int(checkpoint_coverage.get("checkpoint_count") or checkpoint_count)
    if not checkpoint_running and checkpoint_state == "ready" and not checkpoint_coverage.get("ready"):
        checkpoint_state = "coverage-gap"
    # Do not recurse through replay_period_index_status() while assembling maintenance.
    period_ready = str(meta.get("state") or "") in ("ready", "ready-with-warnings")
    return {
        "period_index_ready": period_ready,
        "search_index": {
            "state": search_state,
            "ready": search_state == "ready",
            "running": search_running,
            "chunk_count": search_count,
            "total_chunk_count": total_chunk_count,
            "identity_count": int(cached_metrics.get("identity_count") or 0),
            "alias_count": int(cached_metrics.get("alias_count") or 0),
            "progress_percent": _meta_float(meta, "search_index_progress_percent", 0.0),
            "message": meta.get("search_index_message", ""),
            "updated_at": meta.get("search_index_updated_at", ""),
            "last_successful_at": meta.get("search_index_last_successful_at", "") or (meta.get("search_index_updated_at", "") if search_state == "ready" else ""),
        },
        "state_checkpoints": {
            "state": checkpoint_state,
            "ready": checkpoint_state == "ready" and bool(checkpoint_coverage.get("ready")),
            "running": checkpoint_running,
            "checkpoint_count": checkpoint_count,
            "progress_percent": _meta_float(meta, "state_checkpoints_progress_percent", 0.0),
            "message": (
                "Replay state checkpoint coverage is unavailable. Use Rebuild Index."
                if checkpoint_state == "coverage-gap"
                else meta.get("state_checkpoints_message", "")
            ),
            "updated_at": meta.get("state_checkpoints_updated_at", ""),
            "last_successful_at": meta.get("state_checkpoints_last_successful_at", "") or (meta.get("state_checkpoints_updated_at", "") if checkpoint_state == "ready" else ""),
            "coverage": checkpoint_coverage,
        },
    }


def replay_period_index_status(base: Optional[Path] = None) -> Dict[str, Any]:
    base = base or replay_dir()
    base_key = _replay_period_index_base_key(base)
    lock_state = replay_period_index_rebuild_lock_status()
    try:
        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                meta = _replay_period_index_get_meta(conn, base_key)
                row = conn.execute(
                    "SELECT COUNT(*) AS count FROM replay_chunks WHERE base_path=?", (base_key,)
                ).fetchone()
                pragma_version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
            finally:
                conn.close()
        chunk_count = int(row["count"] if row else 0)
        in_progress = bool(lock_state.get("in_progress"))
        stored_state = str(meta.get("state", "missing") or "missing")
        state = "rebuilding" if in_progress else stored_state
        if stored_state == "rebuilding" and not in_progress:
            state = "repair-required"
        # While a repair is running, continue serving the previous complete or
        # partial index. The atomic swap occurs only after the new index passes
        # path-coverage validation.
        ready = state in ("ready", "ready-with-warnings") or (in_progress and chunk_count > 0)
        total = _meta_int(meta, "rebuild_total_chunks", 0)
        scanned = _meta_int(meta, "rebuild_scanned_chunks", 0)
        percent = _meta_float(meta, "rebuild_progress_percent", 0.0)
        if total > 0:
            percent = max(percent, min(100.0, scanned * 100.0 / total))
        return {
            "state": state,
            "stored_state": stored_state,
            "ready": ready,
            "serving_existing_index": bool(in_progress and chunk_count > 0),
            "rebuild_in_progress": in_progress,
            "rebuild_pid": lock_state.get("pid") or meta.get("rebuild_pid", ""),
            "rebuild_requested_by": lock_state.get("requested_by") or meta.get("rebuild_requested_by", ""),
            "rebuild_started_at": lock_state.get("started_at") or meta.get("last_rebuild_started", ""),
            "rebuild_total_chunks": total,
            "rebuild_scanned_chunks": scanned,
            "rebuild_progress_percent": round(max(0.0, min(100.0, percent)), 1),
            "rebuild_message": meta.get("rebuild_message", ""),
            "updated_at": meta.get("updated_at", ""),
            "last_rebuild_started": meta.get("last_rebuild_started", ""),
            "last_rebuild_completed": meta.get("last_rebuild_completed", ""),
            "last_error": meta.get("last_error", ""),
            "chunk_count": chunk_count,
            "schema_version": REPLAY_PERIOD_INDEX_SCHEMA_VERSION,
            "database_schema_version": pragma_version,
            "path": str(REPLAY_PERIOD_INDEX_DB),
            "lock_path": str(REPLAY_PERIOD_INDEX_LOCK_FILE),
        }
    except Exception as exc:
        return {
            "state": "error", "ready": False, "last_error": str(exc),
            "rebuild_in_progress": bool(lock_state.get("in_progress")),
            "chunk_count": 0, "schema_version": REPLAY_PERIOD_INDEX_SCHEMA_VERSION,
            "path": str(REPLAY_PERIOD_INDEX_DB), "lock_path": str(REPLAY_PERIOD_INDEX_LOCK_FILE),
        }


def playback_state() -> Dict[str, Any]:
    return read_json(REPLAY_CONTROL, {"active": False}) if REPLAY_CONTROL.exists() else {"active": False}


def playback_active() -> bool:
    state = playback_state()
    return bool(state.get("active"))


def set_playback_state(active: bool, **kwargs: Any) -> Dict[str, Any]:
    state = dict(kwargs)
    state["active"] = bool(active)
    state["updated"] = now_iso()
    with _write_lock:
        write_json(REPLAY_CONTROL, state)
    return state


def patch_playback_state(session_id: str = "", **values: Any) -> Dict[str, Any]:
    """Atomically merge worker/UI playback fields without losing newer updates.

    Replay loader and playback threads update different fields concurrently.  A
    read-modify-write outside one lock allowed an older loader snapshot to
    overwrite the current playback phase/time.  Keep the entire merge under the
    shared lock and optionally reject updates from an obsolete session.
    """
    with _write_lock:
        state = playback_state()
        if session_id and state.get("session_id") != session_id:
            return state
        state.update(values)
        state["updated"] = now_iso()
        write_json(REPLAY_CONTROL, state)
        return state


def extract_complete_cot_events(buffer: bytes) -> Tuple[List[bytes], bytes]:
    events: List[bytes] = []
    while True:
        start = buffer.find(b"<event")
        if start < 0:
            return events, buffer[-16:]
        if start > 0:
            buffer = buffer[start:]
        end = buffer.find(b"</event>")
        if end < 0:
            return events, buffer
        end += len(b"</event>")
        events.append(buffer[:end].strip())
        buffer = buffer[end:]


def event_root(cot: bytes | str) -> Optional[ET.Element]:
    try:
        if isinstance(cot, bytes):
            text = cot.decode("utf-8", errors="replace").strip()
        else:
            text = str(cot or "").strip()
        if not text.startswith("<"):
            return None
        root = ET.fromstring(text)
        if root.tag.split("}")[-1] != "event":
            return None
        return root
    except Exception:
        return None


def event_uid(root: ET.Element) -> str:
    return str(root.attrib.get("uid") or "").strip()


def event_type(root: ET.Element) -> str:
    return str(root.attrib.get("type") or "").strip()


def cot_source(root: ET.Element, default: str = "gateway") -> str:
    uid = event_uid(root).upper()
    typ = event_type(root)
    if uid.startswith("TAKGW-ADSB"):
        return "adsb"
    if uid.startswith("TAKGW-AIS"):
        return "ais"
    if uid.startswith("TAKGW-USGS"):
        return "usgs"
    if uid.startswith("TAKGW-NWS"):
        return "nws"
    if uid.startswith("TAKGW-NIFC"):
        return "nifc"
    if uid.startswith("TAKGW-FIRMS") or uid.startswith("TAKGW-NASA"):
        return "firms"
    if uid.startswith("TAKGW-NHC"):
        return "nhc"
    if typ.startswith("a-f-G") or typ.startswith("a-n-G") or typ.startswith("a-u-G") or "ANDROID" in uid or "ATAK" in uid:
        return "eud_pli"
    for d in root.iter():
        tag = d.tag.split("}")[-1]
        if tag == "takgateway_external":
            return str(d.attrib.get("source") or default).strip() or default
        if tag == "takgateway_adsb":
            return "adsb"
    return default


def is_replay_cot(cot: bytes | str) -> bool:
    if isinstance(cot, bytes):
        return b"takgateway_replay" in cot or b"TAKGW-REPLAY" in cot
    text = str(cot or "")
    return "takgateway_replay" in text or "TAKGW-REPLAY" in text


def is_probable_eud_pli(root: ET.Element) -> bool:
    if cot_source(root, "") == "eud_pli":
        return True
    typ = event_type(root)
    uid = event_uid(root).upper()
    if typ.startswith(("a-f-G", "a-n-G", "a-u-G", "a-h-G")):
        return True
    if typ.startswith("a-") and any(x in uid for x in ("ANDROID", "ATAK", "EUD")):
        return True
    return False


def content_hash(text: str) -> str:
    # Ignore volatile CoT timing attributes for dedup. Location/detail changes still record.
    normalized = re.sub(r'\s(?:time|start|stale)="[^"]*"', '', text)
    return hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()


def chunk_path(base: Path, when: Optional[dt.datetime] = None) -> Path:
    when = when or utc_now()
    when = when.astimezone(dt.timezone.utc)
    minute = (when.minute // 15) * 15
    chunk = when.replace(minute=minute, second=0, microsecond=0)
    day_dir = base / chunk.strftime("%Y-%m-%d")
    return day_dir / f"{chunk.strftime('%H%M')}.jsonl.gz"


def _chunk_index_signature(base: Path) -> Tuple[Tuple[str, int], ...]:
    """Return a cheap directory signature for the replay chunk-file index.

    Appending to an existing chunk does not change the list of chunk paths, while
    creating or deleting a chunk updates the containing day directory mtime. This
    lets the setup web process reuse its index without recursively walking replay
    storage for every status refresh and playback start.
    """
    if not base.exists():
        return tuple()
    signature: List[Tuple[str, int]] = []
    try:
        signature.append((".", int(base.stat().st_mtime_ns)))
        for child in sorted(base.iterdir(), key=lambda item: item.name):
            if child.is_dir():
                signature.append((child.name, int(child.stat().st_mtime_ns)))
    except Exception:
        return tuple()
    return tuple(signature)


def invalidate_chunk_index(base: Optional[Path] = None) -> None:
    base = base or replay_dir()
    try:
        key = str(base.resolve())
    except Exception:
        key = str(base)
    with _chunk_index_lock:
        _chunk_index_cache.pop(key, None)


def all_chunk_files(base: Optional[Path] = None, force: bool = False) -> List[Path]:
    base = base or replay_dir()
    if not base.exists():
        return []
    try:
        key = str(base.resolve())
    except Exception:
        key = str(base)
    signature = _chunk_index_signature(base)
    if not force:
        with _chunk_index_lock:
            cached = _chunk_index_cache.get(key)
            if cached and cached.get("signature") == signature:
                return list(cached.get("paths") or [])
    paths = sorted([item for item in base.glob("**/*.jsonl.gz") if item.is_file()])
    with _chunk_index_lock:
        _chunk_index_cache[key] = {"signature": signature, "paths": list(paths), "updated": time.monotonic()}
    return paths


def dir_size_bytes(base: Path) -> int:
    total = 0
    if not base.exists():
        return 0
    for p in base.glob("**/*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except Exception:
            pass
    return total


def read_live_uids() -> Dict[str, Dict[str, Any]]:
    data = read_json(REPLAY_LIVE_UIDS, {"uids": {}})
    if not isinstance(data, dict):
        return {}
    uids = data.get("uids", {})
    return uids if isinstance(uids, dict) else {}


def remember_live_uid(uid: str, source: str, cot_type: str = "") -> None:
    if not uid or uid.startswith("TAKGW-REPLAY"):
        return
    try:
        with _write_lock:
            data = read_json(REPLAY_LIVE_UIDS, {"uids": {}})
            if not isinstance(data, dict):
                data = {"uids": {}}
            uids = data.setdefault("uids", {})
            uids[uid] = {"source": source or "gateway", "cot_type": cot_type or "", "updated": now_iso()}
            # keep file bounded
            if len(uids) > 5000:
                ordered = sorted(uids.items(), key=lambda kv: str(kv[1].get("updated", "")))
                data["uids"] = dict(ordered[-4000:])
            write_json(REPLAY_LIVE_UIDS, data)
    except Exception:
        pass


def replay_window_duration_seconds(item: Dict[str, Any]) -> int:
    try:
        start = dt.datetime.fromisoformat(str(item.get("start_utc", "")))
        end = dt.datetime.fromisoformat(str(item.get("end_utc", "")))
        return max(0, int((ensure_utc(end) - ensure_utc(start)).total_seconds()))
    except Exception:
        return 15 * 60


def cleanup_empty_replay_dirs(base: Path) -> None:
    for d in sorted([p for p in base.glob("*") if p.is_dir()], reverse=True):
        try:
            next(d.iterdir())
        except StopIteration:
            try:
                d.rmdir()
            except Exception:
                pass
        except Exception:
            pass


def retention_keep_from(now: dt.datetime, retention_seconds: int) -> dt.datetime:
    """Return the first 15-minute chunk boundary allowed by wall-clock retention.

    Replay chunks are indivisible 15-minute files.  Rounding the cutoff *up* to
    the next chunk boundary guarantees that no retained chunk starts earlier
    than the configured wall-clock horizon.  This can retain a few minutes less
    than the nominal duration, but never more.
    """
    now_utc = ensure_utc(now)
    cutoff = now_utc - dt.timedelta(seconds=max(0, int(retention_seconds)))
    minute = (cutoff.minute // 15) * 15
    floor = cutoff.replace(minute=minute, second=0, microsecond=0)
    if cutoff > floor:
        return floor + dt.timedelta(minutes=15)
    return floor


def cleanup_wall_clock_retention(
    base: Path, retention_seconds: int, now: Optional[dt.datetime] = None
) -> Dict[str, Any]:
    """Enforce TAKGW_REPLAY_RETENTION as strict wall-clock history.

    i205 replaces the legacy accumulated-recorded-duration policy.  Sparse or
    missing source data can no longer cause old Replay chunks to survive beyond
    the configured horizon.  Deletion remains chunk-granular and the cutoff is
    rounded upward so retained data never exceeds the requested age.
    """
    if retention_seconds <= 0:
        return {"removed": 0, "keep_from_utc": "", "paths": []}
    keep_from = retention_keep_from(now or utc_now(), retention_seconds)
    removed_paths: List[Path] = []
    for item in replay_windows(base):
        try:
            start = ensure_utc(dt.datetime.fromisoformat(str(item.get("start_utc", "")).replace("Z", "+00:00")))
        except Exception:
            continue
        if start >= keep_from:
            continue
        path = Path(str(item.get("path") or ""))
        try:
            if path.is_file():
                path.unlink()
                removed_paths.append(path)
        except Exception:
            pass
    if removed_paths:
        replay_period_index_remove_paths(removed_paths, base)
    return {
        "removed": len(removed_paths),
        "keep_from_utc": keep_from.isoformat(),
        "paths": [str(p) for p in removed_paths],
    }


def cleanup_recorded_duration(base: Path, retention_seconds: int) -> None:
    """Compatibility wrapper for callers predating i205.

    Retention is wall-clock based as of i205; the historical function name is
    retained only so third-party/admin scripts do not fail after upgrade.
    """
    cleanup_wall_clock_retention(base, retention_seconds)


def cleanup_storage(env: Optional[Dict[str, str]] = None, force: bool = False) -> None:
    global _last_cleanup
    now = time.time()
    if not force and now - _last_cleanup < 60:
        return
    _last_cleanup = now
    env = env or merged_env()
    base = replay_dir(env)
    base.mkdir(parents=True, exist_ok=True)
    retention_seconds = parse_duration_seconds(env.get("TAKGW_REPLAY_RETENTION"), 6 * 3600)
    max_bytes = parse_size_bytes(env.get("TAKGW_REPLAY_MAX_DISK"), 500 * 1024 * 1024)
    min_free = parse_size_bytes(env.get("TAKGW_REPLAY_MIN_FREE"), 1024 * 1024 * 1024)

    # i205: retention is a strict wall-clock horizon. Sparse recording must not
    # allow chunks older than TAKGW_REPLAY_RETENTION to survive indefinitely.
    cleanup_wall_clock_retention(base, retention_seconds)
    cleanup_empty_replay_dirs(base)

    files = all_chunk_files(base)
    removed_paths: List[Path] = []
    if max_bytes > 0:
        while dir_size_bytes(base) > max_bytes and files:
            victim = files.pop(0)
            try:
                victim.unlink()
                removed_paths.append(victim)
            except Exception:
                pass
    if min_free > 0:
        while True:
            try:
                usage = shutil.disk_usage(str(base))
            except Exception:
                break
            if usage.free >= min_free:
                break
            files = all_chunk_files(base)
            if not files:
                break
            try:
                victim = files[0]
                victim.unlink()
                removed_paths.append(victim)
            except Exception:
                break
    if removed_paths:
        replay_period_index_remove_paths(removed_paths, base)
    cleanup_empty_replay_dirs(base)


def write_status(extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    env = merged_env()
    base = replay_dir(env)
    used = dir_size_bytes(base)
    max_bytes = parse_size_bytes(env.get("TAKGW_REPLAY_MAX_DISK"), 500 * 1024 * 1024)
    min_free = parse_size_bytes(env.get("TAKGW_REPLAY_MIN_FREE"), 1024 * 1024 * 1024)
    chunks = all_chunk_files(base)
    try:
        disk = shutil.disk_usage(str(base if base.exists() else base.parent))
        disk_free = disk.free
    except Exception:
        disk_free = 0
    windows = replay_windows(base)
    state = playback_state()
    status = {
        "updated": now_iso(),
        "recording_enabled": recording_enabled(env),
        "recording_session": recording_session_status(),
        "playback_enabled": playback_toggle_enabled(env),
        "playback_active": bool(state.get("active")),
        "playback_state": state,
        "replay_dir": str(base),
        "used_bytes": used,
        "used_display": fmt_bytes(used),
        "max_bytes": max_bytes,
        "max_display": "No limit" if max_bytes == 0 else fmt_bytes(max_bytes),
        "disk_free_bytes": disk_free,
        "disk_free_display": fmt_bytes(disk_free),
        "minimum_free_bytes": min_free,
        "minimum_free_display": fmt_bytes(min_free),
        "record_sources": {src: source_recording_enabled(src, env) for src in REPLAY_SOURCE_KEYS},
        "chunk_count": len(chunks),
        "windows": windows[-12:],
        "periods": replay_periods(base),
        "oldest_chunk": windows[0]["start"] if windows else "",
        "newest_chunk": windows[-1]["end"] if windows else "",
        "period_index": replay_period_index_status(base),
        "maintenance": replay_maintenance_status(base),
        "recorder_continuity": read_json(REPLAY_RECORDER_HEALTH, {}),
    }
    if max_bytes > 0:
        status["used_percent"] = round(min(100.0, used * 100.0 / max_bytes), 1)
    else:
        status["used_percent"] = None
    if extra:
        status.update(extra)
    write_json(REPLAY_STATUS, status)
    return status


def record_cot(cot: bytes | str, source_hint: str = "gateway") -> bool:
    env = merged_env()
    if not recording_enabled(env):
        return False
    if playback_active() or is_replay_cot(cot):
        return False
    root = event_root(cot)
    if root is None:
        return False
    uid = event_uid(root)
    if not uid:
        return False
    if isinstance(cot, bytes):
        cot_text = cot.decode("utf-8", errors="replace").strip()
    else:
        cot_text = str(cot or "").strip()
    src = normalize_replay_source(cot_source(root, source_hint))
    if not source_recording_enabled(src, env):
        return False
    sha = content_hash(cot_text)
    key = f"{src}:{uid}"
    if _recent_hashes.get(key) == sha:
        return False
    _recent_hashes[key] = sha
    if len(_recent_hashes) > 10000:
        for k in list(_recent_hashes.keys())[:2000]:
            _recent_hashes.pop(k, None)
    try:
        base = replay_dir(env)
        base.mkdir(parents=True, exist_ok=True)
        cleanup_storage(env)
        try:
            usage = shutil.disk_usage(str(base))
            min_free = parse_size_bytes(env.get("TAKGW_REPLAY_MIN_FREE"), 1024 * 1024 * 1024)
            if min_free > 0 and usage.free < min_free:
                write_status({"last_record_error": "minimum free disk threshold reached"})
                return False
        except Exception:
            pass
        recorded_at = utc_now().isoformat(timespec="milliseconds").replace("+00:00", "Z")
        if src == "adsb":
            event_time = str(root.attrib.get("time") or "").strip()
            if event_time:
                try:
                    dt.datetime.fromisoformat(event_time.replace("Z", "+00:00"))
                    recorded_at = event_time
                except Exception:
                    pass
        record = {
            "recorded_at": recorded_at,
            "source": src,
            "uid": uid,
            "cot_type": event_type(root),
            "sha256": sha,
            "cot": cot_text,
        }
        path = chunk_path(base)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock:
            with gzip.open(path, "at", encoding="utf-8") as f:
                f.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        replay_period_index_record_event(path, base, record["recorded_at"], src)
        try:
            replay_search_index_record_event(path, base, record)
        except Exception:
            # Search indexing is supplemental. A persisted Replay event must never
            # be reported as a recording failure because identity indexing can be
            # repaired from the recording during the next validation/rebuild.
            _replay_period_index_validation.pop(_replay_period_index_base_key(base), None)
        try:
            replay_state_maybe_checkpoint_async(base, record["recorded_at"])
        except Exception:
            pass
        remember_live_uid(uid, src, event_type(root))
        write_status({"last_recorded": record["recorded_at"], "last_recorded_source": src})
        return True
    except Exception as exc:
        try:
            write_status({"last_record_error": str(exc)})
        except Exception:
            pass
        return False


def record_cot_bytes(data: bytes, source_hint: str = "gateway") -> int:
    events, _tail = extract_complete_cot_events(data or b"")
    count = 0
    for event in events:
        if record_cot(event, source_hint=source_hint):
            count += 1
    return count


def chunk_file_window(path: Path) -> Optional[Dict[str, Any]]:
    try:
        day = path.parent.name
        hm = path.stem.split(".")[0]
        start_utc = dt.datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H%M").replace(tzinfo=dt.timezone.utc)
        end_utc = start_utc + dt.timedelta(minutes=15)
        size = path.stat().st_size
        return {
            "start": fmt_server_local(start_utc),
            "end": fmt_server_local(end_utc),
            "start_utc": start_utc.isoformat(),
            "end_utc": end_utc.isoformat(),
            "size_bytes": size,
            "size_display": fmt_bytes(size),
            "path": str(path),
        }
    except Exception:
        return None


def _scan_replay_chunk_for_index(path: Path, base: Path) -> Optional[Dict[str, Any]]:
    item = chunk_file_window(path)
    if not item:
        return None
    sources: set[str] = set()
    event_count = 0
    first_event_utc = ""
    last_event_utc = ""
    try:
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except Exception:
                    continue
                event_count += 1
                source = normalize_replay_source(record.get("source") or "gateway")
                if source:
                    sources.add(source)
                stamp = str(record.get("recorded_at") or "").strip()
                if stamp:
                    if not first_event_utc or stamp < first_event_utc:
                        first_event_utc = stamp
                    if not last_event_utc or stamp > last_event_utc:
                        last_event_utc = stamp
    except Exception:
        # A chunk may be in the middle of an append. The next validation/sync pass
        # will retry it; filename time/size still keep the period visible now.
        pass
    try:
        stat = path.stat()
        size_bytes = int(stat.st_size)
        mtime_ns = int(stat.st_mtime_ns)
    except Exception:
        size_bytes = int(item.get("size_bytes") or 0)
        mtime_ns = 0
    return {
        "base_path": _replay_period_index_base_key(base),
        "relative_path": _replay_period_index_relative_path(path, base),
        "start_utc": str(item.get("start_utc") or ""),
        "end_utc": str(item.get("end_utc") or ""),
        "size_bytes": size_bytes,
        "event_count": event_count,
        "sources": sorted(sources),
        "first_event_utc": first_event_utc,
        "last_event_utc": last_event_utc,
        "mtime_ns": mtime_ns,
    }


def _replay_period_index_upsert(conn: sqlite3.Connection, item: Dict[str, Any], generation: str) -> None:
    conn.execute(
        """
        INSERT INTO replay_chunks(
            base_path,relative_path,start_utc,end_utc,size_bytes,event_count,
            sources_json,first_event_utc,last_event_utc,mtime_ns,generation,indexed_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(base_path,relative_path) DO UPDATE SET
            start_utc=excluded.start_utc,
            end_utc=excluded.end_utc,
            size_bytes=CASE WHEN excluded.mtime_ns >= replay_chunks.mtime_ns THEN excluded.size_bytes ELSE replay_chunks.size_bytes END,
            event_count=CASE WHEN excluded.mtime_ns > replay_chunks.mtime_ns THEN excluded.event_count ELSE MAX(replay_chunks.event_count, excluded.event_count) END,
            sources_json=CASE WHEN excluded.mtime_ns > replay_chunks.mtime_ns THEN excluded.sources_json ELSE replay_chunks.sources_json END,
            first_event_utc=CASE WHEN excluded.mtime_ns > replay_chunks.mtime_ns THEN excluded.first_event_utc ELSE replay_chunks.first_event_utc END,
            last_event_utc=CASE WHEN excluded.mtime_ns > replay_chunks.mtime_ns THEN excluded.last_event_utc ELSE replay_chunks.last_event_utc END,
            mtime_ns=MAX(replay_chunks.mtime_ns, excluded.mtime_ns),
            generation=CASE WHEN excluded.mtime_ns >= replay_chunks.mtime_ns THEN excluded.generation ELSE replay_chunks.generation END,
            indexed_at=excluded.indexed_at
        """,
        (
            item.get("base_path", ""), item.get("relative_path", ""),
            item.get("start_utc", ""), item.get("end_utc", ""),
            int(item.get("size_bytes") or 0), int(item.get("event_count") or 0),
            json.dumps(sorted(set(item.get("sources") or [])), separators=(",", ":")),
            item.get("first_event_utc", ""), item.get("last_event_utc", ""),
            int(item.get("mtime_ns") or 0), generation, now_iso(),
        ),
    )


def _replay_period_index_stage_upsert(
    conn: sqlite3.Connection,
    item: Dict[str, Any],
    rebuild_id: str,
) -> None:
    conn.execute(
        """
        INSERT INTO replay_chunks_rebuild(
            base_path,rebuild_id,relative_path,start_utc,end_utc,size_bytes,event_count,
            sources_json,first_event_utc,last_event_utc,mtime_ns,indexed_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(base_path,rebuild_id,relative_path) DO UPDATE SET
            start_utc=excluded.start_utc,
            end_utc=excluded.end_utc,
            size_bytes=excluded.size_bytes,
            event_count=excluded.event_count,
            sources_json=excluded.sources_json,
            first_event_utc=excluded.first_event_utc,
            last_event_utc=excluded.last_event_utc,
            mtime_ns=excluded.mtime_ns,
            indexed_at=excluded.indexed_at
        """,
        (
            item.get("base_path", ""), rebuild_id, item.get("relative_path", ""),
            item.get("start_utc", ""), item.get("end_utc", ""),
            int(item.get("size_bytes") or 0), int(item.get("event_count") or 0),
            json.dumps(sorted(set(item.get("sources") or [])), separators=(",", ":")),
            item.get("first_event_utc", ""), item.get("last_event_utc", ""),
            int(item.get("mtime_ns") or 0), now_iso(),
        ),
    )


def _replay_period_index_write_rebuild_progress(
    base_key: str,
    rebuild_id: str,
    scanned: int,
    total: int,
    message: str,
    requested_by: str,
) -> None:
    percent = 100.0 if total <= 0 else min(100.0, scanned * 100.0 / total)
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            _replay_period_index_set_meta(
                conn,
                base_key,
                state="rebuilding",
                rebuild_id=rebuild_id,
                rebuild_pid=str(os.getpid()),
                rebuild_requested_by=str(requested_by or "automatic"),
                rebuild_total_chunks=str(max(0, int(total))),
                rebuild_scanned_chunks=str(max(0, int(scanned))),
                rebuild_progress_percent=f"{percent:.1f}",
                rebuild_message=str(message or "Rebuilding Replay index..."),
                updated_at=now_iso(),
                last_error="",
            )
            conn.commit()
        finally:
            conn.close()


def _replay_period_index_path_sets(base: Path) -> Tuple[set[str], set[str]]:
    base_key = _replay_period_index_base_key(base)
    physical = {
        _replay_period_index_relative_path(path, base)
        for path in all_chunk_files(base, force=True)
        if path.is_file()
    }
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            indexed = {
                str(row["relative_path"])
                for row in conn.execute(
                    "SELECT relative_path FROM replay_chunks WHERE base_path=?", (base_key,)
                ).fetchall()
            }
        finally:
            conn.close()
    return physical, indexed


def rebuild_replay_period_index(
    base: Optional[Path] = None,
    requested_by: str = "manual",
    _lock_file: Any = None,
) -> Dict[str, Any]:
    """Transactionally build or repair the persistent Replay index.

    Exactly one process may rebuild at a time. All expensive chunk scans are
    written to a staging table; the live index is merged atomically only after
    every physical path has been staged. Concurrent live-recording updates are
    preserved when their file mtime is newer than the staged row.
    """
    base = base or replay_dir()
    base.mkdir(parents=True, exist_ok=True)
    base_key = _replay_period_index_base_key(base)
    owns_lock = _lock_file is None
    lock_file = _lock_file or _try_acquire_replay_period_index_rebuild_lock(base, requested_by)
    if lock_file is None:
        return {
            "ok": False,
            "state": "already-in-progress",
            "already_in_progress": True,
            "message": "Rebuild already in progress.",
            "base": str(base),
            "index": str(REPLAY_PERIOD_INDEX_DB),
        }

    rebuild_id = uuid.uuid4().hex
    started = now_iso()
    scanned = 0
    errors: List[str] = []
    last_progress_write = 0.0
    try:
        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                conn.execute(
                    "DELETE FROM replay_chunks_rebuild WHERE base_path=?", (base_key,)
                )
                _replay_period_index_set_meta(
                    conn,
                    base_key,
                    state="rebuilding",
                    rebuild_id=rebuild_id,
                    rebuild_pid=str(os.getpid()),
                    rebuild_requested_by=str(requested_by or "manual"),
                    last_rebuild_started=started,
                    rebuild_total_chunks="0",
                    rebuild_scanned_chunks="0",
                    rebuild_progress_percent="0.0",
                    rebuild_message="Discovering Replay chunks...",
                    updated_at=started,
                    last_error="",
                )
                conn.commit()
            finally:
                conn.close()

        files = all_chunk_files(base, force=True)
        known: Dict[str, Path] = {
            _replay_period_index_relative_path(path, base): path for path in files
        }
        total = len(known)
        _replay_period_index_write_rebuild_progress(
            base_key, rebuild_id, 0, total,
            "Scanning Replay chunks...", requested_by,
        )

        conn = _replay_period_index_connect()
        try:
            for relative, path in sorted(known.items()):
                if not path.exists():
                    continue
                item = _scan_replay_chunk_for_index(path, base)
                if not item:
                    errors.append(f"Could not index Replay chunk: {relative}")
                    continue
                _replay_period_index_stage_upsert(conn, item, rebuild_id)
                scanned += 1
                now_mono = time.monotonic()
                if scanned % 20 == 0:
                    conn.commit()
                if (
                    scanned == total
                    or now_mono - last_progress_write >= _replay_period_index_progress_write_interval
                ):
                    conn.commit()
                    _replay_period_index_write_rebuild_progress(
                        base_key, rebuild_id, scanned, total,
                        f"Scanning Replay chunks: {scanned} of {total}", requested_by,
                    )
                    last_progress_write = now_mono
            conn.commit()
        finally:
            conn.close()

        # Reconcile path additions/removals that occurred while the initial
        # archive snapshot was being scanned. Chunk paths roll only every 15
        # minutes, so a few bounded passes are enough without blocking recording.
        for _pass in range(4):
            latest = {
                _replay_period_index_relative_path(path, base): path
                for path in all_chunk_files(base, force=True)
                if path.is_file()
            }
            additions = sorted(set(latest) - set(known))
            removals = sorted(set(known) - set(latest))
            if not additions and not removals:
                known = latest
                break
            known = latest
            total = len(known)
            conn = _replay_period_index_connect()
            try:
                if removals:
                    conn.executemany(
                        "DELETE FROM replay_chunks_rebuild WHERE base_path=? AND rebuild_id=? AND relative_path=?",
                        [(base_key, rebuild_id, rel) for rel in removals],
                    )
                for relative in additions:
                    item = _scan_replay_chunk_for_index(latest[relative], base)
                    if not item:
                        errors.append(f"Could not index Replay chunk: {relative}")
                        continue
                    _replay_period_index_stage_upsert(conn, item, rebuild_id)
                    scanned += 1
                conn.commit()
            finally:
                conn.close()
            _replay_period_index_write_rebuild_progress(
                base_key, rebuild_id, min(scanned, total), total,
                "Reconciling Replay chunks recorded during rebuild...", requested_by,
            )

        if errors:
            raise RuntimeError("; ".join(errors[:5]))

        final_files = {
            _replay_period_index_relative_path(path, base): path
            for path in all_chunk_files(base, force=True)
            if path.is_file()
        }
        final_paths = set(final_files)

        _replay_period_index_write_rebuild_progress(
            base_key, rebuild_id, len(final_paths), len(final_paths),
            "Committing rebuilt Replay index...", requested_by,
        )

        # One short transaction merges all staged rows and removes only paths
        # that are confirmed absent. The previous index remains usable until
        # this point, so a crash or scan failure cannot replace it with a half
        # rebuilt generation.
        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                staged = conn.execute(
                    """
                    SELECT base_path,relative_path,start_utc,end_utc,size_bytes,event_count,
                           sources_json,first_event_utc,last_event_utc,mtime_ns
                    FROM replay_chunks_rebuild
                    WHERE base_path=? AND rebuild_id=?
                    ORDER BY relative_path
                    """,
                    (base_key, rebuild_id),
                ).fetchall()
                staged_paths = {str(row["relative_path"]) for row in staged}
                if staged_paths != final_paths:
                    missing = sorted(final_paths - staged_paths)
                    raise RuntimeError(
                        f"Replay index staging incomplete: {len(missing)} physical chunk(s) were not staged."
                    )
                for row in staged:
                    _replay_period_index_upsert(
                        conn,
                        {
                            "base_path": str(row["base_path"]),
                            "relative_path": str(row["relative_path"]),
                            "start_utc": str(row["start_utc"]),
                            "end_utc": str(row["end_utc"]),
                            "size_bytes": int(row["size_bytes"] or 0),
                            "event_count": int(row["event_count"] or 0),
                            "sources": json.loads(str(row["sources_json"] or "[]")),
                            "first_event_utc": str(row["first_event_utc"] or ""),
                            "last_event_utc": str(row["last_event_utc"] or ""),
                            "mtime_ns": int(row["mtime_ns"] or 0),
                        },
                        rebuild_id,
                    )

                existing_paths = {
                    str(row["relative_path"])
                    for row in conn.execute(
                        "SELECT relative_path FROM replay_chunks WHERE base_path=?", (base_key,)
                    ).fetchall()
                }
                confirmed_absent = [
                    rel for rel in existing_paths - final_paths
                    if not (base / rel).exists()
                ]
                if confirmed_absent:
                    conn.executemany(
                        "DELETE FROM replay_chunks WHERE base_path=? AND relative_path=?",
                        [(base_key, rel) for rel in confirmed_absent],
                    )

                final_count = int(conn.execute(
                    "SELECT COUNT(*) AS count FROM replay_chunks WHERE base_path=?", (base_key,)
                ).fetchone()["count"])
                completed = now_iso()
                _replay_period_index_set_meta(
                    conn,
                    base_key,
                    state="ready",
                    last_rebuild_completed=completed,
                    updated_at=completed,
                    last_error="",
                    chunk_count=str(final_count),
                    rebuild_total_chunks=str(len(final_paths)),
                    rebuild_scanned_chunks=str(len(final_paths)),
                    rebuild_progress_percent="100.0",
                    rebuild_message=f"Replay index rebuild complete: {final_count} chunks indexed.",
                )
                conn.execute(
                    "DELETE FROM replay_chunks_rebuild WHERE base_path=? AND rebuild_id=?",
                    (base_key, rebuild_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

        # A chunk may roll immediately after final discovery. Repair only newly
        # missing paths while the exclusive rebuild lease is still held.
        for _pass in range(3):
            physical, indexed_paths = _replay_period_index_path_sets(base)
            missing = sorted(physical - indexed_paths)
            extra = sorted(indexed_paths - physical)
            if not missing and not extra:
                break
            with _replay_period_index_lock:
                conn = _replay_period_index_connect()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    for relative in missing:
                        path = base / relative
                        if not path.exists():
                            continue
                        item = _scan_replay_chunk_for_index(path, base)
                        if item:
                            _replay_period_index_upsert(conn, item, rebuild_id)
                    for relative in extra:
                        if not (base / relative).exists():
                            conn.execute(
                                "DELETE FROM replay_chunks WHERE base_path=? AND relative_path=?",
                                (base_key, relative),
                            )
                    conn.commit()
                finally:
                    conn.close()

        physical, indexed_paths = _replay_period_index_path_sets(base)
        if physical != indexed_paths:
            raise RuntimeError(
                f"Replay index validation failed after rebuild: {len(physical)} physical, "
                f"{len(indexed_paths)} indexed."
            )

        # Reconcile persistent period identities while the lightweight index is
        # authoritative, then release expensive search/checkpoint work to independent
        # background maintenance. Recorded Periods remains serviceable immediately.
        try:
            _replay_period_identity_reconcile(base, replay_periods(base, apply_metadata=True))
        except Exception:
            pass
        if owns_lock:
            # Explicit/manual rebuilds remain deterministic for CLI/tests: return
            # only after supplemental indexes are usable.
            rebuild_replay_search_index(base)
            rebuild_replay_state_checkpoints(base)
        else:
            # Automatic request-path repair releases period availability first;
            # supplemental work continues independently in the background.
            _replay_maintenance_set_state(base, "search", "queued", message="Replay search index queued.")
            _replay_maintenance_set_state(base, "state_checkpoint", "queued", message="Replay state checkpoints queued.")

        completed = now_iso()
        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                _replay_period_index_set_meta(
                    conn,
                    base_key,
                    state="ready",
                    last_rebuild_completed=completed,
                    updated_at=completed,
                    last_error="",
                    chunk_count=str(len(indexed_paths)),
                    rebuild_total_chunks=str(len(physical)),
                    rebuild_scanned_chunks=str(len(indexed_paths)),
                    rebuild_progress_percent="100.0",
                    rebuild_message=f"Replay index rebuild complete: {len(indexed_paths)} chunks indexed.",
                )
                conn.commit()
            finally:
                conn.close()

        invalidate_chunk_index(base)
        invalidate_controller_recordings_cache()
        _replay_period_index_validation.pop(base_key, None)
        return {
            "ok": True,
            "state": "ready",
            "chunks_indexed": len(indexed_paths),
            "physical_chunks": len(physical),
            "errors": [],
            "base": str(base),
            "index": str(REPLAY_PERIOD_INDEX_DB),
            "message": f"Replay index rebuild complete: {len(indexed_paths)} chunks indexed.",
        }
    except Exception as exc:
        try:
            with _replay_period_index_lock:
                conn = _replay_period_index_connect()
                try:
                    conn.execute(
                        "DELETE FROM replay_chunks_rebuild WHERE base_path=? AND rebuild_id=?",
                        (base_key, rebuild_id),
                    )
                    _replay_period_index_set_meta(
                        conn,
                        base_key,
                        state="error",
                        updated_at=now_iso(),
                        last_error=str(exc),
                        rebuild_message=f"Replay index rebuild failed: {exc}",
                    )
                    conn.commit()
                finally:
                    conn.close()
        except Exception:
            pass
        return {
            "ok": False,
            "state": "error",
            "error": str(exc),
            "message": f"Replay index rebuild failed: {exc}",
            "base": str(base),
            "index": str(REPLAY_PERIOD_INDEX_DB),
        }
    finally:
        if owns_lock:
            _release_replay_period_index_rebuild_lock(lock_file)


def _replay_period_index_validate_now(base: Path) -> Dict[str, Any]:
    """Validate the lightweight period/chunk index independently of supplemental indexes."""
    base_key = _replay_period_index_base_key(base)
    files = all_chunk_files(base, force=True)
    fs_rows: Dict[str, Tuple[int, int]] = {}
    for path in files:
        try:
            stat = path.stat()
            fs_rows[_replay_period_index_relative_path(path, base)] = (
                int(stat.st_size), int(stat.st_mtime_ns)
            )
        except Exception:
            continue
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            db_rows = {
                str(row["relative_path"]): (
                    int(row["size_bytes"] or 0), int(row["mtime_ns"] or 0)
                )
                for row in conn.execute(
                    "SELECT relative_path,size_bytes,mtime_ns FROM replay_chunks WHERE base_path=?",
                    (base_key,),
                ).fetchall()
            }
            search_rows = {
                str(row["relative_path"]): int(row["mtime_ns"] or 0)
                for row in conn.execute(
                    "SELECT relative_path,mtime_ns FROM replay_search_chunks WHERE base_path=?",
                    (base_key,),
                ).fetchall()
            }
            checkpoint_count = int(conn.execute(
                "SELECT COUNT(*) FROM replay_state_checkpoints WHERE base_path=?",
                (base_key,),
            ).fetchone()[0] or 0)
            meta = _replay_period_index_get_meta(conn, base_key)
            schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
        finally:
            conn.close()
    fs_paths = set(fs_rows)
    db_paths = set(db_rows)
    missing = sorted(fs_paths - db_paths)
    extra = sorted(db_paths - fs_paths)
    metadata_mismatches = sum(
        1 for relative in fs_paths & db_paths if fs_rows[relative] != db_rows[relative]
    )
    search_paths = set(search_rows)
    search_missing = sorted(fs_paths - search_paths)
    search_extra = sorted(search_paths - fs_paths)
    search_mismatches = sum(1 for relative in fs_paths & search_paths if fs_rows[relative][1] != search_rows[relative])
    lock_state = replay_period_index_rebuild_lock_status()
    stored_state = str(meta.get("state", "missing") or "missing")
    period_valid = (
        not lock_state.get("in_progress")
        and stored_state in ("ready", "ready-with-warnings")
        and schema_version >= REPLAY_PERIOD_INDEX_SCHEMA_VERSION
        and not missing
        and not extra
        and metadata_mismatches == 0
    )
    search_ready = not search_missing and not search_extra and not search_mismatches and str(meta.get("search_index_state") or "") == "ready"
    state_checkpoints_ready = ((not fs_paths) or checkpoint_count > 0) and str(meta.get("state_checkpoints_state") or "") == "ready"
    return {
        "valid": period_valid,
        "ready": period_valid,
        "period_index_ready": period_valid,
        "file_count": len(fs_rows),
        "index_count": len(db_rows),
        "missing_count": len(missing),
        "extra_count": len(extra),
        "metadata_mismatch_count": metadata_mismatches,
        "search_missing_count": len(search_missing),
        "search_extra_count": len(search_extra),
        "search_mismatch_count": search_mismatches,
        "search_ready": search_ready,
        "state_checkpoint_count": checkpoint_count,
        "state_checkpoints_ready": state_checkpoints_ready,
        "missing_examples": missing[:10],
        "extra_examples": extra[:10],
        "state": "rebuilding" if lock_state.get("in_progress") else stored_state,
        "schema_version": schema_version,
        "checked_at": time.monotonic(),
    }


def start_replay_period_index_rebuild(
    base: Optional[Path] = None,
    requested_by: str = "manual",
) -> Dict[str, Any]:
    """Start one background rebuild or report that one is already active.

    The cross-process flock is acquired before a thread is created, so a second
    request is rejected immediately and is never queued behind the active job.
    """
    base = base or replay_dir()
    base.mkdir(parents=True, exist_ok=True)
    base_key = _replay_period_index_base_key(base)
    lock_file = _try_acquire_replay_period_index_rebuild_lock(base, requested_by)
    if lock_file is None:
        return {
            "ok": True,
            "started": False,
            "already_in_progress": True,
            "state": "rebuilding",
            "message": "Rebuild already in progress.",
            "index": replay_period_index_status(base),
        }

    def runner() -> None:
        result: Dict[str, Any] = {}
        try:
            result = rebuild_replay_period_index(
                base,
                requested_by=requested_by,
                _lock_file=lock_file,
            )
        finally:
            _release_replay_period_index_rebuild_lock(lock_file)
            with _replay_period_index_lock:
                current = _replay_period_index_threads.get(base_key)
                if current is threading.current_thread():
                    _replay_period_index_threads.pop(base_key, None)
        if result.get("ok"):
            _start_replay_post_index_maintenance(base)

    try:
        thread = threading.Thread(
            target=runner,
            name="tak-gateway-replay-index-rebuild",
            daemon=True,
        )
        with _replay_period_index_lock:
            _replay_period_index_threads[base_key] = thread
        thread.start()
    except Exception:
        _release_replay_period_index_rebuild_lock(lock_file)
        with _replay_period_index_lock:
            _replay_period_index_threads.pop(base_key, None)
        raise
    return {
        "ok": True,
        "started": True,
        "already_in_progress": False,
        "state": "rebuilding",
        "message": "Replay index rebuild started.",
        "index": replay_period_index_status(base),
    }


def _start_replay_period_index_rebuild(base: Path) -> Dict[str, Any]:
    return start_replay_period_index_rebuild(base, requested_by="automatic")


def ensure_replay_period_index(base: Optional[Path] = None, background: bool = True, force_validate: bool = False) -> Dict[str, Any]:
    """Validate the index cheaply and repair it outside request handling."""
    base = base or replay_dir()
    base.mkdir(parents=True, exist_ok=True)
    base_key = _replay_period_index_base_key(base)
    cached = _replay_period_index_validation.get(base_key)
    if not force_validate and cached and time.monotonic() - float(cached.get("checked_at") or 0) < 30.0:
        return dict(cached)
    try:
        state = _replay_period_index_validate_now(base)
    except Exception as exc:
        state = {"valid": False, "ready": False, "state": "error", "error": str(exc), "checked_at": time.monotonic()}
    _replay_period_index_validation[base_key] = dict(state)
    if not state.get("valid"):
        if background:
            _start_replay_period_index_rebuild(base)
        else:
            rebuilt = rebuild_replay_period_index(base)
            state = _replay_period_index_validate_now(base) if rebuilt.get("ok") else state
            _replay_period_index_validation[base_key] = dict(state)
    return dict(state)


def replay_period_index_record_event(path: Path, base: Path, recorded_at: str, source: str) -> None:
    """Incrementally keep the active chunk metadata current after one append."""
    item = chunk_file_window(path)
    if not item:
        return
    base_key = _replay_period_index_base_key(base)
    relative = _replay_period_index_relative_path(path, base)
    try:
        stat = path.stat()
        size_bytes, mtime_ns = int(stat.st_size), int(stat.st_mtime_ns)
    except Exception:
        size_bytes, mtime_ns = int(item.get("size_bytes") or 0), 0
    index_ready = False
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            meta = _replay_period_index_get_meta(conn, base_key)
            index_ready = meta.get("state") in ("ready", "ready-with-warnings")
            row = conn.execute(
                "SELECT event_count,sources_json,first_event_utc,last_event_utc,generation FROM replay_chunks WHERE base_path=? AND relative_path=?",
                (base_key, relative),
            ).fetchone()
            sources = set()
            event_count = 0
            first_event_utc = recorded_at
            last_event_utc = recorded_at
            generation = "live"
            if row:
                event_count = int(row["event_count"] or 0)
                try:
                    sources.update(json.loads(str(row["sources_json"] or "[]")))
                except Exception:
                    pass
                first_event_utc = str(row["first_event_utc"] or recorded_at)
                last_event_utc = max(str(row["last_event_utc"] or ""), recorded_at)
                generation = str(row["generation"] or "live")
            if source:
                sources.add(normalize_replay_source(source))
            indexed = {
                "base_path": base_key, "relative_path": relative,
                "start_utc": str(item.get("start_utc") or ""), "end_utc": str(item.get("end_utc") or ""),
                "size_bytes": size_bytes, "event_count": event_count + 1,
                "sources": sorted(sources), "first_event_utc": first_event_utc,
                "last_event_utc": last_event_utc, "mtime_ns": mtime_ns,
            }
            _replay_period_index_upsert(conn, indexed, generation)
            _replay_period_index_set_meta(conn, base_key, updated_at=now_iso())
            conn.commit()
        finally:
            conn.close()
    if index_ready:
        _replay_period_index_validation[base_key] = {
            "valid": True, "ready": True, "state": "ready",
            "checked_at": time.monotonic(),
        }
    else:
        _replay_period_index_validation.pop(base_key, None)
    invalidate_controller_recordings_cache()



def replay_period_index_record_empty_chunk(path: Path, base: Path) -> None:
    """Index an intentionally empty recorder-continuity chunk.

    i204 creates the current 15-minute chunk even when no source emits a new CoT
    event.  The empty gzip member is recorder infrastructure, not a fabricated
    TAK event.  Keeping it in the same durable chunk index makes quiet intervals
    explicit and prevents an active recording from silently developing holes.
    """
    indexed = _scan_replay_chunk_for_index(path, base)
    if not indexed:
        return
    base_key = _replay_period_index_base_key(base)
    index_ready = False
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            meta = _replay_period_index_get_meta(conn, base_key)
            index_ready = meta.get("state") in ("ready", "ready-with-warnings")
            _replay_period_index_upsert(conn, indexed, "continuity")
            _replay_period_index_set_meta(conn, base_key, updated_at=now_iso())
            conn.commit()
        finally:
            conn.close()
    if index_ready:
        _replay_period_index_validation[base_key] = {
            "valid": True, "ready": True, "state": "ready",
            "checked_at": time.monotonic(),
        }
    else:
        _replay_period_index_validation.pop(base_key, None)
    invalidate_controller_recordings_cache()


def ensure_recording_continuity_tick(now: Optional[dt.datetime] = None, base: Optional[Path] = None) -> Dict[str, Any]:
    """Guarantee the current recorder interval exists while recording is ON.

    This function intentionally creates only the *current* interval.  It never
    backfills an interval that was missed while the recorder/watchdog or server
    was actually down, so genuine outages remain visible as coverage gaps.
    """
    env = merged_env()
    now_utc = ensure_utc(now or utc_now())
    base = base or replay_dir(env)
    result: Dict[str, Any] = {
        "updated": now_utc.isoformat(),
        "recording_enabled": recording_enabled(env),
        "chunk_created": False,
        "chunk_exists": False,
        "playback_active": playback_active(),
        "error": "",
    }
    try:
        if not result["recording_enabled"]:
            result.update({"state": "idle", "message": "Replay recording is disabled."})
            write_json(REPLAY_RECORDER_HEALTH, result)
            return result

        session = current_recording_session(create_if_missing=True)
        result["session_id"] = str(session.get("id") or "")
        result["session_name"] = str(session.get("name") or "")
        path = chunk_path(base, now_utc)
        item = chunk_file_window(path) if path.exists() else None
        created = False
        base.mkdir(parents=True, exist_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock:
            if not path.exists():
                # A valid empty gzip member is enough to make a quiet interval a
                # durable part of the recording without inventing a CoT object.
                with gzip.open(path, "wb"):
                    pass
                created = True
        if created:
            replay_period_index_record_empty_chunk(path, base)
            item = chunk_file_window(path)
            try:
                replay_state_maybe_checkpoint_async(base, now_utc.isoformat())
            except Exception:
                pass
        elif item is None:
            item = chunk_file_window(path)

        cleanup_storage(env)
        result.update({
            "state": "recording",
            "message": "Replay recorder continuity healthy.",
            "chunk_created": created,
            "chunk_exists": path.is_file(),
            "chunk_path": str(path),
            "interval_start_utc": str((item or {}).get("start_utc") or ""),
            "interval_end_utc": str((item or {}).get("end_utc") or ""),
        })
        write_json(REPLAY_RECORDER_HEALTH, result)
        return result
    except Exception as exc:
        result.update({"state": "error", "error": str(exc), "message": "Replay recorder continuity check failed."})
        try:
            write_json(REPLAY_RECORDER_HEALTH, result)
        except Exception:
            pass
        return result


def replay_period_index_remove_paths(paths: Iterable[Path], base: Optional[Path] = None) -> None:
    base = base or replay_dir()
    base_key = _replay_period_index_base_key(base)
    relative = [_replay_period_index_relative_path(Path(path), base) for path in paths]
    if not relative:
        return
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            conn.executemany(
                "DELETE FROM replay_chunks WHERE base_path=? AND relative_path=?",
                [(base_key, rel) for rel in relative],
            )
            conn.executemany("DELETE FROM replay_search_aliases WHERE base_path=? AND relative_path=?", [(base_key, rel) for rel in relative])
            conn.executemany("DELETE FROM replay_search_chunks WHERE base_path=? AND relative_path=?", [(base_key, rel) for rel in relative])
            # i198: retained checkpoints are keyed to durable recording lineage.
            # Chunk retention must not erase the surviving checkpoint set.
            _replay_period_index_set_meta(conn, base_key, updated_at=now_iso())
            conn.commit()
        finally:
            conn.close()
    _replay_period_index_validation.pop(base_key, None)
    invalidate_chunk_index(base)
    invalidate_controller_recordings_cache()
    try:
        _replay_state_prune_checkpoints(base)
    except Exception:
        # Retention remains authoritative even if best-effort checkpoint pruning
        # cannot complete. Existing retained checkpoints are never cleared here.
        pass


def replay_period_index_touch(base: Optional[Path] = None, metadata_reason: str = "metadata-update") -> None:
    """Record rename/merge metadata changes alongside the persistent index."""
    base = base or replay_dir()
    base_key = _replay_period_index_base_key(base)
    try:
        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                _replay_period_index_set_meta(
                    conn, base_key, updated_at=now_iso(), metadata_updated_at=now_iso(),
                    metadata_reason=str(metadata_reason or "metadata-update"),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        # The period metadata itself remains authoritative; startup repair will
        # recreate index metadata if this best-effort touch cannot be written.
        pass


def replay_period_index_clear(base: Optional[Path] = None) -> None:
    base = base or replay_dir()
    base_key = _replay_period_index_base_key(base)
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            conn.execute("DELETE FROM replay_chunks WHERE base_path=?", (base_key,))
            conn.execute("DELETE FROM replay_search_aliases WHERE base_path=?", (base_key,))
            conn.execute("DELETE FROM replay_search_chunks WHERE base_path=?", (base_key,))
            conn.execute("DELETE FROM replay_state_checkpoints WHERE base_path=?", (base_key,))
            conn.execute("DELETE FROM replay_state_checkpoints_staging WHERE base_path=?", (base_key,))
            _replay_period_index_set_meta(conn, base_key, state="ready", updated_at=now_iso(), last_error="", chunk_count="0")
            conn.commit()
        finally:
            conn.close()
    _replay_period_index_validation.pop(base_key, None)
    invalidate_chunk_index(base)
    invalidate_controller_recordings_cache()


def _replay_period_index_windows(base: Path) -> List[Dict[str, Any]]:
    base_key = _replay_period_index_base_key(base)
    with _replay_period_index_lock:
        conn = _replay_period_index_connect()
        try:
            rows = conn.execute(
                """
                SELECT relative_path,start_utc,end_utc,size_bytes,event_count,sources_json,
                       first_event_utc,last_event_utc,mtime_ns
                FROM replay_chunks WHERE base_path=? ORDER BY start_utc,relative_path
                """,
                (base_key,),
            ).fetchall()
        finally:
            conn.close()
    out: List[Dict[str, Any]] = []
    for row in rows:
        try:
            start = ensure_utc(dt.datetime.fromisoformat(str(row["start_utc"]).replace("Z", "+00:00")))
            end = ensure_utc(dt.datetime.fromisoformat(str(row["end_utc"]).replace("Z", "+00:00")))
            sources = json.loads(str(row["sources_json"] or "[]"))
        except Exception:
            continue
        size = int(row["size_bytes"] or 0)
        out.append({
            "start": fmt_server_local(start), "end": fmt_server_local(end),
            "start_utc": start.isoformat(), "end_utc": end.isoformat(),
            "size_bytes": size, "size_display": fmt_bytes(size),
            "path": str(base / str(row["relative_path"])),
            "event_count": int(row["event_count"] or 0),
            "sources": sorted(set(str(x) for x in sources if str(x))),
            "first_event_utc": str(row["first_event_utc"] or ""),
            "last_event_utc": str(row["last_event_utc"] or ""),
            "mtime_ns": int(row["mtime_ns"] or 0),
        })
    return out


def replay_windows(base: Optional[Path] = None) -> List[Dict[str, Any]]:
    base = base or replay_dir()
    # Request handling reads only persistent index metadata. Full filesystem
    # reconciliation belongs to startup/upgrade maintenance, never /periods.
    state = replay_period_index_status(base)
    if state.get("ready"):
        return _replay_period_index_windows(base)
    _start_replay_period_index_rebuild(base)
    # During an automatic repair, keep the period list available from filenames
    # without reopening compressed chunks in the request path.
    out: List[Dict[str, Any]] = []
    for p in all_chunk_files(base):
        item = chunk_file_window(p)
        if item:
            item.update({"event_count": 0, "sources": [], "first_event_utc": "", "last_event_utc": ""})
            out.append(item)
    return out


def replay_periods(base: Optional[Path] = None, apply_metadata: bool = True) -> List[Dict[str, Any]]:
    """Return user-facing Replay recordings from durable chunks and sessions.

    i205 keeps quiet/source-outage intervals continuous because the recorder
    watchdog writes an explicit empty chunk for them.  A genuinely missing
    recorder interval is therefore authoritative evidence of a recording gap
    and splits Playback into a new entry even if the recording-session flag was
    never manually toggled.  A real stop/start also remains a hard split.
    """
    try:
        gap_tolerance = int(str(merged_env().get("TAKGW_REPLAY_PERIOD_GAP_TOLERANCE_SECONDS", "120")).strip() or "120")
    except Exception:
        gap_tolerance = 120
    gap_tolerance = max(1, min(3600, gap_tolerance))
    windows = replay_windows(base)

    sessions: List[Dict[str, Any]] = []
    for raw in recording_sessions():
        if not isinstance(raw, dict) or not raw.get("id"):
            continue
        try:
            ss = ensure_utc(dt.datetime.fromisoformat(str(raw.get("start_utc", "")).replace("Z", "+00:00")))
            end_text = str(raw.get("end_utc") or "")
            se = utc_now() if raw.get("active") or not end_text else ensure_utc(dt.datetime.fromisoformat(end_text.replace("Z", "+00:00")))
            if se <= ss:
                continue
        except Exception:
            continue
        sessions.append({**raw, "_start": ss, "_end": se})

    def session_for_window(start: dt.datetime, end: dt.datetime) -> Dict[str, Any]:
        best: Tuple[float, Dict[str, Any]] = (0.0, {})
        for session in sessions:
            overlap = max(0.0, (min(end, session["_end"]) - max(start, session["_start"])).total_seconds())
            if overlap > best[0]:
                best = (overlap, session)
        return best[1] if best[0] > 0 else {}

    periods: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for item in windows:
        try:
            start = ensure_utc(dt.datetime.fromisoformat(str(item.get("start_utc", "")).replace("Z", "+00:00")))
            end = ensure_utc(dt.datetime.fromisoformat(str(item.get("end_utc", "")).replace("Z", "+00:00")))
        except Exception:
            continue
        size = int(item.get("size_bytes") or 0)
        path = str(item.get("path") or "")
        session = session_for_window(start, end)
        session_id = str(session.get("id") or "")
        legacy_session_name = normalize_recording_name(session.get("name"), session.get("_start") or start) if session else ""
        seed = {
            "start_dt": start, "end_dt": end, "size_bytes": size,
            "chunk_count": 1, "paths": [path] if path else [], "gaps": [],
            "sources": set(item.get("sources") or []),
            "event_count": int(item.get("event_count") or 0),
            "session_id": session_id,
            "session_name": legacy_session_name,
            "session_active": bool(session.get("active")) if session else False,
            "segment_anchor_utc": start.isoformat(),
        }
        if current is None:
            seed["session_name"] = _replay_i206_entry_name(session_id, start, legacy_session_name)
            current = seed
            continue
        prev_end = current.get("end_dt")
        current_session_id = str(current.get("session_id") or "")
        same_session = bool(session_id and current_session_id and session_id == current_session_id)
        contiguous = bool(
            isinstance(prev_end, dt.datetime)
            and start <= prev_end + dt.timedelta(seconds=gap_tolerance)
        )
        legacy_contiguous = bool(not session_id and not current_session_id and contiguous)
        if (same_session and contiguous) or legacy_contiguous:
            if not isinstance(prev_end, dt.datetime) or end > prev_end:
                current["end_dt"] = end
            current["size_bytes"] = int(current.get("size_bytes") or 0) + size
            current["chunk_count"] = int(current.get("chunk_count") or 0) + 1
            current.setdefault("sources", set()).update(item.get("sources") or [])
            current["event_count"] = int(current.get("event_count") or 0) + int(item.get("event_count") or 0)
            current["session_active"] = bool(current.get("session_active") or (session.get("active") if session else False))
            if path:
                current.setdefault("paths", []).append(path)
        else:
            # A missing recorder interval is a genuine recording gap. Quiet
            # sources do not reach this branch because i204+ creates an explicit
            # empty continuity chunk for every healthy interval. i206 assigns
            # this genuinely new Playback entry its own creation-time name.
            periods.append(format_period_dict(current))
            seed["session_name"] = _replay_i206_entry_name(session_id, start, legacy_session_name)
            current = seed
    if current is not None:
        periods.append(format_period_dict(current))
    if not apply_metadata:
        return periods

    meta = period_metadata()
    for rename in meta.get("renames", []):
        if not isinstance(rename, dict):
            continue
        for period in periods:
            try:
                ps = ensure_utc(dt.datetime.fromisoformat(str(period.get("start_utc", "")).replace("Z", "+00:00")))
                pe = ensure_utc(dt.datetime.fromisoformat(str(period.get("end_utc", "")).replace("Z", "+00:00")))
            except Exception:
                continue
            if _same_period(rename, ps, pe):
                period["name"] = normalize_recording_name(rename.get("name"), ps)
    for merge in meta.get("merges", []):
        if not isinstance(merge, dict):
            continue
        try:
            ms = ensure_utc(dt.datetime.fromisoformat(str(merge.get("start_utc", "")).replace("Z", "+00:00")))
            me = ensure_utc(dt.datetime.fromisoformat(str(merge.get("end_utc", "")).replace("Z", "+00:00")))
        except Exception:
            continue
        covered = [p for p in periods if ensure_utc(dt.datetime.fromisoformat(str(p.get("start_utc", "")).replace("Z", "+00:00"))) >= ms - dt.timedelta(seconds=2) and ensure_utc(dt.datetime.fromisoformat(str(p.get("end_utc", "")).replace("Z", "+00:00"))) <= me + dt.timedelta(seconds=2)]
        if len(covered) < 2:
            continue
        first_index = periods.index(covered[0])
        merged = {
            "start": fmt_server_local(ms), "end": fmt_server_local(me),
            "start_utc": ms.isoformat(), "end_utc": me.isoformat(),
            "duration_seconds": max(0, int((me-ms).total_seconds())),
            "duration_display": format_duration(max(0, int((me-ms).total_seconds()))),
            "size_bytes": sum(int(p.get("size_bytes") or 0) for p in covered),
            "size_display": fmt_bytes(sum(int(p.get("size_bytes") or 0) for p in covered)),
            "chunk_count": sum(int(p.get("chunk_count") or 0) for p in covered),
            "paths": [q for p in covered for q in list(p.get("paths") or [])],
            "sources": sorted({src for p in covered for src in list(p.get("sources") or [])}),
            "event_count": sum(int(p.get("event_count") or 0) for p in covered),
            "name": normalize_recording_name(merge.get("name"), ms),
            "has_gaps": bool(int(merge.get("gap_seconds") or 0)),
            "gaps": [{"duration_seconds": int(merge.get("gap_seconds") or 0), "reason": "user_merged_adjacent_recordings"}] if int(merge.get("gap_seconds") or 0) else [],
            "session_id": "",
            "session_active": False,
        }
        periods = [p for p in periods if p not in covered]
        periods.insert(first_index, merged)
    return periods

# i213: The Playback card presents chunk-safe, up-to-24-hour slices. The
# canonical recording periods / IDs are intentionally unchanged for Replay API
# clients, state checkpoints, period search and existing recording management.
def replay_daily_periods(base: Optional[Path] = None,
                         periods: Optional[List[Dict[str, Any]]] = None,
                         windows: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Split only the UI view; never split a recorded compressed chunk.

    A boundary that falls inside a compressed chunk moves to that chunk's
    boundary. This keeps each entry's set of files disjoint, so deleting one
    displayed day cannot delete any data used by another day.
    """
    base = base or replay_dir()
    periods = replay_periods(base) if periods is None else periods
    windows = replay_windows(base) if windows is None else windows
    by_path = {str(w.get("path")): w for w in windows if w.get("path")}
    meta = period_metadata()
    overrides = {}
    for item in meta.get("daily_names", []):
        if isinstance(item, dict):
            overrides[(str(item.get("start_utc") or ""), str(item.get("end_utc") or ""))] = str(item.get("name") or "")

    def parse(value):
        try:
            return ensure_utc(dt.datetime.fromisoformat(str(value or "").replace("Z", "+00:00")))
        except (ValueError, TypeError):
            return None

    def display(value):
        try:
            return dt.datetime.strptime(fmt_server_local(value), "%Y-%m-%d %H:%M").strftime("%b %d %Y %H:%M")
        except (ValueError, TypeError):
            return str(fmt_server_local(value))

    output = []
    for parent in periods:
        parent_start = parse(parent.get("start_utc"))
        parent_end = parse(parent.get("end_utc"))
        if parent_start is None or parent_end is None or parent_end <= parent_start:
            continue
        chunks = []
        for raw_path in parent.get("paths") or []:
            w = by_path.get(str(raw_path))
            if not w:
                continue
            a, b = parse(w.get("start_utc")), parse(w.get("end_utc"))
            if a is None or b is None or b <= a:
                continue
            chunks.append((a, b, w))
        chunks.sort(key=lambda x: (x[0], x[1], str(x[2].get("path"))))
        if not chunks:
            # Conservative read-only fallback during period-index rebuilding.
            # Do not expose an unsafe partial-window Delete operation.
            row = dict(parent)
            row.update({"parent_start_utc": parent.get("start_utc"),
                        "parent_end_utc": parent.get("end_utc"),
                        "daily_chunk_safe": False,
                        "display_start": display(parent_start), "display_end": display(parent_end)})
            output.append(row)
            continue

        def emit(parts):
            if not parts:
                return
            a, b = parts[0][0], max(x[1] for x in parts)
            size = sum(int(x[2].get("size_bytes") or 0) for x in parts)
            old_name = str(parent.get("name") or "")
            # Auto-generated recording names are formatted consistently with
            # the new date preference; user-supplied names remain unchanged.
            name = display(a) if not old_name or re.fullmatch(r"\d{2}-\d{2}-\d{4} \d{2}:\d{2}", old_name) else old_name
            key = (a.isoformat(), b.isoformat())
            if overrides.get(key):
                name = overrides[key]
            row = dict(parent)
            row.update({
                "start": fmt_server_local(a), "end": fmt_server_local(b),
                "start_utc": a.isoformat(), "end_utc": b.isoformat(),
                "display_start": display(a), "display_end": display(b),
                "name": name, "size_bytes": size, "size_display": fmt_bytes(size),
                "duration_seconds": max(0, int((b-a).total_seconds())),
                "duration_display": format_duration(max(0, int((b-a).total_seconds()))),
                "chunk_count": len(parts),
                "paths": [str(x[2].get("path")) for x in parts],
                "event_count": sum(int(x[2].get("event_count") or 0) for x in parts),
                "sources": sorted(set(str(src) for x in parts for src in x[2].get("sources") or [])),
                "parent_start_utc": parent.get("start_utc"),
                "parent_end_utc": parent.get("end_utc"),
                "daily_chunk_safe": all((x[1]-x[0]) <= dt.timedelta(days=1) for x in parts),
            })
            output.append(row)

        parts = []
        anchor_time = chunks[0][0]
        cutoff = anchor_time + dt.timedelta(days=1)
        last_end = None
        for a, b, w in chunks:
            # Actual recorder gaps must remain visible, including merged
            # recordings with intentional gaps, not only cross-period gaps.
            if parts and ((b > cutoff) or (last_end is not None and a > last_end + dt.timedelta(seconds=120))):
                emit(parts)
                parts = []
                anchor_time = a
                cutoff = anchor_time + dt.timedelta(days=1)
                last_end = None
            parts.append((a, b, w))
            last_end = max(last_end, b) if last_end else b
        emit(parts)
    return output


def rename_replay_daily_period(start: dt.datetime, end: dt.datetime, name: Any,
                               base: Optional[Path] = None) -> Dict[str, Any]:
    """Rename a displayed day, retaining canonical period names and IDs."""
    base = base or replay_dir()
    a, b = ensure_utc(start), ensure_utc(end)
    if b <= a:
        raise ValueError("Choose a valid daily recording.")
    if next((p for p in replay_periods(base) if _same_period(p, a, b)), None):
        # Full-length daily entries retain historical rename semantics.
        return rename_replay_period(a, b, name)
    if not any(_same_period(p, a, b) and p.get("daily_chunk_safe") for p in replay_daily_periods(base)):
        raise ValueError("This daily entry changed. Refresh and try again.")
    chosen = normalize_recording_name(name, a)
    with _write_lock:
        data = period_metadata()
        entries = [x for x in data.get("daily_names", []) if isinstance(x, dict) and not _same_period(x, a, b)]
        entries.append({"start_utc": a.isoformat(), "end_utc": b.isoformat(), "name": chosen})
        data["daily_names"] = entries[-2000:]
        write_json(REPLAY_PERIOD_METADATA, data)
    replay_period_index_touch(base, metadata_reason="daily-rename")
    return {"ok": True, "name": chosen, "start_utc": a.isoformat(), "end_utc": b.isoformat()}


def delete_replay_daily_periods(ranges: Iterable[Tuple[dt.datetime, dt.datetime]],
                                base: Optional[Path] = None) -> Dict[str, Any]:
    """Delete only chunks exclusively assigned to the selected daily rows."""
    base = base or replay_dir()
    requested = []
    for start, end in ranges:
        a, b = ensure_utc(start), ensure_utc(end)
        if b <= a:
            raise ValueError("Choose a valid daily replay entry.")
        if not any(abs((a-x).total_seconds()) <= 2 and abs((b-y).total_seconds()) <= 2 for x, y in requested):
            requested.append((a, b))
    if not requested:
        raise ValueError("Choose a daily replay entry to delete.")
    parents = replay_periods(base)
    dayrows = replay_daily_periods(base, parents)
    selected = []
    for a, b in requested:
        row = next((p for p in dayrows if _same_period(p, a, b)), None)
        if row is None or not row.get("daily_chunk_safe"):
            raise ValueError("Replay data changed or its index is incomplete. Refresh and try again; no data was deleted.")
        if row.get("session_active") and b >= utc_now() - dt.timedelta(minutes=2):
            raise ValueError("Stop recording before deleting the active recording's newest day.")
        if row not in selected:
            selected.append(row)
    to_delete = {str(p) for row in selected for p in row.get("paths") or []}
    retained = {str(p) for row in dayrows if row not in selected for p in row.get("paths") or []}
    if not to_delete or to_delete & retained:
        raise ValueError("The selected day shares chunks with another entry. No data was deleted.")
    # Only prune canonical period identity and rename/merge metadata when every
    # day belonging to that original recording has been selected.
    full_parents = [p for p in parents if set(str(x) for x in p.get("paths") or []) <= to_delete]
    if full_parents:
        try:
            _replay_period_identity_reconcile(base, parents)
        except Exception:
            pass

    removed_paths = []
    removed_bytes = 0
    for name in sorted(to_delete):
        p = Path(name)
        if not p.is_file():
            continue
        try:
            sz = p.stat().st_size
            p.unlink()
            removed_paths.append(p)
            removed_bytes += sz
        except OSError:
            continue
    if full_parents:
        _replay_cleanup_deleted_period_metadata(full_parents, base)
    with _write_lock:
        data = period_metadata()
        data["daily_names"] = [item for item in data.get("daily_names", [])
                               if isinstance(item, dict) and not any(_same_period(item, a, b) for a, b in requested)]
        write_json(REPLAY_PERIOD_METADATA, data)
    if removed_paths:
        replay_period_index_remove_paths(removed_paths, base)
    invalidate_chunk_index(base)
    invalidate_controller_recordings_cache()
    write_status({"last_period_delete": now_iso(), "period_entries_removed": len(selected),
                  "period_chunks_removed": len(removed_paths), "period_bytes_removed": removed_bytes})
    return {"ok": True, "entries_removed": len(selected), "chunks_removed": len(removed_paths),
            "bytes_removed": removed_bytes, "bytes_removed_display": fmt_bytes(removed_bytes)}


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    parts: List[str] = []
    if days:
        parts.append(f"{days} day" + ("s" if days != 1 else ""))
    if hours:
        parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))
    if minutes or not parts:
        parts.append(f"{minutes} minute" + ("s" if minutes != 1 else ""))
    return " ".join(parts[:2])


def format_period_dict(raw: Dict[str, Any]) -> Dict[str, Any]:
    start = ensure_utc(raw.get("start_dt"))
    end = ensure_utc(raw.get("end_dt"))
    duration_seconds = max(0, int((end - start).total_seconds()))
    size = int(raw.get("size_bytes") or 0)
    return {
        "start": fmt_server_local(start),
        "end": fmt_server_local(end),
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "duration_seconds": duration_seconds,
        "duration_display": format_duration(duration_seconds),
        "size_bytes": size,
        "size_display": fmt_bytes(size),
        "chunk_count": int(raw.get("chunk_count") or 0),
        "paths": list(raw.get("paths") or []),
        "sources": sorted(set(raw.get("sources") or [])),
        "event_count": int(raw.get("event_count") or 0),
        "name": str(raw.get("session_name") or "") or recording_name_for_period(start, end),
        "session_id": str(raw.get("session_id") or ""),
        "session_active": bool(raw.get("session_active")),
        "segment_anchor_utc": str(raw.get("segment_anchor_utc") or start.isoformat()),
        "has_gaps": bool(raw.get("gaps")),
        "gaps": list(raw.get("gaps") or []),
    }


def _replay_cleanup_deleted_period_metadata(selected: List[Dict[str, Any]], base: Path) -> None:
    """Remove period-local UI metadata and durable identities for deleted entries."""
    if not selected:
        return
    bounds: List[Tuple[dt.datetime, dt.datetime]] = []
    stable_ids: set[str] = set()
    aliases: set[str] = set()
    anchors: set[str] = set()
    for period in selected:
        try:
            ps = ensure_utc(dt.datetime.fromisoformat(str(period.get("start_utc") or "").replace("Z", "+00:00")))
            pe = ensure_utc(dt.datetime.fromisoformat(str(period.get("end_utc") or "").replace("Z", "+00:00")))
        except Exception:
            continue
        bounds.append((ps, pe))
        anchor = str(period.get("segment_anchor_utc") or period.get("start_utc") or "")
        if anchor:
            anchors.add(api_iso(anchor))
        try:
            sid = _replay_period_stable_id_readonly(period, base)
        except Exception:
            sid = ""
        if sid:
            stable_ids.add(sid)
            try:
                aliases.update(_replay_period_identity_aliases(sid, base))
            except Exception:
                pass

    def overlaps(item: Dict[str, Any]) -> bool:
        try:
            a = ensure_utc(dt.datetime.fromisoformat(str(item.get("start_utc") or "").replace("Z", "+00:00")))
            b = ensure_utc(dt.datetime.fromisoformat(str(item.get("end_utc") or "").replace("Z", "+00:00")))
        except Exception:
            return False
        return any(a < pe and b > ps for ps, pe in bounds)

    with _write_lock:
        data = period_metadata()
        data["renames"] = [x for x in data.get("renames", []) if not (isinstance(x, dict) and overlaps(x))]
        data["merges"] = [x for x in data.get("merges", []) if not (isinstance(x, dict) and overlaps(x))]
        kept_entry_names = []
        for item in data.get("entry_names", []):
            if not isinstance(item, dict):
                continue
            anchor = api_iso(item.get("segment_anchor_utc"))
            if anchor and anchor in anchors:
                continue
            kept_entry_names.append(item)
        data["entry_names"] = kept_entry_names[-2000:]
        write_json(REPLAY_PERIOD_METADATA, data)

    if stable_ids or aliases:
        base_key = _replay_period_index_base_key(base)
        ids = sorted(stable_ids | aliases)
        with _replay_period_index_lock:
            conn = _replay_period_index_connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                placeholders = ",".join("?" for _ in ids)
                if ids:
                    conn.execute(
                        f"DELETE FROM replay_state_checkpoints WHERE base_path=? AND period_id IN ({placeholders})",
                        [base_key, *ids],
                    )
                    conn.execute(
                        f"DELETE FROM replay_state_checkpoints_staging WHERE base_path=? AND period_id IN ({placeholders})",
                        [base_key, *ids],
                    )
                for sid in stable_ids:
                    conn.execute("DELETE FROM replay_period_identity_aliases WHERE base_path=? AND stable_id=?", (base_key, sid))
                    conn.execute("DELETE FROM replay_period_identities WHERE base_path=? AND stable_id=?", (base_key, sid))
                conn.commit()
            finally:
                conn.close()
    replay_period_index_touch(base, metadata_reason="period-delete")


def delete_replay_periods(ranges: Iterable[Tuple[dt.datetime, dt.datetime]], base: Optional[Path] = None) -> Dict[str, Any]:
    """Delete one or more exact logical Replay entries in a single operation.

    The currently-rendered logical periods are authoritative. A requested range
    must still resolve to an exact period (within the existing two-second UI
    tolerance) so deleting one selected row can never spill into an unselected
    adjacent entry merely because both belong to the same recording session.
    """
    base = base or replay_dir()
    requested: List[Tuple[dt.datetime, dt.datetime]] = []
    for start, end in ranges:
        ps, pe = ensure_utc(start), ensure_utc(end)
        if pe <= ps:
            raise ValueError("Choose a valid replay period to delete.")
        if not any(abs((ps-a).total_seconds()) <= 2 and abs((pe-b).total_seconds()) <= 2 for a, b in requested):
            requested.append((ps, pe))
    if not requested:
        raise ValueError("Select at least one replay period to delete.")

    current_periods = replay_periods(base)
    selected: List[Dict[str, Any]] = []
    for ps, pe in requested:
        match = next((p for p in current_periods if _same_period(p, ps, pe)), None)
        if match is None:
            raise ValueError("A selected Replay entry changed before deletion. Refresh the list and try again.")
        if match not in selected:
            selected.append(match)

    # Reconcile identities before the files disappear so checkpoint ownership can
    # be removed precisely for the selected entries.
    try:
        _replay_period_identity_reconcile(base, current_periods)
    except Exception:
        pass

    paths: List[Path] = []
    seen_paths: set[str] = set()
    for period in selected:
        for raw_path in period.get("paths") or []:
            path = Path(str(raw_path or ""))
            if not path:
                continue
            key = str(path)
            if key in seen_paths:
                continue
            seen_paths.add(key)
            paths.append(path)

    removed = 0
    bytes_removed = 0
    removed_paths: List[Path] = []
    for path in paths:
        try:
            if path.is_file():
                try:
                    bytes_removed += path.stat().st_size
                except Exception:
                    pass
                path.unlink()
                removed_paths.append(path)
                removed += 1
        except Exception:
            continue

    try:
        for d in sorted([x for x in base.glob("*") if x.is_dir()]):
            try:
                next(d.iterdir())
            except StopIteration:
                d.rmdir()
            except Exception:
                pass
    except Exception:
        pass

    _replay_cleanup_deleted_period_metadata(selected, base)
    if removed_paths:
        replay_period_index_remove_paths(removed_paths, base)
    invalidate_chunk_index(base)
    invalidate_controller_recordings_cache()
    write_status({
        "last_period_delete": now_iso(),
        "period_entries_removed": len(selected),
        "period_chunks_removed": removed,
        "period_bytes_removed": bytes_removed,
    })
    return {
        "ok": True,
        "entries_removed": len(selected),
        "chunks_removed": removed,
        "bytes_removed": bytes_removed,
        "bytes_removed_display": fmt_bytes(bytes_removed),
    }


def delete_replay_period(start: dt.datetime, end: dt.datetime, base: Optional[Path] = None) -> Dict[str, Any]:
    """Backward-compatible single-entry delete wrapper."""
    return delete_replay_periods([(start, end)], base)


def parse_time_input(value: str) -> Optional[dt.datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    # The setup web UI sends datetime-local values. Treat timezone-less input as
    # local to the TAK Gateway server, then convert to UTC for replay lookup.
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            local_dt = dt.datetime.strptime(text, fmt).replace(tzinfo=server_local_tz())
            return local_dt.astimezone(dt.timezone.utc)
        except Exception:
            pass
    try:
        d = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=server_local_tz())
        return d.astimezone(dt.timezone.utc)
    except Exception:
        return None


def iter_records(start: dt.datetime, end: dt.datetime, base: Optional[Path] = None) -> Iterable[Dict[str, Any]]:
    base = base or replay_dir()
    for path in all_chunk_files(base):
        try:
            # Fast skip by chunk start/end.
            day = path.parent.name
            hm = path.stem.split(".")[0]
            chunk_start = dt.datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H%M").replace(tzinfo=dt.timezone.utc)
            chunk_end = chunk_start + dt.timedelta(minutes=15)
            if chunk_end < start or chunk_start > end:
                continue
            with gzip.open(path, "rt", encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                        ts = dt.datetime.fromisoformat(str(rec.get("recorded_at", "")).replace("Z", "+00:00"))
                        if start <= ts <= end:
                            rec["_ts"] = ts
                            yield rec
                    except Exception:
                        continue
        except Exception:
            continue


def xml_attr(value: Any) -> str:
    s = str(value or "")
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def xml_text(value: Any) -> str:
    s = str(value or "")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def replay_modify_cot(cot: str, rec: Dict[str, Any]) -> str:
    root = event_root(cot)
    if root is None:
        return cot
    original_uid = event_uid(root)
    source = str(rec.get("source") or "gateway")
    new_uid = f"TAKGW-REPLAY-{source.upper()}-{original_uid}"
    root.set("uid", new_uid[:190])
    detail = None
    for child in list(root):
        if child.tag.split("}")[-1] == "detail":
            detail = child
            break
    if detail is None:
        detail = ET.SubElement(root, "detail")
    ET.SubElement(detail, REPLAY_DETAIL_TAG, {
        "source": source,
        "original_uid": original_uid,
        "original_time": str(rec.get("recorded_at") or ""),
        "mode": "exclusive-playback",
    })
    remarks = None
    for child in detail.iter():
        if child.tag.split("}")[-1] == "remarks":
            remarks = child
            break
    prefix = f"Replay: TAK Gateway\nOriginal time: {rec.get('recorded_at','')}\nSource: {source}\n"
    if remarks is not None:
        remarks.text = prefix + (remarks.text or "")
    else:
        remarks = ET.SubElement(detail, "remarks")
        remarks.text = prefix.strip()
    return ET.tostring(root, encoding="unicode")


def build_delete_cot(uid: str, source: str = "gateway") -> str:
    t = utc_now()
    now = t.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    stale = (t - dt.timedelta(seconds=5)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="t-x-d-d" how="m-g" time="{now}" start="{now}" stale="{stale}">'
        f'<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/>'
        f'<detail><{REPLAY_DETAIL_TAG} action="clear-live" source="{xml_attr(source)}"/>'
        f'<remarks>{xml_text("TAK Gateway Replay Mode clearing live marker during exclusive playback")}</remarks>'
        f'</detail></event>'
    )


def send_to_direct_feed(cot: str, host: str = DEFAULT_DIRECT_INGEST_HOST, port: int = DEFAULT_DIRECT_INGEST_PORT, timeout: float = 2.0) -> Tuple[bool, str]:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as s:
            data = cot.encode("utf-8")
            if not data.endswith(b"\n"):
                data += b"\n"
            s.sendall(data)
        return True, "sent"
    except Exception as exc:
        return False, str(exc)


def send_many_to_direct_feed(cots: Iterable[str], host: str = DEFAULT_DIRECT_INGEST_HOST, port: int = DEFAULT_DIRECT_INGEST_PORT, timeout: float = 2.0) -> Tuple[int, str]:
    """Send a marker-cleanup batch over one Direct Feed TCP connection."""
    payloads: List[bytes] = []
    for cot in cots:
        data = str(cot or "").encode("utf-8")
        if not data:
            continue
        if not data.endswith(b"\n"):
            data += b"\n"
        payloads.append(data)
    if not payloads:
        return 0, "no markers"
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as sock:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                pass
            sock.sendall(b"".join(payloads))
        return len(payloads), "sent"
    except Exception as exc:
        return 0, str(exc)


def clear_live_markers(host: str, port: int) -> int:
    deletes: List[str] = []
    for uid, meta in read_live_uids().items():
        if not uid or str(uid).startswith("TAKGW-REPLAY"):
            continue
        deletes.append(build_delete_cot(uid, str(meta.get("source") or "gateway")))
    count, _message = send_many_to_direct_feed(deletes, host, port)
    return count


def clear_replay_markers(host: str, port: int) -> int:
    # Send deletes for replay versions of known live UIDs. This catches the common
    # one-to-one replay UID prefix pattern without requiring a playback session DB.
    deletes: List[str] = []
    for uid, meta in read_live_uids().items():
        src = str(meta.get("source") or "gateway").upper()
        replay_uid = f"TAKGW-REPLAY-{src}-{uid}"[:190]
        deletes.append(build_delete_cot(replay_uid, "replay"))
    count, _message = send_many_to_direct_feed(deletes, host, port)
    return count



def speed_multiplier(speed: Any) -> float:
    """Return a safe replay speed multiplier from preset or custom speed text."""
    text = str(speed or "2x").strip().lower()
    if text in ("real", "real time", "realtime"):
        return 1.0
    if text.endswith("x"):
        text = text[:-1].strip()
    try:
        value = float(text)
    except Exception:
        value = 2.0
    return float(max(0.25, min(120.0, value)))


def format_hms(seconds: Any) -> str:
    try:
        total = max(0, int(float(seconds)))
    except Exception:
        total = 0
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def progress_state_fields(start: dt.datetime, end: dt.datetime, current: dt.datetime, speed: str, messages_sent: int = 0, paused: bool = False) -> Dict[str, Any]:
    start = ensure_utc(start)
    end = ensure_utc(end)
    current = ensure_utc(current)
    total_seconds = max(0, int((end - start).total_seconds()))
    elapsed_seconds = max(0, min(total_seconds, int((current - start).total_seconds())))
    percent = 100.0 if total_seconds <= 0 else max(0.0, min(100.0, elapsed_seconds * 100.0 / total_seconds))
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "current": current.isoformat(),
        "speed": str(speed or "2x"),
        "paused": bool(paused),
        "total_seconds": total_seconds,
        "elapsed_seconds": elapsed_seconds,
        "current_display": format_hms(elapsed_seconds),
        "total_display": format_hms(total_seconds),
        "progress_percent": round(percent, 1),
        "progress_percent_display": f"{int(round(percent))}%",
        "messages_sent": int(messages_sent),
    }


def pause_playback() -> Dict[str, Any]:
    state = playback_state()
    if not state.get("active"):
        return {"ok": False, "message": "Replay playback is not running."}
    state["paused"] = True
    state["phase"] = "paused"
    state["phase_display"] = "Paused"
    state["updated"] = now_iso()
    write_json(REPLAY_CONTROL, state)
    write_status({"last_playback_paused": now_iso()})
    return {"ok": True, "paused": True}


def resume_playback() -> Dict[str, Any]:
    state = playback_state()
    if not state.get("active"):
        return {"ok": False, "message": "Replay playback is not running."}
    state["paused"] = False
    state["phase"] = "playing"
    state["phase_display"] = "Playing"
    state["updated"] = now_iso()
    write_json(REPLAY_CONTROL, state)
    write_status({"last_playback_resumed": now_iso()})
    return {"ok": True, "paused": False}


def back_playback(wall_seconds: int = 30) -> Dict[str, Any]:
    state = playback_state()
    if not state.get("active"):
        return {"ok": False, "message": "Replay playback is not running."}
    try:
        timeline_start = dt.datetime.fromisoformat(str(state.get("timeline_start") or state.get("start", "")).replace("Z", "+00:00"))
        current = dt.datetime.fromisoformat(str(state.get("current") or state.get("start", "")).replace("Z", "+00:00"))
    except Exception:
        return {"ok": False, "message": "Replay playback state is missing timing data."}
    timeline_start = ensure_utc(timeline_start)
    current = ensure_utc(current)
    wall_seconds = max(1, int(wall_seconds))
    recorded_seconds = wall_seconds * speed_multiplier(state.get("speed", "2x"))
    target = max(timeline_start, current - dt.timedelta(seconds=recorded_seconds))
    req_id = int(state.get("rewind_request_id") or 0) + 1
    preserve_paused = bool(state.get("paused"))
    state["rewind_request_id"] = req_id
    state["rewind_to"] = target.isoformat()
    state["seek_resume_paused"] = preserve_paused
    state["active"] = True
    state["phase"] = "seek_pending"
    state["phase_display"] = "Moving back 30 seconds…"
    state["control_pending"] = True
    state["pending_action"] = "back_30"
    state["updated"] = now_iso()
    write_json(REPLAY_CONTROL, state)
    write_status({
        "last_playback_back": now_iso(),
        "last_playback_back_wall_seconds": wall_seconds,
        "last_playback_back_recorded_seconds": round(recorded_seconds, 3),
        "last_playback_preserved_paused": preserve_paused,
    })
    return {
        "ok": True,
        "rewind_to": target.isoformat(),
        "wall_seconds": wall_seconds,
        "recorded_seconds": round(recorded_seconds, 3),
        "request_id": req_id,
        "paused": preserve_paused,
    }


def seek_playback(percent: Any = None, target_time: Any = None) -> Dict[str, Any]:
    state = playback_state()
    if not state.get("active"):
        return {"ok": False, "message": "Replay playback is not running."}
    try:
        start = ensure_utc(dt.datetime.fromisoformat(str(state.get("timeline_start") or state.get("start", "")).replace("Z", "+00:00")))
        end = ensure_utc(dt.datetime.fromisoformat(str(state.get("end", "")).replace("Z", "+00:00")))
    except Exception:
        return {"ok": False, "message": "Replay playback state is missing timing data."}
    if end <= start:
        return {"ok": False, "message": "Replay playback state has an invalid time range."}
    if target_time is not None:
        try:
            target = ensure_utc(dt.datetime.fromisoformat(str(target_time).replace("Z", "+00:00")))
        except Exception:
            return {"ok": False, "message": "Replay seek target time is invalid."}
    else:
        try:
            pct = max(0.0, min(100.0, float(percent)))
        except Exception:
            return {"ok": False, "message": "Replay seek percentage is invalid."}
        total = (end - start).total_seconds()
        target = start + dt.timedelta(seconds=total * pct / 100.0)
    target = max(start, min(end, target))
    req_id = int(state.get("rewind_request_id") or 0) + 1
    preserve_paused = bool(state.get("paused"))
    state["rewind_request_id"] = req_id
    state["rewind_to"] = target.isoformat()
    state["seek_resume_paused"] = preserve_paused
    state["active"] = True
    state["phase"] = "seek_pending"
    state["phase_display"] = "Seeking…"
    state["control_pending"] = True
    state["pending_action"] = "seek"
    state["updated"] = now_iso()
    write_json(REPLAY_CONTROL, state)
    write_status({"last_playback_seek": now_iso(), "last_playback_seek_to": target.isoformat(), "last_playback_preserved_paused": preserve_paused})
    return {"ok": True, "seek_to": target.isoformat(), "request_id": req_id, "paused": preserve_paused}

def replay_chunk_files_for_window(start: dt.datetime, end: dt.datetime, base: Optional[Path] = None) -> List[Path]:
    """Return chronologically ordered replay chunks overlapping a window."""
    base = base or replay_dir()
    start = ensure_utc(start)
    end = ensure_utc(end)
    selected: List[Path] = []
    for path in all_chunk_files(base):
        try:
            day = path.parent.name
            hm = path.stem.split(".")[0]
            chunk_start = dt.datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H%M").replace(tzinfo=dt.timezone.utc)
            chunk_end = chunk_start + dt.timedelta(minutes=15)
            if chunk_end < start or chunk_start > end:
                continue
            selected.append(path)
        except Exception:
            continue
    return sorted(selected)


def start_replay_window(
    start: dt.datetime,
    end: dt.datetime,
    speed: str = "2x",
    timeline_start: Optional[dt.datetime] = None,
    resume_paused: bool = False,
    clear_live: bool = True,
) -> Dict[str, Any]:
    """Stream a replay window progressively into Direct Feed with bounded memory.

    Chunk decompression and initial buffering run in parallel with marker cleanup.
    Playback starts at the first actual event in the requested range after a small
    buffer is available. A seek restart keeps the original timeline zero and the
    prior pause/play state.
    """
    env = merged_env()
    requested_start = ensure_utc(start)
    end = ensure_utc(end)
    if timeline_start is not None:
        timeline_start = ensure_utc(timeline_start)
    host = env.get("TAKGW_REPLAY_DIRECT_INGEST_HOST", DEFAULT_DIRECT_INGEST_HOST)
    try:
        port = int(env.get("TAKGW_REPLAY_DIRECT_INGEST_PORT", str(DEFAULT_DIRECT_INGEST_PORT)) or DEFAULT_DIRECT_INGEST_PORT)
    except Exception:
        port = DEFAULT_DIRECT_INGEST_PORT
    speed = str(speed or "2x").strip().lower()
    multiplier = speed_multiplier(speed)
    session_id = uuid.uuid4().hex[:12]
    chunk_paths = replay_chunk_files_for_window(requested_start, end, replay_dir(env))
    total_chunks = len(chunk_paths)
    sent = 0
    cleared = 0
    provisional_start = timeline_start or requested_start

    set_playback_state(
        True,
        session_id=session_id,
        started_at=now_iso(),
        requested_start=requested_start.isoformat(),
        timeline_start=provisional_start.isoformat(),
        cleared_live_markers=0,
        cleared_replay_markers=0,
        phase="preparing",
        phase_display="Preparing playback...",
        chunks_loaded=0,
        chunks_total=total_chunks,
        load_percent=0.0,
        load_percent_display="0%",
        buffer_percent=0.0,
        buffer_percent_display="0%",
        buffered_until=requested_start.isoformat(),
        buffer_events=0,
        buffer_capacity_events=REPLAY_QUEUE_MAX_EVENTS,
        buffer_ahead_seconds=0,
        buffer_ahead_display="00:00:00",
        buffer_target_seconds=0,
        buffer_target_display="00:00:00",
        **progress_state_fields(provisional_start, end, provisional_start, speed, messages_sent=0, paused=resume_paused),
    )

    if not chunk_paths:
        set_playback_state(False, session_id=session_id, phase="error", phase_display="No replay data in selected window.", error="No replay data in selected window.", **progress_state_fields(provisional_start, end, provisional_start, speed, 0, resume_paused))
        return {"ok": False, "message": "No replay data in selected window.", "session_id": session_id}

    try:
        queue_max_events = max(5000, int(env.get("TAKGW_REPLAY_QUEUE_MAX_EVENTS", str(REPLAY_QUEUE_MAX_EVENTS)) or REPLAY_QUEUE_MAX_EVENTS))
    except Exception:
        queue_max_events = REPLAY_QUEUE_MAX_EVENTS
    try:
        initial_buffer_wall_seconds = max(2.0, float(env.get("TAKGW_REPLAY_INITIAL_BUFFER_WALL_SECONDS", str(REPLAY_INITIAL_BUFFER_WALL_SECONDS)) or REPLAY_INITIAL_BUFFER_WALL_SECONDS))
    except Exception:
        initial_buffer_wall_seconds = REPLAY_INITIAL_BUFFER_WALL_SECONDS
    initial_buffer_timeline_seconds = max(
        REPLAY_INITIAL_BUFFER_MIN_TIMELINE_SECONDS,
        min(REPLAY_INITIAL_BUFFER_MAX_TIMELINE_SECONDS, multiplier * initial_buffer_wall_seconds),
    )

    record_queue: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue(maxsize=queue_max_events)
    producer_stop = threading.Event()
    producer_done = threading.Event()
    first_record_ready = threading.Event()
    initial_buffer_ready = threading.Event()
    cleanup_done = threading.Event()
    first_record: Dict[str, Any] = {}
    cleanup_result: Dict[str, Any] = {"count": 0, "error": ""}
    initial_buffer_events = REPLAY_INITIAL_BUFFER_EVENTS
    buffer_lock = threading.RLock()
    buffer_horizon: Dict[str, Optional[dt.datetime]] = {"ts": requested_start}

    def state_patch(**values: Any) -> None:
        patch_playback_state(session_id, **values)

    state_patch(
        buffer_capacity_events=queue_max_events,
        buffer_target_seconds=int(round(initial_buffer_timeline_seconds)),
        buffer_target_display=format_hms(initial_buffer_timeline_seconds),
    )

    def set_buffer_horizon(ts: dt.datetime) -> None:
        with buffer_lock:
            buffer_horizon["ts"] = ensure_utc(ts)

    def current_buffer_reference(fallback: dt.datetime) -> dt.datetime:
        try:
            raw = playback_state().get("current")
            if raw:
                return ensure_utc(dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00")))
        except Exception:
            pass
        return ensure_utc(fallback)

    def buffer_status(current: dt.datetime) -> Dict[str, Any]:
        current = ensure_utc(current)
        with buffer_lock:
            horizon = ensure_utc(buffer_horizon.get("ts") or current)
        ahead = max(0.0, (horizon - current).total_seconds())
        progress_start = timeline_start or first_record.get("ts") or requested_start
        span = max(1.0, (end - progress_start).total_seconds())
        horizon_pct = max(0.0, min(100.0, (horizon - progress_start).total_seconds() * 100.0 / span))
        return {
            "buffer_events": record_queue.qsize(),
            "buffer_capacity_events": queue_max_events,
            "buffered_until": horizon.isoformat(),
            "buffer_percent": round(horizon_pct, 1),
            "buffer_percent_display": f"{int(round(horizon_pct))}%",
            "buffer_ahead_seconds": int(round(ahead)),
            "buffer_ahead_display": format_hms(ahead),
            "buffer_target_seconds": int(round(initial_buffer_timeline_seconds)),
            "buffer_target_display": format_hms(initial_buffer_timeline_seconds),
        }

    def producer() -> None:
        loaded = 0
        queued_since_status = 0
        last_buffer_status = 0.0
        try:
            for path in chunk_paths:
                if producer_stop.is_set():
                    break
                try:
                    with gzip.open(path, "rt", encoding="utf-8") as source_file:
                        for line in source_file:
                            if producer_stop.is_set():
                                break
                            try:
                                rec = json.loads(line)
                                ts = dt.datetime.fromisoformat(str(rec.get("recorded_at", "")).replace("Z", "+00:00"))
                                ts = ensure_utc(ts)
                                if ts < requested_start or ts > end:
                                    continue
                                rec["_ts"] = ts
                            except Exception:
                                continue
                            if not first_record_ready.is_set():
                                first_record["ts"] = ts
                                first_record_ready.set()
                            while not producer_stop.is_set():
                                try:
                                    record_queue.put(rec, timeout=0.25)
                                    set_buffer_horizon(ts)
                                    queued_since_status += 1
                                    first_ts_for_buffer = ensure_utc(first_record.get("ts") or ts)
                                    buffered_timeline_seconds = max(0.0, (ts - first_ts_for_buffer).total_seconds())
                                    queued_events = record_queue.qsize()
                                    if queued_events >= initial_buffer_events or (queued_events >= REPLAY_INITIAL_BUFFER_MIN_EVENTS and buffered_timeline_seconds >= initial_buffer_timeline_seconds):
                                        initial_buffer_ready.set()
                                    now_mono = time.monotonic()
                                    if queued_since_status >= 250 or now_mono - last_buffer_status >= 0.5:
                                        state_patch(**buffer_status(current_buffer_reference(first_record.get("ts") or requested_start)))
                                        queued_since_status = 0
                                        last_buffer_status = now_mono
                                    break
                                except queue.Full:
                                    initial_buffer_ready.set()
                                    state_patch(**buffer_status(current_buffer_reference(first_record.get("ts") or requested_start)))
                    loaded += 1
                    pct = 100.0 if total_chunks <= 0 else loaded * 100.0 / total_chunks
                    state_patch(
                        chunks_loaded=loaded,
                        chunks_total=total_chunks,
                        load_percent=round(pct, 1),
                        load_percent_display=f"{int(round(pct))}%",
                        **buffer_status(current_buffer_reference(first_record.get("ts") or requested_start)),
                    )
                except Exception as exc:
                    state_patch(last_chunk_error=str(exc), chunks_loaded=loaded, chunks_total=total_chunks)
        finally:
            producer_done.set()
            initial_buffer_ready.set()
            try:
                record_queue.put(None, timeout=1.0)
            except Exception:
                pass

    def cleanup_worker() -> None:
        try:
            if clear_live:
                cleanup_result["count"] = clear_live_markers(host, port)
            else:
                cleanup_result["count"] = clear_replay_markers(host, port)
        except Exception as exc:
            cleanup_result["error"] = str(exc)
        finally:
            cleanup_done.set()

    producer_thread = threading.Thread(target=producer, name=f"takgw-replay-loader-{session_id}", daemon=True)
    cleanup_thread = threading.Thread(target=cleanup_worker, name=f"takgw-replay-cleanup-{session_id}", daemon=True)
    producer_thread.start()
    cleanup_thread.start()

    # Preparation is now parallel: wait for marker cleanup and a small initial
    # queue, rather than completing the two expensive stages sequentially.
    while True:
        current_state = playback_state()
        if not current_state.get("active") or current_state.get("session_id") != session_id:
            producer_stop.set()
            producer_thread.join(timeout=2.0)
            cleanup_thread.join(timeout=2.0)
            return {"ok": False, "message": "Replay playback was stopped during preparation.", "session_id": session_id}
        if producer_done.is_set() and not first_record_ready.is_set():
            producer_stop.set()
            cleanup_thread.join(timeout=2.0)
            set_playback_state(False, session_id=session_id, phase="error", phase_display="No replay events in selected window.", error="No replay events in selected window.", **progress_state_fields(provisional_start, end, provisional_start, speed, 0, resume_paused))
            return {"ok": False, "message": "No replay events in selected window.", "session_id": session_id}
        if cleanup_done.is_set() and first_record_ready.is_set() and initial_buffer_ready.is_set():
            break
        if not cleanup_done.is_set():
            phase = "clearing"
            phase_display = "Clearing live markers..." if clear_live else "Clearing replay markers..."
        else:
            phase = "buffering"
            phase_display = "Buffering playback..."
        state_patch(phase=phase, phase_display=phase_display, **buffer_status(current_buffer_reference(first_record.get("ts") or requested_start)))
        time.sleep(0.1)

    cleanup_thread.join(timeout=1.0)
    cleared = int(cleanup_result.get("count") or 0)
    first_ts = ensure_utc(first_record.get("ts") or requested_start)
    effective_timeline_start = timeline_start or first_ts
    effective_timeline_start = min(effective_timeline_start, first_ts)
    preparation_patch: Dict[str, Any] = {
        "requested_start": requested_start.isoformat(),
        "timeline_start": effective_timeline_start.isoformat(),
        "start": effective_timeline_start.isoformat(),
        "current": first_ts.isoformat(),
        "paused": bool(resume_paused),
        "phase": "paused" if resume_paused else "playing",
        "phase_display": "Paused" if resume_paused else "Playing",
        **buffer_status(first_ts),
    }
    if clear_live:
        preparation_patch["cleared_live_markers"] = cleared
    else:
        preparation_patch["cleared_replay_markers"] = cleared
    preparation_patch.update(progress_state_fields(effective_timeline_start, end, first_ts, speed, messages_sent=0, paused=resume_paused))
    state_patch(**preparation_patch)

    prev_ts: Optional[dt.datetime] = None
    current_time = first_ts
    last_progress_write = 0.0
    handled_rewind_id = 0
    natural_completion = False

    def update_progress(current: dt.datetime, paused: bool = False, force: bool = False, phase: Optional[str] = None, phase_display: Optional[str] = None) -> None:
        nonlocal last_progress_write
        now_mono = time.monotonic()
        if not force and now_mono - last_progress_write < REPLAY_TICK_SECONDS:
            return
        last_progress_write = now_mono
        current_state = playback_state()
        if current_state.get("session_id") != session_id:
            return
        values = progress_state_fields(effective_timeline_start, end, current, speed, messages_sent=sent, paused=bool(paused or current_state.get("paused")))
        values["active"] = True
        values["timeline_start"] = effective_timeline_start.isoformat()
        values.update(buffer_status(current))
        if phase:
            values["phase"] = phase
        if phase_display:
            values["phase_display"] = phase_display
        patch_playback_state(session_id, **values)

    def wait_controls(current: dt.datetime) -> tuple[bool, Optional[dt.datetime], bool]:
        nonlocal handled_rewind_id
        while True:
            current_state = playback_state()
            if not current_state.get("active") or current_state.get("session_id") != session_id:
                return False, None, False
            req_id = int(current_state.get("rewind_request_id") or 0)
            if req_id and req_id != handled_rewind_id:
                handled_rewind_id = req_id
                try:
                    target = ensure_utc(dt.datetime.fromisoformat(str(current_state.get("rewind_to", "")).replace("Z", "+00:00")))
                except Exception:
                    target = current
                preserve_paused = bool(current_state.get("seek_resume_paused", current_state.get("paused")))
                return True, max(effective_timeline_start, min(end, target)), preserve_paused
            if current_state.get("paused"):
                update_progress(current, paused=True, force=True, phase="paused", phase_display="Paused")
                time.sleep(REPLAY_TICK_SECONDS)
                continue
            return True, None, False

    try:
        while True:
            ok, seek_target, seek_paused = wait_controls(current_time)
            if not ok:
                break
            if seek_target is not None:
                state_patch(
                    active=False,
                    paused=seek_paused,
                    phase="seek_pending",
                    phase_display="Preparing seek...",
                    seek_restart_start=seek_target.isoformat(),
                    seek_timeline_start=effective_timeline_start.isoformat(),
                    seek_resume_paused=seek_paused,
                )
                break
            try:
                rec = record_queue.get(timeout=1.0)
            except queue.Empty:
                if producer_done.is_set():
                    natural_completion = True
                    break
                update_progress(current_time, force=True, phase="buffering", phase_display="Buffering playback...")
                continue
            if rec is None:
                natural_completion = True
                break
            ts = rec.get("_ts") if isinstance(rec.get("_ts"), dt.datetime) else current_time
            ts = ensure_utc(ts)
            if prev_ts is None:
                update_progress(ts, force=True, phase="playing", phase_display="Playing")
            if multiplier > 0 and prev_ts is not None:
                remaining = max(0.0, (ts - prev_ts).total_seconds() / multiplier)
                sleep_started = time.monotonic()
                while remaining > 0:
                    ok, seek_target, seek_paused = wait_controls(current_time)
                    if not ok or seek_target is not None:
                        break
                    step = min(REPLAY_TICK_SECONDS, remaining)
                    time.sleep(step)
                    remaining -= step
                    elapsed = time.monotonic() - sleep_started
                    total_wall = max(0.001, (ts - prev_ts).total_seconds() / multiplier)
                    ratio = max(0.0, min(1.0, elapsed / total_wall))
                    current_time = prev_ts + dt.timedelta(seconds=(ts - prev_ts).total_seconds() * ratio)
                    update_progress(current_time, phase="playing", phase_display="Playing")
                if not ok or seek_target is not None:
                    if seek_target is not None:
                        state_patch(
                            active=False,
                            paused=seek_paused,
                            phase="seek_pending",
                            phase_display="Preparing seek...",
                            seek_restart_start=seek_target.isoformat(),
                            seek_timeline_start=effective_timeline_start.isoformat(),
                            seek_resume_paused=seek_paused,
                        )
                    break
            prev_ts = ts
            current_time = ts
            cot = replay_modify_cot(str(rec.get("cot") or ""), rec)
            ok_sent, _msg = send_to_direct_feed(cot, host, port)
            if ok_sent:
                sent += 1
            update_progress(current_time, force=(sent % 10 == 0), phase="playing", phase_display="Playing")
    finally:
        producer_stop.set()
        producer_thread.join(timeout=2.0)

    final_state = playback_state()
    was_seek = final_state.get("session_id") == session_id and final_state.get("phase") == "seek_pending"
    was_stopped = final_state.get("session_id") != session_id or not final_state.get("active")
    if was_seek:
        return {"ok": True, "seek_restart": True, "session_id": session_id, "messages_sent": sent}
    completed_naturally = bool(natural_completion and not was_stopped)
    final_current = end if completed_naturally else current_time
    set_playback_state(
        False,
        session_id=session_id,
        completed_at=now_iso() if completed_naturally else None,
        stopped_at=now_iso() if was_stopped else None,
        requested_start=requested_start.isoformat(),
        timeline_start=effective_timeline_start.isoformat(),
        cleared_live_markers=cleared if clear_live else int(final_state.get("cleared_live_markers") or 0),
        cleared_replay_markers=cleared if not clear_live else int(final_state.get("cleared_replay_markers") or 0),
        phase="completed" if completed_naturally else "stopped",
        phase_display="Completed" if completed_naturally else "Stopped",
        chunks_loaded=int(final_state.get("chunks_loaded") or 0),
        chunks_total=total_chunks,
        load_percent=float(final_state.get("load_percent") or 0),
        load_percent_display=str(final_state.get("load_percent_display") or "0%"),
        buffer_percent=float(final_state.get("buffer_percent") or final_state.get("load_percent") or 0),
        buffer_percent_display=str(final_state.get("buffer_percent_display") or final_state.get("load_percent_display") or "0%"),
        buffered_until=str(final_state.get("buffered_until") or final_current.isoformat()),
        buffer_events=0,
        buffer_capacity_events=queue_max_events,
        buffer_ahead_seconds=0,
        buffer_ahead_display="00:00:00",
        buffer_target_seconds=int(round(initial_buffer_timeline_seconds)),
        buffer_target_display=format_hms(initial_buffer_timeline_seconds),
        **progress_state_fields(effective_timeline_start, end, final_current, speed, messages_sent=sent, paused=False),
    )
    status_patch = {
        "last_playback_messages": sent,
        "last_playback_cleared_live": cleared if clear_live else 0,
        "last_playback_cleared_replay": cleared if not clear_live else 0,
    }
    status_patch["last_playback_completed" if completed_naturally else "last_playback_stopped"] = now_iso()
    write_status(status_patch)
    return {"ok": True, "messages_sent": sent, "cleared_live_markers": cleared if clear_live else 0, "cleared_replay_markers": cleared if not clear_live else 0, "session_id": session_id}

def stop_playback(clear_replay: bool = True) -> Dict[str, Any]:
    env = merged_env()
    host = env.get("TAKGW_REPLAY_DIRECT_INGEST_HOST", DEFAULT_DIRECT_INGEST_HOST)
    try:
        port = int(env.get("TAKGW_REPLAY_DIRECT_INGEST_PORT", str(DEFAULT_DIRECT_INGEST_PORT)) or DEFAULT_DIRECT_INGEST_PORT)
    except Exception:
        port = DEFAULT_DIRECT_INGEST_PORT
    state = playback_state()
    state.update({"active": False, "paused": False, "stopped_at": now_iso(), "updated": now_iso()})
    write_json(REPLAY_CONTROL, state)
    cleared = clear_replay_markers(host, port) if clear_replay else 0
    write_status({"last_playback_stopped": now_iso(), "last_replay_markers_cleared": cleared})
    return {"ok": True, "cleared_replay_markers": cleared}



def api_iso(value: dt.datetime | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            return value
    return ensure_utc(value).isoformat(timespec="seconds").replace("+00:00", "Z")


def replay_api_period_id(start: dt.datetime | str, end: dt.datetime | str) -> str:
    s = api_iso(start).replace("-", "").replace(":", "").replace("Z", "Z")
    e = api_iso(end).replace("-", "").replace(":", "").replace("Z", "Z")
    return f"{s}_{e}"


def replay_api_chunk_id(path: Path, base: Optional[Path] = None) -> str:
    base = base or replay_dir()
    try:
        rel = path.resolve().relative_to(base.resolve()).as_posix()
    except Exception:
        rel = path.name
    return hashlib.sha256(rel.encode("utf-8", errors="replace")).hexdigest()[:32]


def replay_api_find_chunk(chunk_id: str, base: Optional[Path] = None) -> Optional[Path]:
    cid = str(chunk_id or "").strip().lower()
    if not re.match(r"^[a-f0-9]{16,64}$", cid):
        return None
    base = base or replay_dir()
    for path in all_chunk_files(base):
        if replay_api_chunk_id(path, base).lower() == cid:
            return path
    return None


def replay_api_chunk_metadata(path: Path, base: Optional[Path] = None, scan: bool = True) -> Dict[str, Any]:
    base = base or replay_dir()
    item = chunk_file_window(path) or {}
    sources: set[str] = set()
    event_count = 0
    first_event_utc = ""
    last_event_utc = ""
    if scan:
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    event_count += 1
                    src = normalize_replay_source(rec.get("source") or "gateway")
                    if src:
                        sources.add(src)
                    ts = str(rec.get("recorded_at") or "").strip()
                    if ts:
                        if not first_event_utc or ts < first_event_utc:
                            first_event_utc = ts
                        if not last_event_utc or ts > last_event_utc:
                            last_event_utc = ts
        except Exception:
            pass
    return {
        "id": replay_api_chunk_id(path, base),
        "start_utc": api_iso(item.get("start_utc")),
        "end_utc": api_iso(item.get("end_utc")),
        "size_bytes": int(item.get("size_bytes") or (path.stat().st_size if path.exists() else 0)),
        "size_display": fmt_bytes(int(item.get("size_bytes") or (path.stat().st_size if path.exists() else 0))),
        "sources": sorted(sources),
        "event_count": event_count,
        "first_event_utc": first_event_utc,
        "last_event_utc": last_event_utc,
        "format": "jsonl",
        "compression": "gzip",
        "content_type": "application/x-ndjson",
        "content_encoding": "gzip",
    }


def replay_api_periods(base: Optional[Path] = None, scan: bool = True) -> Dict[str, Any]:
    """Return indexed Replay periods without scanning compressed chunks.

    The ``scan`` argument remains for API compatibility but is intentionally
    ignored in i160; gzip scans are confined to index build/repair work.
    """
    base = base or replay_dir()
    index_state = replay_period_index_status(base)
    if not index_state.get("ready"):
        _start_replay_period_index_rebuild(base)
    out: List[Dict[str, Any]] = []
    for period in replay_periods(base):
        sources = sorted(set(period.get("sources") or []))
        legacy_id = replay_api_period_id(period.get("start_utc"), period.get("end_utc"))
        stable_id = _replay_period_stable_id_readonly(period, base)
        aliases = _replay_period_identity_aliases(stable_id, base)
        item = {
            "id": stable_id,
            "stable_id": stable_id,
            "legacy_id": legacy_id,
            "aliases": aliases,
            "name": period.get("name") or recording_name_for_period(ensure_utc(period.get("start_utc")), ensure_utc(period.get("end_utc"))),
            "start_utc": api_iso(period.get("start_utc")),
            "end_utc": api_iso(period.get("end_utc")),
            "start_local": period.get("start") or "",
            "end_local": period.get("end") or "",
            "duration_seconds": int(period.get("duration_seconds") or 0),
            "duration_display": period.get("duration_display") or "",
            "sources": sources,
            "source_count": len(sources),
            "event_count": int(period.get("event_count") or 0),
            "chunk_count": int(period.get("chunk_count") or 0),
            "size_bytes": int(period.get("size_bytes") or 0),
            "size_display": period.get("size_display") or fmt_bytes(int(period.get("size_bytes") or 0)),
            "has_gaps": bool(period.get("has_gaps")),
            "gaps": list(period.get("gaps") or []),
        }
        out.append(item)
    return {
        "ok": True,
        "api_version": "replay-v1",
        "generated_at": api_iso(utc_now()),
        "replay_dir": str(base),
        "period_count": len(out),
        "periods": out,
        "index": {
            "schema_version": REPLAY_PERIOD_INDEX_SCHEMA_VERSION,
            "state": index_state.get("state", "unknown"),
            "ready": bool(index_state.get("ready")),
        },
        "maintenance": replay_maintenance_status(base),
    }


_controller_periods_cache_lock = threading.RLock()
_controller_periods_cache: Dict[str, Any] = {"signature": None, "payload": None}


def replay_controller_recordings(base: Optional[Path] = None, force: bool = False) -> Dict[str, Any]:
    """Return the lightweight recordings list used by the ATAK controller.

    The full Replay API periods endpoint scans every compressed chunk to derive
    source and event totals.  The controller dropdown only needs period identity,
    name, time, duration, and size, so avoid decompressing replay data here.
    Cache the lightweight payload until replay storage or period metadata changes.
    """
    base = base or replay_dir()
    try:
        base_key = str(base.resolve())
    except Exception:
        base_key = str(base)
    try:
        metadata_mtime = int(REPLAY_PERIOD_METADATA.stat().st_mtime_ns) if REPLAY_PERIOD_METADATA.exists() else 0
    except Exception:
        metadata_mtime = 0
    try:
        sessions_mtime = int(REPLAY_RECORDING_SESSIONS.stat().st_mtime_ns) if REPLAY_RECORDING_SESSIONS.exists() else 0
    except Exception:
        sessions_mtime = 0
    signature = (base_key, _chunk_index_signature(base), metadata_mtime, sessions_mtime)

    if not force:
        with _controller_periods_cache_lock:
            if _controller_periods_cache.get("signature") == signature:
                cached = _controller_periods_cache.get("payload")
                if isinstance(cached, dict):
                    return dict(cached)

    payload = replay_api_periods(base, scan=False)
    payload["controller_lightweight"] = True
    with _controller_periods_cache_lock:
        _controller_periods_cache["signature"] = signature
        _controller_periods_cache["payload"] = dict(payload)
    return payload


def invalidate_controller_recordings_cache() -> None:
    with _controller_periods_cache_lock:
        _controller_periods_cache["signature"] = None
        _controller_periods_cache["payload"] = None


def replay_api_manifest(period_id: str, base: Optional[Path] = None) -> Dict[str, Any]:
    base = base or replay_dir()
    wanted = str(period_id or "").strip()
    period = _replay_period_resolve(wanted, base)
    if period is None:
        return {"ok": False, "error": "Replay period not found.", "period_id": wanted}
    pid = str(period.get("stable_id") or period.get("id") or wanted)
    legacy_id = str(period.get("legacy_id") or replay_api_period_id(period.get("start_utc"), period.get("end_utc")))
    chunks = []
    sources: set[str] = set()
    event_count = 0
    for raw_path in period.get("paths") or []:
        path = Path(str(raw_path))
        meta = replay_api_chunk_metadata(path, base, scan=True)
        sources.update(meta.get("sources") or [])
        event_count += int(meta.get("event_count") or 0)
        chunks.append(meta)
    return {
        "ok": True,
        "api_version": "replay-v1",
        "period_id": pid,
        "stable_id": pid,
        "legacy_id": legacy_id,
        "requested_period_id": wanted,
        "start_utc": api_iso(period.get("start_utc")),
        "end_utc": api_iso(period.get("end_utc")),
        "duration_seconds": int(period.get("duration_seconds") or 0),
        "sources": sorted(sources),
        "event_count": event_count,
        "chunk_count": len(chunks),
        "size_bytes": int(period.get("size_bytes") or 0),
        "size_display": period.get("size_display") or fmt_bytes(int(period.get("size_bytes") or 0)),
        "has_gaps": bool(period.get("has_gaps")),
        "gaps": list(period.get("gaps") or []),
        "chunks": chunks,
    }

def replay_api_chunk_bytes(chunk_id: str, base: Optional[Path] = None) -> Tuple[Optional[bytes], Dict[str, Any]]:
    base = base or replay_dir()
    path = replay_api_find_chunk(chunk_id, base)
    if path is None or not path.exists() or not path.is_file():
        return None, {"ok": False, "error": "Replay chunk not found.", "chunk_id": str(chunk_id or "")}
    meta = replay_api_chunk_metadata(path, base, scan=True)
    return path.read_bytes(), {"ok": True, "chunk": meta}


def replay_api_events(start: dt.datetime, end: dt.datetime, sources: Optional[List[str]] = None, limit: int = 5000, base: Optional[Path] = None) -> Dict[str, Any]:
    start = ensure_utc(start)
    end = ensure_utc(end)
    if end <= start:
        return {"ok": False, "error": "Choose a valid start/end replay window."}
    wanted = {normalize_replay_source(src) for src in (sources or []) if str(src or "").strip()}
    max_limit = max(1, min(25000, int(limit or 5000)))
    events: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    truncated = False
    for rec in iter_records(start, end, base):
        src = normalize_replay_source(rec.get("source") or "gateway")
        if wanted and src not in wanted:
            continue
        item = {k: v for k, v in rec.items() if not str(k).startswith("_")}
        item["source"] = src
        events.append(item)
        counts[src] = counts.get(src, 0) + 1
        if len(events) >= max_limit:
            truncated = True
            break
    return {
        "ok": True,
        "api_version": "replay-v1",
        "start_utc": api_iso(start),
        "end_utc": api_iso(end),
        "sources": sorted(wanted) if wanted else sorted(counts),
        "event_count": len(events),
        "source_counts": counts,
        "truncated": truncated,
        "limit": max_limit,
        "events": events,
    }


def clear_storage() -> Dict[str, Any]:
    base = replay_dir()
    removed = 0
    if base.exists():
        for p in all_chunk_files(base):
            try:
                p.unlink()
                removed += 1
            except Exception:
                pass
    replay_period_index_clear(base)
    invalidate_chunk_index(base)
    write_status({"last_clear": now_iso(), "chunks_removed": removed})
    return {"ok": True, "chunks_removed": removed}


def status_summary() -> Dict[str, Any]:
    try:
        cleanup_storage()
    except Exception:
        pass
    return write_status()
