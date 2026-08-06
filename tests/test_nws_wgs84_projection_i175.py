#!/usr/bin/env python3
from pathlib import Path
import math
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from shapely.geometry import Polygon
from shapely.ops import transform as shapely_transform, unary_union

import tak_external_sources as ext


def feature(alert_id: str, event: str, severity: str = "Moderate"):
    return {
        "id": alert_id,
        "properties": {
            "id": alert_id,
            "event": event,
            "severity": severity,
            "areaDesc": alert_id,
            "sent": "2026-07-23T00:00:00Z",
            "effective": "2026-07-23T00:00:00Z",
            "expires": "2026-07-24T00:00:00Z",
        },
    }


def record(alert_id: str, event: str, geometry, domain: str = "terrestrial"):
    alert = feature(alert_id, event)
    rank, _label = ext.nws_alert_rank(alert["properties"])
    zone_info = {
        "zone_id": f"ZONE-{alert_id}",
        "zone_name": alert_id,
        "zone_type": "forecast",
        "coverage_domain": domain,
        "geometry_provenance": "wgs84-i175-test",
    }
    item = (rank, "2026-07-23T00:00:00Z", 1.0, [], alert, zone_info, 0)
    return {
        "item": item,
        "items": [item],
        "geometry": geometry,
        "legacy_uids": [f"LEGACY-{alert_id}"],
        "domain": domain,
        "kind": "wgs84-test",
        "membership_partition": True,
    }


def test_live_wgs84_geometry_uses_per_cluster_metric_projection():
    # Adjacent, deliberately angular Southern California-like polygons.
    west_ll = Polygon([
        (-119.95, 34.00), (-119.55, 34.00), (-119.55, 34.12),
        (-119.70, 34.18), (-119.55, 34.30), (-119.95, 34.30),
        (-119.95, 34.00),
    ])
    east_ll = Polygon([
        (-119.55, 34.00), (-119.15, 34.00), (-119.15, 34.30),
        (-119.55, 34.30), (-119.55, 34.00),
    ])
    global_forward, global_reverse = ext.nws_metric_transformers([west_ll, east_ll])
    west_metric = shapely_transform(global_forward, west_ll)
    east_metric = shapely_transform(global_forward, east_ll)

    records = [
        record("heat", "Heat Advisory", west_metric),
        record("wind", "Wind Advisory", east_metric),
    ]
    result = {}
    output = ext.nws_apply_shared_gaussian_raster_fabric(
        records,
        result,
        metric_to_wgs84=global_reverse,
        wgs84_to_metric=global_forward,
    )

    assert output is not None and output
    assert result["coverage_raster_fabric_applied"] is True
    assert result["coverage_raster_fabric_cluster_local_metric_projection_applied"] is True
    assert result["coverage_raster_fabric_clusters_local_metric_projected"] >= 1
    assert result["coverage_raster_fabric_clusters_vector_fallback"] == 0
    assert result["coverage_raster_fabric_unassigned_occupied_cells"] == 0
    assert result["coverage_raster_fabric_same_domain_overlap_sq_meters"] == 0.0
    assert result["coverage_raster_fabric_source_records_missing"] == 0

    source_union = unary_union([west_metric, east_metric])
    output_union = unary_union([row["geometry"] for row in output])
    assert output_union.is_valid
    assert output_union.symmetric_difference(source_union).area > 1_000.0

    retained = set()
    for row in output:
        ll = shapely_transform(global_reverse, row["geometry"])
        assert ll.is_valid and not ll.is_empty
        min_lon, min_lat, max_lon, max_lat = ll.bounds
        assert -180.0 <= min_lon <= max_lon <= 180.0
        assert -90.0 <= min_lat <= max_lat <= 90.0
        assert -121.0 < min_lon < -118.0
        assert 33.0 < min_lat < 35.5
        retained.update(ext.nws_feature_member_ids(row["item"][4]))
    assert retained == {"heat", "wind"}


if __name__ == "__main__":
    test_live_wgs84_geometry_uses_per_cluster_metric_projection()
    print("NWS per-cluster WGS84 metric projection i175 test passed")
