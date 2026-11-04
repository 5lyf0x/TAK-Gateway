#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_input_gateway as gateway
from tak_gateway_runtime_common import adsb_filter_class, adsb_operator_filter_match, aircraft_to_cot


def base_cfg() -> dict[str, str]:
    return {
        "ADSB_SOURCE_TYPE": "airplanes_live",
        "ADSB_FALLBACK_ENABLE": "true",
        "ADSB_FALLBACK_URL": "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius_nm}",
        "ADSB_PRIMARY_RETRY_SECONDS": "600",
        "ADSB_FILTER_ALTITUDE_MODE": "all",
        "ADSB_FILTER_ALTITUDE_FT": "10000",
        "ADSB_FILTER_CIVIL": "true",
        "ADSB_FILTER_GOVERNMENT": "true",
        "ADSB_FILTER_MILITARY": "true",
        "ADSB_FILTER_UNKNOWN": "true",
    }


def reset_provider_state() -> None:
    gateway.ADSB_PROVIDER_STATE.update({
        "active_provider": "",
        "fallback_active": False,
        "primary_retry_at": 0.0,
        "primary_last_error": "",
        "primary_last_failure_at": "",
        "primary_last_success_at": "",
        "secondary_last_error": "",
        "secondary_last_success_at": "",
    })


def test_valid_empty_primary_does_not_fallback() -> None:
    reset_provider_state()
    calls = []
    old = gateway.fetch_json
    try:
        def fake(url, timeout, header_name="", header_value=""):
            calls.append(url)
            return {"ac": []}
        gateway.fetch_json = fake
        data, provider, error, retry_at = gateway.fetch_public_adsb_with_fallback(
            base_cfg(), "https://api.airplanes.live/v2/point/34/-118/20", 34.0, -118.0, 20, 5
        )
    finally:
        gateway.fetch_json = old
    assert provider == gateway.PRIMARY_PROVIDER
    assert data == {"ac": []}
    assert error == ""
    assert retry_at == 0.0
    assert len(calls) == 1 and "airplanes.live" in calls[0]


def test_primary_failure_uses_secondary_and_cooldown_then_recovers() -> None:
    reset_provider_state()
    calls = []
    old = gateway.fetch_json
    try:
        def first(url, timeout, header_name="", header_value=""):
            calls.append(url)
            if "airplanes.live" in url:
                raise RuntimeError("HTTP 403 Forbidden")
            return {"ac": [{"hex": "abc123", "lat": 34.0, "lon": -118.0, "flight": "TEST"}]}
        gateway.fetch_json = first
        data, provider, error, retry_at = gateway.fetch_public_adsb_with_fallback(
            base_cfg(), "https://api.airplanes.live/v2/point/34/-118/20", 34.0, -118.0, 20, 5
        )
        assert provider == gateway.SECONDARY_PROVIDER
        assert "HTTP 403" in error
        assert retry_at > gateway.time.time()
        assert data["ac"][0]["_takgateway_provider"] == gateway.SECONDARY_PROVIDER
        assert len(calls) == 2

        calls.clear()
        data, provider, error, retry_at2 = gateway.fetch_public_adsb_with_fallback(
            base_cfg(), "https://api.airplanes.live/v2/point/34/-118/20", 34.0, -118.0, 20, 5
        )
        assert provider == gateway.SECONDARY_PROVIDER
        assert len(calls) == 1 and "adsb.lol" in calls[0]
        assert retry_at2 == retry_at

        gateway.ADSB_PROVIDER_STATE["primary_retry_at"] = 0.0
        calls.clear()
        def recovered(url, timeout, header_name="", header_value=""):
            calls.append(url)
            return {"ac": [{"hex": "def456", "lat": 34.0, "lon": -118.0, "flight": "RECOVER"}]}
        gateway.fetch_json = recovered
        data, provider, error, retry_at = gateway.fetch_public_adsb_with_fallback(
            base_cfg(), "https://api.airplanes.live/v2/point/34/-118/20", 34.0, -118.0, 20, 5
        )
        assert provider == gateway.PRIMARY_PROVIDER
        assert error == "" and retry_at == 0.0
        assert len(calls) == 1 and "airplanes.live" in calls[0]
    finally:
        gateway.fetch_json = old


def test_aircraft_type_and_altitude_filters() -> None:
    cfg = base_cfg()
    civil = {"hex": "c1", "flight": "UAL1", "lat": 34.0, "lon": -118.0, "alt_baro": 12000}
    military = {"hex": "ae1234", "flight": "RCH123", "lat": 34.0, "lon": -118.0, "alt_baro": 8000}
    government = {"hex": "g1", "flight": "LAPD1", "lat": 34.0, "lon": -118.0, "alt_baro": 5000}
    unknown = {"hex": "u1", "lat": 34.0, "lon": -118.0, "alt_baro": 3000}

    assert adsb_filter_class(civil) == "civilian"
    assert adsb_filter_class(military) == "military"
    assert adsb_filter_class(government) == "government"
    assert adsb_filter_class(unknown) == "unknown"

    cfg["ADSB_FILTER_CIVIL"] = "false"
    assert adsb_operator_filter_match(civil, cfg)[0] is False
    assert adsb_operator_filter_match(military, cfg)[0] is True
    cfg["ADSB_FILTER_CIVIL"] = "true"
    cfg["ADSB_FILTER_UNKNOWN"] = "false"
    assert adsb_operator_filter_match(unknown, cfg)[0] is False

    cfg["ADSB_FILTER_UNKNOWN"] = "true"
    cfg["ADSB_FILTER_ALTITUDE_MODE"] = "above"
    cfg["ADSB_FILTER_ALTITUDE_FT"] = "10000"
    assert adsb_operator_filter_match(civil, cfg)[0] is True
    assert adsb_operator_filter_match(military, cfg)[0] is False
    cfg["ADSB_FILTER_ALTITUDE_MODE"] = "below"
    assert adsb_operator_filter_match(government, cfg)[0] is True
    assert adsb_operator_filter_match(civil, cfg)[0] is False


def test_provider_provenance_is_preserved_in_cot() -> None:
    ac = {
        "hex": "abc123", "flight": "TEST1", "lat": 34.0, "lon": -118.0,
        "alt_baro": 10000, "gs": 200, "track": 90,
        "_takgateway_provider": "ADSB.lol",
    }
    cot = aircraft_to_cot(ac, stale_seconds=70)
    assert cot is not None
    assert 'provider="ADSB.lol"' in cot
    assert 'version="i211"' in cot



def test_explicit_filter_exclusions_are_recorded_before_live_publish() -> None:
    import tak_gateway_replay as replay
    cfg = base_cfg()
    cfg["ADSB_FILTER_CIVIL"] = "false"
    rows = [
        {"hex": "c1", "flight": "UAL1", "lat": 34.0, "lon": -118.0, "alt_baro": 12000},
        {"hex": "ae1234", "flight": "RCH123", "lat": 34.0, "lon": -118.0, "alt_baro": 8000},
    ]
    seen = []
    old = replay.record_cot
    try:
        replay.record_cot = lambda cot, source_hint="gateway": seen.append((cot, source_hint)) or True
        count = gateway._record_operator_filter_exclusions(rows, cfg, 70)
    finally:
        replay.record_cot = old
    assert count == 1
    assert len(seen) == 1 and seen[0][1] == "adsb"
    assert 'callsign="UAL1"' in seen[0][0]


def test_webgui_filter_contract() -> None:
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    for marker in (
        "Airplanes.live primary ADS-B with automatic ADSB.lol fallback",
        "ADSB_FALLBACK_URL",
        "ADSB_PRIMARY_RETRY_SECONDS",
        "adsbAltitudeModeI203",
        "adsbAltitudeValueI203",
        "adsbAltitudeUnitI203",
        "adsbFilterCivilI203",
        "adsbFilterGovernmentI203",
        "adsbFilterMilitaryI203",
        "adsbFilterUnknownI203",
        "CIV","GOV","MIL","UNK",
        "Aircraft excluded only by these controls remain eligible for Replay recording",
    ):
        assert marker in setup, marker


if __name__ == "__main__":
    test_valid_empty_primary_does_not_fallback()
    test_primary_failure_uses_secondary_and_cooldown_then_recovers()
    test_aircraft_type_and_altitude_filters()
    test_provider_provenance_is_preserved_in_cot()
    test_explicit_filter_exclusions_are_recorded_before_live_publish()
    test_webgui_filter_contract()
    print("TAK Gateway i203 ADS-B fallback and publishing-filter tests passed")
