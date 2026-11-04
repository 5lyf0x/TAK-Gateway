#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from shapely.geometry import MultiPolygon, box

import tak_external_sources as ext
from tak_gateway_nws_raster_fabric import build_shared_gaussian_fabric


def feature(alert_id: str, event: str, severity: str = "Moderate"):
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


def candidate(alert_id: str, event: str, ring, zone_id: str):
    alert = feature(alert_id, event)
    rank, _label = ext.nws_alert_rank(alert["properties"])
    zone_info = {
        "zone_id": zone_id,
        "zone_name": zone_id,
        "zone_type": "forecast",
        "coverage_domain": "terrestrial",
        "geometry_provenance": "i174-test",
    }
    return (
        rank,
        "2026-07-23T00:00:00Z",
        1.0,
        ring,
        alert,
        zone_info,
        0,
    )


def test_cleaner_collapse_does_not_block_raster_publication():
    candidates = [
        candidate(
            "heat",
            "Heat Advisory",
            [(34.0, -120.0), (34.0, -119.9), (34.1, -119.9), (34.1, -120.0)],
            "ZONE-HEAT",
        ),
        candidate(
            "wind",
            "Wind Advisory",
            [(34.0, -119.9), (34.0, -119.8), (34.1, -119.8), (34.1, -119.9)],
            "ZONE-WIND",
        ),
    ]

    original_clean = ext.nws_try_coverage_clean
    original_write_cache = ext.nws_write_last_good_candidates

    def collapsed_cleaner(records, result, domain="terrestrial"):
        message = f"CoverageCleaner collapsed 1 {domain} membership partition(s)"
        result["coverage_clean_error"] = message
        result["coverage_membership_collapse_blocked"] = 1
        result.setdefault("coverage_clean_domains", {})[domain] = {
            "input_polygons": len(records),
            "output_polygons": 0,
            "applied": False,
            "error": message,
        }
        return None

    try:
        ext.nws_try_coverage_clean = collapsed_cleaner
        ext.nws_write_last_good_candidates = lambda _rows, result: result.update(
            {"coverage_last_good_cache_written": True}
        )
        result = {}
        output = ext.nws_reconcile_hybrid_coverage(candidates, result)
    finally:
        ext.nws_try_coverage_clean = original_clean
        ext.nws_write_last_good_candidates = original_write_cache

    assert output
    assert result["coverage_clean_bypassed_for_raster"] is True
    assert "collapsed 1 terrestrial" in result["coverage_clean_bypass_domains"]["terrestrial"]["reason"]
    assert result["coverage_raster_fabric_applied"] is True
    assert result["coverage_raster_fabric_clusters_fabric_applied"] >= 1
    assert result["coverage_raster_fabric_source_records_missing"] == 0
    assert result["coverage_invariants_passed"] is True
    assert "coverage_fallback_mode" not in result
    assert output[0][4]["properties"]["event"] == "Heat Advisory + Wind Advisory"
    assert output[0][5]["raster_fabric"] is True


def test_distant_alerts_are_processed_in_independent_clusters():
    records = [
        {
            "geometry": box(0, 0, 10_000, 10_000),
            "domain": "terrestrial",
            "class_key": (2, 1),
            "priority": (1, 2),
        },
        {
            "geometry": box(2_000_000, 2_000_000, 2_010_000, 2_010_000),
            "domain": "terrestrial",
            "class_key": (2, 1),
            "priority": (1, 2),
        },
        {
            "geometry": box(4_000_000, 0, 4_010_000, 10_000),
            "domain": "marine",
            "class_key": (1, 1),
            "priority": (1, 1),
        },
    ]
    components, stats = build_shared_gaussian_fabric(
        records,
        maximum_fine_cells=200_000,
    )
    assert components is not None
    assert stats["clusters_total"] == 3
    assert stats["clusters_fabric_applied"] == 3
    assert stats["clusters_vector_fallback"] == 0
    assert stats["maximum_cluster_fine_cells"] < 200_000
    assert stats["same_domain_overlap_sq_meters"] == 0.0
    assert stats["retained_source_records"] == 3
    assert {index for row in components for index in row["source_indices"]} == {0, 1, 2}


def test_distant_parts_of_one_multipolygon_do_not_create_one_huge_grid():
    records = [
        {
            "geometry": MultiPolygon([
                box(0, 0, 10_000, 10_000),
                box(3_000_000, 0, 3_010_000, 10_000),
            ]),
            "domain": "terrestrial",
            "class_key": (2, 1),
            "priority": (1, 2),
        }
    ]
    components, stats = build_shared_gaussian_fabric(
        records,
        maximum_fine_cells=200_000,
    )
    assert components is not None
    assert stats["atomic_records"] == 2
    assert stats["clusters_total"] == 2
    assert stats["clusters_fabric_applied"] == 2
    assert stats["retained_source_records"] == 1
    assert all(row["source_indices"] == [0] for row in components)



def test_one_oversized_cluster_does_not_discard_successful_clusters():
    records = [
        {
            "geometry": box(0, 0, 200_000, 200_000),
            "domain": "terrestrial",
            "class_key": (2, 1),
            "priority": (1, 2),
        },
        {
            "geometry": box(1_000_000, 0, 1_010_000, 10_000),
            "domain": "terrestrial",
            "class_key": (2, 1),
            "priority": (1, 2),
        },
    ]
    components, stats = build_shared_gaussian_fabric(
        records,
        maximum_fine_cells=100_000,
    )
    assert components is not None
    assert stats["clusters_total"] == 2
    assert stats["clusters_fabric_applied"] == 1
    assert stats["clusters_vector_fallback"] == 1
    assert stats["cluster_partial_fallback"] is True
    assert stats["same_domain_overlap_sq_meters"] == 0.0
    assert {index for row in components for index in row["source_indices"]} == {0, 1}
    assert any(row.get("fabric_applied") is True for row in components)
    assert any(row.get("cluster_fallback") is True for row in components)

def test_specific_fallback_reason_is_not_overwritten():
    row = candidate(
        "heat",
        "Heat Advisory",
        [(34.0, -120.0), (34.0, -119.9), (34.1, -119.9), (34.1, -120.0)],
        "ZONE-HEAT",
    )
    result = {"coverage_fallback_mode": "validated-source-geometry-raster-cluster-2"}
    output = ext.nws_validated_source_candidates([row], result)
    assert len(output) == 1
    assert result["coverage_fallback_mode"] == "validated-source-geometry-raster-cluster-2"


def test_v43_cot_generation():
    alert = feature("heat", "Heat Advisory")
    zone_info = {
        "zone_id": "ZONE-HEAT",
        "zone_name": "ZONE-HEAT",
        "zone_type": "forecast",
        "coverage_domain": "terrestrial",
        "raster_fabric": True,
        "raster_fabric_sigma": 1.5,
        "raster_fabric_base_cell_meters": 500.0,
        "raster_fabric_output_cell_meters": 125.0,
    }
    ring = [(34.0, -120.0), (34.0, -119.9), (34.1, -119.9), (34.1, -120.0)]
    built = ext.nws_alert_polygon_to_cot(alert, 3600, 1.0, ring, zone_info, 0, 120)
    assert built is not None
    _cot, uid, _legacy, _sent_vertices, _original_vertices = built
    assert uid.startswith("TAKGATE-NWS-V45-POLY-")


if __name__ == "__main__":
    test_cleaner_collapse_does_not_block_raster_publication()
    test_distant_alerts_are_processed_in_independent_clusters()
    test_distant_parts_of_one_multipolygon_do_not_create_one_huge_grid()
    test_one_oversized_cluster_does_not_discard_successful_clusters()
    test_specific_fallback_reason_is_not_overwritten()
    test_v43_cot_generation()
    print("NWS clustered raster fabric i174 tests passed")
