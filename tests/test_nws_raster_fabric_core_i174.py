#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from shapely.geometry import box
from shapely.ops import unary_union

import tak_external_sources as ext
from tak_gateway_nws_raster_fabric import build_shared_gaussian_fabric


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


def record(alert_id: str, event: str, geometry, domain: str = "terrestrial", severity: str = "Moderate"):
    alert = feature(alert_id, event, severity)
    rank, _label = ext.nws_alert_rank(alert["properties"])
    zone_info = {
        "zone_id": f"ZONE-{alert_id}",
        "zone_name": alert_id,
        "zone_type": "forecast",
        "coverage_domain": domain,
        "geometry_provenance": "test",
    }
    item = (rank, "2026-07-23T00:00:00Z", 1.0, [], alert, zone_info, 0)
    return {
        "item": item,
        "items": [item],
        "geometry": geometry,
        "legacy_uids": [f"LEGACY-{alert_id}"],
        "domain": domain,
        "kind": "test",
        "membership_partition": True,
        "coverage_cleaned": True,
        "coverage_simplified": True,
    }


def test_same_severity_adjacent_hazards_become_one_smoothed_component():
    records = [
        record("heat", "Heat Advisory", box(0, 0, 10_000, 10_000)),
        record("wind", "Wind Advisory", box(10_000, 0, 20_000, 10_000)),
    ]
    result = {}
    output = ext.nws_apply_shared_gaussian_raster_fabric(records, result)
    assert output is not None
    assert len(output) == 1
    assert output[0]["domain"] == "terrestrial"
    assert output[0]["item"][4]["properties"]["event"] == "Heat Advisory + Wind Advisory"
    assert set(ext.nws_feature_member_ids(output[0]["item"][4])) == {"heat", "wind"}
    parts = output[0]["item"][4]["properties"]["_takgateway_nws_fabric_parts"]
    assert {(part["event"], part["zone_id"]) for part in parts} == {
        ("Heat Advisory", "ZONE-heat"),
        ("Wind Advisory", "ZONE-wind"),
    }
    zone_info = ext.nws_merge_zone_info_for_coverage(output[0], 0, 1)
    remarks = ext.nws_alert_remarks(output[0]["item"][4]["properties"], "Advisory", 1.0, zone_info)
    assert "Underlying display areas (internal boundaries omitted):" in remarks
    assert "Heat Advisory: ZONE-heat" in remarks
    assert "Wind Advisory: ZONE-wind" in remarks
    assert output[0]["raster_fabric"] is True
    assert output[0]["raster_fabric_sigma"] == 1.25
    assert result["coverage_raster_fabric_applied"] is True
    assert result["coverage_raster_fabric_unassigned_occupied_cells"] == 0
    assert result["coverage_raster_fabric_same_domain_overlap_sq_meters"] == 0.0
    assert result["coverage_raster_fabric_source_records_missing"] == 0


def test_different_severity_classes_share_exact_nonoverlapping_boundary():
    records = [
        record("heat", "Heat Advisory", box(0, 0, 10_000, 10_000), severity="Moderate"),
        record("warning", "High Wind Warning", box(10_000, 0, 20_000, 10_000), severity="Severe"),
    ]
    result = {}
    output = ext.nws_apply_shared_gaussian_raster_fabric(records, result)
    assert output is not None
    assert len(output) == 2
    geometries = [row["geometry"] for row in output]
    assert geometries[0].intersection(geometries[1]).area == 0.0
    assert geometries[0].boundary.intersection(geometries[1].boundary).length > 0.0
    combined = unary_union(geometries)
    assert combined.is_valid
    assert result["coverage_raster_fabric_unassigned_occupied_cells"] == 0


def test_land_and_marine_never_merge_or_overlap():
    records = [
        record("land", "Heat Advisory", box(0, 0, 10_000, 10_000), domain="terrestrial"),
        record("marine", "Small Craft Advisory", box(10_000, 0, 20_000, 10_000), domain="marine"),
    ]
    result = {}
    output = ext.nws_apply_shared_gaussian_raster_fabric(records, result)
    assert output is not None
    assert {row["domain"] for row in output} == {"terrestrial", "marine"}
    land = next(row["geometry"] for row in output if row["domain"] == "terrestrial")
    marine = next(row["geometry"] for row in output if row["domain"] == "marine")
    assert land.intersection(marine).area == 0.0
    assert result["coverage_raster_fabric_domain_separation"] is True



def test_higher_priority_class_wins_exact_smoothing_ties():
    components, stats = build_shared_gaussian_fabric([
        {
            "geometry": box(0, 0, 10_000, 10_000),
            "domain": "terrestrial",
            "class_key": (1, 1),
            "priority": (1, 1),
        },
        {
            "geometry": box(0, 0, 10_000, 10_000),
            "domain": "terrestrial",
            "class_key": (3, 3),
            "priority": (3, 3),
        },
    ])
    assert components is not None
    assert components
    assert {tuple(row["class_key"]) for row in components} == {(3, 3)}
    assert stats["unassigned_occupied_cells"] == 0
    assert stats["same_domain_overlap_sq_meters"] == 0.0


def test_v43_cot_generation_contains_fabric_metadata():
    source = record("heat", "Heat Advisory", box(0, 0, 10_000, 10_000))
    result = {}
    output = ext.nws_apply_shared_gaussian_raster_fabric([source], result)
    assert output is not None and len(output) == 1
    row = output[0]
    zone_info = ext.nws_merge_zone_info_for_coverage(row, 0, 1)
    ring = [(34.0, -120.0), (34.0, -119.9), (34.1, -119.9), (34.1, -120.0)]
    built = ext.nws_alert_polygon_to_cot(row["item"][4], 3600, 1.0, ring, zone_info, 0, 120)
    assert built is not None
    cot, uid, _legacy, _sent_vertices, _original_vertices = built
    assert uid.startswith("TAKGATE-NWS-V45-POLY-")
    assert 'raster_fabric="true"' in cot
    assert 'raster_fabric_sigma="1.25"' in cot
    assert 'raster_fabric_output_cell_meters="300.0"' in cot
    assert zone_info["exact_product_membership"] is False
    assert 'strokeWeight value="2.0"' in cot
    assert 'fillColor value=' in cot


if __name__ == "__main__":
    test_same_severity_adjacent_hazards_become_one_smoothed_component()
    test_different_severity_classes_share_exact_nonoverlapping_boundary()
    test_land_and_marine_never_merge_or_overlap()
    test_higher_priority_class_wins_exact_smoothing_ties()
    test_v43_cot_generation_contains_fabric_metadata()
    print("NWS shared Gaussian raster fabric core i174 tests passed")
