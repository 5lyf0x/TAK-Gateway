#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from shapely.geometry import box
import numpy as np

import tak_external_sources as ext
import tak_gateway_nws_raster_fabric as fabric


def feature(alert_id: str, event: str, severity: str):
    return {
        "id": alert_id,
        "properties": {
            "id": alert_id,
            "event": event,
            "severity": severity,
            "urgency": "Expected",
            "certainty": "Likely",
            "areaDesc": alert_id,
            "sent": "2026-07-23T00:00:00Z",
            "effective": "2026-07-23T00:00:00Z",
            "expires": "2026-07-24T00:00:00Z",
        },
    }


def candidate(alert_id: str, event: str, severity: str, ring):
    alert = feature(alert_id, event, severity)
    rank, _label = ext.nws_alert_rank(alert["properties"])
    zone_info = {
        "zone_id": f"ZONE-{alert_id}",
        "zone_name": alert_id,
        "zone_type": "forecast",
        "coverage_domain": "terrestrial",
        "geometry_provenance": "range-clip-i176-test",
    }
    return (
        rank,
        "2026-07-23T00:00:00Z",
        0.0,
        ring,
        alert,
        zone_info,
        0,
    )


def metric_record(alert_id: str, event: str, severity: str, geometry):
    alert = feature(alert_id, event, severity)
    rank, _label = ext.nws_alert_rank(alert["properties"])
    zone_info = {
        "zone_id": f"ZONE-{alert_id}",
        "zone_name": alert_id,
        "zone_type": "forecast",
        "coverage_domain": "terrestrial",
        "geometry_provenance": "metadata-repair-i176-test",
    }
    item = (
        rank,
        "2026-07-23T00:00:00Z",
        0.0,
        [],
        alert,
        zone_info,
        0,
    )
    return {
        "item": item,
        "items": [item],
        "geometry": geometry,
        "legacy_uids": [f"LEGACY-{alert_id}"],
        "domain": "terrestrial",
        "kind": "i176-test",
        "membership_partition": True,
    }



def test_vectorized_bilinear_matches_reference_interpolation():
    source = np.array([
        [0.0, 1.0, 4.0],
        [2.0, 3.0, 8.0],
    ], dtype=np.float32)
    factor = 4
    old_x = np.arange(source.shape[1], dtype=np.float32)
    new_x = np.linspace(
        0.0, float(source.shape[1] - 1), source.shape[1] * factor,
        dtype=np.float32,
    )
    horizontal = np.empty(
        (source.shape[0], source.shape[1] * factor), dtype=np.float32
    )
    for row in range(source.shape[0]):
        horizontal[row, :] = np.interp(new_x, old_x, source[row, :])
    old_y = np.arange(source.shape[0], dtype=np.float32)
    new_y = np.linspace(
        0.0, float(source.shape[0] - 1), source.shape[0] * factor,
        dtype=np.float32,
    )
    expected = np.empty(
        (source.shape[0] * factor, source.shape[1] * factor),
        dtype=np.float32,
    )
    for col in range(expected.shape[1]):
        expected[:, col] = np.interp(new_y, old_y, horizontal[:, col])

    actual = fabric._bilinear_upsample(source, factor)
    assert actual.shape == expected.shape
    assert np.allclose(actual, expected, atol=1.0e-6)

def test_range_plus_halo_clips_large_zone_and_masks_bounding_box():
    # Roughly 1 degree square around Southern California. Only the configured
    # 10-mile circle plus the 3 km Gaussian halo should enter the raster.
    source = candidate(
        "HEAT-LARGE",
        "Heat Advisory",
        "Moderate",
        [
            (33.5, -120.0),
            (33.5, -119.0),
            (34.5, -119.0),
            (34.5, -120.0),
        ],
    )
    result = {
        "center_lat": 34.0,
        "center_lon": -119.5,
        "range_miles_used": 10.0,
    }

    original_write = ext.nws_write_last_good_candidates
    original_load = ext.nws_load_last_good_candidates
    try:
        ext.nws_write_last_good_candidates = lambda _rows, status: status.update(
            {"coverage_last_good_cache_written": True}
        )
        ext.nws_load_last_good_candidates = lambda _status: []
        output = ext.nws_reconcile_hybrid_coverage([source], result)
    finally:
        ext.nws_write_last_good_candidates = original_write
        ext.nws_load_last_good_candidates = original_load

    assert output
    assert result["coverage_range_clip_applied"] is True
    assert result["coverage_range_clip_records_clipped"] == 1
    assert result["coverage_range_clip_records_dropped"] == 0
    assert result["coverage_range_clip_area_reduction_percent"] > 75.0
    assert result["coverage_raster_fabric_applied"] is True
    assert result["coverage_raster_fabric_source_records_missing"] == 0
    assert result["coverage_raster_fabric_unassigned_occupied_cells"] == 0
    assert result["coverage_raster_fabric_same_domain_overlap_sq_meters"] == 0.0
    assert result["coverage_raster_fabric_total_fine_cells_masked"] > 0
    assert result["coverage_raster_fabric_processing_seconds"] >= 0.0
    assert (
        result["coverage_raster_fabric_total_fine_cells_inside_processing_mask"]
        < result["coverage_raster_fabric_total_fine_cells"]
    )
    assert result["coverage_invariants_passed"] is True

    maximum_allowed_miles = (
        10.0
        + ext.NWS_RASTER_FABRIC_RANGE_HALO_METERS / 1609.344
        + 0.35
    )
    for row in output:
        assert row[5]["range_clipped"] is True
        assert row[5]["range_miles"] == 10.0
        assert "HEAT-LARGE" in ext.nws_feature_member_ids(row[4])
        for lat, lon in row[3]:
            distance = ext.haversine_miles(34.0, -119.5, lat, lon)
            assert distance <= maximum_allowed_miles


def test_absorbed_source_metadata_is_reassigned_without_discarding_fabric():
    # The lower-priority advisory is fully enclosed by a higher-priority
    # warning. Raster ownership may absorb its visible cells, but its alert and
    # zone metadata must remain attached to the surviving component.
    records = [
        metric_record(
            "WARNING-LARGE",
            "Extreme Heat Warning",
            "Extreme",
            box(0, 0, 20_000, 20_000),
        ),
        metric_record(
            "ADVISORY-SMALL",
            "Heat Advisory",
            "Moderate",
            box(9_000, 9_000, 9_500, 9_500),
        ),
    ]
    result = {}
    output = ext.nws_apply_shared_gaussian_raster_fabric(records, result)

    assert output
    assert result["coverage_raster_fabric_applied"] is True
    assert result["coverage_raster_fabric_metadata_repair_applied"] is True
    assert result[
        "coverage_raster_fabric_metadata_reassigned_source_records"
    ] == 1
    assert result[
        "coverage_raster_fabric_metadata_reassigned_source_indices"
    ] == [1]
    assert result["coverage_raster_fabric_source_records_retained"] == 2
    assert result["coverage_raster_fabric_source_records_missing"] == 0

    member_ids = {
        member_id
        for row in output
        for member_id in ext.nws_feature_member_ids(row["item"][4])
    }
    assert member_ids == {"WARNING-LARGE", "ADVISORY-SMALL"}


if __name__ == "__main__":
    test_vectorized_bilinear_matches_reference_interpolation()
    test_range_plus_halo_clips_large_zone_and_masks_bounding_box()
    test_absorbed_source_metadata_is_reassigned_without_discarding_fabric()
    print("NWS range clipping and metadata preservation i176 tests passed")
