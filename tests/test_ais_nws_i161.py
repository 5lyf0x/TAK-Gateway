#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_external_sources as ext
import tak_gateway_setup_web as web


def feature(alert_id: str, event: str, severity: str, *, description: str = "", instruction: str = "") -> dict:
    return {
        "id": alert_id,
        "properties": {
            "id": alert_id,
            "event": event,
            "headline": f"{event} headline",
            "severity": severity,
            "urgency": "Immediate",
            "certainty": "Observed",
            "sent": "2026-07-22T00:00:00Z",
            "effective": "2026-07-22T00:00:00Z",
            "expires": "2026-07-22T06:00:00Z",
            "description": description or f"{event} description",
            "instruction": instruction or f"{event} instruction",
        },
    }


def rectangle(x0: float, x1: float, y0: float = 0.0, y1: float = 1.0):
    # Rings are stored as (lat, lon).
    return [(y0, x0), (y0, x1), (y1, x1), (y1, x0)]


def candidate(rank: int, alert: dict, ring, index: int = 0):
    return (rank, "2026-07-22T00:00:00Z", 1.0, ring, alert, None, index)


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


def run_nws(candidates):
    fake = FakeGEOS314()
    old_runtime = ext.get_geos314_runtime
    old_cache = ext.NWS_COVERAGE_LAST_GOOD_FILE
    old_legacy = ext.NWS_COVERAGE_LEGACY_CACHE_FILES
    with tempfile.TemporaryDirectory() as td:
        ext.get_geos314_runtime = lambda **_kwargs: fake
        ext.NWS_COVERAGE_LAST_GOOD_FILE = Path(td) / "nws-cache.json"
        ext.NWS_COVERAGE_LEGACY_CACHE_FILES = ()
        try:
            result = {}
            output = ext.merge_nws_polygon_candidates(candidates, result, True, True)
        finally:
            ext.get_geos314_runtime = old_runtime
            ext.NWS_COVERAGE_LAST_GOOD_FILE = old_cache
            ext.NWS_COVERAGE_LEGACY_CACHE_FILES = old_legacy
    return fake, result, output


def test_nws_cross_hazard_overlap_partitions_exact_membership_and_color() -> None:
    if not ext.SHAPELY_AVAILABLE:
        raise AssertionError("Shapely is required for the i169 NWS membership partition")
    warning = feature("WARN-1", "Severe Thunderstorm Warning", "Severe")
    emergency = feature("EMERG-1", "Flash Flood Emergency", "Extreme")
    _fake, result, output = run_nws([
        candidate(3, warning, rectangle(0.0, 1.0)),
        candidate(4, emergency, rectangle(0.5, 1.5)),
    ])
    memberships = {tuple(ext.nws_feature_member_ids(item[4])) for item in output}
    assert memberships == {
        ("WARN-1",),
        ("EMERG-1", "WARN-1"),
    }, (result, memberships)
    assert result["coverage_raster_fabric_applied"] is True
    assert result["coverage_raster_fabric_unassigned_occupied_cells"] == 0
    assert result["coverage_raster_fabric_same_domain_overlap_sq_meters"] == 0.0
    assert result["coverage_membership_partition_applied"] is True
    overlap = next(item for item in output if tuple(ext.nws_feature_member_ids(item[4])) == ("EMERG-1", "WARN-1"))
    props = overlap[4]["properties"]
    assert props["_takgateway_nws_dominant_rank"] == 4, props
    built = ext.nws_alert_polygon_to_cot(overlap[4], 600, 1.0, overlap[3], overlap[5], overlap[6], 120)
    assert built is not None
    cot, uid, _legacy, _vertices, _original = built
    assert 'color="emergency-magenta"' in cot, cot
    assert 'member_alert_ids="EMERG-1,WARN-1"' in cot, cot
    assert uid.startswith("TAKGATE-NWS-V45-POLY-")


def test_nws_touching_distinct_memberships_remain_separate() -> None:
    a = feature("A", "Flood Warning", "Severe")
    b = feature("B", "Wind Advisory", "Moderate")
    _fake1, result1, out1 = run_nws([
        candidate(3, a, rectangle(0.0, 1.0)),
        candidate(2, b, rectangle(1.0, 2.0)),
    ])
    _fake2, result2, out2 = run_nws([
        candidate(2, b, rectangle(1.0, 2.0)),
        candidate(3, a, rectangle(0.0, 1.0)),
    ])
    assert len(out1) == len(out2) == 2
    assert {tuple(ext.nws_feature_member_ids(item[4])) for item in out1} == {("A",), ("B",)}
    assert {tuple(ext.nws_feature_member_ids(item[4])) for item in out2} == {("A",), ("B",)}
    assert result1["coverage_same_severity_groups_merged"] == 0
    assert result2["coverage_same_severity_groups_merged"] == 0


def test_ais_error_classification_backoff_and_status_panel() -> None:
    assert ext.ais_classify_connection_error(RuntimeError("HTTP/1.1 503 Service Unavailable")) == (
        "upstream-http-503",
        "AISStream unavailable: HTTP 503 Service Unavailable",
    )
    assert ext.ais_classify_connection_error(RuntimeError("AISstream WebSocket handshake failed: no response")) == (
        "upstream-no-handshake",
        "AISStream unavailable: no WebSocket handshake response",
    )

    with tempfile.TemporaryDirectory(prefix="takgw-i161-ais-") as td:
        original_state = ext.AIS_CONNECTION_STATE
        original_cache = ext.AIS_VESSEL_CACHE_STATE
        original_uniform = ext.random.uniform
        ext.AIS_CONNECTION_STATE = Path(td) / "connection.json"
        ext.AIS_VESSEL_CACHE_STATE = Path(td) / "cache.json"
        ext.random.uniform = lambda _a, _b: 1.0
        try:
            first = ext.ais_record_connection_failure(RuntimeError("HTTP/1.1 503 Service Unavailable"), 600)
            second = ext.ais_record_connection_failure(RuntimeError("no response"), 600)
            assert first["retry_delay_seconds"] == 60, first
            assert second["retry_delay_seconds"] == 120, second
            assert second["consecutive_failures"] == 2
            assert "api" not in " ".join(str(v).lower() for v in second.values())
            success = ext.ais_record_connection_success({"123456789": {"mmsi": "123456789", "lat": 1.0, "lon": 2.0}}, 600)
            assert success["consecutive_failures"] == 0
            assert success["last_successful_connection"]
            cache = ext.ais_cache_status(600)
            assert cache["count"] == 1 and cache["retained"] is True, cache
        finally:
            ext.AIS_CONNECTION_STATE = original_state
            ext.AIS_VESSEL_CACHE_STATE = original_cache
            ext.random.uniform = original_uniform

    status = {
        "sources": [{
            "id": "ais_vessels",
            "enabled": True,
            "state": "error",
            "diagnostic_message": "AISStream unavailable: HTTP 503 Service Unavailable",
            "last_attempt": "2026-07-22T15:00:00Z",
            "last_successful_connection": "2026-07-22T14:00:00Z",
            "next_retry_at": "2026-07-22T15:04:00Z",
            "retry_backoff_attempt": 3,
            "cached_vessels_count": 12,
            "cached_vessels_retained": True,
            "cached_vessels_retained_until": "2026-07-22T15:10:00Z",
        }]
    }
    panel = web.ais_diagnostics_html(status)
    assert "Connection Status" in panel
    assert "AISStream unavailable: HTTP 503 Service Unavailable" in panel
    assert "Cached vessels" in panel and "12 retained until" in panel
    header = web.source_status_header_html(status, "ais_vessels")
    assert ">ERROR<" in header
    assert "HTTP 503" not in header


def test_card_layout_places_details_below_area_limits() -> None:
    source = (APP / "tak_gateway_setup_web.py").read_text()
    area_pos = source.index('<div class="nhc-group"><div class="nhc-group-title">Area / Limits</div>', source.index('collapsible_source_start("AIS Vessels"'))
    diagnostics_pos = source.index("{ais_diagnostics}", area_pos)
    timing_pos = source.index('<div class="nhc-group"><div class="nhc-group-title">Timing</div>', diagnostics_pos)
    assert area_pos < diagnostics_pos < timing_pos


if __name__ == "__main__":
    test_nws_cross_hazard_overlap_partitions_exact_membership_and_color()
    test_nws_touching_distinct_memberships_remain_separate()
    test_ais_error_classification_backoff_and_status_panel()
    test_card_layout_places_details_below_area_limits()
    print("AIS diagnostics and NWS exact-membership compatibility tests passed")
