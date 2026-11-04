#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_external_sources as ext
import tak_gateway_setup_web as web


def vessel(code: int, name: str = "TEST") -> dict:
    return {
        "mmsi": "123456789",
        "ship_name": name,
        "ais_type_code": code,
        "lat": 33.7,
        "lon": -118.2,
        "sog": 7.5,
        "cog": 137.0,
    }


def test_ais_icon_metadata_and_fixed_orientation() -> None:
    civil = ext.ais_vessel_to_cot(vessel(70, "CARGO TEST"), 600, 10.0)
    law = ext.ais_vessel_to_cot(vessel(55, "POLICE TEST"), 600, 10.0)
    assert civil and law
    assert '<track course="" speed="7.5"/>' in civil
    assert 'course_deg="137"' in civil
    assert 'icon_variant="civil"' in civil
    assert 'icon_asset="ais-civil.png"' in civil
    assert 'icon_width="20"' in civil and 'icon_height="22"' in civil
    assert 'icon_rotate="false"' in civil
    assert 'icon_variant="law"' in law
    assert 'icon_asset="ais-law.png"' in law
    assert 'icon_width="27"' in law and 'icon_height="27"' in law
    assert 'icon_rotate="false"' in law


def test_icon_assets_are_native_and_lightweight() -> None:
    from PIL import Image
    expected = {
        "ais-civil.png": (20, 22),
        "ais-law.png": (27, 27),
    }
    for name, size in expected.items():
        path = APP / "assets" / name
        assert path.is_file()
        with Image.open(path) as image:
            assert image.size == size
            assert image.mode == "RGBA"
        assert path.stat().st_size < 4096


def test_cycle_timing_header_states() -> None:
    completed = {
        "sources": [{
            "id": "usgs_earthquakes",
            "enabled": True,
            "state": "publishing",
            "features_published": 2,
            "total_cycle_duration_seconds": 147.2,
            "last_fetch": "2026-07-23T20:00:00+00:00",
        }],
        "updated_at": "2026-07-23T20:00:00+00:00",
    }
    header = web.source_status_header_html(completed, "usgs_earthquakes")
    assert "Last fetch + prepare: 2m 27s" in header

    first = {
        "sources": [{
            "id": "nifc_fire_perimeters",
            "enabled": True,
            "state": "enabled-waiting-for-first-fetch",
        }]
    }
    header = web.source_status_header_html(first, "nifc_fire_perimeters")
    assert "No completed cycle yet" in header


def test_release_markers() -> None:
    assert (ROOT / "ITERATION").read_text().strip() == "i211"
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    external = (APP / "tak_external_sources.py").read_text()
    assert 'server_version = "tak-gateway-setup/20.0-i211"' in setup
    assert "External Sources i211 coordinator starting" in external
    assert "source-cycle-timing" in setup
    assert "total_cycle_duration_seconds" in external


if __name__ == "__main__":
    test_ais_icon_metadata_and_fixed_orientation()
    test_icon_assets_are_native_and_lightweight()
    test_cycle_timing_header_states()
    test_release_markers()
    print("TAK Gateway i196 AIS icon and cycle timing tests passed")
