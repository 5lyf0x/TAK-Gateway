#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))
import tak_external_sources as ext


def feature(alert_id, event, severity):
    return {
        "id": alert_id,
        "properties": {
            "id": alert_id,
            "event": event,
            "headline": event,
            "severity": severity,
            "urgency": "Immediate",
            "certainty": "Observed",
            "sent": "2026-07-22T00:00:00Z",
            "expires": "2099-07-22T06:00:00Z",
        },
    }


def rectangle(x0, x1, y0=0.0, y1=1.0):
    return [(y0, x0), (y0, x1), (y1, x1), (y1, x0)]


def candidate(rank, alert, ring, index=0):
    return (
        rank,
        "2026-07-22T00:00:00Z",
        1.0,
        ring,
        alert,
        {
            "zone_id": f"z{index}",
            "zone_type": "forecast",
            "geometry_provenance": "ugc-zone-fabric",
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
        claimed = None
        out = []
        for geom in geoms:
            cleaned = geom if claimed is None else geom.difference(claimed)
            out.append(cleaned)
            claimed = geom if claimed is None else claimed.union(geom)
        return out

    def simplify(self, geoms, **kwargs):
        self.simplify_calls.append(kwargs)
        return list(geoms)

    def validate(self, geoms, **kwargs):
        self.validate_calls.append(kwargs)
        return True


def run_with_fake(candidates):
    fake = FakeGEOS314()
    old = ext.get_geos314_runtime
    old_cache = ext.NWS_COVERAGE_LAST_GOOD_FILE
    old_legacy = ext.NWS_COVERAGE_LEGACY_CACHE_FILES
    with tempfile.TemporaryDirectory() as td:
        ext.get_geos314_runtime = lambda **_kw: fake
        ext.NWS_COVERAGE_LAST_GOOD_FILE = Path(td) / "nws-cache.json"
        ext.NWS_COVERAGE_LEGACY_CACHE_FILES = ()
        try:
            result = {}
            output = ext.merge_nws_polygon_candidates(candidates, result, True, True)
        finally:
            ext.get_geos314_runtime = old
            ext.NWS_COVERAGE_LAST_GOOD_FILE = old_cache
            ext.NWS_COVERAGE_LEGACY_CACHE_FILES = old_legacy
    return fake, result, output


def test_private_coveragecleaner_is_the_active_priority_path():
    high = feature("HIGH", "Tornado Warning", "Extreme")
    low = feature("LOW", "Flood Advisory", "Moderate")
    fake, result, output = run_with_fake(
        [candidate(4, high, rectangle(0, 1), 0), candidate(2, low, rectangle(0.8, 1.8), 1)]
    )
    assert fake.clean_calls and fake.simplify_calls and fake.validate_calls
    call = fake.clean_calls[0]
    assert call["overlap_merge_strategy"] == ext.GEOS_MERGE_MIN_INDEX
    assert call["snapping_distance"] == ext.NWS_COVERAGE_SNAP_METERS
    assert call["gap_maximum_width"] == ext.NWS_COVERAGE_GAP_MAX_METERS
    assert result["coverage_clean_applied"] is True
    assert result["coverage_private_geos_version"].startswith("3.14.1")
    assert result["coverage_geos_version"] == "3.14.1"
    assert result["coverage_validate_supported"] is True
    assert result["shapely_geos_version"] == ext.SHAPELY_GEOS_VERSION
    assert result["coverage_invariants_passed"] is True
    assert len(output) == 2
    assert {tuple(ext.nws_feature_member_ids(item[4])) for item in output} == {
        ("LOW",), ("HIGH", "LOW")
    }
    assert result["coverage_raster_fabric_applied"] is True
    assert result["coverage_raster_fabric_unassigned_occupied_cells"] == 0
    polygons = [ext.shapely_polygon_from_ring(item[3]) for item in output]
    for left in range(len(polygons)):
        for right in range(left + 1, len(polygons)):
            assert float(polygons[left].intersection(polygons[right]).area) <= 1e-12


def test_touching_same_severity_groups_merge_after_cleaning_in_display_fabric():
    a = feature("A", "Winter Storm Warning", "Severe")
    b = feature("B", "Ice Storm Warning", "Severe")
    fake, result, output = run_with_fake(
        [candidate(3, a, rectangle(0, 1), 0), candidate(3, b, rectangle(1, 2), 1)]
    )
    assert fake.clean_calls
    assert len(output) == 1, (result, output)
    assert output[0][5]["same_severity_union"] is True
    assert output[0][5]["raster_fabric"] is True
    assert {tuple(ext.nws_feature_member_ids(item[4])) for item in output} == {("A", "B")}
    assert result["coverage_raster_fabric_same_domain_overlap_sq_meters"] == 0.0


def test_iteration_neutral_cache_contract_rejects_i168_membership_cache():
    assert ext.NWS_COVERAGE_LAST_GOOD_FILE.name == "nws-coverage-last-good.json"
    assert ext.NWS_COVERAGE_CACHE_VERSION == "nws-coverage-v12"
    assert ext.NWS_COVERAGE_CACHE_COMPATIBLE_VERSIONS == frozenset({"nws-coverage-v12"})
    source = (APP / "tak_external_sources.py").read_text()
    installer = (ROOT / "install.sh").read_text()
    assert "coverage_last_good_cache_migrated" in source
    assert 'NWS_COVERAGE_CACHE="/var/lib/tak-gateway/nws-coverage-last-good.json"' in installer


def test_obsolete_raster_fallback_is_absent_and_shared_fabric_module_is_present():
    source = (APP / "tak_external_sources.py").read_text()
    for token in (
        "def nws_raster_fallback",
        "coverage_raster_fallback",
        "def nws_planar_overlay_records",
        "def nws_snap_metric_records",
        "NWS_PLANAR_OVERLAY_GRID_METERS",
    ):
        assert token not in source, token
    fabric = (APP / "tak_gateway_nws_raster_fabric.py").read_text()
    assert "def build_shared_gaussian_fabric" in fabric
    assert "def nws_apply_shared_gaussian_raster_fabric" in source
    assert ext.NWS_RASTER_FABRIC_GAUSSIAN_SIGMA == 1.25
    assert ext.NWS_RASTER_FABRIC_OUTPUT_CELL_METERS == 300.0
    assert ext.NWS_COVERAGE_SCOPE == "nws_external_source_only"


if __name__ == "__main__":
    test_private_coveragecleaner_is_the_active_priority_path()
    test_touching_same_severity_groups_merge_after_cleaning_in_display_fabric()
    test_iteration_neutral_cache_contract_rejects_i168_membership_cache()
    test_obsolete_raster_fallback_is_absent_and_shared_fabric_module_is_present()
    print("NWS private CoverageCleaner and membership compatibility tests passed")
