#!/usr/bin/env python3
"""Single Priority Chain configuration, validation, resolution, and history.

The Priority Chain is shared by ADS-B and the supported external-source
adapters.  Configuration remains in the long-standing adsb-center.json state
file so existing installations migrate without losing their ordered callsigns
or fallback coordinates.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import math
import os
import re
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

ETC_DIR = Path("/etc/tak-gateway")
STATE_DIR = Path("/var/lib/tak-gateway")
LOG_DIR = Path("/var/log/tak-gateway")
PRIORITY_CHAIN_FILE = STATE_DIR / "adsb-center.json"
EUD_POSITIONS_FILE = STATE_DIR / "eud-positions.json"
PRIORITY_STATUS_FILE = STATE_DIR / "priority-chain-status.json"
PRIORITY_LOCK_FILE = STATE_DIR / "priority-chain.lock"
PRIORITY_HISTORY_DIR = LOG_DIR / "priority-chain-history"

SOURCE_IDS = ("adsb", "usgs", "nws", "nifc", "firms", "ais", "nhc")
SOURCE_LABELS = {
    "adsb": "ADS-B",
    "usgs": "USGS",
    "nws": "NWS",
    "nifc": "NIFC",
    "firms": "FIRMS",
    "ais": "AIS",
    "nhc": "NHC",
}
UPWARD_REQUIRED_PLI = 3

_process_lock = threading.RLock()


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def now_iso() -> str:
    return now_utc().isoformat(timespec="seconds")


def normalize_callsign(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).upper()


def parse_float(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except Exception:
        return None


def parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on", "enabled")


def clamp_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(float(value))
    except Exception:
        parsed = int(default)
    return max(minimum, min(maximum, parsed))


def clamp_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except Exception:
        parsed = float(default)
    return max(minimum, min(maximum, parsed))


def valid_coordinate(lat: Any, lon: Any) -> bool:
    plat = parse_float(lat)
    plon = parse_float(lon)
    return bool(
        plat is not None
        and plon is not None
        and math.isfinite(plat)
        and math.isfinite(plon)
        and -90.0 <= plat <= 90.0
        and -180.0 <= plon <= 180.0
    )


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_miles = 3958.7613
    p1 = math.radians(float(lat1))
    p2 = math.radians(float(lat2))
    dlat = p2 - p1
    dlon = math.radians(float(lon2) - float(lon1))
    a = math.sin(dlat / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2.0) ** 2
    return radius_miles * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _ensure_dirs() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    PRIORITY_HISTORY_DIR.mkdir(parents=True, exist_ok=True)


@contextmanager
def priority_lock():
    """Serialize state transitions across the Gateway's multiple processes."""
    _ensure_dirs()
    with _process_lock:
        with PRIORITY_LOCK_FILE.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def read_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(errors="replace"))
    except Exception:
        return default


def atomic_write_json(path: Path, data: Any) -> None:
    _ensure_dirs()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(text)
    try:
        os.chmod(tmp, 0o640)
    except Exception:
        pass
    os.replace(tmp, path)


def _default_config() -> Dict[str, Any]:
    return {
        "version": 2,
        "name": "Operations",
        "priority": [],
        "fallback": {"lat": None, "lon": None},
        "sources": {source_id: True for source_id in SOURCE_IDS},
        "freshness": {
            "live_max_age_seconds": 60,
            "allow_last_known": True,
            "last_known_max_age_minutes": 30,
        },
        "validation": {
            "reject_invalid_coordinates": True,
            "reject_sudden_movement": True,
            "max_jump_miles": 100.0,
            "require_valid_updates_after_jump": True,
            "recovery_valid_updates": 2,
        },
    }


def normalize_config(raw: Any) -> Dict[str, Any]:
    defaults = _default_config()
    raw = raw if isinstance(raw, dict) else {}

    priority_raw = raw.get("priority") or raw.get("callsigns") or []
    if isinstance(priority_raw, str):
        priority_raw = priority_raw.replace(",", "\n").splitlines()
    priority: list[str] = []
    seen: set[str] = set()
    for value in list(priority_raw or [])[:20]:
        callsign = normalize_callsign(value)
        if callsign and callsign not in seen:
            seen.add(callsign)
            priority.append(callsign)
        if len(priority) >= 5:
            break

    fallback_raw = raw.get("fallback") if isinstance(raw.get("fallback"), dict) else {}
    fallback_lat = parse_float(fallback_raw.get("lat"))
    fallback_lon = parse_float(fallback_raw.get("lon"))
    if not valid_coordinate(fallback_lat, fallback_lon):
        fallback_lat, fallback_lon = None, None

    sources_raw = raw.get("sources") if isinstance(raw.get("sources"), dict) else {}
    sources = {source_id: parse_bool(sources_raw.get(source_id), True) for source_id in SOURCE_IDS}

    freshness_raw = raw.get("freshness") if isinstance(raw.get("freshness"), dict) else {}
    # Compatibility: a few experimental builds stored these at top level.
    live_age = freshness_raw.get("live_max_age_seconds", raw.get("live_max_age_seconds", 60))
    allow_last = freshness_raw.get("allow_last_known", raw.get("allow_last_known", True))
    last_age = freshness_raw.get("last_known_max_age_minutes", raw.get("last_known_max_age_minutes", 30))

    validation_raw = raw.get("validation") if isinstance(raw.get("validation"), dict) else {}
    reject_invalid = validation_raw.get("reject_invalid_coordinates", raw.get("reject_invalid_coordinates", True))
    reject_jump = validation_raw.get("reject_sudden_movement", raw.get("reject_sudden_movement", True))
    max_jump = validation_raw.get("max_jump_miles", raw.get("max_jump_miles", 100.0))
    require_recovery = validation_raw.get("require_valid_updates_after_jump", raw.get("require_valid_updates_after_jump", True))
    recovery = validation_raw.get("recovery_valid_updates", raw.get("recovery_valid_updates", 2))

    name = re.sub(r"[\x00-\x1f\x7f]", "", str(raw.get("name") or "Operations")).strip()[:64] or "Operations"
    return {
        "version": 2,
        "name": name,
        "priority": priority,
        "fallback": {"lat": fallback_lat, "lon": fallback_lon},
        "sources": sources,
        "freshness": {
            "live_max_age_seconds": clamp_int(live_age, 60, 5, 3600),
            "allow_last_known": parse_bool(allow_last, True),
            "last_known_max_age_minutes": clamp_int(last_age, 30, 1, 10080),
        },
        "validation": {
            "reject_invalid_coordinates": parse_bool(reject_invalid, True),
            "reject_sudden_movement": parse_bool(reject_jump, True),
            "max_jump_miles": round(clamp_float(max_jump, 100.0, 1.0, 20000.0), 3),
            "require_valid_updates_after_jump": parse_bool(require_recovery, True),
            "recovery_valid_updates": clamp_int(recovery, 2, 1, 10),
        },
    }


def read_priority_config() -> Dict[str, Any]:
    return normalize_config(read_json(PRIORITY_CHAIN_FILE, {}))


def write_priority_config(config: Dict[str, Any]) -> Dict[str, Any]:
    normalized = normalize_config(config)
    normalized["updated_at"] = now_iso()
    with priority_lock():
        atomic_write_json(PRIORITY_CHAIN_FILE, normalized)
        # Force the next resolver call to re-evaluate against the new order and
        # policy while retaining the previous center for transition history.
        status = read_json(PRIORITY_STATUS_FILE, {})
        if isinstance(status, dict):
            status["configuration_updated_at"] = normalized["updated_at"]
            atomic_write_json(PRIORITY_STATUS_FILE, status)
    return normalized


def priority_callsigns() -> list[str]:
    return list(read_priority_config().get("priority") or [])


def priority_callsign_configured(value: Any) -> bool:
    return normalize_callsign(value) in set(priority_callsigns())


def source_uses_priority(source_id: str, config: Optional[Dict[str, Any]] = None) -> bool:
    source = str(source_id or "").strip().lower()
    if not source:
        return True
    cfg = config or read_priority_config()
    return bool((cfg.get("sources") or {}).get(source, True))


def _parse_timestamp(value: Any) -> Optional[dt.datetime]:
    try:
        text = str(value or "").strip().replace("Z", "+00:00")
        if not text:
            return None
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return None


def _age_seconds(value: Any, now: Optional[dt.datetime] = None) -> float:
    parsed = _parse_timestamp(value)
    if not parsed:
        return float("inf")
    current = now or now_utc()
    return max(0.0, (current - parsed).total_seconds())


def _human_age(seconds: float) -> str:
    if not math.isfinite(seconds):
        return ""
    total = max(0, int(seconds))
    if total < 60:
        return f"{total} sec ago"
    minutes = total // 60
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} hr ago"
    return f"{hours // 24} d ago"


def _history_path_for_local_date(date_text: str) -> Path:
    return PRIORITY_HISTORY_DIR / f"priority-chain-resolution-{date_text}.txt"


def _append_history_locked(event: str, subject: str, details: str = "") -> None:
    _ensure_dirs()
    local_now = dt.datetime.now().astimezone()
    path = _history_path_for_local_date(local_now.strftime("%Y-%m-%d"))
    line = f"{local_now.strftime('%Y-%m-%d %H:%M:%S %z')} | {event} | {subject}"
    if details:
        line += f" | {details}"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line.rstrip() + "\n")
    try:
        os.chmod(path, 0o640)
    except Exception:
        pass


def append_history(event: str, subject: str, details: str = "") -> None:
    with priority_lock():
        _append_history_locked(event, subject, details)


def history_dates() -> list[str]:
    _ensure_dirs()
    dates: list[str] = []
    pattern = re.compile(r"^priority-chain-resolution-(\d{4}-\d{2}-\d{2})\.txt$")
    for path in PRIORITY_HISTORY_DIR.glob("priority-chain-resolution-*.txt"):
        match = pattern.match(path.name)
        if match and path.is_file():
            dates.append(match.group(1))
    return sorted(set(dates), reverse=True)


def read_history(date_text: str, max_bytes: int = 1_000_000) -> str:
    date_text = str(date_text or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_text):
        raise ValueError("Invalid history date.")
    path = _history_path_for_local_date(date_text)
    if not path.exists() or not path.is_file():
        return ""
    with path.open("rb") as handle:
        raw = handle.read(max(1, int(max_bytes)) + 1)
    if len(raw) > max_bytes:
        raw = raw[-max_bytes:]
    return raw.decode("utf-8", errors="replace")


def _record_rejection_locked(record: Dict[str, Any], callsign: str, reason: str, now: dt.datetime) -> None:
    previous_state = str(record.get("validation_state") or "")
    previous_reason = str(record.get("last_rejection_reason") or "")
    previous_logged = _parse_timestamp(record.get("last_rejection_logged_at"))
    should_log = previous_state != "rejected" or previous_reason != reason
    if previous_logged and (now - previous_logged).total_seconds() >= 60:
        should_log = True
    if should_log:
        _append_history_locked("REJECT", callsign, reason)
        record["last_rejection_logged_at"] = now.isoformat(timespec="seconds")


def update_eud_position(pos: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and persist one accepted EUD PLI position.

    Rejected coordinates never replace the last accepted point.  After a large
    jump, a configurable number of mutually consistent updates is required
    before the new location becomes authoritative.
    """
    callsign = normalize_callsign(pos.get("callsign") or pos.get("uid") or "")
    if not callsign:
        return {"accepted": False, "reason": "missing callsign"}
    lat = parse_float(pos.get("lat"))
    lon = parse_float(pos.get("lon"))
    now = now_utc()

    with priority_lock():
        cfg = read_priority_config()
        validation = cfg["validation"]
        freshness = cfg["freshness"]
        data = read_json(EUD_POSITIONS_FILE, {"positions": {}})
        if not isinstance(data, dict):
            data = {"positions": {}}
        positions = data.setdefault("positions", {})
        if not isinstance(positions, dict):
            positions = {}
            data["positions"] = positions
        record = dict(positions.get(callsign) or {})
        record["uid"] = str(pos.get("uid") or record.get("uid") or "")
        record["callsign"] = str(pos.get("callsign") or callsign)
        record["normalized_callsign"] = callsign
        record["last_raw_updated"] = now.isoformat(timespec="seconds")
        if pos.get("type"):
            record["last_type"] = str(pos.get("type"))

        rejection_reason = ""
        if not valid_coordinate(lat, lon):
            if validation["reject_invalid_coordinates"]:
                rejection_reason = "invalid latitude/longitude"
        elif validation["reject_sudden_movement"] and valid_coordinate(record.get("lat"), record.get("lon")):
            distance = haversine_miles(float(record["lat"]), float(record["lon"]), float(lat), float(lon))
            if distance > float(validation["max_jump_miles"]):
                if not validation.get("require_valid_updates_after_jump", True):
                    record.pop("pending_jump", None)
                    rejection_reason = (
                        f"position jump {distance:.1f} miles exceeded {float(validation['max_jump_miles']):g} miles"
                    )
                else:
                    pending = record.get("pending_jump") if isinstance(record.get("pending_jump"), dict) else {}
                    pending_lat = parse_float(pending.get("lat"))
                    pending_lon = parse_float(pending.get("lon"))
                    required = int(validation["recovery_valid_updates"])
                    if valid_coordinate(pending_lat, pending_lon):
                        candidate_distance = haversine_miles(float(pending_lat), float(pending_lon), float(lat), float(lon))
                    else:
                        candidate_distance = float("inf")
                    count = int(pending.get("count") or 0) + 1 if candidate_distance <= float(validation["max_jump_miles"]) else 1
                    record["pending_jump"] = {
                        "lat": lat,
                        "lon": lon,
                        "count": count,
                        "required": required,
                        "updated": now.isoformat(timespec="seconds"),
                        "distance_from_last_accepted_miles": round(distance, 3),
                    }
                    if count < required:
                        rejection_reason = (
                            f"position jump {distance:.1f} miles exceeded {float(validation['max_jump_miles']):g} miles; "
                            f"candidate confirmation {count}/{required}"
                        )
                    else:
                        # The jump has repeated consistently enough to become the
                        # new authoritative location.
                        record.pop("pending_jump", None)
                        record["last_recovery_reason"] = f"accepted after {required} consistent updates following a rejected jump"

        if rejection_reason:
            record["validation_state"] = "rejected"
            record["last_rejection_reason"] = rejection_reason
            record["last_rejected_at"] = now.isoformat(timespec="seconds")
            record["valid_streak"] = 0
            _record_rejection_locked(record, callsign, rejection_reason, now)
            positions[callsign] = record
            data["updated"] = now.isoformat(timespec="seconds")
            atomic_write_json(EUD_POSITIONS_FILE, data)
            # Re-evaluate immediately in case the rejected point belonged to the
            # active center and its previous accepted position is already stale.
            _resolve_locked(cfg, data, source_id=None, now=now)
            return {"accepted": False, "callsign": callsign, "reason": rejection_reason}

        if not valid_coordinate(lat, lon):
            # Validation is explicitly disabled.  Invalid values still cannot
            # be used by a geographic source, so retain the previous point.
            reason = "coordinates are not geographically usable"
            record["validation_state"] = "rejected"
            record["last_rejection_reason"] = reason
            record["last_rejected_at"] = now.isoformat(timespec="seconds")
            record["valid_streak"] = 0
            _record_rejection_locked(record, callsign, reason, now)
            positions[callsign] = record
            data["updated"] = now.isoformat(timespec="seconds")
            atomic_write_json(EUD_POSITIONS_FILE, data)
            _resolve_locked(cfg, data, source_id=None, now=now)
            return {"accepted": False, "callsign": callsign, "reason": reason}

        previous_updated = _parse_timestamp(record.get("updated"))
        previous_streak = int(record.get("valid_streak") or 0)
        if previous_updated and (now - previous_updated).total_seconds() <= int(freshness["live_max_age_seconds"]):
            valid_streak = previous_streak + 1
        else:
            valid_streak = 1

        was_rejected = str(record.get("validation_state") or "") == "rejected"
        record.update({
            "lat": float(lat),
            "lon": float(lon),
            "updated": now.isoformat(timespec="seconds"),
            "accepted_updated": now.isoformat(timespec="seconds"),
            "validation_state": "accepted",
            "valid_streak": valid_streak,
        })
        record.pop("pending_jump", None)
        if was_rejected:
            _append_history_locked("RECOVER", callsign, "valid position accepted")
        positions[callsign] = record
        data["updated"] = now.isoformat(timespec="seconds")
        atomic_write_json(EUD_POSITIONS_FILE, data)
        resolution = _resolve_locked(cfg, data, source_id=None, now=now)
        return {"accepted": True, "callsign": callsign, "valid_streak": valid_streak, "resolution": resolution}


def _position_entry(callsign: str, record: Dict[str, Any], cfg: Dict[str, Any], now: dt.datetime, index: int) -> Dict[str, Any]:
    freshness = cfg["freshness"]
    lat = parse_float(record.get("lat"))
    lon = parse_float(record.get("lon"))
    age = _age_seconds(record.get("updated"), now)
    raw_age = _age_seconds(record.get("last_raw_updated") or record.get("updated"), now)
    coordinate_ok = valid_coordinate(lat, lon)
    state = "offline"
    eligible = False
    if coordinate_ok and age <= int(freshness["live_max_age_seconds"]):
        state = "live"
        eligible = True
    elif coordinate_ok and freshness["allow_last_known"] and age <= int(freshness["last_known_max_age_minutes"]) * 60:
        state = "last-known"
        eligible = True

    validation_state = str(record.get("validation_state") or "")
    latest_rejected = validation_state == "rejected" and raw_age <= age
    if latest_rejected:
        # A newly rejected PLI makes this callsign immediately ineligible. The
        # previous accepted coordinate is retained for diagnostics/history, but
        # it must not hold the active center after the current EUD position has
        # failed validation. Recovery and upward return use the normal three-PLI
        # stability rule.
        eligible = False
        state = "invalid"
        display_state = "invalid"
        display_text = "Rejected update"
        reason = str(record.get("last_rejection_reason") or "invalid position")
    elif state == "live":
        display_state = "live"
        display_text = f"Live · {_human_age(age)}"
        reason = ""
    elif state == "last-known":
        display_state = "last-known"
        display_text = f"Last known · {_human_age(age)}"
        reason = ""
    else:
        display_state = "offline"
        display_text = "Offline" if record else "Not seen"
        reason = "position is older than the configured freshness policy" if record else ""

    return {
        "index": index,
        "callsign": callsign,
        "configured": True,
        "lat": lat,
        "lon": lon,
        "updated": record.get("updated", ""),
        "last_raw_updated": record.get("last_raw_updated", ""),
        "age_seconds": None if not math.isfinite(age) else round(age, 1),
        "state": state,
        "display_state": display_state,
        "display_text": display_text,
        "reason": reason,
        "eligible": eligible,
        "valid_streak": int(record.get("valid_streak") or 0),
        "validation_state": validation_state,
    }


def _fallback_resolution(cfg: Dict[str, Any], source: str = "fallback") -> Dict[str, Any]:
    fallback = cfg.get("fallback") or {}
    lat = parse_float(fallback.get("lat"))
    lon = parse_float(fallback.get("lon"))
    if valid_coordinate(lat, lon):
        return {"key": "fallback", "lat": float(lat), "lon": float(lon), "source": source, "state": "fallback"}
    return {"key": "none", "lat": None, "lon": None, "source": "none", "state": "none"}


def _resolve_locked(
    cfg: Dict[str, Any],
    positions_data: Dict[str, Any],
    source_id: Optional[str],
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    now = now or now_utc()
    positions = positions_data.get("positions") if isinstance(positions_data, dict) else {}
    positions = positions if isinstance(positions, dict) else {}
    entries: list[Dict[str, Any]] = []
    for index, callsign in enumerate(cfg.get("priority") or []):
        record = positions.get(callsign) if isinstance(positions.get(callsign), dict) else {}
        entries.append(_position_entry(callsign, record, cfg, now, index))

    # Source checkboxes select dynamic callsign tracking.  An unchecked source
    # retains the fixed fallback center so existing source operation is not
    # silently disabled.
    if source_id and not source_uses_priority(source_id, cfg):
        fallback = _fallback_resolution(cfg, source=f"fallback:{source_id}:priority-disabled")
        fallback.update({"entries": entries, "source_id": source_id, "priority_enabled_for_source": False})
        return fallback

    previous = read_json(PRIORITY_STATUS_FILE, {})
    previous = previous if isinstance(previous, dict) else {}
    previous_key = str(previous.get("active_key") or "none")
    previous_index = None
    if previous_key not in ("fallback", "none"):
        try:
            previous_index = list(cfg.get("priority") or []).index(previous_key)
        except ValueError:
            previous_index = None

    eligible_by_key = {entry["callsign"]: entry for entry in entries if entry["eligible"]}
    chosen: Optional[Dict[str, Any]] = None
    reason = ""

    if previous_key in eligible_by_key:
        current = eligible_by_key[previous_key]
        current_index = int(current["index"])
        higher_ready = [
            entry for entry in entries
            if entry["eligible"] and int(entry["index"]) < current_index and int(entry["valid_streak"]) >= UPWARD_REQUIRED_PLI
        ]
        if higher_ready:
            chosen = higher_ready[0]
            reason = f"higher-priority callsign reached {UPWARD_REQUIRED_PLI} consecutive valid PLI updates"
        else:
            chosen = current
            reason = "active callsign remains eligible"
    elif previous_key == "fallback":
        upward_ready = [
            entry for entry in entries
            if entry["eligible"] and int(entry["valid_streak"]) >= UPWARD_REQUIRED_PLI
        ]
        if upward_ready:
            chosen = upward_ready[0]
            reason = f"callsign reached {UPWARD_REQUIRED_PLI} consecutive valid PLI updates"
    elif previous_key == "none" or previous_index is None:
        # Initial resolver startup has no lower center to protect.  Select the
        # highest eligible callsign immediately.
        chosen = next((entry for entry in entries if entry["eligible"]), None)
        if chosen:
            reason = "initial highest-priority eligible callsign"
    else:
        # The active callsign became ineligible.  Moving to any lower-priority
        # eligible callsign is immediate; an upward move still requires the
        # three-PLI stability threshold.
        allowed: list[Dict[str, Any]] = []
        for entry in entries:
            if not entry["eligible"]:
                continue
            index = int(entry["index"])
            if index > int(previous_index) or (index < int(previous_index) and int(entry["valid_streak"]) >= UPWARD_REQUIRED_PLI):
                allowed.append(entry)
        if allowed:
            chosen = allowed[0]
            if int(chosen["index"]) > int(previous_index):
                reason = "active callsign became ineligible; switched downward immediately"
            else:
                reason = f"higher-priority callsign reached {UPWARD_REQUIRED_PLI} consecutive valid PLI updates"

    if chosen:
        active = {
            "key": chosen["callsign"],
            "lat": float(chosen["lat"]),
            "lon": float(chosen["lon"]),
            "source": f"{chosen['state']}:{chosen['callsign']}",
            "state": chosen["state"],
            "active_index": int(chosen["index"]),
        }
    else:
        active = _fallback_resolution(cfg)
        if active["key"] == "fallback":
            reason = reason or "no eligible priority callsign"
        else:
            reason = reason or "no eligible priority callsign or valid fallback"

    higher_pending = None
    if active["key"] not in ("fallback", "none"):
        active_index = int(active.get("active_index") or 0)
        pending_rows = [
            entry for entry in entries
            if entry["eligible"] and int(entry["index"]) < active_index and int(entry["valid_streak"]) < UPWARD_REQUIRED_PLI
        ]
        if pending_rows:
            entry = pending_rows[0]
            higher_pending = {
                "callsign": entry["callsign"],
                "valid_streak": int(entry["valid_streak"]),
                "required": UPWARD_REQUIRED_PLI,
            }
    elif active["key"] == "fallback":
        pending_rows = [entry for entry in entries if entry["eligible"] and int(entry["valid_streak"]) < UPWARD_REQUIRED_PLI]
        if pending_rows:
            entry = pending_rows[0]
            higher_pending = {
                "callsign": entry["callsign"],
                "valid_streak": int(entry["valid_streak"]),
                "required": UPWARD_REQUIRED_PLI,
            }

    changed = active["key"] != previous_key
    if changed:
        if previous_key in ("", "none"):
            _append_history_locked(
                "ACTIVE",
                active["key"],
                f"{active.get('lat')},{active.get('lon')} | {reason}",
            )
        else:
            _append_history_locked(
                "SWITCH",
                f"{previous_key} -> {active['key']}",
                f"{active.get('lat')},{active.get('lon')} | {reason}",
            )

    active_since = previous.get("active_since") if not changed else now.isoformat(timespec="seconds")
    status = {
        "version": 2,
        "name": cfg.get("name", "Operations"),
        "active_key": active["key"],
        "active_index": active.get("active_index"),
        "active_state": active["state"],
        "active_source": active["source"],
        "lat": active.get("lat"),
        "lon": active.get("lon"),
        "resolved_center": (
            f"{float(active['lat']):.6f}, {float(active['lon']):.6f}"
            if active.get("lat") is not None and active.get("lon") is not None else ""
        ),
        "reason": reason,
        "active_since": active_since or now.isoformat(timespec="seconds"),
        "updated": now.isoformat(timespec="seconds"),
        "upward_candidate": higher_pending,
        "callsigns": entries,
        "sources": cfg.get("sources") or {},
        "freshness": cfg.get("freshness") or {},
        "validation": cfg.get("validation") or {},
        "fallback": cfg.get("fallback") or {},
        "priority": cfg.get("priority") or [],
        "upward_required_pli": UPWARD_REQUIRED_PLI,
    }
    atomic_write_json(PRIORITY_STATUS_FILE, status)
    status.update({"entries": entries, "source_id": source_id, "priority_enabled_for_source": True})
    return status


def resolve_priority_center(source_id: Optional[str] = None) -> Tuple[Optional[float], Optional[float], str]:
    with priority_lock():
        cfg = read_priority_config()
        positions = read_json(EUD_POSITIONS_FILE, {"positions": {}})
        result = _resolve_locked(cfg, positions, source_id=source_id, now=now_utc())
    return result.get("lat"), result.get("lon"), str(result.get("source") or "none")


def priority_status() -> Dict[str, Any]:
    with priority_lock():
        cfg = read_priority_config()
        positions = read_json(EUD_POSITIONS_FILE, {"positions": {}})
        status = _resolve_locked(cfg, positions, source_id=None, now=now_utc())
        dates = history_dates()
    # Always expose five rows to simplify the UI while preserving ordered config.
    by_callsign = {row["callsign"]: row for row in status.get("callsigns") or []}
    rows: list[Dict[str, Any]] = []
    configured = list(cfg.get("priority") or [])
    for index in range(5):
        if index < len(configured):
            rows.append(by_callsign.get(configured[index]) or {
                "index": index,
                "callsign": configured[index],
                "configured": True,
                "display_state": "offline",
                "display_text": "Not seen",
                "eligible": False,
            })
        else:
            rows.append({
                "index": index,
                "callsign": "",
                "configured": False,
                "display_state": "offline",
                "display_text": "Not configured",
                "eligible": False,
            })
    status["callsigns"] = rows
    status["history_dates"] = dates
    status["config"] = cfg
    return status


__all__ = [
    "EUD_POSITIONS_FILE",
    "PRIORITY_CHAIN_FILE",
    "PRIORITY_HISTORY_DIR",
    "PRIORITY_STATUS_FILE",
    "SOURCE_IDS",
    "SOURCE_LABELS",
    "UPWARD_REQUIRED_PLI",
    "history_dates",
    "normalize_callsign",
    "priority_callsign_configured",
    "priority_callsigns",
    "priority_status",
    "read_history",
    "read_priority_config",
    "resolve_priority_center",
    "source_uses_priority",
    "update_eud_position",
    "valid_coordinate",
    "write_priority_config",
]
