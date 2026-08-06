#!/usr/bin/env python3
from pathlib import Path
import json
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import tak_external_sources as ext
import tak_gateway_setup_web as setup


def feature(alert_id: str):
    return {
        "id": alert_id,
        "properties": {
            "id": alert_id,
            "event": "Heat Advisory",
            "severity": "Moderate",
            "urgency": "Expected",
            "certainty": "Likely",
            "areaDesc": alert_id,
            "sent": "2099-07-23T00:00:00Z",
            "effective": "2099-07-23T00:00:00Z",
            "expires": "2099-07-24T00:00:00Z",
        },
    }


def candidate(alert_id: str, ring):
    alert = feature(alert_id)
    rank, _label = ext.nws_alert_rank(alert["properties"])
    return (
        rank,
        "2099-07-23T00:00:00Z",
        0.0,
        ring,
        alert,
        {
            "zone_id": f"ZONE-{alert_id}",
            "zone_name": alert_id,
            "zone_type": "forecast",
            "coverage_domain": "terrestrial",
            "geometry_provenance": "polygon-extent-i179-test",
        },
        0,
    )


def reconcile(source, mode: str, cell: int = 500):
    result = {
        "center_lat": 34.0,
        "center_lon": -119.5,
        "range_miles_used": 10.0,
        "coverage_polygon_extent_mode": mode,
        "coverage_raster_fabric_output_cell_meters": cell,
    }
    original_write = ext.nws_write_last_good_candidates
    original_load = ext.nws_load_last_good_candidates
    try:
        ext.nws_write_last_good_candidates = lambda _rows, _status: None
        ext.nws_load_last_good_candidates = lambda _status: []
        output = ext.nws_reconcile_hybrid_coverage([source], result)
    finally:
        ext.nws_write_last_good_candidates = original_write
        ext.nws_load_last_good_candidates = original_load
    return output, result


def bounds(output):
    lats = [lat for row in output for lat, _lon in row[3]]
    lons = [lon for row in output for _lat, lon in row[3]]
    return min(lats), min(lons), max(lats), max(lons)


def test_polygon_extent_normalization_and_ui():
    assert ext.normalize_nws_polygon_extent_mode("clip-range") == "clip-range"
    assert ext.normalize_nws_polygon_extent_mode("full-original") == "full-original"
    assert ext.normalize_nws_polygon_extent_mode("invalid") == "clip-range"
    assert setup.normalize_nws_polygon_extent_mode_gui("full-original") == "full-original"
    assert setup.normalize_nws_polygon_extent_mode_gui("invalid") == "clip-range"

    html = setup.external_sources_card_html({
        "EXTSRC_NWS_ALERTS_RASTER_CELL_METERS": "300",
        "EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE": "full-original",
    })
    assert 'name="EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE"' in html
    assert "Clip to Range - Recommended" in html
    assert "Full Original Shape" in html
    assert "Smaller cells can require a lot of CPU/RAM." in html
    assert 'class="nws-polygon-extent-row"' in html
    assert 'value="full-original" selected' in html


def test_rebuild_request_records_extent_change():
    with tempfile.TemporaryDirectory() as temp_dir:
        original = setup.NWS_REBUILD_REQUEST_FILE
        setup.NWS_REBUILD_REQUEST_FILE = Path(temp_dir) / "request.json"
        try:
            setup.write_nws_rebuild_request(
                reason="polygon-extent-change",
                polygon_extent_mode="full-original",
            )
            payload = json.loads(setup.NWS_REBUILD_REQUEST_FILE.read_text())
        finally:
            setup.NWS_REBUILD_REQUEST_FILE = original
    assert payload["reason"] == "polygon-extent-change"
    assert payload["polygon_extent_mode"] == "full-original"
    assert "raster_cell_meters" not in payload


def test_clip_and_full_original_modes_use_same_range_selection_but_different_extent():
    source = candidate(
        "LARGE-ZONE",
        [
            (33.5, -120.0),
            (33.5, -119.0),
            (34.5, -119.0),
            (34.5, -120.0),
        ],
    )

    clipped, clipped_status = reconcile(source, "clip-range")
    full, full_status = reconcile(source, "full-original")

    assert clipped and full
    assert clipped_status["coverage_polygon_extent_mode"] == "clip-range"
    assert clipped_status["coverage_range_clip_applied"] is True
    assert clipped_status["coverage_range_clip_area_reduction_percent"] > 75.0
    assert clipped_status["coverage_raster_fabric_processing_mask_requested"] is True

    assert full_status["coverage_polygon_extent_mode"] == "full-original"
    assert full_status["coverage_full_original_shape"] is True
    assert full_status["coverage_range_clip_applied"] is False
    assert full_status["coverage_range_clip_area_reduction_percent"] == 0.0
    assert full_status["coverage_raster_fabric_processing_mask_requested"] is False

    clipped_bounds = bounds(clipped)
    full_bounds = bounds(full)
    assert full_bounds[0] < clipped_bounds[0] - 0.25
    assert full_bounds[1] < clipped_bounds[1] - 0.25
    assert full_bounds[2] > clipped_bounds[2] + 0.25
    assert full_bounds[3] > clipped_bounds[3] + 0.25
    assert all(row[5]["polygon_extent_mode"] == "clip-range" for row in clipped)
    assert all(row[5]["polygon_extent_mode"] == "full-original" for row in full)


def test_last_good_cache_is_extent_mode_specific():
    source = candidate(
        "CACHE-ZONE",
        [(34.0, -119.8), (34.0, -119.2), (34.5, -119.2), (34.5, -119.8)],
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        original_file = ext.NWS_COVERAGE_LAST_GOOD_FILE
        original_legacy = ext.NWS_COVERAGE_LEGACY_CACHE_FILES
        ext.NWS_COVERAGE_LAST_GOOD_FILE = Path(temp_dir) / "cache.json"
        ext.NWS_COVERAGE_LEGACY_CACHE_FILES = ()
        try:
            write_status = {
                "coverage_raster_fabric_output_cell_meters": 300.0,
                "coverage_raster_fabric_base_cell_meters": 600.0,
                "coverage_raster_fabric_supersample": 2,
                "coverage_raster_fabric_vectorization_mode": "gaussian-marching-squares-exclusive",
                "coverage_polygon_extent_mode": "clip-range",
            }
            ext.nws_write_last_good_candidates([source], write_status)

            matching_status = {
                "coverage_raster_fabric_output_cell_meters": 300.0,
                "coverage_polygon_extent_mode": "clip-range",
            }
            assert ext.nws_load_last_good_candidates(matching_status)

            mismatch_status = {
                "coverage_raster_fabric_output_cell_meters": 300.0,
                "coverage_polygon_extent_mode": "full-original",
            }
            assert ext.nws_load_last_good_candidates(mismatch_status) == []
            assert mismatch_status["coverage_last_good_cache_extent_mismatch"] is True
        finally:
            ext.NWS_COVERAGE_LAST_GOOD_FILE = original_file
            ext.NWS_COVERAGE_LEGACY_CACHE_FILES = original_legacy


def test_full_shape_safety_limit_falls_back_without_large_allocation():
    source = candidate(
        "OVERSIZED-ZONE",
        [(30.0, -120.0), (30.0, -115.0), (35.0, -115.0), (35.0, -120.0)],
    )
    output, status = reconcile(source, "full-original", cell=125)
    assert output
    assert status["coverage_full_shape_safety_fallback"] is True
    assert status["coverage_full_shape_safety_fallback_clusters"] >= 1
    assert status["coverage_fallback_mode"] == "validated-source-geometry-raster-fabric-unavailable"
    assert "safety limit" in json.dumps(
        status["coverage_full_shape_safety_fallback_details"]
    ).lower()


if __name__ == "__main__":
    test_polygon_extent_normalization_and_ui()
    test_rebuild_request_records_extent_change()
    test_clip_and_full_original_modes_use_same_range_selection_but_different_extent()
    test_last_good_cache_is_extent_mode_specific()
    test_full_shape_safety_limit_falls_back_without_large_allocation()
    print("NWS polygon extent i179 tests passed")
