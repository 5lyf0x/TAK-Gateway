from __future__ import annotations

import json
import sys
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


def installed_definition(source_id: str = "installed-source") -> dict:
    definition = se.default_definition()
    definition["id"] = source_id
    definition["name"] = "Installed Source"
    definition["connector"]["url"] = "https://example.com/source.geojson"
    definition["retrieval"]["interval_seconds"] = 21600
    definition["presentation"]["fill_argb"] = "536906552"
    definition["publication"]["tak_server_destinations"] = True
    return definition


def test_installed_edits_use_hidden_recovery_session_not_visible_draft(tmp_path):
    configure_temp_dirs(tmp_path)
    definition = installed_definition()
    se.save_definition(definition, {"api_key": "installed-secret"}, "tester")

    edited = json.loads(json.dumps(definition))
    edited["name"] = "Unsaved Installed Edit"
    edited["retrieval"]["interval_seconds"] = 3600
    state = {
        "definition": edited,
        "guided": {"sourceUrl": edited["connector"]["url"], "updatePreset": "3600"},
        "analysis": {"format": "GeoJSON FeatureCollection", "suggestions": []},
        "sample": {"type": "FeatureCollection", "features": []},
        "completed_steps": [0, 1, 2, 3, 4, 6],
    }
    result = se.save_edit_session(edited, {"api_key": "replacement"}, "tester", state, state["completed_steps"])

    assert result["builder_state"]["definition"]["name"] == "Unsaved Installed Edit"
    assert se.list_drafts() == []
    listed = se.list_definitions()
    assert listed[0]["has_edit_session"] is True
    assert listed[0]["edit_session_saved_at"]
    assert se.get_definition("installed-source", include_secret_names=False)["name"] == "Installed Source"

    recovered = se.get_edit_session("installed-source")
    assert recovered["builder_state"]["definition"]["name"] == "Unsaved Installed Edit"
    assert recovered["builder_state"]["completed_steps"] == [0, 1, 2, 3, 4, 6]
    assert recovered["configured_secret_names"] == ["api_key"]
    assert se.edit_session_path("installed-source").stat().st_mode & 0o777 == 0o640
    assert se.edit_session_secret_path("installed-source").stat().st_mode & 0o777 == 0o600


def test_legacy_installed_draft_is_migrated_and_hidden(tmp_path):
    configure_temp_dirs(tmp_path)
    definition = installed_definition("legacy-source")
    se.save_definition(definition, {}, "tester")

    legacy = json.loads(json.dumps(definition))
    legacy["name"] = "Legacy Unsaved Edit"
    legacy["enabled"] = False
    se.ensure_dirs()
    se._atomic_write_text(
        se.draft_path("legacy-source"),
        json.dumps({"saved_at": se.now_iso(), "completed_step": 3, "definition": legacy}) + "\n",
        0o640,
    )
    se._atomic_write_text(se.draft_secret_path("legacy-source"), json.dumps({"api_key": "legacy"}) + "\n", 0o600)

    assert se.list_drafts() == []
    assert not se.draft_path("legacy-source").exists()
    assert se.edit_session_path("legacy-source").exists()
    recovered = se.get_edit_session("legacy-source")
    assert recovered["builder_state"]["definition"]["name"] == "Legacy Unsaved Edit"
    assert recovered["builder_state"]["completed_steps"] == [0, 1, 2, 3]


def test_new_draft_cannot_duplicate_an_installed_source(tmp_path):
    configure_temp_dirs(tmp_path)
    definition = installed_definition("duplicate-source")
    se.save_definition(definition, {}, "tester")
    try:
        se.save_draft(definition, {}, "tester", completed_step=2)
    except ValueError as exc:
        assert "edit session" in str(exc)
    else:
        raise AssertionError("Installed source was incorrectly saved as a visible draft")
    assert se.list_drafts() == []


def test_save_discard_toggle_and_delete_edit_session_lifecycle(tmp_path):
    configure_temp_dirs(tmp_path)
    definition = installed_definition("lifecycle-source")
    se.save_definition(definition, {}, "tester")
    edited = json.loads(json.dumps(definition))
    edited["description"] = "Unsaved description"
    edited["enabled"] = True
    se.save_edit_session(edited, {}, "tester", {"definition": edited, "completed_steps": [0, 1]}, [0, 1])

    toggled = se.set_enabled("lifecycle-source", False, "tester")
    assert toggled["enabled"] is False
    assert se.get_edit_session("lifecycle-source")["builder_state"]["definition"]["enabled"] is False

    se.delete_edit_session("lifecycle-source", "tester")
    assert not se.edit_session_path("lifecycle-source").exists()
    assert se.get_definition("lifecycle-source", include_secret_names=False)["description"] != "Unsaved description"

    se.save_edit_session(edited, {}, "tester", {"definition": edited, "completed_steps": [0, 1]}, [0, 1])
    edited["description"] = "Saved description"
    edited["enabled"] = False
    se.save_definition(edited, {}, "tester")
    assert not se.edit_session_path("lifecycle-source").exists()
    assert se.get_definition("lifecycle-source", include_secret_names=False)["description"] == "Saved description"

    se.save_edit_session(edited, {}, "tester", {"definition": edited, "completed_steps": [0]}, [0])
    se.delete_definition("lifecycle-source", "tester")
    assert not se.edit_session_path("lifecycle-source").exists()
    assert not se.definition_path("lifecycle-source").exists()


def test_browser_contract_preserves_installed_configuration_during_reanalysis():
    js = (APP / "source-extension-builder.js").read_text(encoding="utf-8")
    setup = (APP / "tak_gateway_setup_web.py").read_text(encoding="utf-8")
    card = (APP / "source_extension_builder_card.py").read_text(encoding="utf-8")

    for required in (
        "installedSourceId",
        "edit-session/save",
        "edit-session/delete",
        "applyRecoveredBuilderState",
        "restoreExplicitOperatorConfiguration",
        "assessAnalysisMerge",
        "Existing configuration preserved",
        "Source reanalyzed. Existing configuration was preserved.",
        "Unsaved edit",
        "Resume Edit",
    ):
        assert required in js
    assert "const drafts = (data.drafts || []).filter((item) => !installedIds.has(item.id));" in js
    assert "state.complete = new Set([...Array(steps.length).keys()]);" in js
    assert "state.complete.delete(5);" in js
    assert "restoreWorkingState(previousSnapshot)" in js
    assert 'id="seDiscardEdit"' in card
    for endpoint in (
        "/api/source-extensions/v1/edit-session",
        "/api/source-extensions/v1/edit-session/save",
        "/api/source-extensions/v1/edit-session/delete",
    ):
        assert endpoint in setup
