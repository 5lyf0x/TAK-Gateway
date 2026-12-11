#!/usr/bin/env python3
"""Regression tests for the missing current-storm 0-hour NHC footprint."""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import tak_external_sources as ext


def sample_set():
    lat, lon = 29.859597, -64.576780
    storm = ext.nhc_test_sample_storm(lat, lon)
    forecast = [
        {"kind": "point", "points": [(lat + 0.30 * i, lon - 0.35 * i)],
         "properties": {"forecastHour": 12 * i, "name": f"+{12*i} h"}}
        for i in range(4)
    ]
    return storm, lat, lon, forecast


def test_current_hour_polygon_is_present_with_existing_forecast_bands():
    storm, lat, lon, forecast = sample_set()
    bands, contours = ext.nhc_build_arrival_swath_fallback(storm, lat, lon, forecast, {})
    bands, contours, checks = ext.nhc_reconcile_arrival_geometry_set(bands, contours, lat, lon)
    assert checks["valid"], checks
    assert checks["residual_overlap_area_sq_miles"] <= 0.05
    assert [ext.nhc_forecast_hour(b) for b in bands] == [0, 12, 24, 36]
    assert [ext.nhc_forecast_hour(c) for c in contours] == [12, 24, 36]
    core = bands[0]
    assert core["properties"]["currentStormFootprint"] is True
    assert core["properties"]["name"] == "Current (0h)"
    assert core["points"][0] == core["points"][-1]
    assert len(core["points"]) >= 32
    assert core["style"]["poly_rgb"] == 0x7F1D1D
    if ext.SHAPELY_AVAILABLE:
        from shapely.geometry import Point, Polygon
        footprint = Polygon([ext.nhc_xy_miles(lat, lon, p[0], p[1]) for p in core["points"]])
        assert footprint.contains(Point(0.0, 0.0))
        other = [Polygon([ext.nhc_xy_miles(lat, lon, p[0], p[1]) for p in b["points"]]) for b in bands[1:]]
        assert max(footprint.intersection(o).area for o in other) < 0.05


def test_current_circle_cot_published_as_stable_unique_polygon():
    storm, lat, lon, forecast = sample_set()
    bands, contours = ext.nhc_build_arrival_swath_fallback(storm, lat, lon, forecast, {})
    bands, contours, checks = ext.nhc_reconcile_arrival_geometry_set(bands, contours, lat, lon)
    assert checks["valid"]
    events = [ext.nhc_toa_polygon_to_cot(storm, band, i, len(bands), 900) for i, band in enumerate(bands)]
    assert all(events)
    root = ET.fromstring(events[0])
    assert root.attrib["type"] == "u-d-f"
    assert root.find("./detail/fillColor") is not None
    assert root.find("./detail/strokeColor") is not None
    assert len(root.findall("./detail/link")) >= 32
    assert root.find("./detail/takgateway_external").attrib["product"] == "arrival-time-band"
    assert len({ET.fromstring(e).attrib["uid"] for e in events}) == 4
    assert root.attrib["uid"] == ext.nhc_canonical_uid(storm, "ARRIVAL-BAND", bands[0], 0)


def test_circle_survives_without_shapely():
    storm, lat, lon, forecast = sample_set()
    original = ext.SHAPELY_AVAILABLE
    try:
        ext.SHAPELY_AVAILABLE = False
        bands, contours = ext.nhc_build_arrival_swath_fallback(storm, lat, lon, forecast, {})
        bands, contours, checks = ext.nhc_reconcile_arrival_geometry_set(bands, contours, lat, lon)
        assert checks["valid"], checks
        assert [ext.nhc_forecast_hour(b) for b in bands] == [0, 12, 24, 36]
        assert len(contours) == 3
    finally:
        ext.SHAPELY_AVAILABLE = original


if __name__ == "__main__":
    test_current_hour_polygon_is_present_with_existing_forecast_bands()
    test_current_circle_cot_published_as_stable_unique_polygon()
    test_circle_survives_without_shapely()
    print("NHC current 0h circle tests passed")
