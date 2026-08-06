#!/usr/bin/env python3
"""TAK Gateway ADS-B / Input Gateway runtime.

Polls configured aircraft sources, applies runtime ADS-B profile filters, and
publishes CoT to OTS, Direct EUD Feed, or failover direct feed.
"""
from __future__ import annotations

import json
import time
import urllib.request
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from tak_gateway_runtime_common import (
    ADSB_ENV, CORE_ENV, ADSB_STATUS, FAILOVER_STATUS,
    ensure_runtime_dirs, parse_env, bool_env, atomic_write_json, read_json, now_iso,
    resolve_adsb_center, miles_to_nm, current_adsb_range_miles, aircraft_to_cot,
    aircraft_matches_profile, send_to_direct_feed, send_to_tak_server, read_adsb_watchlist, normalize_adsb_profile
)

def log(msg: str):
    print(f"{now_iso()} {msg}", flush=True)


CENTER_CACHE = {"checked_at": 0.0, "lat": None, "lon": None, "source": "none"}
AIRCRAFT_CACHE: Dict[str, Dict[str, Any]] = {}
AIRCRAFT_CACHE_SEEN: Dict[str, float] = {}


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
    the legacy 90-second cache.  This lets freshness expiry and downward
    failover take effect before the next Airplanes.live request.
    """
    _ = refresh_seconds
    lat, lon, source = resolve_adsb_center(source_id="adsb")
    CENTER_CACHE.update({"checked_at": time.time(), "lat": lat, "lon": lon, "source": source})
    return lat, lon, source

def status(**kwargs):
    data = dict(updated=now_iso(), **kwargs)
    atomic_write_json(ADSB_STATUS, data)

def fetch_json(url: str, timeout: int, header_name: str = "", header_value: str = "") -> Dict[str, Any]:
    headers = {"User-Agent": "tak-gateway/i192"}
    if header_name and header_value:
        headers[header_name] = header_value
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(10_000_000)
    return json.loads(raw.decode("utf-8", errors="replace"))

def source_url(adsb: Dict[str, str]) -> tuple[Optional[str], str, Optional[float], Optional[float], int]:
    st = adsb.get("ADSB_SOURCE_TYPE", "disabled")
    timeout = int(adsb.get("ADSB_SOURCE_TIMEOUT_SECONDS", "10") or 10)
    if st == "airplanes_live" or adsb.get("ADSB_DYNAMIC_URL_ENABLE", "false").lower() == "true":
        center_refresh = int_env(adsb, "ADSB_CENTER_REFRESH_SECONDS", 90, 5, 3600)
        lat, lon, center_source = cached_adsb_center(center_refresh)
        if lat is None or lon is None:
            return None, "no ADS-B center available", lat, lon, 0
        miles = current_adsb_range_miles(adsb)
        radius_nm = miles_to_nm(miles)
        template = adsb.get("ADSB_SOURCE_URL") or "https://api.airplanes.live/v2/point/{lat}/{lon}/{radius_nm}"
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
        timeout = int(adsb.get("ADSB_SOURCE_TIMEOUT_SECONDS", "10") or 10)
        try:
            url, center_source, lat, lon, radius_nm = source_url(adsb)
            if not url:
                status(state="waiting-for-center", profile=profile, output=output, message=center_source)
                time.sleep(refresh)
                continue

            data = fetch_json(url, timeout, adsb.get("ADSB_SOURCE_HEADER_1_NAME", ""), adsb.get("ADSB_SOURCE_HEADER_1_VALUE", ""))
            arr_raw = aircraft_list(data)
            arr = merge_aircraft_snapshot(arr_raw, stale_seconds)
            watch = set(read_adsb_watchlist())
            filtered = [ac for ac in arr if aircraft_matches_profile(ac, profile, watch)]
            cots = []
            for ac in filtered:
                cot = aircraft_to_cot(ac, stale_seconds=stale_seconds)
                if cot:
                    cots.append(cot)
            sent_ots, sent_direct, err = publish(cots, output, core)
            status(
                state="running",
                profile=profile,
                output=output,
                url=url,
                center_source=center_source,
                center_lat=lat,
                center_lon=lon,
                radius_nm=radius_nm,
                aircraft_refresh_seconds=refresh,
                aircraft_stale_seconds=stale_seconds,
                center_refresh_seconds=int_env(adsb, "ADSB_CENTER_REFRESH_SECONDS", 90, 5, 3600),
                aircraft_received=len(arr_raw),
                aircraft_retained=len(arr),
                aircraft_published=len(cots),
                watchlist_count=len(watch),
                sent_ots=sent_ots,
                sent_direct=sent_direct,
                last_error=err,
            )
            log(f"ADS-B {profile}: received={len(arr_raw)} retained={len(arr)} published={len(cots)} ots={sent_ots} direct={sent_direct}")
        except Exception as exc:
            status(state="failed", profile=profile, output=output, last_error=str(exc))
            log(f"ERROR: {exc}")
        time.sleep(refresh)

if __name__ == "__main__":
    main()
