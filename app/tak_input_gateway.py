#!/usr/bin/env python3
"""TAK Gateway ADS-B / Input Gateway runtime.

Polls configured aircraft sources, applies runtime ADS-B profile and operator
filters, and publishes CoT to OTS, Direct EUD Feed, or failover direct feed.
For the web-configured public ADS-B source, Airplanes.live is primary and
ADSB.lol is the automatic secondary provider.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from tak_gateway_runtime_common import (
    ADSB_ENV, CORE_ENV, ADSB_STATUS, FAILOVER_STATUS,
    ensure_runtime_dirs, parse_env, bool_env, atomic_write_json, now_iso,
    resolve_adsb_center, miles_to_nm, current_adsb_range_miles, aircraft_to_cot,
    aircraft_matches_profile, adsb_operator_filter_match, adsb_filter_class,
    send_to_direct_feed, send_to_tak_server, read_adsb_watchlist, normalize_adsb_profile,
)


def log(msg: str):
    print(f"{now_iso()} {msg}", flush=True)


CENTER_CACHE = {"checked_at": 0.0, "lat": None, "lon": None, "source": "none"}
AIRCRAFT_CACHE: Dict[str, Dict[str, Any]] = {}
AIRCRAFT_CACHE_SEEN: Dict[str, float] = {}
ADSB_PROVIDER_STATE: Dict[str, Any] = {
    "active_provider": "",
    "fallback_active": False,
    "primary_retry_at": 0.0,
    "primary_last_error": "",
    "primary_last_failure_at": "",
    "primary_last_success_at": "",
    "secondary_last_error": "",
    "secondary_last_success_at": "",
}

PRIMARY_PROVIDER = "Airplanes.live"
SECONDARY_PROVIDER = "ADSB.lol"
DEFAULT_PRIMARY_URL = "https://api.airplanes.live/v2/point/{lat}/{lon}/{radius_nm}"
DEFAULT_SECONDARY_URL = "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius_nm}"


def int_env(cfg: Dict[str, str], key: str, default: int, minimum: int = 1, maximum: Optional[int] = None) -> int:
    try:
        value = int(float(str(cfg.get(key, str(default))).strip()))
    except Exception:
        value = default
    value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def cached_adsb_center(refresh_seconds: int) -> tuple[Optional[float], Optional[float], str]:
    """Resolve the Priority Chain on every aircraft poll.

    Center resolution is local JSON/state work and is intentionally not held by
    the legacy 90-second cache. This lets freshness expiry and downward failover
    take effect before the next public ADS-B request.
    """
    _ = refresh_seconds
    lat, lon, source = resolve_adsb_center(source_id="adsb")
    CENTER_CACHE.update({"checked_at": time.time(), "lat": lat, "lon": lon, "source": source})
    return lat, lon, source


def status(**kwargs):
    data = dict(updated=now_iso(), **kwargs)
    atomic_write_json(ADSB_STATUS, data)


def _http_error_text(exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read(2048).decode("utf-8", errors="replace").strip()
    except Exception:
        body = ""
    compact = " ".join(body.split())[:500]
    base = f"HTTP {getattr(exc, 'code', '')} {getattr(exc, 'reason', '')}".strip()
    return f"{base}: {compact}" if compact else base


def fetch_json(url: str, timeout: int, header_name: str = "", header_value: str = "") -> Any:
    headers = {"User-Agent": "tak-gateway/i215", "Accept": "application/json"}
    if header_name and header_value:
        headers[header_name] = header_value
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(10_000_000)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(_http_error_text(exc)) from exc
    return json.loads(raw.decode("utf-8", errors="replace"))


def aircraft_response_recognized(data: Any) -> bool:
    """Recognize provider responses without treating a valid empty array as failure."""
    if isinstance(data, list):
        return True
    if not isinstance(data, dict):
        return False
    return isinstance(data.get("ac"), list) or isinstance(data.get("aircraft"), list)


def source_url(adsb: Dict[str, str]) -> tuple[Optional[str], str, Optional[float], Optional[float], int]:
    st = adsb.get("ADSB_SOURCE_TYPE", "disabled")
    if st == "airplanes_live" or adsb.get("ADSB_DYNAMIC_URL_ENABLE", "false").lower() == "true":
        center_refresh = int_env(adsb, "ADSB_CENTER_REFRESH_SECONDS", 90, 5, 3600)
        lat, lon, center_source = cached_adsb_center(center_refresh)
        if lat is None or lon is None:
            return None, "no ADS-B center available", lat, lon, 0
        miles = current_adsb_range_miles(adsb)
        radius_nm = miles_to_nm(miles)
        template = adsb.get("ADSB_SOURCE_URL") or DEFAULT_PRIMARY_URL
        url = template.replace("{lat}", f"{lat:.6f}").replace("{lon}", f"{lon:.6f}").replace("{radius_nm}", str(radius_nm))
        return url, center_source, lat, lon, radius_nm
    if st in ("dump1090_json", "readsb_json"):
        host = adsb.get("ADSB_SOURCE_HOST", "127.0.0.1")
        port = adsb.get("ADSB_SOURCE_PORT", "8080")
        path = adsb.get("ADSB_SOURCE_PATH", "/data/aircraft.json")
        return f"http://{host}:{port}{path}", "fixed-local", None, None, 0
    if st == "generic_json_url":
        return adsb.get("ADSB_SOURCE_URL", ""), "fixed-url", None, None, 0
    return None, f"unsupported source type: {st}", None, None, 0


def fallback_url(adsb: Dict[str, str], lat: Optional[float], lon: Optional[float], radius_nm: int) -> str:
    if lat is None or lon is None:
        return ""
    template = adsb.get("ADSB_FALLBACK_URL") or DEFAULT_SECONDARY_URL
    return template.replace("{lat}", f"{lat:.6f}").replace("{lon}", f"{lon:.6f}").replace("{radius_nm}", str(radius_nm))


def _set_provider_on_rows(data: Any, provider: str) -> Any:
    """Attach internal provider provenance without changing upstream fields."""
    if isinstance(data, dict):
        for key in ("ac", "aircraft"):
            rows = data.get(key)
            if isinstance(rows, list):
                for item in rows:
                    if isinstance(item, dict):
                        item["_takgateway_provider"] = provider
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                item["_takgateway_provider"] = provider
    return data


def fetch_public_adsb_with_fallback(
    adsb: Dict[str, str], primary_url: str, lat: Optional[float], lon: Optional[float], radius_nm: int, timeout: int
) -> tuple[Any, str, str, float]:
    """Fetch public ADS-B with Airplanes.live primary and ADSB.lol fallback.

    Any transport/TLS/timeout/non-2xx/invalid-JSON/unrecognized primary response
    activates the secondary. A recognized empty aircraft array is success. While
    fallback is active, Airplanes.live is probed only every configured recovery
    interval (10 minutes by default).
    """
    now = time.time()
    retry_seconds = int_env(adsb, "ADSB_PRIMARY_RETRY_SECONDS", 600, 60, 86400)
    primary_due = now >= float(ADSB_PROVIDER_STATE.get("primary_retry_at") or 0.0)
    errors: List[str] = []

    if primary_due:
        try:
            data = fetch_json(
                primary_url,
                timeout,
                adsb.get("ADSB_SOURCE_HEADER_1_NAME", ""),
                adsb.get("ADSB_SOURCE_HEADER_1_VALUE", ""),
            )
            if not aircraft_response_recognized(data):
                raise RuntimeError("ADS-B upstream returned an unrecognized response")
            ADSB_PROVIDER_STATE.update({
                "active_provider": PRIMARY_PROVIDER,
                "fallback_active": False,
                "primary_retry_at": 0.0,
                "primary_last_error": "",
                "primary_last_success_at": now_iso(),
            })
            return _set_provider_on_rows(data, PRIMARY_PROVIDER), PRIMARY_PROVIDER, "", 0.0
        except Exception as exc:
            primary_error = str(exc)
            errors.append(f"{PRIMARY_PROVIDER}: {primary_error}")
            ADSB_PROVIDER_STATE.update({
                "primary_last_error": primary_error,
                "primary_last_failure_at": now_iso(),
                "primary_retry_at": time.time() + retry_seconds,
            })
    else:
        primary_error = str(ADSB_PROVIDER_STATE.get("primary_last_error") or "primary recovery cooldown")
        if primary_error:
            errors.append(f"{PRIMARY_PROVIDER}: {primary_error}")

    if not bool_env(adsb.get("ADSB_FALLBACK_ENABLE"), True):
        raise RuntimeError("; ".join(errors) or "ADS-B primary unavailable and fallback disabled")

    secondary_url = fallback_url(adsb, lat, lon, radius_nm)
    if not secondary_url:
        raise RuntimeError("; ".join(errors + [f"{SECONDARY_PROVIDER}: no ADS-B center available"]))
    try:
        data = fetch_json(secondary_url, timeout)
        if not aircraft_response_recognized(data):
            raise RuntimeError("ADS-B upstream returned an unrecognized response")
        ADSB_PROVIDER_STATE.update({
            "active_provider": SECONDARY_PROVIDER,
            "fallback_active": True,
            "secondary_last_error": "",
            "secondary_last_success_at": now_iso(),
        })
        return (
            _set_provider_on_rows(data, SECONDARY_PROVIDER),
            SECONDARY_PROVIDER,
            "; ".join(errors),
            float(ADSB_PROVIDER_STATE.get("primary_retry_at") or 0.0),
        )
    except Exception as exc:
        secondary_error = str(exc)
        ADSB_PROVIDER_STATE["secondary_last_error"] = secondary_error
        errors.append(f"{SECONDARY_PROVIDER}: {secondary_error}")
        raise RuntimeError("; ".join(errors)) from exc


def aircraft_list(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, dict):
        for key in ("ac", "aircraft"):
            arr = data.get(key)
            if isinstance(arr, list):
                return [x for x in arr if isinstance(x, dict)]
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    return []


def merge_aircraft_snapshot(arr: List[Dict[str, Any]], retain_seconds: int) -> List[Dict[str, Any]]:
    """Keep recently observed aircraft through temporary incomplete source snapshots."""
    now = time.time()
    for ac in arr:
        ident = str(ac.get("hex") or ac.get("icao") or "").strip().upper()
        if ident:
            AIRCRAFT_CACHE[ident] = dict(ac)
            AIRCRAFT_CACHE_SEEN[ident] = now
    cutoff = now - max(10, retain_seconds)
    for ident in list(AIRCRAFT_CACHE):
        if AIRCRAFT_CACHE_SEEN.get(ident, 0) < cutoff:
            AIRCRAFT_CACHE.pop(ident, None)
            AIRCRAFT_CACHE_SEEN.pop(ident, None)
    return list(AIRCRAFT_CACHE.values())


def publish(cots: List[str], output: str, core: Dict[str, str]) -> tuple[int, int, str]:
    sent_ots = 0
    sent_direct = 0
    last_error = ""
    ots_failed = False

    def send_all_ots() -> bool:
        nonlocal sent_ots, last_error
        ok_all = True
        for cot in cots:
            ok, msg = send_to_tak_server(cot, core)
            if ok:
                sent_ots += 1
            else:
                ok_all = False
                last_error = msg
                break
        return ok_all

    def send_all_direct():
        nonlocal sent_direct, last_error
        for cot in cots:
            ok, msg = send_to_direct_feed(cot)
            if ok:
                sent_direct += 1
            else:
                last_error = msg

    if output == "disabled":
        return 0, 0, "output disabled"
    if output == "direct-feed":
        send_all_direct()
    elif output == "tak-server":
        if not send_all_ots():
            ots_failed = True
    elif output == "failover-direct-feed":
        if not send_all_ots():
            ots_failed = True
            send_all_direct()
    else:
        last_error = f"unknown output mode: {output}"

    atomic_write_json(FAILOVER_STATUS, {
        "updated": now_iso(),
        "output": output,
        "ots_failed": ots_failed,
        "sent_ots": sent_ots,
        "sent_direct": sent_direct,
        "last_error": last_error,
    })
    return sent_ots, sent_direct, last_error


def _record_operator_filter_exclusions(rows: List[Dict[str, Any]], cfg: Dict[str, str], stale_seconds: int) -> int:
    """Preserve rows hidden only by the new operator filter in Replay.

    Published rows continue through the established output recorder. Recording
    only filter-excluded rows here avoids duplicate live-output writes while
    ensuring a temporary display/publishing filter does not erase history.
    """
    recorded = 0
    try:
        from tak_gateway_replay import record_cot
    except Exception:
        return 0
    for ac in rows:
        matched, _reason = adsb_operator_filter_match(ac, cfg)
        if matched:
            continue
        cot = aircraft_to_cot(ac, stale_seconds=stale_seconds)
        if cot and record_cot(cot, source_hint="adsb"):
            recorded += 1
    return recorded


def _filter_counts(rows: List[Dict[str, Any]], cfg: Dict[str, str]) -> tuple[List[Dict[str, Any]], Dict[str, int]]:
    kept: List[Dict[str, Any]] = []
    counts = {
        "civilian": 0,
        "government": 0,
        "military": 0,
        "unknown": 0,
        "altitude": 0,
        "total": 0,
    }
    for ac in rows:
        matched, reason = adsb_operator_filter_match(ac, cfg)
        if matched:
            kept.append(ac)
            continue
        counts["total"] += 1
        if reason.startswith("class:"):
            cls = reason.split(":", 1)[1]
            if cls in counts:
                counts[cls] += 1
        elif reason.startswith("altitude:"):
            counts["altitude"] += 1
    return kept, counts


def _provider_status_message(provider: str, primary_error: str, retry_at: float) -> str:
    if provider != SECONDARY_PROVIDER:
        return ""
    remaining = max(0, int(retry_at - time.time())) if retry_at else 0
    minutes, seconds = divmod(remaining, 60)
    retry_text = f"{minutes}m {seconds:02d}s" if remaining else "next cycle"
    reason = primary_error or "primary provider unavailable"
    return f"ADSB.lol fallback active. Airplanes.live: {reason}. Next primary probe: {retry_text}."


def main():
    ensure_runtime_dirs()
    while True:
        adsb = parse_env(ADSB_ENV)
        core = parse_env(CORE_ENV)
        enabled = bool_env(adsb.get("ADSB_ENABLE", "false"))
        refresh = int_env(adsb, "ADSB_SOURCE_REFRESH_SECONDS", 10, 1, 3600)
        stale_seconds = int_env(adsb, "ADSB_AIRCRAFT_STALE_SECONDS", 70, 10, 86400)
        if not enabled:
            status(state="disabled", message="ADS-B disabled by config")
            time.sleep(30)
            continue

        profile = normalize_adsb_profile(adsb.get("ADSB_PROFILE", "all"))
        output = adsb.get("ADSB_OUTPUT", "failover-direct-feed").strip().lower()
        timeout = int_env(adsb, "ADSB_SOURCE_TIMEOUT_SECONDS", 10, 1, 120)
        try:
            url, center_source, lat, lon, radius_nm = source_url(adsb)
            if not url:
                status(state="waiting-for-center", profile=profile, output=output, message=center_source)
                time.sleep(refresh)
                continue

            source_type = str(adsb.get("ADSB_SOURCE_TYPE") or "").strip().lower()
            public_auto = source_type == "airplanes_live" or adsb.get("ADSB_DYNAMIC_URL_ENABLE", "false").lower() == "true"
            primary_error = ""
            primary_retry_at = 0.0
            provider = str(adsb.get("ADSB_SOURCE_NAME") or source_type or "ADS-B")
            if public_auto:
                data, provider, primary_error, primary_retry_at = fetch_public_adsb_with_fallback(
                    adsb, url, lat, lon, radius_nm, timeout
                )
                active_url = url if provider == PRIMARY_PROVIDER else fallback_url(adsb, lat, lon, radius_nm)
            else:
                data = fetch_json(url, timeout, adsb.get("ADSB_SOURCE_HEADER_1_NAME", ""), adsb.get("ADSB_SOURCE_HEADER_1_VALUE", ""))
                active_url = url
                _set_provider_on_rows(data, provider)

            arr_raw = aircraft_list(data)
            arr = merge_aircraft_snapshot(arr_raw, stale_seconds)
            watch = set(read_adsb_watchlist())
            profiled = [ac for ac in arr if aircraft_matches_profile(ac, profile, watch)]
            replay_filter_recorded = _record_operator_filter_exclusions(profiled, adsb, stale_seconds)
            filtered, filter_counts = _filter_counts(profiled, adsb)

            cots = []
            for ac in filtered:
                cot = aircraft_to_cot(ac, stale_seconds=stale_seconds)
                if cot:
                    cots.append(cot)
            sent_ots, sent_direct, err = publish(cots, output, core)
            provider_message = _provider_status_message(provider, primary_error, primary_retry_at)
            status(
                state="running",
                profile=profile,
                output=output,
                url=active_url,
                center_source=center_source,
                center_lat=lat,
                center_lon=lon,
                radius_nm=radius_nm,
                aircraft_refresh_seconds=refresh,
                aircraft_stale_seconds=stale_seconds,
                center_refresh_seconds=int_env(adsb, "ADSB_CENTER_REFRESH_SECONDS", 90, 5, 3600),
                aircraft_received=len(arr_raw),
                aircraft_retained=len(arr),
                aircraft_profile_matched=len(profiled),
                aircraft_filter_excluded=filter_counts["total"],
                aircraft_filter_excluded_altitude=filter_counts["altitude"],
                aircraft_filter_excluded_civil=filter_counts["civilian"],
                aircraft_filter_excluded_government=filter_counts["government"],
                aircraft_filter_excluded_military=filter_counts["military"],
                aircraft_filter_excluded_unknown=filter_counts["unknown"],
                aircraft_published=len(cots),
                replay_filter_exclusions_recorded=replay_filter_recorded,
                watchlist_count=len(watch),
                active_provider=provider,
                primary_provider=PRIMARY_PROVIDER if public_auto else provider,
                fallback_provider=SECONDARY_PROVIDER if public_auto else "",
                fallback_active=(provider == SECONDARY_PROVIDER),
                primary_last_error=primary_error,
                primary_retry_at=primary_retry_at,
                message=provider_message,
                sent_ots=sent_ots,
                sent_direct=sent_direct,
                last_error=err,
            )
            log(
                f"ADS-B {profile}: provider={provider} received={len(arr_raw)} retained={len(arr)} "
                f"profiled={len(profiled)} filter_excluded={filter_counts['total']} published={len(cots)} "
                f"ots={sent_ots} direct={sent_direct}"
            )
        except Exception as exc:
            state = dict(ADSB_PROVIDER_STATE)
            status(
                state="failed",
                profile=profile,
                output=output,
                active_provider=state.get("active_provider") or "",
                fallback_active=bool(state.get("fallback_active")),
                primary_last_error=state.get("primary_last_error") or "",
                primary_retry_at=state.get("primary_retry_at") or 0.0,
                last_error=str(exc),
            )
            log(f"ERROR: {exc}")
        time.sleep(refresh)


if __name__ == "__main__":
    main()
