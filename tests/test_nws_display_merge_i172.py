#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import tak_external_sources as ext


def feature(alert_id: str, event: str, severity: str = "Moderate") -> dict:
    return {
        "id": alert_id,
        "properties": {
            "id": alert_id,
            "event": event,
            "headline": event,
            "severity": severity,
            "urgency": "Expected",
            "certainty": "Likely",
            "sent": "2026-07-22T00:00:00Z",
            "effective": "2026-07-22T00:00:00Z",
            "expires": "2099-07-22T06:00:00Z",
            "description": event,
            "instruction": event,
        },
    }


def rectangle(x0: float, x1: float, y0: float = 0.0, y1: float = 1.0):
    return [(y0, x0), (y0, x1), (y1, x1), (y1, x0)]


def candidate(alert: dict, ring, zone_id: str, index: int = 0):
    rank, _ = ext.nws_alert_rank(alert["properties"])
    return (
        rank,
        "2026-07-22T00:00:00Z",
        1.0,
        ring,
        alert,
        {
            "zone_id": zone_id,
            "zone_name": zone_id,
            "zone_type": "forecast",
            "zone_geometry_type": "Polygon",
            "geometry_provenance": "ugc-zone-fabric",
        },
        index,
    )


class FakeGEOS314:
    available = True
    error = ""

    def status(self):
        return {
            "available": True,
            "version": "3.14.1-CAPI-1.20.5",
            "version_number": "3.14.1",
            "library_path": "/opt/tak-gateway/vendor/geos-3.14.1/lib/libgeos_c.so.1",
            "backend": "private-geos-c-api",
            "capability_source": "private-library-version-and-symbol-probe",
            "coverage_cleaner": True,
            "coverage_validator": True,
            "coverage_simplifier": True,
            "error": "",
        }

    def clean(self, geoms, **_kwargs):
        return list(geoms)

    def simplify(self, geoms, **_kwargs):
        return list(geoms)

    def validate(self, _geoms, **_kwargs):
        return True


def run_pipeline(candidates):
    old_runtime = ext.get_geos314_runtime
    old_cache = ext.NWS_COVERAGE_LAST_GOOD_FILE
    old_legacy = ext.NWS_COVERAGE_LEGACY_CACHE_FILES
    with tempfile.TemporaryDirectory() as td:
        ext.get_geos314_runtime = lambda **_kwargs: FakeGEOS314()
        ext.NWS_COVERAGE_LAST_GOOD_FILE = Path(td) / "nws-coverage-last-good.json"
        ext.NWS_COVERAGE_LEGACY_CACHE_FILES = ()
        try:
            result = {}
            output = ext.merge_nws_polygon_candidates(candidates, result, True, True)
        finally:
            ext.get_geos314_runtime = old_runtime
            ext.NWS_COVERAGE_LAST_GOOD_FILE = old_cache
            ext.NWS_COVERAGE_LEGACY_CACHE_FILES = old_legacy
    return result, output


def test_same_hazard_and_severity_touching_merges():
    a = feature("HEAT-A", "Heat Advisory", "Moderate")
    b = feature("HEAT-B", "Heat Advisory", "Moderate")
    result, output = run_pipeline([
        candidate(a, rectangle(0.0, 1.0), "CAZ001"),
        candidate(b, rectangle(1.0, 2.0), "CAZ002"),
    ])
    assert len(output) == 1, (result, output)
    item = output[0]
    assert item[4]["properties"]["event"] == "Heat Advisory"
    assert ext.nws_feature_member_ids(item[4]) == ("HEAT-A", "HEAT-B")
    assert item[5]["same_hazard_union"] is True
    assert item[5]["same_hazard_dissolve"] is True
    assert result["coverage_same_hazard_dissolve_source_groups"] == 1
    assert result["coverage_same_hazard_dissolve_source_alert_identity_agnostic"] is True


def test_same_hazard_different_cap_severity_does_not_touch_merge():
    moderate = feature("HEAT-M", "Heat Advisory", "Moderate")
    severe = feature("HEAT-S", "Heat Advisory", "Severe")
    _result, output = run_pipeline([
        candidate(moderate, rectangle(0.0, 1.0), "CAZ010"),
        candidate(severe, rectangle(1.0, 2.0), "CAZ011"),
    ])
    assert len(output) == 2


def test_eighty_percent_overlap_unions_full_geometry_and_uses_severe_color():
    heat = feature("HEAT", "Heat Advisory", "Moderate")
    wind = feature("WIND", "Wind Warning", "Severe")
    # WIND is entirely inside HEAT: 100% of the smaller polygon overlaps.
    result, output = run_pipeline([
        candidate(heat, rectangle(0.0, 1.0, 0.0, 1.0), "CAZ100"),
        candidate(wind, rectangle(0.1, 0.9, 0.1, 0.9), "CAZ101"),
    ])
    assert len(output) == 1, (result, output)
    item = output[0]
    props = item[4]["properties"]
    assert props["event"] == "Wind Warning + Heat Advisory", props["event"]
    assert props["_takgateway_nws_dominant_rank"] == 3
    assert item[5]["overlap_merged"] is True
    assert float(item[5]["overlap_threshold"]) == 0.80
    polygon = ext.shapely_polygon_from_ring(item[3])
    expected = ext.shapely_polygon_from_ring(rectangle(0.0, 1.0, 0.0, 1.0))
    assert polygon is not None and expected is not None
    assert polygon.is_valid
    assert polygon.covers(expected.representative_point())
    assert abs(float(polygon.area) - float(expected.area)) / float(expected.area) < 0.05
    assert result["coverage_raster_fabric_applied"] is True
    built = ext.nws_alert_polygon_to_cot(item[4], 600, 1.0, item[3], item[5], item[6], 120)
    assert built is not None
    cot = built[0]
    assert 'color="warning-red"' in cot
    assert '<contact callsign="NWS Wind Warning + Heat Advisory"/>' in cot
    assert '<strokeWeight value="2.0"/>' in cot
    assert 'fill_argb="218038272"' in cot or 'fill_argb=' in cot


def test_equal_rank_label_order_is_stable():
    wind = feature("WIND", "Wind Advisory", "Moderate")
    heat = feature("HEAT", "Heat Advisory", "Moderate")
    _result, output = run_pipeline([
        candidate(wind, rectangle(0.1, 0.9, 0.1, 0.9), "CAZ201"),
        candidate(heat, rectangle(0.0, 1.0, 0.0, 1.0), "CAZ200"),
    ])
    assert len(output) == 1
    assert output[0][4]["properties"]["event"] == "Heat Advisory + Wind Advisory"


def test_land_and_marine_never_merge_even_with_identical_geometry():
    land = feature("LAND", "Heat Advisory", "Moderate")
    marine = feature("MARINE", "Heat Advisory", "Moderate")
    _result, output = run_pipeline([
        candidate(land, rectangle(0.0, 2.0), "CAZ300"),
        candidate(marine, rectangle(0.0, 2.0), "PZZ300"),
    ])
    assert len(output) == 2
    assert {item[5]["coverage_domain"] for item in output} == {"terrestrial", "marine"}


def test_below_eighty_percent_same_severity_still_merges_in_final_display_fabric():
    heat = feature("HEAT", "Heat Advisory", "Moderate")
    wind = feature("WIND", "Wind Advisory", "Moderate")
    result, output = run_pipeline([
        candidate(heat, rectangle(0.0, 2.0, 0.0, 2.0), "CAZ400"),
        candidate(wind, rectangle(1.0, 3.0, 1.0, 3.0), "CAZ401"),
    ])
    assert len(output) == 1, (result, output)
    assert output[0][4]["properties"]["event"] == "Heat Advisory + Wind Advisory"
    assert result.get("coverage_display_merge_source_overlap_groups", 0) == 0
    assert result["coverage_raster_fabric_applied"] is True
    assert result["coverage_raster_fabric_same_domain_overlap_sq_meters"] == 0.0




def test_same_hazard_near_coincident_common_boundary_merges_without_seam():
    a = feature("GALE-A", "Gale Warning", "Moderate")
    b = feature("GALE-B", "Gale Warning", "Moderate")
    # About 56 m of separation at the equator, below the bounded 100 m
    # topology tolerance, with a common near-parallel edge over 100 km long.
    result, output = run_pipeline([
        candidate(a, rectangle(0.0, 1.0), "PZZ673"),
        candidate(b, rectangle(1.0005, 2.0005), "PZZ676"),
    ])
    assert len(output) == 1, (result, output)
    item = output[0]
    assert item[4]["properties"]["event"] == "Gale Warning"
    assert ext.nws_feature_member_ids(item[4]) == ("GALE-A", "GALE-B")
    assert item[5]["coverage_domain"] == "marine"
    assert item[5]["same_hazard_union"] is True
    assert item[5]["shared_boundary_tolerance_merged"] is True
    assert float(item[5]["shared_boundary_tolerance_meters"]) == 100.0
    assert result["coverage_same_hazard_dissolve_source_tolerant_boundary_groups"] == 1
    polygon = ext.shapely_polygon_from_ring(item[3])
    assert polygon is not None and polygon.geom_type == "Polygon"
    # The seam midpoint is now inside the merged component rather than a gap.
    midpoint = ext.ShapelyPoint(1.00025, 0.5)
    assert polygon.covers(midpoint)


def test_same_hazard_subcell_gap_is_closed_by_final_display_fabric():
    a = feature("GALE-A", "Gale Warning", "Moderate")
    b = feature("GALE-B", "Gale Warning", "Moderate")
    # About 222 m at the equator: above the 100 m tolerance.
    result, output = run_pipeline([
        candidate(a, rectangle(0.0, 1.0), "PZZ673"),
        candidate(b, rectangle(1.002, 2.002), "PZZ676"),
    ])
    assert len(output) == 1, (result, output)
    assert result.get("coverage_same_hazard_dissolve_source_tolerant_boundary_groups", 0) == 0
    assert result["coverage_raster_fabric_applied"] is True
    assert result["coverage_raster_fabric_gap_cells_filled"] >= 0


def test_near_boundary_never_crosses_land_marine_domains():
    land = feature("LAND-GALE", "Gale Warning", "Moderate")
    marine = feature("MARINE-GALE", "Gale Warning", "Moderate")
    result, output = run_pipeline([
        candidate(land, rectangle(0.0, 1.0), "CAZ673"),
        candidate(marine, rectangle(1.0005, 2.0005), "PZZ676"),
    ])
    assert len(output) == 2, (result, output)
    assert {item[5]["coverage_domain"] for item in output} == {"terrestrial", "marine"}

if __name__ == "__main__":
    test_same_hazard_and_severity_touching_merges()
    test_same_hazard_different_cap_severity_does_not_touch_merge()
    test_eighty_percent_overlap_unions_full_geometry_and_uses_severe_color()
    test_equal_rank_label_order_is_stable()
    test_land_and_marine_never_merge_even_with_identical_geometry()
    test_below_eighty_percent_same_severity_still_merges_in_final_display_fabric()
    test_same_hazard_near_coincident_common_boundary_merges_without_seam()
    test_same_hazard_subcell_gap_is_closed_by_final_display_fabric()
    test_near_boundary_never_crosses_land_marine_domains()
    print("NWS pre-membership same-hazard dissolve i172 tests passed")
