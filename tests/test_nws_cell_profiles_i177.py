#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from shapely.geometry import box

import tak_external_sources as ext


def _feature(alert_id: str):
    return {
        "id": alert_id,
        "properties": {
            "id": alert_id,
            "event": "Heat Advisory",
            "severity": "Moderate",
            "urgency": "Expected",
            "certainty": "Likely",
            "sent": "2026-07-23T00:00:00Z",
            "effective": "2026-07-23T00:00:00Z",
            "expires": "2099-07-24T00:00:00Z",
        },
    }


def _record():
    feature = _feature("CELL-PROFILE")
    rank, _ = ext.nws_alert_rank(feature["properties"])
    item = (
        rank,
        "2026-07-23T00:00:00Z",
        0.0,
        [],
        feature,
        {"zone_id": "CAZ001", "coverage_domain": "terrestrial"},
        0,
    )
    return {
        "item": item,
        "items": [item],
        "geometry": box(0, 0, 12_000, 12_000),
        "legacy_uids": [],
        "domain": "terrestrial",
    }


def test_default_and_all_presets_keep_expected_physical_sigma():
    default = ext.nws_raster_fabric_profile(None)
    assert default["output_cell_meters"] == 300.0
    assert default["base_cell_meters"] == 600.0
    assert default["supersample"] == 2
    assert default["gaussian_sigma"] == 1.25
    assert default["physical_sigma_meters"] == 750.0
    assert default["relative_workload_percent"] == 17.4

    expected = {
        125: (500.0, 4, 1.5),
        200: (600.0, 3, 1.25),
        250: (500.0, 2, 1.5),
        300: (600.0, 2, 1.25),
        500: (500.0, 1, 1.5),
    }
    for cell, values in expected.items():
        profile = ext.nws_raster_fabric_profile(str(cell))
        assert (
            profile["base_cell_meters"],
            profile["supersample"],
            profile["gaussian_sigma"],
        ) == values
        assert profile["output_cell_meters"] == float(cell)
        assert profile["physical_sigma_meters"] == 750.0
        assert profile["range_halo_meters"] >= 3000.0

    assert ext.nws_raster_fabric_profile("not-valid")["output_cell_meters"] == 300.0


def test_requested_profile_controls_fabric_and_metadata():
    result = {"coverage_raster_fabric_output_cell_meters": 500.0}
    output = ext.nws_apply_shared_gaussian_raster_fabric([_record()], result)
    assert output and len(output) == 1
    assert result["coverage_raster_fabric_base_cell_meters"] == 500.0
    assert result["coverage_raster_fabric_supersample"] == 1
    assert result["coverage_raster_fabric_output_cell_meters"] == 500.0
    assert result["coverage_raster_fabric_gaussian_sigma"] == 1.5
    assert output[0]["raster_fabric_output_cell_meters"] == 500.0
    assert output[0]["raster_fabric_base_cell_meters"] == 500.0


def test_webui_has_equal_four_column_row_and_nws_only_rebuild_hook():
    setup = (ROOT / "app" / "tak_gateway_setup_web.py").read_text()
    external = (ROOT / "app" / "tak_external_sources.py").read_text()
    example = (ROOT / "examples" / "external-sources.env.example").read_text()

    assert 'class="nws-settings-grid"' in setup
    assert 'grid-template-columns:repeat(4, minmax(0, 1fr))' in setup
    assert 'grid-template-columns:repeat(2, minmax(0, 1fr))' in setup
    assert 'EXTSRC_NWS_ALERTS_RASTER_CELL_METERS' in setup
    assert '300 m - Recommended' in setup
    assert 'class="auto-apply-select"' in setup
    assert 'reason="raster-cell-size-change"' in setup
    assert 'restart_service_names("tak-external-sources.service")' not in setup[
        setup.index('if name == "EXTSRC_NWS_ALERTS_RASTER_CELL_METERS"'):
        setup.index('if name == "EXTSRC_AIS_VESSELS_FILTER"')
    ]
    assert 'maybe_consume_nws_rebuild_request()' in external
    assert 'raster-cell-size-change' in setup
    assert 'EXTSRC_NWS_ALERTS_RASTER_CELL_METERS="300"' in example
