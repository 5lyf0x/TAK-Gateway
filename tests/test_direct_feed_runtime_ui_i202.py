#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import tak_gateway_setup_web as web


def _render(monkeypatch, status):
    monkeypatch.setattr(web, "service_exists", lambda _name: True)
    monkeypatch.setattr(web, "service_active", lambda _name: True)
    monkeypatch.setattr(web, "port_listening", lambda _port: True)
    monkeypatch.setattr(web, "read_json_file", lambda *_args, **_kwargs: dict(status))
    return web.direct_status_html({
        "DIRECT_FEED_ENABLE": "true",
        "DIRECT_FEED_PORT": "4242",
        "DIRECT_FEED_EUD_PLI_RELAY_ENABLE": "true",
        "DIRECT_FEED_EUD_PLI_FAILOVER_ENABLE": "true",
    })


def test_direct_feed_runtime_uses_grouped_tables(monkeypatch):
    html = _render(monkeypatch, {
        "client_count": 1,
        "eud_pli_failover_mode": "OTS Primary",
        "ots_observer_state": "connected",
        "ots_observer_eud_count": 2,
        "eud_pli_cache_count": 1,
        "eud_pli_relay_count": 7,
        "eud_pli_ots_duplicate_suppressed_count": 9,
    })
    assert 'class="runtime-groups"' in html
    assert html.count('class="runtime-group"') == 3
    assert '<div class="runtime-group-title">Service</div>' in html
    assert '<div class="runtime-group-title">PLI Relay</div>' in html
    assert '<div class="runtime-group-title">OTS Observer</div>' in html
    for label in (
        "Installed", "Running", "Listening", "Clients", "EUD PLI Relay",
        "PLI Failover", "Cached EUDs", "Direct Deliveries",
        "OTS Duplicates Suppressed", "Observer", "OTS EUDs",
    ):
        assert label in html
    assert 'runtime-value-mode">OTS Primary<' in html
    assert 'runtime-value-ok">connected<' in html
    assert 'runtime-number">9<' in html
    assert "Installed: Yes - Running: Yes" not in html


def test_direct_feed_runtime_state_badges(monkeypatch):
    html = _render(monkeypatch, {
        "client_count": 0,
        "eud_pli_failover_mode": "Transition",
        "ots_observer_state": "reconnecting",
        "ots_observer_eud_count": 0,
        "eud_pli_cache_count": 0,
        "eud_pli_relay_count": 0,
        "eud_pli_ots_duplicate_suppressed_count": 0,
    })
    assert 'runtime-value-warn">Transition<' in html
    assert 'runtime-value-warn">reconnecting<' in html


def test_i202_runtime_table_css_contract():
    setup = (ROOT / "app" / "tak_gateway_setup_web.py").read_text()
    for marker in (
        ".runtime-groups { display:grid;",
        "grid-template-columns:.86fr 1.35fr .86fr",
        ".runtime-group-title",
        ".runtime-table",
        ".runtime-value-ok",
        ".runtime-value-mode",
        ".runtime-value-warn",
        ".runtime-value-off",
        "@media (max-width:840px) { .runtime-groups { grid-template-columns:1fr; } }",
    ):
        assert marker in setup, marker


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__]))
