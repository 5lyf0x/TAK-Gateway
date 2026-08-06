from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_gateway_source_extensions as se


def configure_temp_dirs(tmp_path: Path) -> None:
    se.DEFINITION_DIR = tmp_path / "etc" / "definitions"
    se.SECRET_DIR = tmp_path / "etc" / "secrets"
    se.STATUS_DIR = tmp_path / "state" / "status"
    se.LKG_DIR = tmp_path / "state" / "lkg"
    se.SAMPLE_DIR = tmp_path / "state" / "samples"
    se.AUDIT_FILE = tmp_path / "state" / "audit.jsonl"
    se.LOCK_DIR = tmp_path / "state" / "locks"
    se.LOG_FILE = tmp_path / "log" / "source-extensions.log"
    se.RUN_MARKER_DIR = tmp_path / "run" / "source-extensions"
    se.SCHEDULE_DIR = tmp_path / "state" / "schedule"
    se.DRY_RUN_DIR = tmp_path / "state" / "dry-runs"
    se.DRAFT_DIR = tmp_path / "state" / "drafts"
    se.DRAFT_SECRET_DIR = tmp_path / "state" / "draft-secrets"
    se.EDIT_SESSION_DIR = tmp_path / "state" / "edit-sessions"
    se.EDIT_SESSION_SECRET_DIR = tmp_path / "state" / "edit-session-secrets"


def test_draft_lifecycle_is_separate_from_installed_sources(tmp_path):
    configure_temp_dirs(tmp_path)
    definition = se.default_definition()
    definition["id"] = "draft-test"
    definition["name"] = "Draft Test"
    definition["connector"]["url"] = "https://example.com/source.geojson"
    saved = se.save_draft(definition, {"api_key": "secret"}, "tester", completed_step=2)
    assert saved["definition"]["enabled"] is False
    assert saved["completed_step"] == 2
    assert not se.definition_path("draft-test").exists()
    assert se.draft_path("draft-test").exists()
    assert se.draft_secret_path("draft-test").stat().st_mode & 0o777 == 0o600
    listed = se.list_drafts()
    assert listed[0]["id"] == "draft-test"
    assert listed[0]["completed_step"] == 2
    loaded = se.get_draft("draft-test")
    assert loaded["definition"]["name"] == "Draft Test"
    assert loaded["configured_secret_names"] == ["api_key"]
    se.delete_draft("draft-test", "tester")
    assert not se.draft_path("draft-test").exists()


def test_final_save_removes_matching_draft(tmp_path):
    configure_temp_dirs(tmp_path)
    definition = se.default_definition()
    definition["id"] = "finish-test"
    definition["connector"]["url"] = "https://example.com/source.geojson"
    se.save_draft(definition, {}, "tester", completed_step=4)
    se.save_definition(definition, {}, "tester")
    assert se.definition_path("finish-test").exists()
    assert not se.draft_path("finish-test").exists()


def test_guided_interface_contract():
    js = (APP / "source-extension-builder.js").read_text()
    css = (APP / "source-extension-builder.css").read_text()
    card = (APP / "source_extension_builder_card.py").read_text()
    for required in (
        "geometryFamily()",
        "loadArcgisCategoryMetadata",
        "returnDistinctValues",
        "Connect and Analyze",
        "Confirm the important fields",
        "Live map preview",
        "Reset to Recommended",
        "saveDraftProgress",
        "/api/source-extensions/v1/draft/save",
        "Draft Saved",
        "Every 6 hours",
        "scheduleDropdownHtml",
        "data-se-run",
        "/api/source-extensions/v1/run",
        "Ready to enable",
        '>Export</button>',
    ):
        assert required in js
    for required in (
        ".se-map-preview",
        ".se-choice-card",
        ".se-update-grid",
        ".se-installed-stats",
        ".se-reset-row",
        ".se-opacity-field",
    ):
        assert required in css
    assert "Completed steps save automatically" in card
    assert 'id="seSaveDraft"' not in card
    assert "MilitarySpecialUseAirspace" not in js
    assert "NOAA" not in js
    assert "Put validation messages" not in js


def test_advanced_sections_default_closed_and_argb_is_technical_only():
    js = (APP / "source-extension-builder.js").read_text()
    assert "advancedOpen: {}" in js
    assert "data-advanced-key" in js
    assert "Stroke ARGB" in js and "Fill ARGB" in js
    assert "data-opacity-path" in js
    assert "No fill" in js and "No outline" in js


def test_setup_web_exposes_draft_endpoints():
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    for endpoint in (
        "/api/source-extensions/v1/draft",
        "/api/source-extensions/v1/draft/save",
        "/api/source-extensions/v1/draft/delete",
    ):
        assert endpoint in setup
    assert "source_extension_list_drafts" in setup


def test_export_from_memory_is_side_effect_free(tmp_path):
    configure_temp_dirs(tmp_path)
    definition = se.default_definition()
    definition["id"] = "export-only-test"
    definition["name"] = "Export Only Test"
    definition["version"] = "2.3.4"
    definition["enabled"] = True
    definition["connector"]["url"] = "https://example.com/source.geojson"
    se.save_draft(definition, {"api_key": "top-secret"}, "tester", completed_step=5)

    draft_before = se.draft_path("export-only-test").read_bytes()
    secret_before = se.draft_secret_path("export-only-test").read_bytes()
    audit_before = se.AUDIT_FILE.read_bytes()
    raw, filename = se.package_definition_bytes(definition)

    assert filename == "export-only-test-2-3-4.tkgsource"
    assert not se.definition_path("export-only-test").exists()
    assert not se.secret_path("export-only-test").exists()
    assert se.draft_path("export-only-test").read_bytes() == draft_before
    assert se.draft_secret_path("export-only-test").read_bytes() == secret_before
    assert se.AUDIT_FILE.read_bytes() == audit_before
    assert b"top-secret" not in raw

    with zipfile.ZipFile(io.BytesIO(raw), "r") as archive:
        packaged = json.loads(archive.read("source-definition.json"))
        manifest = json.loads(archive.read("manifest.json"))
        assert packaged["id"] == "export-only-test"
        assert packaged["enabled"] is False
        assert manifest["secrets_exported"] is False
        assert "configured_secret_names" not in packaged
        for line in archive.read("CHECKSUMS.sha256").decode("utf-8").splitlines():
            digest, name = line.split("  ", 1)
            assert __import__("hashlib").sha256(archive.read(name)).hexdigest() == digest


def test_export_route_and_browser_contract_are_side_effect_free():
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    js = (APP / "source-extension-builder.js").read_text()
    assert 'package_definition_bytes as source_extension_package_definition_bytes' in setup
    assert 'if path == "/api/source-extensions/v1/export":' in setup
    assert 'source_extension_package_definition_bytes(data.get("definition") or {})' in setup
    export_block = js[js.index("async function exportDefinition()"):js.index("function technicalDefinitionText()") ]
    assert "/api/source-extensions/v1/export?token=" in export_block
    assert "/api/source-extensions/v1/save" not in export_block
    assert "loadInstalled()" not in export_block
    assert "state.editing = true" not in export_block
    assert "state.secrets" not in export_block
    assert "URL.createObjectURL" in export_block


def test_installed_source_export_still_uses_saved_definition(tmp_path):
    configure_temp_dirs(tmp_path)
    definition = se.default_definition()
    definition["id"] = "installed-export-test"
    definition["name"] = "Installed Export Test"
    definition["connector"]["url"] = "https://example.com/source.geojson"
    se.save_definition(definition, {"api_key": "installed-secret"}, "tester")
    audit_before = se.AUDIT_FILE.read_bytes()
    raw, filename = se.package_bytes("installed-export-test")
    assert filename == "installed-export-test-1-0-0.tkgsource"
    assert b"installed-secret" not in raw
    assert se.AUDIT_FILE.read_bytes() == audit_before
    with zipfile.ZipFile(io.BytesIO(raw), "r") as archive:
        packaged = json.loads(archive.read("source-definition.json"))
        assert packaged["id"] == "installed-export-test"
        assert packaged["enabled"] is False



def test_updates_step_uses_compact_dropdown_and_synchronized_recommendation():
    js = (APP / "source-extension-builder.js").read_text()
    assert "scheduleDropdownHtml" in js
    assert "Every 6 hours — Recommended" not in js  # generated dynamically, not statically assigned to a conflicting card
    assert "name=\"seUpdatePreset\"" not in js
    assert "id=\"se-guided-updatePreset\"" not in js  # generated by guidedSelect at runtime
    assert "guidedSelect('Check for updates', 'updatePreset'" in js
    assert "customIntervalValue" in js and "customIntervalUnit" in js
    assert "Last-known-good data is the most recent complete source cycle" in js
    assert "LKG / Last-known-good data" not in js
    assert "Advanced Update and Lifecycle Settings" in js


def test_reference_polygon_recommendation_is_six_hours_generic():
    js = (APP / "source-extension-builder.js").read_text()
    assert "sourceLooksLikeReferenceData" in js
    assert "state.definition.retrieval.interval_seconds = 21600" in js
    assert "Dataset-maintenance timestamps" in js
    assert "MilitarySpecialUseAirspace" not in js
    assert "NOAA" not in js


def test_manual_run_request_prevents_overlap_and_preserves_enabled_state(tmp_path, monkeypatch):
    configure_temp_dirs(tmp_path)
    se.ensure_runtime_dirs = lambda: None
    definition = se.default_definition()
    definition["id"] = "manual-test"
    definition["name"] = "Manual Test"
    definition["enabled"] = False
    definition["connector"]["url"] = "https://example.com/source.geojson"
    se.DEFINITION_DIR.mkdir(parents=True, exist_ok=True)
    se._atomic_write_text(se.definition_path("manual-test"), json.dumps(se.normalize_definition(definition)) + "\n", 0o640)

    class FakeProcess:
        pid = __import__("os").getpid()

    calls = []
    monkeypatch.setattr(se.subprocess, "Popen", lambda args, **kwargs: calls.append((args, kwargs)) or FakeProcess())
    result = se.request_manual_run("manual-test", "tester")
    assert result["ok"] is True
    assert result["accepted"] is True
    assert se.get_definition("manual-test", include_secret_names=False)["enabled"] is False
    status = json.loads(se.status_path("manual-test").read_text())
    assert status["state"] == "queued"
    assert calls and "--manual" in calls[0][0]

    duplicate = se.request_manual_run("manual-test", "tester")
    assert duplicate["ok"] is False
    assert duplicate["busy"] is True
    assert "already queued or running" in duplicate["error"]
    audit = se.AUDIT_FILE.read_text()
    assert "manual-run-requested" in audit


def test_run_cycle_lock_and_manual_audit(tmp_path, monkeypatch):
    configure_temp_dirs(tmp_path)
    se.ensure_runtime_dirs = lambda: None
    definition = se.default_definition()
    definition["id"] = "cycle-test"
    definition["name"] = "Cycle Test"
    definition["connector"]["url"] = "https://example.com/source.geojson"
    definition["publication"] = {"gateway_data_tak_map": False, "direct_feed": False, "tak_server_destinations": False, "recording_replay": False}
    se.DEFINITION_DIR.mkdir(parents=True, exist_ok=True)
    se._atomic_write_text(se.definition_path("cycle-test"), json.dumps(se.normalize_definition(definition)) + "\n", 0o640)
    monkeypatch.setattr(se, "fetch_payload", lambda definition: {"payload": {"items": []}, "http_status": 200})
    monkeypatch.setattr(se, "map_records", lambda definition, payload: {"valid_count": 1, "rejected_count": 0, "records_received": 1, "objects": [{"uid": "one"}]})
    monkeypatch.setattr(se, "object_to_cots", lambda definition, item: ['<event uid="one"></event>'])
    monkeypatch.setattr(se, "_publish_cot", lambda definition, cot: (True, ["test"]))
    result = se.run_cycle("cycle-test", run_kind="manual", actor="tester")
    assert result["state"] == "healthy"
    assert result["run_kind"] == "manual"
    assert result["objects_valid"] == 1
    assert not se.run_lock_path("cycle-test").exists()
    audit = se.AUDIT_FILE.read_text()
    assert "manual-run-start" in audit and "manual-run-complete" in audit


def test_setup_web_manual_run_route_contract():
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    assert "request_manual_run as source_extension_request_manual_run" in setup
    assert 'if path == "/api/source-extensions/v1/run":' in setup
    assert "202 if result.get(\"ok\") else 409" in setup



def test_interrupted_manual_run_recovers_status_and_reenables_ui(tmp_path, monkeypatch):
    configure_temp_dirs(tmp_path)
    se.ensure_runtime_dirs = lambda: None
    definition = se.default_definition()
    definition["id"] = "interrupted-test"
    definition["name"] = "Interrupted Test"
    definition["connector"]["url"] = "https://example.com/source.geojson"
    se.DEFINITION_DIR.mkdir(parents=True, exist_ok=True)
    se._atomic_write_text(se.definition_path("interrupted-test"), json.dumps(se.normalize_definition(definition)) + "\n", 0o640)
    se.atomic_write_json(se.status_path("interrupted-test"), {
        "source_id": "interrupted-test", "state": "running", "message": "Source cycle is running."
    })
    se.atomic_write_json(se.run_lock_path("interrupted-test"), {
        "source_id": "interrupted-test", "token": "dead", "state": "running", "pid": 424242,
        "created_at": se.now_iso(), "updated_at": se.now_iso(), "run_kind": "manual", "actor": "tester"
    })
    monkeypatch.setattr(se, "_pid_alive", lambda pid: False)
    status = se.get_status("interrupted-test")
    assert status["state"] == "error"
    assert "stopped unexpectedly" in status["message"]
    assert not se.run_lock_path("interrupted-test").exists()
    listed = se.list_definitions()
    assert listed[0]["status"]["state"] == "error"
    assert "run-interrupted" in se.AUDIT_FILE.read_text()
