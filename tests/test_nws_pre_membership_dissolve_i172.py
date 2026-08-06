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
    # Keep topology identical while using compact fixtures suitable for the
    # production 600 m / 2x / 300 m raster profile.
    scale = 0.03
    return [
        (y0 * scale, x0 * scale),
        (y0 * scale, x1 * scale),
        (y1 * scale, x1 * scale),
        (y1 * scale, x0 * scale),
    ]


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


def test_adjacent_land_heat_alerts_with_different_ids_dissolve_to_one_component():
    rows = [
        candidate(feature(f"HEAT-{i}", "Heat Advisory"), rectangle(float(i), float(i + 1)), f"CAZ{i:03d}")
        for i in range(6)
    ]
    result, output = run_pipeline(rows)
    assert len(output) == 1, (result, output)
    item = output[0]
    assert item[4]["properties"]["event"] == "Heat Advisory"
    assert ext.nws_feature_member_ids(item[4]) == tuple(f"HEAT-{i}" for i in range(6))
    assert item[5]["coverage_domain"] == "terrestrial"
    assert item[5]["same_hazard_dissolve"] is True
    assert item[5]["same_hazard_union"] is True
    assert item[5]["merged_source_polygons"] == 6
    assert result["coverage_same_hazard_dissolve_source_groups"] == 1
    assert result["coverage_same_hazard_dissolve_source_polygons_absorbed"] == 5
    assert result["coverage_same_hazard_dissolve_source_alert_identity_agnostic"] is True
    merged_zone_ids = set(str(item[5].get("merged_zone_ids") or "").split(","))
    assert {f"CAZ{i:03d}" for i in range(6)}.issubset(merged_zone_ids)


def test_adjacent_marine_gale_alerts_dissolve_but_do_not_cross_to_land():
    marine_rows = [
        candidate(feature(f"GALE-{i}", "Gale Warning"), rectangle(float(i), float(i + 1)), f"PZZ{i:03d}")
        for i in range(3)
    ]
    land = candidate(feature("LAND-GALE", "Gale Warning"), rectangle(3.0, 4.0), "CAZ999")
    result, output = run_pipeline([*marine_rows, land])
    assert len(output) == 2, (result, output)
    marine = next(item for item in output if item[5]["coverage_domain"] == "marine")
    terrestrial = next(item for item in output if item[5]["coverage_domain"] == "terrestrial")
    assert ext.nws_feature_member_ids(marine[4]) == ("GALE-0", "GALE-1", "GALE-2")
    assert ext.nws_feature_member_ids(terrestrial[4]) == ("LAND-GALE",)


def test_disconnected_same_hazard_components_stay_separate():
    result, output = run_pipeline([
        candidate(feature("HEAT-A", "Heat Advisory"), rectangle(0.0, 1.0), "CAZ100"),
        candidate(feature("HEAT-B", "Heat Advisory"), rectangle(1.0, 2.0), "CAZ101"),
        candidate(feature("HEAT-C", "Heat Advisory"), rectangle(5.0, 6.0), "CAZ102"),
    ])
    assert len(output) == 2, (result, output)
    memberships = {ext.nws_feature_member_ids(item[4]) for item in output}
    assert memberships == {("HEAT-A", "HEAT-B"), ("HEAT-C",)}


def test_different_cap_severity_remains_separate_even_when_touching():
    result, output = run_pipeline([
        candidate(feature("HEAT-M", "Heat Advisory", "Moderate"), rectangle(0.0, 1.0), "CAZ200"),
        candidate(feature("HEAT-S", "Heat Advisory", "Severe"), rectangle(1.0, 2.0), "CAZ201"),
    ])
    assert len(output) == 2, (result, output)


def test_partial_cross_hazard_overlap_retains_membership_in_one_same_severity_display_component():
    result, output = run_pipeline([
        candidate(feature("HEAT-A", "Heat Advisory"), rectangle(0.0, 1.0, 0.0, 2.0), "CAZ300"),
        candidate(feature("HEAT-B", "Heat Advisory"), rectangle(1.0, 2.0, 0.0, 2.0), "CAZ301"),
        candidate(feature("WIND", "Wind Advisory"), rectangle(1.0, 3.0, 1.0, 3.0), "CAZ302"),
    ])
    memberships = {ext.nws_feature_member_ids(item[4]) for item in output}
    assert memberships == {("HEAT-A", "HEAT-B", "WIND")}
    assert len(output) == 1
    assert output[0][4]["properties"]["event"] == "Heat Advisory + Wind Advisory"
    assert output[0][5]["raster_fabric"] is True
    assert result["coverage_same_hazard_dissolve_source_groups"] == 1
    assert result["coverage_membership_overlap_parts"] >= 1
    assert result["coverage_raster_fabric_source_records_missing"] == 0


if __name__ == "__main__":
    test_adjacent_land_heat_alerts_with_different_ids_dissolve_to_one_component()
    test_adjacent_marine_gale_alerts_dissolve_but_do_not_cross_to_land()
    test_disconnected_same_hazard_components_stay_separate()
    test_different_cap_severity_remains_separate_even_when_touching()
    test_partial_cross_hazard_overlap_retains_membership_in_one_same_severity_display_component()
    print("NWS pre-membership alert-ID-agnostic dissolve i172 tests passed")
