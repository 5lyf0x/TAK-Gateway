from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import tak_external_sources as ext
import tak_gateway_setup_web as web


def _feature(uid: str, source: str, geometry_type: str = "Polygon") -> dict:
    if geometry_type == "Point":
        geometry = {"type": "Point", "coordinates": [-77.0, 38.9]}
    elif geometry_type == "LineString":
        geometry = {"type": "LineString", "coordinates": [[-77.0, 38.9], [-76.8, 39.0]]}
    else:
        geometry = {"type": "Polygon", "coordinates": [[[-77.0, 38.9], [-76.8, 38.9], [-76.8, 39.0], [-77.0, 38.9]]]}
    return {
        "type": "Feature",
        "id": uid,
        "revision": 1,
        "geometry": geometry,
        "properties": {"uid": uid, "source": source, "title": uid},
    }


def _definition(source_id: str, *, enabled: bool = True, gateway_data: bool = True, name: str = "Extension") -> dict:
    return {
        "id": source_id,
        "name": name,
        "version": "1.2.3",
        "enabled": enabled,
        "publication": {"gateway_data_tak_map": gateway_data},
    }


def test_dynamic_registry_includes_enabled_targeted_extensions_and_zero_count(tmp_path, monkeypatch):
    definitions = tmp_path / "definitions"
    statuses = tmp_path / "status"
    definitions.mkdir()
    statuses.mkdir()
    (definitions / "alpha.json").write_text(json.dumps(_definition("alpha", name="Alpha Areas")))
    (definitions / "zero.json").write_text(json.dumps(_definition("zero", name="Zero Source")))
    (definitions / "disabled.json").write_text(json.dumps(_definition("disabled", enabled=False)))
    (definitions / "direct-only.json").write_text(json.dumps(_definition("direct-only", gateway_data=False)))
    (statuses / "alpha.json").write_text(json.dumps({
        "state": "healthy",
        "message": "Published 1 object.",
        "last_success": "2026-08-02T12:00:00Z",
        "geometry_types": ["Polygon"],
    }))
    monkeypatch.setattr(ext, "SOURCE_EXTENSION_DEFINITION_DIR", definitions)
    monkeypatch.setattr(ext, "SOURCE_EXTENSION_STATUS_DIR", statuses)

    objects = {
        "alpha-1": _feature("alpha-1", "source_extension:alpha"),
        "retained-disabled": _feature("retained-disabled", "source_extension:disabled"),
    }
    rows = ext._gateway_data_source_extension_rows(objects)

    assert sorted(rows) == ["source_extension:alpha", "source_extension:zero"]
    alpha = rows["source_extension:alpha"]
    assert alpha["label"] == "Alpha Areas"
    assert alpha["extension_id"] == "alpha"
    assert alpha["dynamic"] is True
    assert alpha["source_kind"] == "source_extension"
    assert alpha["count"] == 1
    assert alpha["logical_count"] == 1
    assert alpha["geometry_types"] == ["Polygon"]
    assert rows["source_extension:zero"]["count"] == 0
    assert "source_extension:disabled" not in rows
    assert "source_extension:direct-only" not in rows


def test_dynamic_registry_falls_back_to_active_object_geometry(tmp_path, monkeypatch):
    definitions = tmp_path / "definitions"
    statuses = tmp_path / "status"
    definitions.mkdir()
    statuses.mkdir()
    (definitions / "mixed.json").write_text(json.dumps(_definition("mixed", name="Mixed Source")))
    monkeypatch.setattr(ext, "SOURCE_EXTENSION_DEFINITION_DIR", definitions)
    monkeypatch.setattr(ext, "SOURCE_EXTENSION_STATUS_DIR", statuses)

    objects = {
        "p": _feature("p", "source_extension:mixed", "Point"),
        "l": _feature("l", "source_extension:mixed", "LineString"),
        "a": _feature("a", "source_extension:mixed", "Polygon"),
    }
    row = ext._gateway_data_source_extension_rows(objects)["source_extension:mixed"]
    assert row["geometry_types"] == ["LineString", "Point", "Polygon"]


def test_snapshot_exposes_dynamic_registry_metadata(tmp_path, monkeypatch):
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps({
        "revision": 7,
        "generated_at": "2026-08-02T12:00:00Z",
        "objects": {"alpha-1": _feature("alpha-1", "source_extension:alpha")},
        "deleted": [],
        "sources": {
            "source_extension:alpha": {
                "id": "source_extension:alpha",
                "label": "Alpha Areas",
                "dynamic": True,
                "source_kind": "source_extension",
                "enabled": True,
                "count": 1,
            }
        },
        "source_registry": {
            "dynamic_source_discovery": True,
            "dynamic_source_prefix": "source_extension:",
            "source_extension_registry_version": "source-extension-registry-v1-i192",
        },
    }))
    monkeypatch.setattr(web, "EXTERNAL_SNAPSHOT_FILE", snapshot)
    payload = web.Handler.gateway_data_snapshot_payload(None, 0)
    assert payload["full"] is True
    assert payload["sources"]["source_extension:alpha"]["label"] == "Alpha Areas"
    assert payload["source_registry"]["dynamic_source_discovery"] is True
    assert payload["source_registry"]["dynamic_source_prefix"] == "source_extension:"


def test_i192_capability_and_runtime_markers_present():
    setup_text = (ROOT / "app" / "tak_gateway_setup_web.py").read_text()
    runtime_text = (ROOT / "app" / "tak_gateway_source_extensions.py").read_text()
    assert '"dynamic_source_discovery": True' in setup_text
    assert '"source_extension_registry": True' in setup_text
    assert '"zero_object_source_rows": True' in setup_text
    assert 'source-extension-runtime-v1-i192' in runtime_text
    assert "status['geometry_types'] = geometry_types" in runtime_text
