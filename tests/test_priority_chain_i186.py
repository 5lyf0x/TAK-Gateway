#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import tak_gateway_priority_chain as priority
import tak_direct_feed as direct


def configure_paths(monkeypatch, tmp_path: Path) -> None:
    state = tmp_path / "state"
    logs = tmp_path / "logs"
    monkeypatch.setattr(priority, "STATE_DIR", state)
    monkeypatch.setattr(priority, "LOG_DIR", logs)
    monkeypatch.setattr(priority, "PRIORITY_CHAIN_FILE", state / "adsb-center.json")
    monkeypatch.setattr(priority, "EUD_POSITIONS_FILE", state / "eud-positions.json")
    monkeypatch.setattr(priority, "PRIORITY_STATUS_FILE", state / "priority-chain-status.json")
    monkeypatch.setattr(priority, "PRIORITY_LOCK_FILE", state / "priority-chain.lock")
    monkeypatch.setattr(priority, "PRIORITY_HISTORY_DIR", logs / "priority-chain-history")


def base_config(**overrides):
    config = {
        "name": "Operations",
        "priority": ["OPS-LEAD", "OPS-BACKUP"],
        "fallback": {"lat": 34.625781, "lon": -116.823463},
        "sources": {source_id: True for source_id in priority.SOURCE_IDS},
        "freshness": {
            "live_max_age_seconds": 60,
            "allow_last_known": True,
            "last_known_max_age_minutes": 30,
        },
        "validation": {
            "reject_invalid_coordinates": True,
            "reject_sudden_movement": True,
            "max_jump_miles": 100,
            "require_valid_updates_after_jump": True,
            "recovery_valid_updates": 2,
        },
    }
    for key, value in overrides.items():
        config[key] = value
    return config


def pli(callsign: str, lat: float, lon: float):
    return {"uid": f"ANDROID-{callsign}", "callsign": callsign, "type": "a-f-G-U-C-I", "lat": lat, "lon": lon}


def rewrite_position_time(path: Path, callsign: str, seconds_ago: int) -> None:
    data = json.loads(path.read_text())
    stamp = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=seconds_ago)).isoformat(timespec="seconds")
    data["positions"][callsign]["updated"] = stamp
    data["positions"][callsign]["accepted_updated"] = stamp
    path.write_text(json.dumps(data))


def test_config_normalization_and_source_defaults(monkeypatch, tmp_path):
    configure_paths(monkeypatch, tmp_path)
    saved = priority.write_priority_config({
        "name": "  Field Ops  ",
        "priority": [" alpha ", "BRAVO", "alpha", "charlie", "delta", "echo", "foxtrot"],
        "fallback": {"lat": "34.5", "lon": "-117.1"},
    })
    assert saved["name"] == "Field Ops"
    assert saved["priority"] == ["ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO"]
    assert saved["fallback"] == {"lat": 34.5, "lon": -117.1}
    assert set(saved["sources"]) == set(priority.SOURCE_IDS)
    assert all(saved["sources"].values())


def test_initial_selection_downward_immediate_and_upward_requires_three_pli(monkeypatch, tmp_path):
    configure_paths(monkeypatch, tmp_path)
    priority.write_priority_config(base_config(freshness={
        "live_max_age_seconds": 60,
        "allow_last_known": False,
        "last_known_max_age_minutes": 30,
    }))

    first = priority.update_eud_position(pli("OPS-LEAD", 34.1, -117.1))
    assert first["accepted"]
    assert priority.priority_status()["active_key"] == "OPS-LEAD"

    # A valid lower-priority callsign does not displace the active higher one.
    priority.update_eud_position(pli("OPS-BACKUP", 34.2, -117.2))
    assert priority.priority_status()["active_key"] == "OPS-LEAD"

    # A rejected current PLI makes the active center invalid immediately.
    rejected = priority.update_eud_position(pli("OPS-LEAD", 95.0, -117.1))
    assert not rejected["accepted"]
    assert priority.priority_status()["active_key"] == "OPS-BACKUP"

    # Restored higher priority must remain valid for three consecutive PLI updates.

    priority.update_eud_position(pli("OPS-LEAD", 34.1001, -117.1001))
    assert priority.priority_status()["active_key"] == "OPS-BACKUP"
    priority.update_eud_position(pli("OPS-LEAD", 34.1002, -117.1002))
    assert priority.priority_status()["active_key"] == "OPS-BACKUP"
    priority.update_eud_position(pli("OPS-LEAD", 34.1003, -117.1003))
    assert priority.priority_status()["active_key"] == "OPS-LEAD"


def test_last_known_policy_and_fallback(monkeypatch, tmp_path):
    configure_paths(monkeypatch, tmp_path)
    priority.write_priority_config(base_config(
        priority=["OPS-LEAD"],
        freshness={
            "live_max_age_seconds": 5,
            "allow_last_known": True,
            "last_known_max_age_minutes": 1,
        },
    ))
    priority.update_eud_position(pli("OPS-LEAD", 34.1, -117.1))
    rewrite_position_time(priority.EUD_POSITIONS_FILE, "OPS-LEAD", 10)
    status = priority.priority_status()
    assert status["active_key"] == "OPS-LEAD"
    assert status["active_state"] == "last-known"

    rewrite_position_time(priority.EUD_POSITIONS_FILE, "OPS-LEAD", 70)
    status = priority.priority_status()
    assert status["active_key"] == "fallback"
    assert status["resolved_center"] == "34.625781, -116.823463"


def test_invalid_and_jump_validation_with_recovery(monkeypatch, tmp_path):
    configure_paths(monkeypatch, tmp_path)
    priority.write_priority_config(base_config(priority=["OPS-LEAD"]))
    assert priority.update_eud_position(pli("OPS-LEAD", 34.0, -117.0))["accepted"]

    invalid = priority.update_eud_position(pli("OPS-LEAD", 95.0, -117.0))
    assert not invalid["accepted"]
    assert "invalid" in invalid["reason"]

    jump1 = priority.update_eud_position(pli("OPS-LEAD", 40.0, -100.0))
    assert not jump1["accepted"]
    assert "candidate confirmation 1/2" in jump1["reason"]
    jump2 = priority.update_eud_position(pli("OPS-LEAD", 40.0001, -100.0001))
    assert jump2["accepted"]

    data = json.loads(priority.EUD_POSITIONS_FILE.read_text())
    assert data["positions"]["OPS-LEAD"]["lat"] == pytest.approx(40.0001)


def test_unchecked_source_uses_fixed_fallback(monkeypatch, tmp_path):
    configure_paths(monkeypatch, tmp_path)
    cfg = base_config(priority=["OPS-LEAD"])
    cfg["sources"]["nws"] = False
    priority.write_priority_config(cfg)
    priority.update_eud_position(pli("OPS-LEAD", 34.1, -117.1))

    dynamic = priority.resolve_priority_center("adsb")
    fixed = priority.resolve_priority_center("nws")
    assert dynamic[:2] == pytest.approx((34.1, -117.1))
    assert fixed[:2] == pytest.approx((34.625781, -116.823463))
    assert "priority-disabled" in fixed[2]


def test_daily_history_files(monkeypatch, tmp_path):
    configure_paths(monkeypatch, tmp_path)
    priority.write_priority_config(base_config(priority=["OPS-LEAD"]))
    priority.update_eud_position(pli("OPS-LEAD", 34.1, -117.1))
    dates = priority.history_dates()
    assert dates
    text = priority.read_history(dates[0])
    assert "ACTIVE" in text
    assert "OPS-LEAD" in text
    with pytest.raises(ValueError):
        priority.read_history("../../etc/passwd")


def test_direct_feed_limited_priority_pli_path(monkeypatch):
    cot = b'<event version="2.0" uid="ANDROID-OPS" type="a-f-G-U-C-I"><point lat="34" lon="-117" hae="0" ce="10" le="10"/><detail><contact callsign="OPS-LEAD"/></detail></event>'
    seen = []
    monkeypatch.setattr(direct, "priority_callsign_configured", lambda value: value == "OPS-LEAD")
    monkeypatch.setattr(direct, "update_eud_position", lambda pos: seen.append(pos) or {"accepted": True})
    assert direct.process_priority_position_cot(cot, "127.0.0.1:1")
    assert seen and seen[0]["callsign"] == "OPS-LEAD"

    ignored = cot.replace(b"OPS-LEAD", b"OTHER")
    assert not direct.process_priority_position_cot(ignored, "127.0.0.1:1")
    assert len(seen) == 1


def test_web_form_round_trip_and_final_card_contract(monkeypatch, tmp_path):
    configure_paths(monkeypatch, tmp_path)
    import tak_gateway_setup_web as web

    fields = {
        "PRIORITY_CHAIN_NAME": "Unified Operations",
        "PRIORITY_FALLBACK_LATLON": "34.500000, -117.250000",
        "PRIORITY_CALLSIGN_1": "lead-one",
        "PRIORITY_CALLSIGN_2": "backup-two",
        "PRIORITY_LIVE_MAX_AGE_SECONDS": "75",
        "PRIORITY_ALLOW_LAST_KNOWN": "true",
        "PRIORITY_LAST_KNOWN_MAX_AGE_MINUTES": "45",
        "PRIORITY_REJECT_INVALID_COORDINATES": "true",
        "PRIORITY_REJECT_SUDDEN_MOVEMENT": "true",
        "PRIORITY_MAX_JUMP_MILES": "125",
        "PRIORITY_REQUIRE_VALID_UPDATES_AFTER_JUMP": "true",
        "PRIORITY_RECOVERY_VALID_UPDATES": "3",
    }
    for source_id in priority.SOURCE_IDS:
        fields[f"PRIORITY_SOURCE_{source_id.upper()}"] = "true" if source_id != "ais" else "false"

    saved = web.priority_chain_config_from_fields(fields)
    assert saved["name"] == "Unified Operations"
    assert saved["priority"] == ["LEAD-ONE", "BACKUP-TWO"]
    assert saved["sources"]["ais"] is False
    assert saved["freshness"]["live_max_age_seconds"] == 75
    assert saved["freshness"]["last_known_max_age_minutes"] == 45

    html = web.priority_chain_card_html("test-token")
    for text in (
        "Priority Callsigns", "Current Active Center", "Resolved Center",
        "Live position maximum age (seconds)", "Last-known maximum age (minutes)",
        "Reject sudden movement over (miles)", "Recent Resolution History",
        "priorityCopyFallback", "priorityChooseFallbackMap", "priorityViewResolvedMap",
    ):
        assert text in html
    for label in priority.SOURCE_LABELS.values():
        assert label in html
    assert "TAK Server / OTS" not in html  # The separate OTS card remains outside this card.

    with pytest.raises(ValueError):
        web.priority_chain_config_from_fields({**fields, "PRIORITY_FALLBACK_LATLON": "not-a-coordinate"})


def test_jump_recovery_can_be_disabled(monkeypatch, tmp_path):
    configure_paths(monkeypatch, tmp_path)
    cfg = base_config(priority=["OPS-LEAD"])
    cfg["validation"]["require_valid_updates_after_jump"] = False
    priority.write_priority_config(cfg)
    assert priority.update_eud_position(pli("OPS-LEAD", 34.0, -117.0))["accepted"]
    first = priority.update_eud_position(pli("OPS-LEAD", 40.0, -100.0))
    second = priority.update_eud_position(pli("OPS-LEAD", 40.0001, -100.0001))
    assert not first["accepted"] and not second["accepted"]
    data = json.loads(priority.EUD_POSITIONS_FILE.read_text())
    assert data["positions"]["OPS-LEAD"]["lat"] == pytest.approx(34.0)


def test_nifc_source_checkbox_controls_dynamic_vs_manual_center(monkeypatch):
    import tak_external_sources as ext

    monkeypatch.setattr(ext, "source_uses_priority", lambda source_id: True)
    monkeypatch.setattr(ext, "resolve_adsb_center", lambda source_id=None: (34.1, -117.1, f"dynamic:{source_id}"))
    dynamic = ext.resolve_nifc_center({"EXTSRC_NIFC_FIRE_PERIMETERS_CENTER_LATLON": "35.0,-118.0"})
    assert dynamic[:3] == (34.1, -117.1, "dynamic:nifc")
    assert dynamic[3]["priority_chain_selected"] is True

    monkeypatch.setattr(ext, "source_uses_priority", lambda source_id: False)
    manual = ext.resolve_nifc_center({"EXTSRC_NIFC_FIRE_PERIMETERS_CENTER_LATLON": "35.0,-118.0"})
    assert manual[:3] == (35.0, -118.0, "manual-nifc")
    assert manual[3]["priority_chain_selected"] is False
