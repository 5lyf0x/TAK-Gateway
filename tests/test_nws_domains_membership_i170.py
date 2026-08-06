#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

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
            "description": f"{event} description",
            "instruction": f"{event} instruction",
        },
    }


def rectangle(x0: float, x1: float, y0: float = 0.0, y1: float = 1.0):
    return [(y0, x0), (y0, x1), (y1, x1), (y1, x0)]


def candidate(alert: dict, ring, zone_id: str, index: int = 0):
    rank, _label = ext.nws_alert_rank(alert["properties"])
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
            "canonical_boundary_fabric": True,
        },
        index,
    )


class FakeGEOS314:
    available = True
    error = ""

    def __init__(self):
        self.clean_calls = []
        self.simplify_calls = []
        self.validate_calls = []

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

    def clean(self, geoms, **kwargs):
        self.clean_calls.append(kwargs)
        return list(geoms)

    def simplify(self, geoms, **kwargs):
        self.simplify_calls.append(kwargs)
        return list(geoms)

    def validate(self, _geoms, **kwargs):
        self.validate_calls.append(kwargs)
        return True


def run_pipeline(candidates):
    fake = FakeGEOS314()
    old_runtime = ext.get_geos314_runtime
    old_cache = ext.NWS_COVERAGE_LAST_GOOD_FILE
    old_legacy = ext.NWS_COVERAGE_LEGACY_CACHE_FILES
    with tempfile.TemporaryDirectory() as td:
        ext.get_geos314_runtime = lambda **_kwargs: fake
        ext.NWS_COVERAGE_LAST_GOOD_FILE = Path(td) / "nws-coverage-last-good.json"
        ext.NWS_COVERAGE_LEGACY_CACHE_FILES = ()
        try:
            result = {}
            output = ext.merge_nws_polygon_candidates(candidates, result, True, True)
        finally:
            ext.get_geos314_runtime = old_runtime
            ext.NWS_COVERAGE_LAST_GOOD_FILE = old_cache
            ext.NWS_COVERAGE_LEGACY_CACHE_FILES = old_legacy
    return fake, result, output


def memberships(output):
    return {tuple(ext.nws_feature_member_ids(item[4])) for item in output}


def test_marine_and_terrestrial_domains_never_union_across_shoreline():
    land = feature("LAND-HEAT", "Heat Advisory")
    marine = feature("MARINE-GALE", "Gale Warning")
    _fake, result, output = run_pipeline([
        candidate(land, rectangle(0.0, 1.0), "CAZ001"),
        candidate(marine, rectangle(1.0, 2.0), "PZZ001"),
    ])
    assert len(output) == 2, (result, output)
    assert {item[5]["coverage_domain"] for item in output} == {"terrestrial", "marine"}
    assert memberships(output) == {("LAND-HEAT",), ("MARINE-GALE",)}
    assert result["coverage_domain_input_counts"] == {"marine": 1, "terrestrial": 1}
    assert all("Heat Advisory + Gale Warning" not in item[4]["properties"]["event"] for item in output)


def test_same_severity_display_combines_adjacent_hazards_but_retains_all_members():
    heat = feature("HEAT-1", "Heat Advisory")
    beach = feature("BEACH-1", "Beach Hazards Statement")
    inland = feature("INLAND-HEAT", "Heat Advisory")
    beach_zone = rectangle(0.0, 1.0)
    _fake, result, output = run_pipeline([
        candidate(heat, beach_zone, "CAZ354", 0),
        candidate(beach, beach_zone, "CAZ354", 0),
        candidate(inland, rectangle(1.0, 2.0), "CAZ999", 0),
    ])
    assert len(output) == 1, (result, output)
    assert memberships(output) == {("BEACH-1", "HEAT-1", "INLAND-HEAT")}
    merged = output[0]
    assert merged[4]["properties"]["event"] == "Beach Hazards Statement + Heat Advisory"
    assert merged[5]["raster_fabric"] is True
    assert merged[5]["same_severity_union"] is True
    assert result["coverage_exact_zone_membership_groups"] == 1
    assert result["coverage_raster_fabric_applied"] is True
    assert result["coverage_raster_fabric_source_records_missing"] == 0


def test_overlapping_same_severity_zones_publish_one_combined_display_component():
    heat = feature("HEAT", "Heat Advisory")
    wind = feature("WIND", "Wind Advisory")
    _fake, result, output = run_pipeline([
        candidate(heat, rectangle(0.0, 2.0, 0.0, 2.0), "CAZ100"),
        candidate(wind, rectangle(1.0, 3.0, 1.0, 3.0), "CAZ101"),
    ])
    assert memberships(output) == {("HEAT", "WIND")}, (result, output)
    assert len(output) == 1
    combined = output[0]
    assert combined[4]["properties"]["event"] == "Heat Advisory + Wind Advisory"
    assert "TAKGATE-NWS-CLUSTER" not in combined[5]["member_alert_ids"]
    assert result["coverage_membership_overlap_parts"] >= 1
    assert result["coverage_raster_fabric_unassigned_occupied_cells"] == 0
    assert result["coverage_raster_fabric_same_domain_overlap_sq_meters"] == 0.0


def test_adjacent_parts_with_identical_membership_may_merge():
    heat = feature("HEAT-ALL", "Heat Advisory")
    _fake, result, output = run_pipeline([
        candidate(heat, rectangle(0.0, 1.0), "CAZ200", 0),
        candidate(heat, rectangle(1.0, 2.0), "CAZ201", 1),
    ])
    assert len(output) == 1, (result, output)
    assert ext.nws_feature_member_ids(output[0][4]) == ("HEAT-ALL",)
    assert output[0][5]["same_hazard_union"] is True
    assert output[0][5]["exact_membership_union"] is False
    assert result["coverage_same_hazard_dissolve_source_groups"] == 1


def test_v42_cot_reports_domain_and_raster_fabric_metadata():
    gale = feature("GALE", "Gale Warning")
    _fake, _result, output = run_pipeline([
        candidate(gale, rectangle(0.0, 1.0), "PZZ673"),
    ])
    built = ext.nws_alert_polygon_to_cot(
        output[0][4], 600, 1.0, output[0][3], output[0][5], output[0][6], 120
    )
    assert built is not None
    cot, uid, legacy_uids, _vertices, _original = built
    assert uid.startswith("TAKGATE-NWS-V45-POLY-")
    assert any(value.startswith("TAKGATE-NWS-V40-POLY-") for value in legacy_uids)
    assert 'coverage_domain="marine"' in cot
    assert 'raster_fabric="true"' in cot
    assert 'raster_fabric_sigma="1.25"' in cot
    assert 'member_alert_ids="GALE"' in cot


if __name__ == "__main__":
    test_marine_and_terrestrial_domains_never_union_across_shoreline()
    test_same_severity_display_combines_adjacent_hazards_but_retains_all_members()
    test_overlapping_same_severity_zones_publish_one_combined_display_component()
    test_adjacent_parts_with_identical_membership_may_merge()
    test_v42_cot_reports_domain_and_raster_fabric_metadata()
    print("NWS domain separation and controlled display merge compatibility tests passed")
