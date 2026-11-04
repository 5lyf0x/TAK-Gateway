#!/usr/bin/env python3
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import tak_gateway_priority_chain as priority
import tak_gateway_setup_web as web
import tak_gateway_basemaps as basemaps


def configure_paths(monkeypatch, tmp_path):
    etc = tmp_path / "etc"
    state = tmp_path / "state"
    logs = tmp_path / "logs"
    for path in (etc, state, logs):
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(priority, "ETC_DIR", etc)
    monkeypatch.setattr(priority, "STATE_DIR", state)
    monkeypatch.setattr(priority, "LOG_DIR", logs)
    monkeypatch.setattr(priority, "PRIORITY_CHAIN_FILE", state / "adsb-center.json")
    monkeypatch.setattr(priority, "EUD_POSITIONS_FILE", state / "eud-positions.json")
    monkeypatch.setattr(priority, "PRIORITY_STATUS_FILE", state / "priority-chain-status.json")
    monkeypatch.setattr(priority, "PRIORITY_LOCK_FILE", state / "priority-chain.lock")
    monkeypatch.setattr(priority, "PRIORITY_HISTORY_DIR", logs / "priority-chain-history")


def form_fields():
    fields = {
        "PRIORITY_CHAIN_NAME": "Operations",
        "PRIORITY_FALLBACK_LATLON": "34.625781, -116.823463",
        "PRIORITY_CALLSIGN_1": "SlyFox",
        "PRIORITY_CALLSIGN_2": "darkTEK",
        "PRIORITY_CALLSIGN_3": "ZeroCool",
        "PRIORITY_LIVE_MAX_AGE_SECONDS": "60",
        "PRIORITY_ALLOW_LAST_KNOWN": "true",
        "PRIORITY_LAST_KNOWN_MAX_AGE_MINUTES": "30",
        "PRIORITY_REJECT_INVALID_COORDINATES": "true",
        "PRIORITY_REJECT_SUDDEN_MOVEMENT": "true",
        "PRIORITY_MAX_JUMP_MILES": "100",
        "PRIORITY_REQUIRE_VALID_UPDATES_AFTER_JUMP": "true",
        "PRIORITY_RECOVERY_VALID_UPDATES": "2",
    }
    for source_id in priority.SOURCE_IDS:
        fields[f"PRIORITY_SOURCE_{source_id.upper()}"] = "true"
    return fields


def test_lowercase_gui_and_case_insensitive_backend(monkeypatch, tmp_path):
    configure_paths(monkeypatch, tmp_path)
    saved = web.priority_chain_config_from_fields(form_fields())
    # Internal storage remains canonical and case-insensitive.
    assert saved["priority"] == ["SLYFOX", "DARKTEK", "ZEROCOOL"]
    assert priority.priority_callsign_configured("slyfox")
    assert priority.priority_callsign_configured("SLYFOX")
    assert priority.priority_callsign_configured("SlYfOx")

    html = web.priority_chain_card_html("test-token")
    assert 'value="slyfox"' in html
    assert 'value="darktek"' in html
    assert 'value="zerocool"' in html
    assert 'value="SLYFOX"' not in html


def test_priority_chain_drag_and_map_contract():
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    js = (APP / "priority_chain_card.js").read_text()

    assert 'class="priority-drag-handle"' in setup
    assert 'draggable="true"' in setup
    assert "dragstart" in js and "dragover" in js and "dragend" in js
    assert "renumberCallsignRows" in js
    assert "input.name = 'PRIORITY_CALLSIGN_'" in js
    assert "toLowerCase()" in js

    assert "var mapViews = {select:null, view:null};" in js
    assert "localStorage" not in js
    assert "sessionStorage" not in js
    assert "DEFAULT_MAP_ZOOM = 8" in js
    assert "TILE_CACHE_LIMIT_BYTES = 20 * 1024 * 1024" in js
    assert "PREFETCH_CONCURRENCY = 2" in js
    assert "window.addEventListener('load', start" in js
    assert "window.requestIdleCallback(startMapPrecache" in js
    assert "tileGrid(point, DEFAULT_MAP_ZOOM" in js
    assert "tiles.innerHTML = ''" not in js
    assert "window.requestAnimationFrame(renderMapNow)" in js
    assert "latestDesiredNodeKeys" in js
    assert "fetchTile(spec.cacheKey, spec.url)" in js
    assert "URL.revokeObjectURL" in js


def test_priority_chain_layout_and_stepper_contract():
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    assert ".priority-field-actions { display:grid; gap:6px; }" in setup
    assert ".priority-inline-actions { display:flex; justify-content:flex-end;" in setup
    assert "priority-fallback-actions" in setup
    assert ".priority-status-value { color:#f2f7f8; font-size:14px;" in setup
    assert ".priority-group input[type=number]::-webkit-inner-spin-button" in setup
    assert "opacity:1; margin:0; padding:0;" in setup


def test_disposable_tile_cache_write_does_not_fsync(monkeypatch, tmp_path):
    target = tmp_path / "cache" / "tile.png"

    def fail_fsync(_fd):
        raise AssertionError("per-tile fsync must not be called")

    monkeypatch.setattr(basemaps.os, "fsync", fail_fsync)
    basemaps.write_cache(target, b"tile-bytes")
    assert target.read_bytes() == b"tile-bytes"
    assert not list(target.parent.glob(".*.tmp"))


def test_release_manifest_has_current_tests():
    manifest = (ROOT / "MANIFEST.md").read_text()
    # This assertion becomes active after release manifest generation.
    assert "tests/test_priority_chain_i187.py" in manifest
    assert "tests/test_release_i197.py" in manifest


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__]))
