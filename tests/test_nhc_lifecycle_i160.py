#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_external_sources as ext


def forecast(hour: int, lat: float, lon: float) -> dict:
    return {
        "kind": "point",
        "points": [(lat, lon)],
        "properties": {"name": f"+{hour} h", "forecastHour": hour},
    }


def build_set(center_lat: float, center_lon: float, offset: float = 0.0):
    storm = ext.nhc_test_sample_storm(center_lat + offset, center_lon + offset)
    storm["stormId"] = storm["id"] = "AL05TEST"
    features = [
        forecast(0, center_lat + offset, center_lon + offset),
        forecast(12, center_lat + 0.25 + offset, center_lon - 0.45 + offset),
        forecast(24, center_lat + 0.55 + offset, center_lon - 0.95 + offset),
        forecast(36, center_lat + 0.85 + offset, center_lon - 1.55 + offset),
    ]
    bands, contours = ext.nhc_build_arrival_swath_fallback(
        storm, center_lat + offset, center_lon + offset, features, {}
    )
    bands, contours, diagnostics = ext.nhc_reconcile_arrival_geometry_set(
        bands, contours, center_lat + offset, center_lon + offset
    )
    return storm, features, bands, contours, diagnostics


def test_coordinated_geometry_and_stable_uids() -> None:
    storm1, features1, bands1, contours1, diag1 = build_set(29.0, -90.0, 0.0)
    storm2, features2, bands2, contours2, diag2 = build_set(29.0, -90.0, 0.4)
    assert diag1["valid"] is True, diag1
    assert diag2["valid"] is True, diag2
    assert diag1["maximum_seam_gap_miles"] <= 1.0, diag1
    assert diag2["maximum_seam_gap_miles"] <= 1.0, diag2
    assert diag1.get("residual_overlap_area_sq_miles", 0.0) <= 0.05, diag1
    assert diag2.get("residual_overlap_area_sq_miles", 0.0) <= 0.05, diag2
    assert [ext.nhc_forecast_hour(x) for x in bands1] == sorted(ext.nhc_forecast_hour(x) for x in bands1)
    assert [ext.nhc_forecast_hour(x) for x in contours1] == sorted(ext.nhc_forecast_hour(x) for x in contours1)
    assert all(len(x["points"]) >= 4 and x["points"][0] == x["points"][-1] for x in bands1), bands1
    for feature in bands1:
        xy = [ext.nhc_xy_miles(29.0, -90.0, lat, lon) for lat, lon in feature["points"]]
        signed = sum(xy[i][0] * xy[i + 1][1] - xy[i + 1][0] * xy[i][1] for i in range(len(xy) - 1))
        assert signed >= 0.0, signed
    assert all((x.get("properties") or {}).get("coordinatedGeometry") is True for x in bands1 + contours1)

    point_uids1 = [ext.nhc_canonical_uid(storm1, "forecast-point", feature, i) for i, feature in enumerate(features1)]
    point_uids2 = [ext.nhc_canonical_uid(storm2, "forecast-point", feature, i) for i, feature in enumerate(features2)]
    band_uids1 = [ext.nhc_canonical_uid(storm1, "toa-band", feature, i) for i, feature in enumerate(bands1)]
    band_uids2 = [ext.nhc_canonical_uid(storm2, "toa-band", feature, i) for i, feature in enumerate(bands2)]
    contour_uids1 = [ext.nhc_canonical_uid(storm1, "toa-contour", feature, i) for i, feature in enumerate(contours1)]
    contour_uids2 = [ext.nhc_canonical_uid(storm2, "toa-contour", feature, i) for i, feature in enumerate(contours2)]
    assert point_uids1 == point_uids2, (point_uids1, point_uids2)
    assert band_uids1 == band_uids2, (band_uids1, band_uids2)
    assert contour_uids1 == contour_uids2, (contour_uids1, contour_uids2)
    assert [x["points"] for x in bands1] != [x["points"] for x in bands2]


def test_registry_retires_obsolete_children() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i160-nhc-registry-") as td:
        original_registry = ext.EXTERNAL_UID_REGISTRY
        original_delete = ext.send_external_delete
        ext.EXTERNAL_UID_REGISTRY = Path(td) / "external-uids.json"
        deleted = []
        try:
            ext.send_external_delete = lambda uid, _cfg, reason="": (deleted.append((uid, reason)) or True, "ok")
            first = []
            ext.register_external_uid(first, "AL05TEST:center", "TAKGATE-NHC-CENTER")
            ext.register_external_uid(first, "AL05TEST:arrival-band:hour-012", "TAKGATE-NHC-BAND-012")
            ext.register_external_uid(first, "AL05TEST:arrival-band:hour-024", "TAKGATE-NHC-BAND-024")
            result1 = {}
            ext.update_external_uid_registry("nhc_tropical", first, {}, result1)
            assert result1["active_logical_objects"] == 3, result1

            second = []
            ext.register_external_uid(second, "AL05TEST:center", "TAKGATE-NHC-CENTER")
            ext.register_external_uid(second, "AL05TEST:arrival-band:hour-012", "TAKGATE-NHC-BAND-012")
            result2 = {}
            ext.update_external_uid_registry("nhc_tropical", second, {}, result2)
            assert deleted == [("TAKGATE-NHC-BAND-024", "external-source-replaced-or-expired")], deleted
            assert result2["registry_cleanup_deletes_sent"] == 1, result2
            assert result2["active_logical_objects"] == 2, result2
        finally:
            ext.EXTERNAL_UID_REGISTRY = original_registry
            ext.send_external_delete = original_delete


def test_legacy_uid_patterns_and_invalid_geometry_guard_contract() -> None:
    source = (APP / "tak_external_sources.py").read_text()
    for prefix in (
        "TAKGATE-NHC-TOA-BAND-V147-", "TAKGATE-NHC-TOA-CONTOUR-V147-",
        "TAKGATE-NHC-FCST-", "TAKGATE-NHC-WIND-RADII-", "TAKGATE-NHC-CONE-",
    ):
        assert prefix in source, prefix
    assert "i160-nhc-canonical-lifecycle-migration" in source
    assert "NHC arrival swath withheld: coordinated advisory geometry failed" in source
    assert 'result["active_storm_count"] = len(storms)' in source


if __name__ == "__main__":
    test_coordinated_geometry_and_stable_uids()
    test_registry_retires_obsolete_children()
    test_legacy_uid_patterns_and_invalid_geometry_guard_contract()
    print("NHC lifecycle i160 tests passed")
