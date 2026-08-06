from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_gateway_source_extensions as se


def suggestion(analysis, field):
    return next(item for item in analysis["suggestions"] if item["field"] == field)


def test_authoritative_geojson_suppresses_conflicting_coordinate_guesses():
    payload = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": 1,
                "properties": {
                    "name": "Area A",
                    "controllingagency": "Agency text",
                    "status": "active",
                },
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[-81.1, 27.7], [-81.2, 27.7], [-81.1, 27.5], [-81.1, 27.7]]],
                },
            },
            {
                "type": "Feature",
                "id": 2,
                "properties": {
                    "name": "Area B",
                    "controllingagency": "Another agency",
                    "status": "active",
                },
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[-82.1, 28.7], [-82.2, 28.7], [-82.1, 28.5], [-82.1, 28.7]]],
                },
            },
        ],
    }
    analysis = se.analyze_payload(payload)
    assert analysis["analyzer_version"] == "evidence-v2"
    assert suggestion(analysis, "records.path")["value"] == "$.features[*]"
    assert suggestion(analysis, "mapping.geometry")["value"] == "$.geometry"
    assert suggestion(analysis, "mapping.latitude")["status"] == "not_applicable"
    assert suggestion(analysis, "mapping.longitude")["status"] == "not_applicable"
    assert all(item.get("value") != "$.properties.controllingagency" for item in analysis["suggestions"])


def test_separate_coordinates_require_valid_values_and_pairing():
    payload = {
        "items": [
            {"id": "A", "name": "Alpha", "latitude": 34.1, "longitude": -118.2},
            {"id": "B", "name": "Bravo", "latitude": 34.2, "longitude": -118.3},
            {"id": "C", "name": "Charlie", "latitude": 34.3, "longitude": -118.4},
        ]
    }
    analysis = se.analyze_payload(payload)
    assert suggestion(analysis, "mapping.latitude")["value"] == "$.latitude"
    assert suggestion(analysis, "mapping.longitude")["value"] == "$.longitude"


def test_unlabeled_numeric_fields_are_not_silently_assumed_coordinates():
    payload = {"items": [{"id": 1, "alpha": 34.1, "beta": -118.2}, {"id": 2, "alpha": 34.2, "beta": -118.3}]}
    analysis = se.analyze_payload(payload)
    assert suggestion(analysis, "mapping.latitude")["status"] == "unresolved"
    assert suggestion(analysis, "mapping.longitude")["status"] == "unresolved"


def test_combined_coordinates_are_reported_for_review_not_auto_applied():
    payload = {"items": [{"id": "A", "location": "34.1,-118.2"}, {"id": "B", "location": "34.2,-118.3"}]}
    analysis = se.analyze_payload(payload)
    finding = next(item for item in analysis["findings"] if item["category"] == "Combined coordinates")
    assert finding["path"] == "$.location"
    assert finding["supported_mapping"] is False
