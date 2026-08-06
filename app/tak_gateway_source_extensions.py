#!/usr/bin/env python3
"""Declarative Source Extension Builder/runtime for TAK Gateway i192.

Phase-one support: HTTP JSON/GeoJSON sources, sample analysis, safe field mapping,
Shapely-backed geometry processing, package import/export, isolated secrets, dry
runs, automatic health/statistics, and scheduled publication through TAK Gateway.
No extension-supplied executable code is accepted.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from tak_gateway_runtime_common import (
    ETC_DIR, STATE_DIR, LOG_DIR, CORE_ENV, atomic_write_json, bool_env,
    cot_stale_time, ensure_runtime_dirs, now_iso, parse_env, read_json,
    send_to_direct_feed, send_to_tak_server, xml_attr, xml_text,
)

try:
    from shapely.geometry import GeometryCollection, LineString, MultiLineString, MultiPoint, MultiPolygon, Point, Polygon, mapping, shape
    from shapely.ops import unary_union
    try:
        from shapely.validation import make_valid
    except Exception:
        make_valid = None
    SHAPELY_AVAILABLE = True
    SHAPELY_ERROR = ""
except Exception as exc:
    GeometryCollection = LineString = MultiLineString = MultiPoint = MultiPolygon = Point = Polygon = None
    mapping = shape = unary_union = None
    make_valid = None
    SHAPELY_AVAILABLE = False
    SHAPELY_ERROR = str(exc)

try:
    from tak_gateway_geos314 import get_geos314_runtime
except Exception:
    get_geos314_runtime = None

DEFINITION_DIR = ETC_DIR / "source-extensions" / "definitions"
SECRET_DIR = ETC_DIR / "source-extensions" / "secrets"
STATUS_DIR = STATE_DIR / "source-extensions" / "status"
LKG_DIR = STATE_DIR / "source-extensions" / "last-known-good"
SAMPLE_DIR = STATE_DIR / "source-extensions" / "samples"
AUDIT_FILE = STATE_DIR / "source-extensions" / "audit.jsonl"
LOCK_DIR = STATE_DIR / "source-extensions" / "locks"
RUN_MARKER_DIR = Path("/run/tak-gateway/source-extensions")
SCHEDULE_DIR = STATE_DIR / "source-extensions" / "schedule"
DRY_RUN_DIR = STATE_DIR / "source-extensions" / "dry-runs"
DRAFT_DIR = STATE_DIR / "source-extensions" / "drafts"
DRAFT_SECRET_DIR = STATE_DIR / "source-extensions" / "draft-secrets"
EDIT_SESSION_DIR = STATE_DIR / "source-extensions" / "edit-sessions"
EDIT_SESSION_SECRET_DIR = STATE_DIR / "source-extensions" / "edit-session-secrets"
LOG_FILE = LOG_DIR / "source-extensions.log"
PACKAGE_SCHEMA = "tak-gateway-source-extension-v1"
RUNTIME_VERSION = "source-extension-runtime-v1-i192"
DEFAULT_MAX_RESPONSE_MB = 20
MAX_PACKAGE_BYTES = 25 * 1024 * 1024
MAX_RECORDS = 10000
COORDINATOR_HEARTBEAT_SECONDS = 2.0
ID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,126}[a-z0-9])?$")

FALLBACK_ICON_REGISTRY = [
    {"id":"tak.generic.friendly","name":"Generic Friendly","category":"General","cot_type":"a-f-G-U-C","sidc":"SFGPU----------","usericon":"","source":"TAK built-in"},
    {"id":"tak.generic.neutral","name":"Generic Neutral","category":"General","cot_type":"a-n-G-U-C","sidc":"SNGPU----------","usericon":"","source":"TAK built-in"},
    {"id":"tak.generic.unknown","name":"Generic Unknown","category":"General","cot_type":"a-u-G-U-C","sidc":"SUGPU----------","usericon":"","source":"TAK built-in"},
    {"id":"atak.spot.red","name":"Spot Map Red","category":"Spot Map","cot_type":"b-m-p-s-m","sidc":"","usericon":"COT_MAPPING_SPOTMAP/b-m-p-s-m/-65536","source":"ATAK built-in"},
    {"id":"atak.spot.orange","name":"Spot Map Orange","category":"Spot Map","cot_type":"b-m-p-s-m","sidc":"","usericon":"COT_MAPPING_SPOTMAP/b-m-p-s-m/-23296","source":"ATAK built-in"},
    {"id":"tak.emergency.operations","name":"Emergency Operations","category":"Emergency","cot_type":"a-f-G-E-O","sidc":"SFGPE----------","usericon":"","source":"TAK built-in"},
    {"id":"tak.emergency.medical","name":"Emergency Medical","category":"Emergency","cot_type":"a-f-G-E-M","sidc":"SFGPE----------","usericon":"","source":"TAK built-in"},
    {"id":"tak.infrastructure.hospital","name":"Hospital","category":"Infrastructure","cot_type":"a-f-G-I-H","sidc":"SFGPI----------","usericon":"","source":"TAK built-in"},
    {"id":"tak.transport.vehicle","name":"Vehicle","category":"Transportation","cot_type":"a-f-G-E-V","sidc":"SFGPEV---------","usericon":"","source":"TAK built-in"},
    {"id":"tak.transport.aircraft","name":"Aircraft","category":"Transportation","cot_type":"a-f-A","sidc":"SFAP-----------","usericon":"","source":"TAK built-in"},
    {"id":"tak.hazard.fire","name":"Fire / Heat Detection","category":"Hazard","cot_type":"a-f-G-E-F","sidc":"SFGPE----------","usericon":"","source":"TAK built-in"},
    {"id":"tak.hazard.earthquake","name":"Earthquake","category":"Hazard","cot_type":"a-n-G-E-E","sidc":"SNGPE----------","usericon":"","source":"TAK built-in"},
]


def ensure_dirs() -> None:
    ensure_runtime_dirs()
    for path in (DEFINITION_DIR, SECRET_DIR, STATUS_DIR, LKG_DIR, SAMPLE_DIR, LOCK_DIR, RUN_MARKER_DIR, SCHEDULE_DIR, DRY_RUN_DIR, DRAFT_DIR, DRAFT_SECRET_DIR, EDIT_SESSION_DIR, EDIT_SESSION_SECRET_DIR):
        path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(SECRET_DIR, 0o700)
        os.chmod(DEFINITION_DIR, 0o750)
        os.chmod(DRAFT_SECRET_DIR, 0o700)
        os.chmod(DRAFT_DIR, 0o750)
        os.chmod(EDIT_SESSION_SECRET_DIR, 0o700)
        os.chmod(EDIT_SESSION_DIR, 0o750)
    except Exception:
        pass


def log(message: str) -> None:
    ensure_dirs()
    line = f"{now_iso()} {message}\n"
    try:
        with LOG_FILE.open("a", encoding="utf-8") as handle:
            handle.write(line)
    except Exception:
        pass
    print(line.rstrip(), flush=True)


def audit(action: str, source_id: str, actor: str = "system", details: Optional[Dict[str, Any]] = None) -> None:
    ensure_dirs()
    payload = {"time": now_iso(), "action": action, "source_id": source_id, "actor": actor or "system", "details": details or {}}
    with AUDIT_FILE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n")


def _atomic_write_text(path: Path, text: str, mode: int = 0o640) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, mode)
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def _slug(value: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return text[:96] or "source-extension"


def validate_source_id(source_id: str) -> str:
    source_id = str(source_id or "").strip().lower()
    if not ID_RE.fullmatch(source_id):
        raise ValueError("Source ID must contain only lowercase letters, numbers, dots, dashes, or underscores.")
    return source_id


def definition_path(source_id: str) -> Path:
    return DEFINITION_DIR / (validate_source_id(source_id) + ".json")


def secret_path(source_id: str) -> Path:
    return SECRET_DIR / (validate_source_id(source_id) + ".json")


def status_path(source_id: str) -> Path:
    return STATUS_DIR / (validate_source_id(source_id) + ".json")


def lkg_path(source_id: str) -> Path:
    return LKG_DIR / (validate_source_id(source_id) + ".json")


def run_lock_path(source_id: str) -> Path:
    return LOCK_DIR / (validate_source_id(source_id) + ".json")


def schedule_path(source_id: str) -> Path:
    return SCHEDULE_DIR / (validate_source_id(source_id) + ".json")


def default_definition() -> Dict[str, Any]:
    return {
        "schema": PACKAGE_SCHEMA,
        "schema_version": 1,
        "id": "new-source",
        "name": "New Source",
        "description": "",
        "publisher": "",
        "version": "1.0.0",
        "attribution": "",
        "license": "",
        "enabled": False,
        "autostart": True,
        "connector": {
            "type": "http-json", "method": "GET", "url": "", "headers": {}, "query": {}, "body": "",
            "auth": {"type": "none", "header_name": "X-API-Key", "query_name": "api_key"},
            "tls_verify": True, "allow_private_network": False, "follow_redirects": False,
        },
        "retrieval": {"interval_seconds": 60, "timeout_seconds": 10, "max_response_mb": DEFAULT_MAX_RESPONSE_MB, "retry_seconds": 60, "max_records": 1000},
        "records": {"path": "$.features[*]", "mode": "full-snapshot"},
        "mapping": {
            "uid": "$.id", "name": "$.properties.name", "description": "$.properties.description", "status": "$.properties.status",
            "observed_at": "$.properties.updated", "geometry": "$.geometry", "latitude": "", "longitude": "", "altitude": "",
            "remarks_template": "{description}", "group_by": "",
        },
        "processing": {
            "make_valid": True, "remove_holes": False, "dissolve": False, "decompose_multi": False,
            "simplify": False, "simplify_tolerance": 0.0001, "max_transport_vertices": 500,
            "minimum_component_area": 0, "minimum_component_area_unit": "acres", "representative_point": True,
            "coverage_validate": False, "coverage_clean": False, "coverage_simplify": False,
        },
        "presentation": {
            "registry_id": "tak.generic.friendly", "cot_type": "a-f-G-U-C", "sidc": "SFGPU----------", "usericon": "",
            "affiliation": "friendly", "label_template": "{name}", "stroke_argb": "-65536", "fill_argb": "1073676288", "stroke_width": 2.0,
            "labels_visible": True,
        },
        "filters": [],
        "lifecycle": {"failure_behavior": "pause-preserve-lkg", "stale_seconds": 3600, "missing_record": "remove-after-successful-snapshot", "delete_confirmation_cycles": 1},
        "publication": {"gateway_data_tak_map": True, "direct_feed": False, "tak_server_destinations": False, "recording_replay": True},
        "audit_note": "",
    }


def normalize_definition(raw: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Source definition must be a JSON object.")
    base = default_definition()
    out = dict(base)
    for key in ("schema", "schema_version", "id", "name", "description", "publisher", "version", "attribution", "license", "enabled", "autostart", "audit_note"):
        if key in raw:
            out[key] = raw[key]
    for section in ("connector", "retrieval", "records", "mapping", "processing", "presentation", "lifecycle", "publication"):
        value = dict(base[section])
        if isinstance(raw.get(section), dict):
            value.update(raw[section])
        if section == "connector":
            auth = dict(base[section]["auth"])
            if isinstance(value.get("auth"), dict):
                auth.update(value["auth"])
            value["auth"] = auth
            value["headers"] = dict(value.get("headers") or {})
            value["query"] = dict(value.get("query") or {})
        out[section] = value
    out["filters"] = list(raw.get("filters") or [])
    out["schema"] = PACKAGE_SCHEMA
    out["schema_version"] = 1
    out["id"] = validate_source_id(str(out.get("id") or _slug(out.get("name"))))
    out["name"] = str(out.get("name") or out["id"]).strip()[:128]
    out["version"] = str(out.get("version") or "1.0.0").strip()[:48]
    url = str(out["connector"].get("url") or "").strip()
    if url:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("Endpoint URL must be an HTTP or HTTPS URL with a hostname.")
    out["connector"]["method"] = str(out["connector"].get("method") or "GET").upper()
    if out["connector"]["method"] not in ("GET", "POST"):
        raise ValueError("Only GET and POST are supported in Source Extension API v1.")
    retrieval = out["retrieval"]
    retrieval["interval_seconds"] = max(10, min(86400, int(retrieval.get("interval_seconds") or 60)))
    retrieval["timeout_seconds"] = max(2, min(120, int(retrieval.get("timeout_seconds") or 10)))
    retrieval["max_response_mb"] = max(1, min(100, int(retrieval.get("max_response_mb") or DEFAULT_MAX_RESPONSE_MB)))
    retrieval["retry_seconds"] = max(10, min(3600, int(retrieval.get("retry_seconds") or 60)))
    retrieval["max_records"] = max(1, min(MAX_RECORDS, int(retrieval.get("max_records") or 1000)))
    out["lifecycle"]["stale_seconds"] = max(60, min(2592000, int(out["lifecycle"].get("stale_seconds") or 3600)))
    out["processing"]["max_transport_vertices"] = max(20, min(50000, int(out["processing"].get("max_transport_vertices") or 500)))
    return out



def draft_path(source_id: str) -> Path:
    return DRAFT_DIR / (validate_source_id(source_id) + ".json")


def draft_secret_path(source_id: str) -> Path:
    return DRAFT_SECRET_DIR / (validate_source_id(source_id) + ".json")


def edit_session_path(source_id: str) -> Path:
    return EDIT_SESSION_DIR / (validate_source_id(source_id) + ".json")


def edit_session_secret_path(source_id: str) -> Path:
    return EDIT_SESSION_SECRET_DIR / (validate_source_id(source_id) + ".json")


def _installed_source_exists(source_id: str) -> bool:
    return definition_path(validate_source_id(source_id)).exists()


def _sanitize_builder_state(raw_state: Optional[Dict[str, Any]], definition: Dict[str, Any], completed_steps: Optional[Sequence[int]] = None) -> Dict[str, Any]:
    state = dict(raw_state or {})
    state["definition"] = definition
    safe: Dict[str, Any] = {
        "definition": definition,
        "guided": state.get("guided") if isinstance(state.get("guided"), dict) else {},
        "analysis": state.get("analysis") if isinstance(state.get("analysis"), dict) else None,
        "sample": state.get("sample"),
        "sample_meta": state.get("sample_meta") if isinstance(state.get("sample_meta"), dict) else None,
        "dry_run": state.get("dry_run") if isinstance(state.get("dry_run"), dict) else None,
        "analysis_merge_notice": state.get("analysis_merge_notice") if isinstance(state.get("analysis_merge_notice"), dict) else None,
    }
    values = completed_steps if completed_steps is not None else state.get("completed_steps")
    if isinstance(values, (list, tuple, set)):
        safe["completed_steps"] = sorted({max(0, min(6, int(value))) for value in values})
    else:
        safe["completed_steps"] = []
    return safe


def save_edit_session(raw: Dict[str, Any], secrets_doc: Optional[Dict[str, Any]] = None, actor: str = "administrator", builder_state: Optional[Dict[str, Any]] = None, completed_steps: Optional[Sequence[int]] = None) -> Dict[str, Any]:
    ensure_dirs()
    definition = normalize_definition(raw)
    source_id = definition["id"]
    if not _installed_source_exists(source_id):
        raise FileNotFoundError(f"Installed source extension not found: {source_id}")
    installed = get_definition(source_id, include_secret_names=False)
    previous = read_json(edit_session_secret_path(source_id), {})
    effective_secrets = dict(previous) if isinstance(previous, dict) else {}
    if secrets_doc is not None:
        effective_secrets.update({str(k): str(v) for k, v in dict(secrets_doc).items() if str(v) != ""})
    safe_state = _sanitize_builder_state(builder_state, definition, completed_steps)
    envelope = {
        "saved_at": now_iso(),
        "base_definition_digest": _validation_digest(installed, None),
        "builder_state": safe_state,
    }
    _atomic_write_text(edit_session_path(source_id), json.dumps(envelope, indent=2, sort_keys=True) + "\n", 0o640)
    if secrets_doc is not None:
        _atomic_write_text(edit_session_secret_path(source_id), json.dumps(effective_secrets, indent=2, sort_keys=True) + "\n", 0o600)
    audit("edit-session-save", source_id, actor, {"completed_steps": safe_state.get("completed_steps", [])})
    return {"saved_at": envelope["saved_at"], "builder_state": safe_state}


def get_edit_session(source_id: str) -> Dict[str, Any]:
    source_id = validate_source_id(source_id)
    if not _installed_source_exists(source_id):
        raise FileNotFoundError(f"Installed source extension not found: {source_id}")
    path = edit_session_path(source_id)
    if not path.exists():
        raise FileNotFoundError(f"No unsaved edit session exists for: {source_id}")
    envelope = read_json(path, {})
    state = envelope.get("builder_state") if isinstance(envelope, dict) else None
    if not isinstance(state, dict) or not isinstance(state.get("definition"), dict):
        raise ValueError("Source extension edit session is invalid.")
    definition = normalize_definition(state["definition"])
    if definition["id"] != source_id:
        raise ValueError("Source extension edit session identity does not match the installed source.")
    safe_state = _sanitize_builder_state(state, definition, state.get("completed_steps"))
    secrets_doc = read_json(edit_session_secret_path(source_id), {})
    return {
        "saved_at": str(envelope.get("saved_at") or ""),
        "base_definition_digest": str(envelope.get("base_definition_digest") or ""),
        "builder_state": safe_state,
        "configured_secret_names": sorted(secrets_doc.keys()) if isinstance(secrets_doc, dict) else [],
    }


def delete_edit_session(source_id: str, actor: str = "administrator", audit_delete: bool = True) -> None:
    source_id = validate_source_id(source_id)
    removed = False
    for path in (edit_session_path(source_id), edit_session_secret_path(source_id)):
        try:
            path.unlink()
            removed = True
        except FileNotFoundError:
            pass
    if removed and audit_delete:
        audit("edit-session-discard", source_id, actor)


def _migrate_installed_draft(source_id: str) -> None:
    source_id = validate_source_id(source_id)
    if not _installed_source_exists(source_id) or not draft_path(source_id).exists():
        return
    try:
        envelope = read_json(draft_path(source_id), {})
        definition = normalize_definition(envelope.get("definition") or {})
        completed = envelope.get("completed_step")
        completed_steps = list(range(0, min(6, int(completed)) + 1)) if completed is not None else []
        secrets_doc = read_json(draft_secret_path(source_id), {})
        if not edit_session_path(source_id).exists():
            save_edit_session(definition, secrets_doc if isinstance(secrets_doc, dict) else {}, "migration", {"definition": definition, "completed_steps": completed_steps}, completed_steps)
        for path in (draft_path(source_id), draft_secret_path(source_id)):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        audit("draft-migrated-to-edit-session", source_id, "system")
    except Exception as exc:
        log(f"source-extension draft migration failed id={source_id}: {exc}")


def save_draft(raw: Dict[str, Any], secrets_doc: Optional[Dict[str, Any]] = None, actor: str = "administrator", completed_step: Optional[int] = None) -> Dict[str, Any]:
    ensure_dirs()
    definition = normalize_definition(raw)
    if _installed_source_exists(definition["id"]):
        raise ValueError("Installed source edits must be saved as an edit session, not as a new-source draft.")
    definition["enabled"] = False
    previous = read_json(draft_secret_path(definition["id"]), {})
    effective_secrets = dict(previous) if isinstance(previous, dict) else {}
    if secrets_doc is not None:
        effective_secrets.update({str(k): str(v) for k, v in dict(secrets_doc).items() if str(v) != ""})
    envelope = {
        "saved_at": now_iso(),
        "completed_step": int(completed_step) if completed_step is not None else None,
        "definition": definition,
    }
    _atomic_write_text(draft_path(definition["id"]), json.dumps(envelope, indent=2, sort_keys=True) + "\n", 0o640)
    if secrets_doc is not None:
        _atomic_write_text(draft_secret_path(definition["id"]), json.dumps(effective_secrets, indent=2, sort_keys=True) + "\n", 0o600)
    audit("draft-save", definition["id"], actor, {"completed_step": completed_step})
    return {"definition": definition, "saved_at": envelope["saved_at"], "completed_step": envelope["completed_step"]}


def get_draft(source_id: str) -> Dict[str, Any]:
    path = draft_path(source_id)
    if not path.exists():
        raise FileNotFoundError(f"Source extension draft not found: {source_id}")
    envelope = read_json(path, {})
    if not isinstance(envelope, dict) or not isinstance(envelope.get("definition"), dict):
        raise ValueError("Source extension draft is invalid.")
    definition = normalize_definition(envelope["definition"])
    secrets_doc = read_json(draft_secret_path(source_id), {})
    return {
        "definition": definition,
        "saved_at": str(envelope.get("saved_at") or ""),
        "completed_step": envelope.get("completed_step"),
        "configured_secret_names": sorted(secrets_doc.keys()) if isinstance(secrets_doc, dict) else [],
    }


def list_drafts() -> List[Dict[str, Any]]:
    ensure_dirs()
    rows: List[Dict[str, Any]] = []
    for path in sorted(DRAFT_DIR.glob("*.json")):
        if _installed_source_exists(path.stem):
            _migrate_installed_draft(path.stem)
            continue
        try:
            envelope = read_json(path, {})
            definition = normalize_definition(envelope.get("definition") or {})
            rows.append({
                "id": definition["id"], "name": definition["name"], "version": definition["version"],
                "saved_at": str(envelope.get("saved_at") or ""), "completed_step": envelope.get("completed_step"),
                "endpoint_host": urllib.parse.urlparse(str(definition["connector"].get("url") or "")).hostname or "",
            })
        except Exception as exc:
            rows.append({"id": path.stem, "name": path.stem, "saved_at": "", "error": str(exc)})
    return rows


def delete_draft(source_id: str, actor: str = "administrator") -> None:
    source_id = validate_source_id(source_id)
    for path in (draft_path(source_id), draft_secret_path(source_id)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    audit("draft-delete", source_id, actor)


def list_definitions() -> List[Dict[str, Any]]:
    ensure_dirs()
    rows: List[Dict[str, Any]] = []
    for path in sorted(DEFINITION_DIR.glob("*.json")):
        try:
            definition = normalize_definition(json.loads(path.read_text(encoding="utf-8")))
            status = get_status(definition["id"])
            schedule = read_json(schedule_path(definition["id"]), {})
            rows.append({
                "id": definition["id"], "name": definition["name"], "version": definition["version"],
                "enabled": bool(definition.get("enabled")), "autostart": bool(definition.get("autostart", True)),
                "endpoint_host": urllib.parse.urlparse(str(definition["connector"].get("url") or "")).hostname or "",
                "status": status if isinstance(status, dict) else {},
                "next_scheduled_at": str(schedule.get("next_due_at") or "") if definition.get("enabled") and isinstance(schedule, dict) else "",
                "has_edit_session": edit_session_path(definition["id"]).exists(),
                "edit_session_saved_at": str(read_json(edit_session_path(definition["id"]), {}).get("saved_at") or "") if edit_session_path(definition["id"]).exists() else "",
            })
        except Exception as exc:
            rows.append({"id": path.stem, "name": path.stem, "enabled": False, "status": {"state":"invalid", "message":str(exc)}})
    return rows


def get_definition(source_id: str, include_secret_names: bool = True) -> Dict[str, Any]:
    path = definition_path(source_id)
    if not path.exists():
        raise FileNotFoundError(f"Source extension not found: {source_id}")
    definition = normalize_definition(json.loads(path.read_text(encoding="utf-8")))
    if include_secret_names:
        secrets_doc = read_json(secret_path(source_id), {})
        definition["configured_secret_names"] = sorted(secrets_doc.keys()) if isinstance(secrets_doc, dict) else []
    return definition


def _run_marker_path(source_id: str) -> Path:
    return RUN_MARKER_DIR / (validate_source_id(source_id) + ".run")


def _set_run_requested(source_id: str, requested: bool) -> None:
    ensure_dirs()
    marker = _run_marker_path(source_id)
    if requested:
        _atomic_write_text(marker, now_iso() + "\n", 0o640)
    else:
        try:
            marker.unlink()
        except FileNotFoundError:
            pass




def _validation_digest(definition: Dict[str, Any], secrets_doc: Optional[Dict[str, Any]] = None) -> str:
    normalized = normalize_definition(definition)
    material = json.loads(json.dumps(normalized))
    for key in ("enabled", "autostart", "audit_note"):
        material.pop(key, None)
    secrets = dict(secrets_doc or {})
    payload = {"definition": material, "secrets": secrets}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _dry_run_path(source_id: str) -> Path:
    return DRY_RUN_DIR / (validate_source_id(source_id) + ".json")


def _require_current_dry_run(definition: Dict[str, Any], secrets_doc: Optional[Dict[str, Any]] = None) -> None:
    result = read_json(_dry_run_path(definition["id"]), {})
    expected = _validation_digest(definition, secrets_doc)
    if not isinstance(result, dict) or not result.get("ok") or result.get("digest") != expected:
        raise ValueError("A successful dry run of the current source definition and credentials is required before activation.")


def _refresh_gateway_data_source_registry() -> None:
    """Refresh dynamic source metadata without changing extension lifecycle state.

    Source definition changes can add or remove a TAK Map row even when no CoT
    object is published (for example a new zero-object extension or a disabled
    extension). Refresh the Gateway Data snapshot immediately so TAK Map does
    not need to wait for the independent External Sources coordinator cycle.
    Registry refresh failures are non-fatal to source administration.
    """
    try:
        from tak_external_sources import (
            GATEWAY_DATA_LOCK_FILE, gateway_data_flush, interprocess_file_lock,
        )
        cfg = parse_env(ETC_DIR / "external-sources.env")
        with interprocess_file_lock(GATEWAY_DATA_LOCK_FILE):
            gateway_data_flush(cfg, force=True)
    except Exception as exc:
        log(f"Gateway Data Source Extension registry refresh deferred: {exc}")

def save_definition(raw: Dict[str, Any], secrets_doc: Optional[Dict[str, Any]] = None, actor: str = "administrator", clear_edit_session: bool = True) -> Dict[str, Any]:
    ensure_dirs()
    definition = normalize_definition(raw)
    existing = definition_path(definition["id"]).exists()
    previous = read_json(secret_path(definition["id"]), {})
    effective_secrets = dict(previous) if isinstance(previous, dict) else {}
    if secrets_doc is not None:
        effective_secrets.update({str(k): str(v) for k, v in dict(secrets_doc).items() if str(v) != ""})
    if definition.get("enabled"):
        _require_current_dry_run(definition, effective_secrets)
    _atomic_write_text(definition_path(definition["id"]), json.dumps(definition, indent=2, sort_keys=True) + "\n", 0o640)
    if secrets_doc is not None:
        _atomic_write_text(secret_path(definition["id"]), json.dumps(effective_secrets, indent=2, sort_keys=True) + "\n", 0o600)
    if definition.get("enabled"):
        _set_run_requested(definition["id"], True)
    else:
        _set_run_requested(definition["id"], False)
    audit("update" if existing else "create", definition["id"], actor, {"enabled": bool(definition.get("enabled")), "version": definition["version"], "audit_note": definition.get("audit_note", "")})
    for path in (draft_path(definition["id"]), draft_secret_path(definition["id"])):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    if clear_edit_session:
        delete_edit_session(definition["id"], actor, audit_delete=False)
    _refresh_gateway_data_source_registry()
    return definition


def delete_definition(source_id: str, actor: str = "administrator") -> None:
    source_id = validate_source_id(source_id)
    for path in (definition_path(source_id), secret_path(source_id), status_path(source_id), lkg_path(source_id), SAMPLE_DIR / f"{source_id}.json", run_lock_path(source_id), schedule_path(source_id), _run_marker_path(source_id), _dry_run_path(source_id), draft_path(source_id), draft_secret_path(source_id), edit_session_path(source_id), edit_session_secret_path(source_id)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    audit("delete", source_id, actor)
    _refresh_gateway_data_source_registry()


def set_enabled(source_id: str, enabled: bool, actor: str = "administrator") -> Dict[str, Any]:
    definition = get_definition(source_id, include_secret_names=False)
    definition["enabled"] = bool(enabled)
    save_definition(definition, None, actor, clear_edit_session=False)
    if edit_session_path(source_id).exists():
        try:
            envelope = read_json(edit_session_path(source_id), {})
            state = envelope.get("builder_state") if isinstance(envelope, dict) else None
            if isinstance(state, dict) and isinstance(state.get("definition"), dict):
                state["definition"]["enabled"] = bool(enabled)
                envelope["builder_state"] = state
                _atomic_write_text(edit_session_path(source_id), json.dumps(envelope, indent=2, sort_keys=True) + "\n", 0o640)
        except Exception as exc:
            log(f"source-extension edit-session enable sync failed id={source_id}: {exc}")
    try:
        schedule_path(source_id).unlink()
    except FileNotFoundError:
        pass
    audit("enable" if enabled else "disable", source_id, actor)
    return definition


def _path_tokens(expr: str) -> List[Any]:
    text = str(expr or "").strip()
    if not text or text in ("$", "@"):
        return []
    if text.startswith("$.") or text.startswith("@."):
        text = text[2:]
    elif text.startswith("$") or text.startswith("@"):
        text = text[1:]
    tokens: List[Any] = []
    for part in re.split(r"\.(?![^\[]*\])", text):
        if not part:
            continue
        match = re.fullmatch(r"([^\[]+)(?:\[(\*|\d+)\])?", part)
        if not match:
            tokens.append(part)
            continue
        tokens.append(match.group(1))
        if match.group(2) == "*": tokens.append("*")
        elif match.group(2) is not None: tokens.append(int(match.group(2)))
    return tokens


def resolve_path(obj: Any, expr: str, default: Any = None) -> Any:
    if expr is None or expr == "":
        return default
    text = str(expr)
    if text.startswith("literal:"):
        return text[8:]
    current: Any = obj
    for token in _path_tokens(text):
        if token == "*":
            if isinstance(current, list):
                return current
            return default
        if isinstance(token, int):
            if not isinstance(current, list) or token >= len(current): return default
            current = current[token]
        elif isinstance(current, dict):
            if token not in current: return default
            current = current[token]
        else:
            return default
    return current


def extract_records(payload: Any, path_expr: str) -> List[Any]:
    tokens = _path_tokens(path_expr)
    current: List[Any] = [payload]
    for token in tokens:
        next_values: List[Any] = []
        for value in current:
            if token == "*":
                if isinstance(value, list): next_values.extend(value)
            elif isinstance(token, int):
                if isinstance(value, list) and token < len(value): next_values.append(value[token])
            elif isinstance(value, dict) and token in value:
                next_values.append(value[token])
        current = next_values
    if len(current) == 1 and isinstance(current[0], list):
        return current[0]
    return current


def _validate_host(hostname: str, allow_private: bool) -> List[str]:
    addresses: List[str] = []
    try:
        for row in socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM):
            address = row[4][0]
            if address not in addresses: addresses.append(address)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve endpoint hostname: {exc}") from exc
    if not allow_private:
        for address in addresses:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                raise ValueError(f"Endpoint resolves to blocked private or special-use address: {address}")
    return addresses


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_private: bool):
        super().__init__()
        self.allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("Redirect target must be an HTTP or HTTPS URL with a hostname.")
        _validate_host(parsed.hostname, self.allow_private)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_payload(definition: Dict[str, Any], secrets_doc: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    definition = normalize_definition(definition)
    connector, retrieval = definition["connector"], definition["retrieval"]
    url = str(connector.get("url") or "").strip()
    if not url: raise ValueError("Endpoint URL is required.")
    parsed = urllib.parse.urlparse(url)
    addresses = _validate_host(parsed.hostname or "", bool(connector.get("allow_private_network")))
    query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    query.update({str(k): str(v) for k, v in dict(connector.get("query") or {}).items()})
    secrets_doc = dict(secrets_doc or read_json(secret_path(definition["id"]), {}) or {})
    auth = dict(connector.get("auth") or {})
    auth_type = str(auth.get("type") or "none")
    headers = {str(k): str(v) for k, v in dict(connector.get("headers") or {}).items()}
    headers.setdefault("Accept", "application/geo+json, application/json;q=0.9")
    headers.setdefault("User-Agent", "TAK-Gateway-Source-Extension/i192")
    if auth_type == "bearer":
        token = secrets_doc.get("bearer_token") or secrets_doc.get("token")
        if not token: raise ValueError("Bearer token is not configured.")
        headers["Authorization"] = "Bearer " + str(token)
    elif auth_type == "basic":
        username = str(secrets_doc.get("username") or auth.get("username") or "")
        password = str(secrets_doc.get("password") or "")
        if not username or not password: raise ValueError("Basic-auth username and password are not configured.")
        headers["Authorization"] = "Basic " + base64.b64encode((username + ":" + password).encode()).decode()
    elif auth_type == "api-key-header":
        key = secrets_doc.get("api_key")
        if not key: raise ValueError("API key is not configured.")
        headers[str(auth.get("header_name") or "X-API-Key")] = str(key)
    elif auth_type == "api-key-query":
        key = secrets_doc.get("api_key")
        if not key: raise ValueError("API key is not configured.")
        query[str(auth.get("query_name") or "api_key")] = str(key)
    elif auth_type not in ("none", ""):
        raise ValueError(f"Unsupported authentication type: {auth_type}")
    final_url = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path or "/", parsed.params, urllib.parse.urlencode(query), parsed.fragment))
    body = str(connector.get("body") or "").encode("utf-8") if connector["method"] == "POST" else None
    request = urllib.request.Request(final_url, data=body, method=connector["method"], headers=headers)
    context = ssl.create_default_context() if bool(connector.get("tls_verify", True)) else ssl._create_unverified_context()
    handlers: List[Any] = [urllib.request.HTTPSHandler(context=context)]
    allow_private = bool(connector.get("allow_private_network"))
    handlers.append(_SafeRedirect(allow_private) if bool(connector.get("follow_redirects", False)) else _NoRedirect())
    opener = urllib.request.build_opener(*handlers)
    started = time.monotonic()
    max_bytes = int(retrieval["max_response_mb"]) * 1024 * 1024
    try:
        with opener.open(request, timeout=int(retrieval["timeout_seconds"])) as response:
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes: raise ValueError(f"Response exceeded the configured {retrieval['max_response_mb']} MB limit.")
            content_type = str(response.headers.get("Content-Type") or "")
            status_code = int(getattr(response, "status", 200) or 200)
            effective_url = str(response.geturl() or final_url)
            effective = urllib.parse.urlparse(effective_url)
            if not effective.hostname:
                raise ValueError("The effective response URL has no hostname.")
            _validate_host(effective.hostname, allow_private)
    except urllib.error.HTTPError as exc:
        detail = exc.read(4096).decode("utf-8", "replace")
        raise ValueError(f"HTTP {exc.code}: {detail[:800]}") from exc
    elapsed_ms = int((time.monotonic() - started) * 1000)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Source Extension API v1 requires JSON or GeoJSON. The response could not be parsed as JSON: {exc}") from exc
    return {"payload": payload, "raw_size": len(raw), "content_type": content_type, "status_code": status_code, "duration_ms": elapsed_ms, "effective_url": effective_url, "resolved_addresses": addresses}


ANALYZER_VERSION = "evidence-v2"
ANALYZER_SAMPLE_LIMIT = 100
_MISSING = object()
_GEOJSON_GEOMETRY_TYPES = {
    "Point", "MultiPoint", "LineString", "MultiLineString",
    "Polygon", "MultiPolygon", "GeometryCollection",
}


def _candidate_paths(payload: Any) -> List[Tuple[str, int, float, str]]:
    """Find arrays of record-like objects at arbitrary shallow nesting.

    The score combines array coverage, structural consistency, and authoritative
    format evidence. It deliberately does not rely on one hard-coded key name.
    """
    rows: List[Tuple[str, int, float, str]] = []

    def walk(value: Any, path: str, depth: int) -> None:
        if depth > 6:
            return
        if isinstance(value, list):
            if value:
                dict_count = sum(1 for item in value if isinstance(item, dict))
                if dict_count:
                    coverage = dict_count / len(value)
                    feature_count = sum(
                        1 for item in value
                        if isinstance(item, dict) and item.get("type") == "Feature"
                    )
                    feature_rate = feature_count / dict_count
                    score = 45.0 * coverage + 20.0 * min(1.0, math.log10(dict_count + 1))
                    reason = f"{dict_count} object records; {coverage:.0%} of array entries are objects."
                    candidate_path = f"{path}[*]" if path != "$" else "$[*]"
                    if feature_rate >= 0.8:
                        score += 25.0
                        reason += f" {feature_rate:.0%} are GeoJSON Features."
                    rows.append((candidate_path, dict_count, min(100.0, score), reason))
            return
        if isinstance(value, dict):
            for key, child in value.items():
                if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", key):
                    continue
                child_path = f"$.{key}" if path == "$" else f"{path}.{key}"
                walk(child, child_path, depth + 1)

    walk(payload, "$", 0)
    if isinstance(payload, dict) and payload.get("type") == "FeatureCollection" and isinstance(payload.get("features"), list):
        count = sum(1 for item in payload["features"] if isinstance(item, dict))
        rows = [row for row in rows if row[0] != "$.features[*]"]
        rows.append(("$.features[*]", count, 100.0, "Authoritative GeoJSON FeatureCollection features array."))
    rows.sort(key=lambda item: (item[2], item[1]), reverse=True)
    return rows


def _iter_record_paths(value: Any, path: str = "$", depth: int = 0) -> Iterable[Tuple[str, Any]]:
    if depth > 5 or not isinstance(value, dict):
        return
    for key, child in value.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            continue
        child_path = f"$.{key}" if path == "$" else f"{path}.{key}"
        yield child_path, child
        if isinstance(child, dict) and not _is_geojson_geometry(child):
            yield from _iter_record_paths(child, child_path, depth + 1)


def _is_geojson_geometry(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    geometry_type = value.get("type")
    if geometry_type not in _GEOJSON_GEOMETRY_TYPES:
        return False
    if geometry_type == "GeometryCollection":
        return isinstance(value.get("geometries"), list)
    return isinstance(value.get("coordinates"), list)


def _coerce_number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", text):
            try:
                number = float(text)
                return number if math.isfinite(number) else None
            except Exception:
                return None
    return None


def _parse_timestamp_candidate(value: Any) -> Optional[str]:
    if isinstance(value, bool) or value is None or value == "":
        return None
    number = _coerce_number(value)
    if number is not None:
        epoch = number / 1000.0 if abs(number) >= 1e11 else number
        # Plausible source timestamps from 1980 through 2100. This rejects
        # ordinary identifiers, altitudes, and measurements that happen to be numeric.
        if 315532800 <= epoch <= 4102444800:
            try:
                return dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).isoformat().replace("+00:00", "Z")
            except Exception:
                return None
        return None
    text = str(value).strip()
    if not text or len(text) > 80:
        return None
    candidates = [text, text.replace("Z", "+00:00")]
    for candidate in candidates:
        try:
            parsed = dt.datetime.fromisoformat(candidate)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        except Exception:
            pass
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%Y%m%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            parsed = dt.datetime.strptime(text, fmt).replace(tzinfo=dt.timezone.utc)
            return parsed.isoformat().replace("+00:00", "Z")
        except Exception:
            pass
    return None


def _leaf_name(path: str) -> str:
    return str(path or "").rsplit(".", 1)[-1].lower()


def _name_tokens(path: str) -> List[str]:
    leaf = _leaf_name(path)
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", leaf)
    return [token for token in re.split(r"[^a-z0-9]+", expanded.lower()) if token]


_SEMANTIC_NAMES: Dict[str, Dict[str, int]] = {
    "uid": {"id":38,"uid":40,"uuid":40,"guid":38,"globalid":40,"objectid":38,"identifier":38,"featureid":36,"eventid":36,"incidentid":36,"recordid":34},
    "name": {"name":40,"title":38,"label":35,"callsign":38,"featurename":40,"displayname":40,"incidentname":40,"eventname":36},
    "description": {"description":40,"desc":35,"details":34,"summary":34,"remarks":32,"featuredescription":40},
    "geometry": {"geometry":40,"geom":38,"shape":35,"wkt":34},
    "latitude": {"latitude":40,"lat":38,"y":24,"ycoord":32,"ycoordinate":34,"decimallatitude":40},
    "longitude": {"longitude":40,"lon":38,"lng":38,"long":32,"x":24,"xcoord":32,"xcoordinate":34,"decimallongitude":40},
    "timestamp": {"observedat":40,"observationtime":40,"eventtime":38,"updatedat":38,"updated":36,"modifiedat":36,"modified":34,"timestamp":38,"datetime":36,"time":28,"date":24,"createdat":30},
    "status": {"status":40,"state":32,"condition":32,"airspacestatus":40,"operationalstatus":40,"lifecycle":30},
    "unit": {"unit":38,"units":38,"uom":40,"unitofmeasure":40,"measurementunit":38},
}


def _semantic_score(path: str, target: str) -> int:
    names = _SEMANTIC_NAMES[target]
    leaf = _leaf_name(path)
    compact = re.sub(r"[^a-z0-9]+", "", leaf)
    tokens = _name_tokens(path)
    best = names.get(compact, 0)
    for token in tokens:
        best = max(best, names.get(token, 0) - 4)
    # Compound fields such as featureName and airspaceStatus are useful, but
    # single-character aliases x/y are never substring-matched.
    for name, weight in names.items():
        if len(name) >= 4 and name in compact:
            best = max(best, weight - 10)
        elif len(name) >= 3 and (compact.startswith(name) or compact.endswith(name)):
            best = max(best, weight - 12)
    return max(0, best)


def _profile_paths(records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    paths: Dict[str, None] = {}
    for record in records:
        for path, _value in _iter_record_paths(record):
            paths[path] = None
    profiles: List[Dict[str, Any]] = []
    total = max(1, len(records))
    for path in sorted(paths):
        values: List[Any] = []
        present = 0
        nulls = 0
        for record in records:
            value = resolve_path(record, path, _MISSING)
            if value is _MISSING:
                continue
            present += 1
            if value is None or value == "":
                nulls += 1
            else:
                values.append(value)
        if not present:
            continue
        type_counts: Dict[str, int] = {}
        numeric: List[float] = []
        timestamp_success = 0
        geometry_success = 0
        string_lengths: List[int] = []
        unique_markers: set[str] = set()
        for value in values:
            if isinstance(value, bool): kind = "boolean"
            elif isinstance(value, (int, float)): kind = "number"
            elif isinstance(value, str): kind = "string"
            elif isinstance(value, dict): kind = "object"
            elif isinstance(value, list): kind = "array"
            else: kind = type(value).__name__
            type_counts[kind] = type_counts.get(kind, 0) + 1
            number = _coerce_number(value)
            if number is not None:
                numeric.append(number)
            if _parse_timestamp_candidate(value) is not None:
                timestamp_success += 1
            if _is_geojson_geometry(value):
                geometry_success += 1
            if isinstance(value, str):
                string_lengths.append(len(value.strip()))
            try:
                unique_markers.add(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str))
            except Exception:
                unique_markers.add(repr(value))
        nonnull = len(values)
        dominant_type = max(type_counts, key=type_counts.get) if type_counts else "none"
        dominant_rate = (type_counts.get(dominant_type, 0) / nonnull) if nonnull else 0.0
        profiles.append({
            "path": path,
            "present": present,
            "nonnull": nonnull,
            "nulls": nulls,
            "coverage": present / total,
            "nonnull_coverage": nonnull / total,
            "values": values,
            "types": type_counts,
            "dominant_type": dominant_type,
            "type_consistency": dominant_rate,
            "unique_count": len(unique_markers),
            "unique_ratio": (len(unique_markers) / nonnull) if nonnull else 0.0,
            "numeric_values": numeric,
            "numeric_rate": (len(numeric) / nonnull) if nonnull else 0.0,
            "timestamp_rate": (timestamp_success / nonnull) if nonnull else 0.0,
            "geometry_rate": (geometry_success / nonnull) if nonnull else 0.0,
            "average_string_length": (sum(string_lengths) / len(string_lengths)) if string_lengths else 0.0,
        })
    return profiles


def _confidence(score: float) -> str:
    if score >= 80:
        return "high"
    if score >= 60:
        return "medium"
    return "low"


def _candidate_summary(profile: Dict[str, Any], score: float, evidence: Sequence[str], **extra: Any) -> Dict[str, Any]:
    result = {
        "path": profile["path"],
        "score": round(float(score), 1),
        "confidence": _confidence(score),
        "evidence": list(evidence),
    }
    result.update(extra)
    return result


def _alternatives(candidates: Sequence[Dict[str, Any]], selected_path: str = "", limit: int = 3) -> List[Dict[str, Any]]:
    return [
        {"path": item["path"], "score": item["score"], "confidence": item["confidence"], "reason": "; ".join(item.get("evidence", [])[:2])}
        for item in candidates if item["path"] != selected_path
    ][:limit]


def _suggestion(field: str, candidate: Optional[Dict[str, Any]], reason: str, *, status: str = "recommended", alternatives: Sequence[Dict[str, Any]] = (), evidence: Sequence[str] = ()) -> Dict[str, Any]:
    if candidate is None:
        return {
            "field": field,
            "value": "",
            "confidence": "low" if status == "unresolved" else "high",
            "score": 0,
            "status": status,
            "reason": reason,
            "evidence": list(evidence),
            "alternatives": list(alternatives),
        }
    return {
        "field": field,
        "value": candidate["path"],
        "confidence": candidate["confidence"],
        "score": candidate["score"],
        "status": status,
        "reason": reason,
        "evidence": list(candidate.get("evidence", [])) + list(evidence),
        "alternatives": list(alternatives),
    }


def _rank_uid(profiles: Sequence[Dict[str, Any]], record_count: int) -> List[Dict[str, Any]]:
    ranked: List[Dict[str, Any]] = []
    for profile in profiles:
        if profile["dominant_type"] not in ("string", "number") or profile["nonnull"] == 0:
            continue
        semantic = _semantic_score(profile["path"], "uid")
        if semantic <= 0:
            continue
        score = semantic
        score += 28 * profile["unique_ratio"]
        score += 20 * profile["nonnull_coverage"]
        score += 8 * profile["type_consistency"]
        if profile["path"] == "$.id":
            score += 6
        if record_count > 1 and profile["unique_ratio"] < 0.8:
            score -= 30
        if record_count < 2:
            score = min(score, 72)
        elif record_count < 5:
            score = min(score, 90)
        evidence = [
            f"present and non-null in {profile['nonnull']}/{record_count} sampled records",
            f"{profile['unique_ratio']:.0%} unique among non-null values",
            f"field-name evidence score {semantic}/40",
            f"{profile['type_consistency']:.0%} type consistency ({profile['dominant_type']})",
        ]
        ranked.append(_candidate_summary(profile, max(0, min(100, score)), evidence))
    return sorted(ranked, key=lambda item: item["score"], reverse=True)


def _rank_text(profiles: Sequence[Dict[str, Any]], target: str, record_count: int) -> List[Dict[str, Any]]:
    ranked: List[Dict[str, Any]] = []
    for profile in profiles:
        if profile["dominant_type"] != "string" or profile["nonnull"] == 0:
            continue
        semantic = _semantic_score(profile["path"], target)
        if semantic <= 0:
            continue
        avg_len = profile["average_string_length"]
        useful_length = 1.0 if (target == "name" and 1 <= avg_len <= 120) or (target == "description" and avg_len >= 4) else 0.4
        score = semantic + 30 * profile["nonnull_coverage"] + 15 * profile["type_consistency"] + 10 * useful_length
        evidence = [
            f"present and non-null in {profile['nonnull']}/{record_count} sampled records",
            f"field-name evidence score {semantic}/40",
            f"average text length {avg_len:.1f} characters",
            f"{profile['type_consistency']:.0%} string consistency",
        ]
        ranked.append(_candidate_summary(profile, min(100, score), evidence))
    return sorted(ranked, key=lambda item: item["score"], reverse=True)


def _rank_timestamp(profiles: Sequence[Dict[str, Any]], record_count: int) -> List[Dict[str, Any]]:
    ranked: List[Dict[str, Any]] = []
    for profile in profiles:
        semantic = _semantic_score(profile["path"], "timestamp")
        if profile["timestamp_rate"] <= 0:
            continue
        score = 45 * profile["timestamp_rate"] + 20 * profile["nonnull_coverage"] + semantic + 5 * profile["type_consistency"]
        if semantic == 0:
            score -= 15
        if record_count < 2:
            score = min(score, 75)
        evidence = [
            f"{profile['timestamp_rate']:.0%} of non-null values parse as plausible timestamps",
            f"present and non-null in {profile['nonnull']}/{record_count} sampled records",
            f"field-name evidence score {semantic}/40",
        ]
        ranked.append(_candidate_summary(profile, max(0, min(100, score)), evidence))
    return sorted(ranked, key=lambda item: item["score"], reverse=True)


def _rank_status(profiles: Sequence[Dict[str, Any]], record_count: int) -> List[Dict[str, Any]]:
    ranked: List[Dict[str, Any]] = []
    for profile in profiles:
        if profile["dominant_type"] not in ("string", "boolean", "number") or profile["nonnull"] == 0:
            continue
        semantic = _semantic_score(profile["path"], "status")
        if semantic <= 0:
            continue
        cardinality_limit = max(3, min(20, int(math.sqrt(max(1, record_count)) * 3)))
        compact = profile["unique_count"] <= cardinality_limit
        score = semantic + 25 * profile["nonnull_coverage"] + 15 * profile["type_consistency"] + (15 if compact else 0)
        if record_count < 2:
            score = min(score, 75)
        evidence = [
            f"present and non-null in {profile['nonnull']}/{record_count} sampled records",
            f"field-name evidence score {semantic}/40",
            f"{profile['unique_count']} distinct sampled values" + (" (status-like cardinality)" if compact else ""),
        ]
        ranked.append(_candidate_summary(profile, min(100, score), evidence))
    return sorted(ranked, key=lambda item: item["score"], reverse=True)


def _rank_geometry(profiles: Sequence[Dict[str, Any]], records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ranked: List[Dict[str, Any]] = []
    feature_rate = sum(1 for row in records if row.get("type") == "Feature") / max(1, len(records))
    for profile in profiles:
        if profile["geometry_rate"] <= 0:
            continue
        semantic = _semantic_score(profile["path"], "geometry")
        authoritative = profile["path"] == "$.geometry" and feature_rate >= 0.8
        score = 50 * profile["geometry_rate"] + 20 * profile["nonnull_coverage"] + semantic + (20 if authoritative else 0)
        geometry_types = sorted({str(value.get("type")) for value in profile["values"] if _is_geojson_geometry(value)})
        evidence = [
            f"valid GeoJSON geometry structure in {profile['geometry_rate']:.0%} of non-null values",
            f"present and non-null in {profile['nonnull']}/{len(records)} sampled records",
            f"observed geometry types: {', '.join(geometry_types) or 'unknown'}",
        ]
        if authoritative:
            evidence.append("top-level geometry on GeoJSON Feature records")
        ranked.append(_candidate_summary(profile, min(100, score), evidence, authoritative=authoritative, geometry_types=geometry_types))
    return sorted(ranked, key=lambda item: item["score"], reverse=True)


def _rank_coordinate(profiles: Sequence[Dict[str, Any]], target: str, record_count: int) -> List[Dict[str, Any]]:
    ranked: List[Dict[str, Any]] = []
    lower, upper = (-90.0, 90.0) if target == "latitude" else (-180.0, 180.0)
    for profile in profiles:
        semantic = _semantic_score(profile["path"], target)
        if semantic <= 0 or profile["numeric_rate"] < 0.8 or not profile["numeric_values"]:
            continue
        valid = sum(1 for number in profile["numeric_values"] if lower <= number <= upper)
        valid_rate = valid / len(profile["numeric_values"])
        if valid_rate < 0.9:
            continue
        score = semantic + 30 * valid_rate + 20 * profile["nonnull_coverage"] + 10 * profile["type_consistency"]
        evidence = [
            f"{profile['numeric_rate']:.0%} numeric values",
            f"{valid_rate:.0%} within valid {target} range {lower:g}..{upper:g}",
            f"present and non-null in {profile['nonnull']}/{record_count} sampled records",
            f"field-name evidence score {semantic}/40",
        ]
        ranked.append(_candidate_summary(profile, min(100, score), evidence))
    return sorted(ranked, key=lambda item: item["score"], reverse=True)


def _same_parent(path_a: str, path_b: str) -> bool:
    return path_a.rsplit(".", 1)[0] == path_b.rsplit(".", 1)[0]


def _best_coordinate_pair(lat_candidates: Sequence[Dict[str, Any]], lon_candidates: Sequence[Dict[str, Any]]) -> Optional[Tuple[Dict[str, Any], Dict[str, Any], float]]:
    pairs: List[Tuple[Dict[str, Any], Dict[str, Any], float]] = []
    for lat in lat_candidates[:5]:
        for lon in lon_candidates[:5]:
            if lat["path"] == lon["path"]:
                continue
            score = (lat["score"] + lon["score"]) / 2
            if _same_parent(lat["path"], lon["path"]):
                score += 8
            pairs.append((lat, lon, min(100.0, score)))
    return max(pairs, key=lambda item: item[2]) if pairs else None


def _combined_coordinate_findings(profiles: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    for profile in profiles:
        path = profile["path"]
        semantic = max(_semantic_score(path, "latitude"), _semantic_score(path, "longitude"), 20 if any(term in _leaf_name(path) for term in ("coordinate", "location", "position", "latlon", "lonlat")) else 0)
        if semantic <= 0 or not profile["values"]:
            continue
        formats: Dict[str, int] = {}
        lonlat_valid = 0
        latlon_valid = 0
        inspected = 0
        for value in profile["values"]:
            first = second = None
            fmt = ""
            if isinstance(value, (list, tuple)) and len(value) >= 2:
                first, second, fmt = _coerce_number(value[0]), _coerce_number(value[1]), "numeric array"
            elif isinstance(value, dict):
                lat_key = next((key for key in value if _semantic_score(f"$.{key}", "latitude") >= 30), None)
                lon_key = next((key for key in value if _semantic_score(f"$.{key}", "longitude") >= 30), None)
                if lat_key and lon_key:
                    first, second, fmt = _coerce_number(value[lat_key]), _coerce_number(value[lon_key]), "nested coordinate object"
                    if first is not None and second is not None:
                        latlon_valid += 1
                        inspected += 1
                        formats[fmt] = formats.get(fmt, 0) + 1
                        continue
            elif isinstance(value, str):
                point = re.fullmatch(r"\s*POINT\s*\(\s*([-+0-9.eE]+)\s+([-+0-9.eE]+)\s*\)\s*", value, re.I)
                pair = re.fullmatch(r"\s*([-+0-9.eE]+)\s*[,; ]\s*([-+0-9.eE]+)\s*", value)
                match = point or pair
                if match:
                    first, second = _coerce_number(match.group(1)), _coerce_number(match.group(2))
                    fmt = "WKT POINT" if point else "delimited coordinate string"
            if first is None or second is None:
                continue
            inspected += 1
            formats[fmt] = formats.get(fmt, 0) + 1
            if -180 <= first <= 180 and -90 <= second <= 90:
                lonlat_valid += 1
            if -90 <= first <= 90 and -180 <= second <= 180:
                latlon_valid += 1
        if not inspected:
            continue
        best_format = max(formats, key=formats.get)
        lonlat_rate = lonlat_valid / inspected
        latlon_rate = latlon_valid / inspected
        if lonlat_rate >= 0.8 and latlon_rate < 0.8:
            order = "longitude, latitude"
            confidence = "high"
        elif latlon_rate >= 0.8 and lonlat_rate < 0.8:
            order = "latitude, longitude"
            confidence = "high"
        else:
            order = "ambiguous; operator confirmation required"
            confidence = "low"
        findings.append({
            "category": "Combined coordinates",
            "status": "detected",
            "confidence": confidence,
            "path": path,
            "message": f"Detected {best_format} in {inspected} sampled values; likely order: {order}.",
            "supported_mapping": False,
        })
    return findings[:5]


def _unit_findings(profiles: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    for profile in profiles:
        semantic = _semantic_score(profile["path"], "unit")
        if semantic <= 0 or profile["dominant_type"] != "string" or profile["nonnull"] == 0:
            continue
        examples = []
        for value in profile["values"]:
            text = str(value)
            if text not in examples:
                examples.append(text)
            if len(examples) == 4:
                break
        findings.append({
            "category": "Units",
            "status": "candidate",
            "confidence": _confidence(min(100, semantic + 40 * profile["nonnull_coverage"])),
            "path": profile["path"],
            "message": f"Possible unit field; sampled values: {', '.join(examples)}.",
        })
    return findings[:5]


def _pagination_findings(payload: Any) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    if not isinstance(payload, dict):
        return findings
    for path, value in _iter_record_paths(payload):
        leaf = _leaf_name(path)
        compact = re.sub(r"[^a-z0-9]+", "", leaf)
        if compact in {"next", "nextpage", "nexturl", "cursor", "nextcursor", "continuationtoken", "offset", "page", "totalpages"}:
            findings.append({
                "category": "Pagination",
                "status": "candidate",
                "confidence": "medium",
                "path": path,
                "message": f"Possible pagination control or continuation field with value type {type(value).__name__}.",
            })
    return findings[:5]


def analyze_payload(payload: Any) -> Dict[str, Any]:
    candidates = _candidate_paths(payload)
    if candidates:
        record_path = candidates[0][0]
    elif isinstance(payload, list):
        record_path = "$[*]"
    else:
        record_path = "$"
    extracted = extract_records(payload, record_path)
    records = [row for row in extracted if isinstance(row, dict)][:ANALYZER_SAMPLE_LIMIT]
    sample = records[0] if records else {}
    profiles = _profile_paths(records)
    record_count = len(records)

    if isinstance(payload, dict) and payload.get("type") == "FeatureCollection":
        format_name = "GeoJSON FeatureCollection"
    elif isinstance(payload, dict) and payload.get("type") == "Feature":
        format_name = "GeoJSON Feature"
    elif isinstance(payload, list):
        format_name = "JSON array"
    elif isinstance(payload, dict):
        format_name = "JSON object"
    else:
        format_name = "JSON scalar"

    suggestions: List[Dict[str, Any]] = []
    record_candidate = {
        "path": record_path,
        "score": candidates[0][2] if candidates else 55.0,
        "confidence": _confidence(candidates[0][2] if candidates else 55.0),
        "evidence": [candidates[0][3] if candidates else "Payload itself is the only record candidate."],
    }
    suggestions.append(_suggestion(
        "records.path", record_candidate,
        f"Selected the highest-scoring record collection after comparing {max(1, len(candidates))} candidate collection(s).",
        alternatives=[{"path": path, "score": round(score, 1), "confidence": _confidence(score), "reason": reason} for path, _count, score, reason in candidates[1:4]],
    ))

    uid_candidates = _rank_uid(profiles, record_count)
    uid = uid_candidates[0] if uid_candidates and uid_candidates[0]["score"] >= 60 else None
    suggestions.append(_suggestion(
        "mapping.uid", uid,
        "Recommended from uniqueness, completeness, type consistency, and identity-oriented field semantics." if uid else "No field met the minimum evidence threshold for a stable unique identifier.",
        status="recommended" if uid else "unresolved",
        alternatives=_alternatives(uid_candidates, uid["path"] if uid else ""),
    ))

    name_candidates = _rank_text(profiles, "name", record_count)
    name_candidate = name_candidates[0] if name_candidates and name_candidates[0]["score"] >= 60 else None
    suggestions.append(_suggestion(
        "mapping.name", name_candidate,
        "Recommended from text coverage, usable value length, type consistency, and display-name semantics." if name_candidate else "No reliable display-name field was identified.",
        status="recommended" if name_candidate else "unresolved",
        alternatives=_alternatives(name_candidates, name_candidate["path"] if name_candidate else ""),
    ))

    description_candidates = _rank_text(profiles, "description", record_count)
    description_candidate = description_candidates[0] if description_candidates and description_candidates[0]["score"] >= 60 else None
    suggestions.append(_suggestion(
        "mapping.description", description_candidate,
        "Recommended from descriptive text semantics and cross-record coverage." if description_candidate else "No reliable description field was identified; this mapping may remain empty.",
        status="recommended" if description_candidate else "unresolved",
        alternatives=_alternatives(description_candidates, description_candidate["path"] if description_candidate else ""),
    ))

    geometry_candidates = _rank_geometry(profiles, records)
    geometry_candidate = geometry_candidates[0] if geometry_candidates and geometry_candidates[0]["score"] >= 65 else None
    geometry_authoritative = bool(geometry_candidate and geometry_candidate.get("authoritative"))
    suggestions.append(_suggestion(
        "mapping.geometry", geometry_candidate,
        "Authoritative GeoJSON geometry is present and should take precedence over inferred coordinate fields." if geometry_authoritative else ("Recommended from valid geometry structure, coverage, and field semantics." if geometry_candidate else "No reliable geometry object was identified; separate or combined coordinates may be required."),
        status="recommended" if geometry_candidate else "unresolved",
        alternatives=_alternatives(geometry_candidates, geometry_candidate["path"] if geometry_candidate else ""),
    ))

    findings: List[Dict[str, Any]] = []
    if geometry_authoritative:
        geometry_types = ", ".join(geometry_candidate.get("geometry_types", [])) or "GeoJSON"
        suggestions.append(_suggestion(
            "mapping.latitude", None,
            f"Not applicable because authoritative {geometry_types} geometry is selected.",
            status="not_applicable",
            evidence=["Separate latitude is suppressed to prevent a conflicting mapping."],
        ))
        suggestions.append(_suggestion(
            "mapping.longitude", None,
            f"Not applicable because authoritative {geometry_types} geometry is selected.",
            status="not_applicable",
            evidence=["Separate longitude is suppressed to prevent a conflicting mapping."],
        ))
        findings.append({
            "category": "Coordinate order",
            "status": "authoritative",
            "confidence": "high",
            "path": geometry_candidate["path"],
            "message": "GeoJSON defines coordinate order as longitude, latitude; no operator guess is required.",
        })
    else:
        lat_candidates = _rank_coordinate(profiles, "latitude", record_count)
        lon_candidates = _rank_coordinate(profiles, "longitude", record_count)
        pair = _best_coordinate_pair(lat_candidates, lon_candidates)
        if pair and pair[2] >= 65:
            lat_candidate, lon_candidate, pair_score = pair
            if record_count < 2:
                pair_score = min(pair_score, 75.0)
            lat_candidate = dict(lat_candidate, score=round(pair_score, 1), confidence=_confidence(pair_score))
            lon_candidate = dict(lon_candidate, score=round(pair_score, 1), confidence=_confidence(pair_score))
            suggestions.append(_suggestion(
                "mapping.latitude", lat_candidate,
                "Recommended as part of the strongest validated latitude/longitude pair.",
                alternatives=_alternatives(lat_candidates, lat_candidate["path"]),
            ))
            suggestions.append(_suggestion(
                "mapping.longitude", lon_candidate,
                "Recommended as part of the strongest validated latitude/longitude pair.",
                alternatives=_alternatives(lon_candidates, lon_candidate["path"]),
            ))
        else:
            suggestions.append(_suggestion(
                "mapping.latitude", None,
                "No numeric field had sufficient range, consistency, semantic, and paired-coordinate evidence for latitude.",
                status="unresolved",
                alternatives=_alternatives(lat_candidates),
            ))
            suggestions.append(_suggestion(
                "mapping.longitude", None,
                "No numeric field had sufficient range, consistency, semantic, and paired-coordinate evidence for longitude.",
                status="unresolved",
                alternatives=_alternatives(lon_candidates),
            ))
        findings.extend(_combined_coordinate_findings(profiles))

    timestamp_candidates = _rank_timestamp(profiles, record_count)
    timestamp_candidate = timestamp_candidates[0] if timestamp_candidates and timestamp_candidates[0]["score"] >= 65 and timestamp_candidates[0]["confidence"] != "low" else None
    suggestions.append(_suggestion(
        "mapping.observed_at", timestamp_candidate,
        "Recommended from consistent timestamp parsing, coverage, and timestamp-oriented semantics." if timestamp_candidate else "No field consistently parsed as a plausible source timestamp. Gateway fetch time should be retained separately.",
        status="recommended" if timestamp_candidate else "unresolved",
        alternatives=_alternatives(timestamp_candidates, timestamp_candidate["path"] if timestamp_candidate else ""),
    ))

    status_candidates = _rank_status(profiles, record_count)
    status_candidate = status_candidates[0] if status_candidates and status_candidates[0]["score"] >= 60 else None
    suggestions.append(_suggestion(
        "mapping.status", status_candidate,
        "Recommended from status-oriented semantics, value cardinality, type consistency, and coverage." if status_candidate else "No reliable lifecycle or status field was identified.",
        status="recommended" if status_candidate else "unresolved",
        alternatives=_alternatives(status_candidates, status_candidate["path"] if status_candidate else ""),
    ))

    findings.extend(_unit_findings(profiles))
    findings.extend(_pagination_findings(payload))
    findings.append({
        "category": "Lifecycle",
        "status": "requires_confirmation",
        "confidence": "low",
        "path": "",
        "message": "One sample response cannot prove full-snapshot versus incremental semantics. Confirm lifecycle behavior before activation.",
    })

    warnings: List[str] = []
    if record_count == 0:
        warnings.append("No object records were found at the selected record path.")
    if uid is None:
        warnings.append("Activation should remain blocked until a stable UID mapping is confirmed.")
    if geometry_candidate is None and not any(item.get("category") == "Combined coordinates" for item in findings):
        warnings.append("No publishable geometry or coordinate representation was detected.")
    if timestamp_candidate is None:
        warnings.append("No reliable source timestamp was found; do not infer one from descriptive text.")

    return {
        "analyzer_version": ANALYZER_VERSION,
        "format": format_name,
        "record_path_candidates": [
            {"path": path, "count": count, "score": round(score, 1), "confidence": _confidence(score), "reason": reason}
            for path, count, score, reason in candidates
        ],
        "sample_record": sample,
        "suggestions": suggestions,
        "findings": findings,
        "warnings": warnings,
        "record_count_sample": record_count,
        "field_count_analyzed": len(profiles),
    }

def _parse_time(value: Any) -> str:
    if value is None or value == "": return ""
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 1e12: number /= 1000.0
        try: return dt.datetime.fromtimestamp(number, tz=dt.timezone.utc).isoformat().replace("+00:00", "Z")
        except Exception: return ""
    text = str(value).strip()
    if not text: return ""
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None: parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    except Exception:
        return text[:80]


def _ring_without_holes(geom: Any) -> Any:
    if isinstance(geom, Polygon): return Polygon(geom.exterior)
    if isinstance(geom, MultiPolygon): return MultiPolygon([Polygon(poly.exterior) for poly in geom.geoms if not poly.is_empty])
    if isinstance(geom, GeometryCollection): return GeometryCollection([_ring_without_holes(g) for g in geom.geoms])
    return geom


def _vertex_count(geom: Any) -> int:
    if isinstance(geom, Point): return 1
    if isinstance(geom, LineString): return len(geom.coords)
    if isinstance(geom, Polygon): return len(geom.exterior.coords) + sum(len(r.coords) for r in geom.interiors)
    if hasattr(geom, "geoms"): return sum(_vertex_count(g) for g in geom.geoms)
    return 0


def _simplify_to_vertices(geom: Any, max_vertices: int, initial_tolerance: float) -> Any:
    if _vertex_count(geom) <= max_vertices: return geom
    tolerance = max(1e-8, float(initial_tolerance or 0.0001))
    candidate = geom
    for _ in range(16):
        candidate = geom.simplify(tolerance, preserve_topology=True)
        if _vertex_count(candidate) <= max_vertices: return candidate
        tolerance *= 1.8
    return candidate


def _component_area_acres(geom: Any) -> float:
    # Spherical approximation suitable for filtering and diagnostics. Coordinates are WGS84 degrees.
    if not isinstance(geom, Polygon): return 0.0
    coords = list(geom.exterior.coords)
    if len(coords) < 4: return 0.0
    radius = 6371008.8
    area = 0.0
    for i in range(len(coords)-1):
        lon1, lat1 = map(math.radians, coords[i]); lon2, lat2 = map(math.radians, coords[i+1])
        area += (lon2-lon1) * (2 + math.sin(lat1) + math.sin(lat2))
    return abs(area * radius * radius / 2.0) / 4046.8564224


def process_geometry(geometry: Dict[str, Any], settings: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    if not SHAPELY_AVAILABLE: raise ValueError(f"Shapely is required for geometry processing: {SHAPELY_ERROR}")
    geom = shape(geometry)
    notes: List[str] = []
    if geom.is_empty: raise ValueError("Geometry is empty.")
    if settings.get("make_valid") and not geom.is_valid:
        geom = make_valid(geom) if make_valid else geom.buffer(0)
        notes.append("make-valid")
    if settings.get("remove_holes"):
        geom = _ring_without_holes(geom); notes.append("holes-removed")
    minimum = float(settings.get("minimum_component_area") or 0)
    if minimum > 0 and isinstance(geom, (Polygon, MultiPolygon)):
        parts = [geom] if isinstance(geom, Polygon) else list(geom.geoms)
        kept = [p for p in parts if _component_area_acres(p) >= minimum]
        if not kept: raise ValueError("All polygon components were removed by the minimum-area filter.")
        geom = kept[0] if len(kept) == 1 else MultiPolygon(kept); notes.append("area-filtered")
    if settings.get("simplify"):
        before = _vertex_count(geom)
        geom = _simplify_to_vertices(geom, int(settings.get("max_transport_vertices") or 500), float(settings.get("simplify_tolerance") or 0.0001))
        after = _vertex_count(geom)
        if after < before: notes.append(f"simplified:{before}->{after}")
    if geom.is_empty: raise ValueError("Geometry became empty after processing.")
    return mapping(geom), notes


def _render_template(template: str, values: Dict[str, Any]) -> str:
    result = str(template or "")
    for key, value in values.items(): result = result.replace("{" + key + "}", "" if value is None else str(value))
    return result


def _filter_match(record: Dict[str, Any], rule: Dict[str, Any]) -> bool:
    path = str(rule.get("path") or "")
    operator = str(rule.get("operator") or "equals").strip().lower()
    expected = rule.get("value")
    actual = resolve_path(record, path, None)
    if operator == "equals": return str(actual) == str(expected)
    if operator == "not-equals": return str(actual) != str(expected)
    if operator == "contains": return str(expected).lower() in str(actual or "").lower()
    if operator == "exists": return actual not in (None, "")
    if operator in ("greater-than", "less-than"):
        try:
            left, right = float(actual), float(expected)
            return left > right if operator == "greater-than" else left < right
        except Exception:
            return False
    if operator == "age-seconds":
        parsed = _parse_time(actual)
        try:
            value = dt.datetime.fromisoformat(parsed.replace("Z", "+00:00"))
            age = (dt.datetime.now(dt.timezone.utc) - value.astimezone(dt.timezone.utc)).total_seconds()
            return age <= float(expected)
        except Exception:
            return False
    raise ValueError(f"Unsupported filter operator: {operator}")


def _passes_filters(record: Dict[str, Any], rules: Sequence[Dict[str, Any]]) -> bool:
    for rule in rules:
        if isinstance(rule, dict) and not _filter_match(record, rule):
            return False
    return True


def map_records(definition: Dict[str, Any], payload: Any) -> Dict[str, Any]:
    definition = normalize_definition(definition)
    records = extract_records(payload, str(definition["records"].get("path") or "$"))
    records = records[:int(definition["retrieval"]["max_records"])]
    mapped: List[Dict[str, Any]] = []; rejected: List[Dict[str, Any]] = []
    mapping_cfg = definition["mapping"]; processing = definition["processing"]
    filtered_count = 0
    for index, record in enumerate(records):
        try:
            if not isinstance(record, dict): raise ValueError("Record is not an object.")
            if not _passes_filters(record, definition.get("filters") or []):
                filtered_count += 1
                continue
            uid_value = resolve_path(record, mapping_cfg.get("uid"), "")
            if uid_value in (None, ""): raise ValueError("Stable UID mapping returned an empty value.")
            source_uid = str(uid_value).strip()
            uid = f"tkgw-ext:{definition['id']}:{source_uid}"[:240]
            name = str(resolve_path(record, mapping_cfg.get("name"), source_uid) or source_uid)[:128]
            description = str(resolve_path(record, mapping_cfg.get("description"), "") or "")[:4000]
            status = str(resolve_path(record, mapping_cfg.get("status"), "") or "")[:128]
            observed = _parse_time(resolve_path(record, mapping_cfg.get("observed_at"), ""))
            geometry_value = resolve_path(record, mapping_cfg.get("geometry"), None)
            if isinstance(geometry_value, dict) and geometry_value.get("type"):
                geometry = geometry_value
            else:
                lat = float(resolve_path(record, mapping_cfg.get("latitude"), "nan")); lon = float(resolve_path(record, mapping_cfg.get("longitude"), "nan"))
                if not (-90 <= lat <= 90 and -180 <= lon <= 180): raise ValueError("Latitude or longitude is outside the valid range.")
                geometry = {"type":"Point", "coordinates":[lon, lat]}
            processed, notes = process_geometry(geometry, processing)
            values = {"uid":source_uid,"name":name,"description":description,"status":status,"observed_at":observed}
            callsign = _render_template(str(definition["presentation"].get("label_template") or "{name}"), values)[:128]
            remarks = _render_template(str(mapping_cfg.get("remarks_template") or "{description}"), values)[:4000]
            group_key = str(resolve_path(record, mapping_cfg.get("group_by"), source_uid) or source_uid)
            mapped.append({"uid":uid,"source_uid":source_uid,"group_key":group_key,"name":name,"description":description,"status":status,"observed_at":observed,"geometry":processed,"callsign":callsign or name,"remarks":remarks,"processing_notes":notes,"record_index":index})
        except Exception as exc:
            rejected.append({"record_index":index,"error":str(exc),"record_preview":record if isinstance(record,(dict,list,str,int,float,bool)) else str(record)})
    if processing.get("dissolve") and mapped:
        group_expr = str(mapping_cfg.get("group_by") or mapping_cfg.get("uid") or "")
        grouped: Dict[str,List[Dict[str,Any]]] = {}
        for item in mapped: grouped.setdefault(item.get("group_key") or item["source_uid"], []).append(item)
        dissolved: List[Dict[str,Any]] = []
        for key, items in grouped.items():
            if len(items) == 1: dissolved.append(items[0]); continue
            try:
                unioned = unary_union([shape(item["geometry"]) for item in items])
                first = dict(items[0]); first["geometry"] = mapping(unioned); first["processing_notes"] = list(first["processing_notes"]) + [f"dissolved:{len(items)}"]
                dissolved.append(first)
            except Exception as exc:
                rejected.append({"record_index":items[0]["record_index"],"error":f"Dissolve failed: {exc}"})
        mapped = dissolved
    coverage_requested = any(processing.get(key) for key in ("coverage_validate", "coverage_clean", "coverage_simplify"))
    if coverage_requested and mapped:
        polygons = []
        polygon_indexes = []
        for idx, item in enumerate(mapped):
            geom = shape(item["geometry"])
            if isinstance(geom, (Polygon, MultiPolygon)):
                polygons.append(geom); polygon_indexes.append(idx)
        if not polygons:
            raise ValueError("GEOS coverage operations require polygon or MultiPolygon records.")
        runtime = get_geos314_runtime() if get_geos314_runtime else None
        if runtime is None or not runtime.available:
            raise ValueError("Private GEOS 3.14 coverage runtime is unavailable.")
        if processing.get("coverage_validate") and not runtime.validate(polygons, gap_width=0.0):
            raise ValueError("The sample polygon coverage is invalid.")
        if processing.get("coverage_clean"):
            polygons = runtime.clean(polygons, snapping_distance=0.0, gap_maximum_width=0.0)
        if processing.get("coverage_simplify"):
            polygons = runtime.simplify(polygons, tolerance=float(processing.get("simplify_tolerance") or 0.0001), preserve_boundary=True)
        for idx, geom in zip(polygon_indexes, polygons):
            mapped[idx]["geometry"] = mapping(geom)
            mapped[idx]["processing_notes"] = list(mapped[idx].get("processing_notes") or []) + ["geos-coverage"]
    return {"records_received":len(records),"records_filtered":filtered_count,"objects":mapped,"rejected":rejected,"valid_count":len(mapped),"rejected_count":len(rejected)}


def _geometry_representative(geometry: Dict[str, Any]) -> Tuple[float,float]:
    geom = shape(geometry)
    point = geom if isinstance(geom, Point) else geom.representative_point()
    return float(point.y), float(point.x)


def _signed_argb(value: Any, default: str) -> str:
    text = str(value if value not in (None, "") else default)
    try: return str(int(text))
    except Exception: return default


def object_to_cots(definition: Dict[str, Any], item: Dict[str, Any]) -> List[str]:
    presentation = definition["presentation"]; stale_seconds = int(definition["lifecycle"]["stale_seconds"])
    event_time, stale = cot_stale_time(stale_seconds)
    uid = item["uid"]; callsign = item["callsign"]; remarks = item["remarks"]
    geometry = item["geometry"]; geom_type = geometry.get("type")
    metadata = (
        f'<takgateway_source_extension source_id="{xml_attr(definition["id"])}" source_version="{xml_attr(definition["version"])}" '
        f'source_uid="{xml_attr(item["source_uid"])}" observed_at="{xml_attr(item.get("observed_at") or "")}" status="{xml_attr(item.get("status") or "")}"/>'
    )
    if geom_type == "Point":
        lon, lat = geometry["coordinates"][:2]
        cot_type = str(presentation.get("cot_type") or "a-f-G-U-C")
        usericon = str(presentation.get("usericon") or "")
        icon_xml = f'<usericon iconsetpath="{xml_attr(usericon)}"/>' if usericon else ""
        sidc = str(presentation.get("sidc") or "")
        sidc_xml = f'<__mil_sym_2525C><_2525c code="{xml_attr(sidc)}"/></__mil_sym_2525C>' if sidc else ""
        return [f'<event version="2.0" uid="{xml_attr(uid)}" type="{xml_attr(cot_type)}" how="m-g" time="{event_time}" start="{event_time}" stale="{stale}"><point lat="{float(lat):.7f}" lon="{float(lon):.7f}" hae="0.0" ce="9999999" le="9999999"/><detail><contact callsign="{xml_attr(callsign)}"/><remarks>{xml_text(remarks)}</remarks>{icon_xml}{sidc_xml}<archive value="false"/><takv device="TAK Gateway" platform="TAK Gateway" version="i192"/>{metadata}</detail></event>']
    geom = shape(geometry)
    parts: List[Any] = []
    if isinstance(geom, Polygon): parts = [geom]
    elif isinstance(geom, MultiPolygon): parts = list(geom.geoms)
    elif isinstance(geom, LineString):
        parts = [geom]
    elif isinstance(geom, MultiLineString): parts = list(geom.geoms)
    elif isinstance(geom, MultiPoint):
        return sum((object_to_cots(definition, {**item, "uid":f"{uid}:{idx+1}", "geometry":mapping(part)}) for idx,part in enumerate(geom.geoms)), [])
    else: raise ValueError(f"Unsupported geometry type for CoT publication: {geom_type}")
    rows: List[str] = []
    for index, part in enumerate(parts):
        part_uid = uid if len(parts) == 1 else f"{uid}:part:{index+1}"
        lat, lon = _geometry_representative(mapping(part))
        if isinstance(part, Polygon): coords = [(float(y),float(x)) for x,y,*_ in part.exterior.coords]; cot_type = "u-d-f"
        else: coords = [(float(y),float(x)) for x,y,*_ in part.coords]; cot_type = "u-d-f"
        links = "".join(f'<link point="{plat:.7f},{plon:.7f}"/>' for plat,plon in coords)
        fill = _signed_argb(presentation.get("fill_argb"), "1073676288"); stroke = _signed_argb(presentation.get("stroke_argb"), "-65536")
        labels = "true" if bool(presentation.get("labels_visible", True)) and index == 0 else "false"
        rows.append(f'<event version="2.0" uid="{xml_attr(part_uid)}" type="{cot_type}" how="h-g-i-g-o" time="{event_time}" start="{event_time}" stale="{stale}"><point lat="{lat:.7f}" lon="{lon:.7f}" hae="0.0" ce="9999999" le="9999999"/><detail><contact callsign="{xml_attr(callsign)}"/><remarks>{xml_text(remarks)}</remarks><strokeColor value="{xml_attr(stroke)}"/><strokeWeight value="{xml_attr(presentation.get("stroke_width") or 2.0)}"/><strokeStyle value="solid"/><fillColor value="{xml_attr(fill)}"/><labels_on value="{labels}"/>{links}<archive value="false"/><takv device="TAK Gateway" platform="TAK Gateway" version="i192"/>{metadata}</detail></event>')
    return rows


def delete_cot(uid: str) -> str:
    event_time, stale = cot_stale_time(60)
    return f'<event version="2.0" uid="{xml_attr(uid)}" type="t-x-d-d" how="m-g" time="{event_time}" start="{event_time}" stale="{stale}"><point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/><detail><archive value="true"/><takgateway_source_extension delete="true"/></detail></event>'


def dry_run(definition: Dict[str, Any], secrets_doc: Optional[Dict[str, Any]] = None, payload: Any = None, record_validation: bool = True) -> Dict[str, Any]:
    definition = normalize_definition(definition)
    effective_secrets = dict(secrets_doc or read_json(secret_path(definition["id"]), {}) or {})
    fetch_meta: Dict[str,Any] = {}
    if payload is None:
        fetched = fetch_payload(definition, effective_secrets); payload = fetched.pop("payload"); fetch_meta = fetched
    mapped = map_records(definition, payload)
    previews: List[Dict[str,Any]] = []
    for item in mapped["objects"][:25]:
        try: cot_count = len(object_to_cots(definition, item))
        except Exception as exc: cot_count = 0; item = {**item,"publication_error":str(exc)}
        previews.append({"uid":item["uid"],"name":item["name"],"geometry_type":item["geometry"].get("type"),"processing_notes":item.get("processing_notes",[]),"cot_count":cot_count,"publication_error":item.get("publication_error","")})
    result = {"ok": mapped["valid_count"] > 0, "fetch": fetch_meta, **mapped, "objects": previews, "definition_id":definition["id"], "shapely_available":SHAPELY_AVAILABLE, "geos314": get_geos314_runtime().status() if get_geos314_runtime else {"available":False}}
    if record_validation and result["ok"]:
        ensure_dirs()
        atomic_write_json(_dry_run_path(definition["id"]), {"ok": True, "validated_at": now_iso(), "digest": _validation_digest(definition, effective_secrets), "valid_count": result["valid_count"]})
    return result


def _parse_iso(value: Any) -> Optional[dt.datetime]:
    text = str(value or '').strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace('Z', '+00:00'))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    # A zombie still answers kill(pid, 0), but it cannot complete work and
    # must not keep a source locked. Linux exposes the process state in stat.
    try:
        fields = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8').split()
        if len(fields) > 2 and fields[2] == 'Z':
            return False
    except (FileNotFoundError, PermissionError, OSError):
        pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _read_run_lock(source_id: str) -> Dict[str, Any]:
    payload = read_json(run_lock_path(source_id), {})
    return payload if isinstance(payload, dict) else {}


def _run_lock_stale(source_id: str, payload: Optional[Dict[str, Any]] = None) -> bool:
    path = run_lock_path(source_id)
    payload = payload if isinstance(payload, dict) else _read_run_lock(source_id)
    pid = int(payload.get('pid') or 0)
    # A reserved run with a recorded child PID is stale as soon as that
    # process no longer exists. PID-less queued reservations receive a short
    # grace period so the setup-web process can finish spawning the worker.
    if pid:
        return not _pid_alive(pid)
    created = _parse_iso(payload.get('created_at') or payload.get('updated_at'))
    age = (dt.datetime.now(dt.timezone.utc) - created).total_seconds() if created else 999999
    return age > 600


def run_active(source_id: str) -> bool:
    path = run_lock_path(source_id)
    if not path.exists():
        return False
    payload = _read_run_lock(source_id)
    if _run_lock_stale(source_id, payload):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return False
    return True


def get_status(source_id: str) -> Dict[str, Any]:
    """Return current status and recover a UI-stuck interrupted run."""
    source_id = validate_source_id(source_id)
    status = read_json(status_path(source_id), {})
    status = dict(status) if isinstance(status, dict) else {}
    if status.get('state') in ('queued', 'running') and not run_active(source_id):
        status.update({
            'source_id': source_id,
            'state': 'error',
            'message': 'The previous source cycle stopped unexpectedly. Select Run to try again.',
            'last_error': 'Source cycle process ended before completion.',
            'completed_at': now_iso(),
        })
        atomic_write_json(status_path(source_id), status)
        audit('run-interrupted', source_id, 'system')
    return status


def _claim_run(source_id: str, run_kind: str, actor: str, token: str = '') -> Tuple[Optional[str], Dict[str, Any]]:
    ensure_dirs()
    source_id = validate_source_id(source_id)
    path = run_lock_path(source_id)
    if token:
        current = _read_run_lock(source_id)
        if current.get('token') != token:
            return None, current
        current.update({'state': 'running', 'pid': os.getpid(), 'updated_at': now_iso(), 'run_kind': run_kind, 'actor': actor})
        atomic_write_json(path, current)
        return token, current
    for _ in range(2):
        token = uuid.uuid4().hex
        payload = {'source_id': source_id, 'token': token, 'state': 'running', 'pid': os.getpid(), 'created_at': now_iso(), 'updated_at': now_iso(), 'run_kind': run_kind, 'actor': actor}
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                json.dump(payload, handle, sort_keys=True, separators=(',', ':'))
                handle.write('\n')
                handle.flush()
                os.fsync(handle.fileno())
            return token, payload
        except FileExistsError:
            current = _read_run_lock(source_id)
            if _run_lock_stale(source_id, current):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                continue
            return None, current
    return None, _read_run_lock(source_id)


def _release_run(source_id: str, token: str) -> None:
    path = run_lock_path(source_id)
    current = _read_run_lock(source_id)
    if current.get('token') == token:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def request_manual_run(source_id: str, actor: str = 'administrator') -> Dict[str, Any]:
    ensure_dirs()
    source_id = validate_source_id(source_id)
    definition = get_definition(source_id, include_secret_names=False)
    actor = str(actor or 'administrator')[:160]
    path = run_lock_path(source_id)
    for _ in range(2):
        token = uuid.uuid4().hex
        lock = {'source_id': source_id, 'token': token, 'state': 'queued', 'pid': 0, 'created_at': now_iso(), 'updated_at': now_iso(), 'run_kind': 'manual', 'actor': actor}
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                json.dump(lock, handle, sort_keys=True, separators=(',', ':'))
                handle.write('\n')
                handle.flush()
                os.fsync(handle.fileno())
            break
        except FileExistsError:
            current = _read_run_lock(source_id)
            if _run_lock_stale(source_id, current):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                continue
            status = read_json(status_path(source_id), {})
            return {'ok': False, 'busy': True, 'error': 'A source cycle is already queued or running.', 'status': status if isinstance(status, dict) else {}}
    else:
        return {'ok': False, 'busy': True, 'error': 'A source cycle is already queued or running.', 'status': read_json(status_path(source_id), {})}

    previous = read_json(status_path(source_id), {})
    queued = dict(previous) if isinstance(previous, dict) else {}
    queued.update({'source_id': source_id, 'name': definition['name'], 'state': 'queued', 'message': 'Manual source cycle queued.', 'queued_at': now_iso(), 'run_kind': 'manual', 'manual_actor': actor})
    atomic_write_json(status_path(source_id), queued)
    audit('manual-run-requested', source_id, actor)
    try:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), '--manual', source_id, '--run-token', token, '--actor', actor],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
        )
        # The child can transition the lock from queued to running before
        # Popen returns. Only add its PID while the reservation is still in
        # the queued state; never overwrite the child's running lock.
        current = _read_run_lock(source_id)
        if current.get('token') == token and current.get('state') == 'queued':
            current['pid'] = process.pid
            current['updated_at'] = now_iso()
            atomic_write_json(path, current)
        # Reap the detached worker when it exits so a failed child cannot
        # remain as a zombie in the long-lived setup-web process.
        if hasattr(process, 'wait'):
            threading.Thread(target=process.wait, name=f'source-run-{source_id}', daemon=True).start()
    except Exception:
        _release_run(source_id, token)
        raise
    return {'ok': True, 'accepted': True, 'source_id': source_id, 'pid': process.pid, 'status': queued}


def _publish_cot(definition: Dict[str, Any], cot: str) -> Tuple[bool,List[str]]:
    publication = definition["publication"]; messages: List[str] = []; ok = True
    if publication.get("gateway_data_tak_map"):
        try:
            from tak_external_sources import _gateway_data_ingest_cot, gateway_data_flush, interprocess_file_lock, GATEWAY_DATA_LOCK_FILE
            cfg = parse_env(ETC_DIR / "external-sources.env")
            with interprocess_file_lock(GATEWAY_DATA_LOCK_FILE):
                _gateway_data_ingest_cot(cot); gateway_data_flush(cfg, force=True)
            messages.append("Gateway Data/TAK Map")
        except Exception as exc: ok=False; messages.append("Gateway Data error: " + str(exc))
    if publication.get("direct_feed"):
        result, message = send_to_direct_feed(cot); ok = ok and result; messages.append("Direct Feed: " + message)
    elif publication.get("recording_replay"):
        try:
            from tak_gateway_replay import record_cot
            recorded = bool(record_cot(cot, source_hint="gateway"))
            messages.append("Recording and Replay: " + ("recorded" if recorded else "recording disabled or source excluded"))
        except Exception as exc:
            ok = False; messages.append("Recording and Replay error: " + str(exc))
    if publication.get("tak_server_destinations"):
        result, message = send_to_tak_server(cot, parse_env(CORE_ENV)); ok = ok and result; messages.append("TAK Server: " + message)
    return ok, messages


def run_cycle(source_id: str, run_kind: str = 'scheduled', actor: str = 'system', claimed_token: str = '') -> Dict[str, Any]:
    started = time.monotonic()
    source_id = validate_source_id(source_id)
    # Resolve and validate the definition before claiming the run lock so a
    # malformed or removed source cannot leave a stale lock behind.
    definition = get_definition(source_id, include_secret_names=False)
    token, lock = _claim_run(source_id, run_kind, actor, claimed_token)
    if not token:
        return {'ok': False, 'busy': True, 'source_id': source_id, 'state': str(lock.get('state') or 'running'), 'message': 'A source cycle is already queued or running.'}
    previous_status = read_json(status_path(source_id), {})
    status: Dict[str, Any] = {}
    if isinstance(previous_status, dict):
        for key in ('last_success', 'last_known_good', 'last_known_good_retained', 'completed_at', 'objects_valid', 'records_received', 'objects_published'):
            if key in previous_status:
                status[key] = previous_status[key]
    status.update({'source_id': source_id, 'name': definition['name'], 'state': 'running', 'message': 'Source cycle is running.', 'last_attempt': now_iso(), 'runtime': RUNTIME_VERSION, 'automatic_health_statistics': True, 'run_kind': run_kind})
    if run_kind == 'manual':
        status['manual_actor'] = actor
        audit('manual-run-start', source_id, actor)
    atomic_write_json(status_path(source_id), status)
    try:
        fetched = fetch_payload(definition)
        payload = fetched.pop('payload')
        mapped = map_records(definition, payload)
        geometry_types = sorted({str((item.get('geometry') or {}).get('type') or '').strip() for item in mapped.get('objects', []) if str((item.get('geometry') or {}).get('type') or '').strip()})
        status['geometry_types'] = geometry_types
        if mapped['valid_count'] == 0:
            raise ValueError(f"No valid objects were produced; {mapped['rejected_count']} records were rejected.")
        previous = read_json(lkg_path(source_id), {})
        previous_uids = set(previous.get('uids') or []) if isinstance(previous, dict) else set()
        current_uids: set[str] = set()
        published = 0
        errors: List[str] = []
        for item in mapped['objects']:
            for cot in object_to_cots(definition, item):
                match = re.search(r' uid="([^"]+)"', cot)
                if match:
                    current_uids.add(match.group(1))
                success, messages = _publish_cot(definition, cot)
                if success:
                    published += 1
                else:
                    errors.extend(messages)
        removed = 0
        if definition['records'].get('mode') == 'full-snapshot' and definition['lifecycle'].get('missing_record') == 'remove-after-successful-snapshot':
            for uid in sorted(previous_uids - current_uids):
                success, messages = _publish_cot(definition, delete_cot(uid))
                if success:
                    removed += 1
                else:
                    errors.extend(messages)
        lkg = {'source_id': source_id, 'updated_at': now_iso(), 'uids': sorted(current_uids), 'object_count': mapped['valid_count'], 'payload_sha256': hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()}
        atomic_write_json(lkg_path(source_id), lkg)
        status.update({'state': 'healthy' if not errors else 'degraded', 'message': f"Published {published} CoT objects from {mapped['valid_count']} normalized records.", 'last_success': now_iso(), 'last_known_good': lkg['updated_at'], 'last_known_good_retained': True, 'records_received': mapped['records_received'], 'objects_valid': mapped['valid_count'], 'objects_rejected': mapped['rejected_count'], 'objects_published': published, 'objects_removed': removed, 'publication_errors': errors[:20], 'fetch': fetched})
    except Exception as exc:
        previous = read_json(lkg_path(source_id), {})
        status.update({'state': 'paused-lkg' if definition['lifecycle'].get('failure_behavior') == 'pause-preserve-lkg' else 'error', 'message': str(exc), 'last_error': str(exc), 'last_known_good': str(previous.get('updated_at') or '') if isinstance(previous, dict) else '', 'last_known_good_retained': bool(previous), 'objects_valid': 0, 'objects_published': 0})
    finally:
        status['duration_seconds'] = round(time.monotonic() - started, 3)
        status['completed_at'] = now_iso()
        status['next_update_seconds'] = int(definition['retrieval']['interval_seconds'] if status.get('state') in ('healthy', 'degraded') else definition['retrieval']['retry_seconds'])
        atomic_write_json(status_path(source_id), status)
        _release_run(source_id, token)
        if run_kind == 'manual':
            audit('manual-run-complete', source_id, actor, {'state': status.get('state'), 'objects_valid': status.get('objects_valid', 0), 'duration_seconds': status.get('duration_seconds', 0)})
    return status


def run_coordinator() -> int:
    ensure_dirs()
    workers: Dict[str, subprocess.Popen] = {}
    started: Dict[str, float] = {}
    next_due: Dict[str, float] = {}
    log('Source Extension coordinator starting.')
    while True:
        loop = time.monotonic()
        now = time.time()
        try:
            definitions = {row['id']: row for row in list_definitions() if row.get('enabled') and (row.get('autostart', True) or _run_marker_path(row['id']).exists())}
            for source_id in definitions:
                if source_id not in next_due:
                    schedule = read_json(schedule_path(source_id), {})
                    try:
                        next_due[source_id] = float(schedule.get('next_due_epoch') or 0)
                    except Exception:
                        next_due[source_id] = 0
            for source_id, process in list(workers.items()):
                code = process.poll()
                if code is None and time.monotonic() - started.get(source_id, time.monotonic()) > 180:
                    process.terminate()
                    try:
                        code = process.wait(timeout=5)
                    except Exception:
                        process.kill()
                        code = process.wait(timeout=5)
                if code is None:
                    continue
                workers.pop(source_id, None)
                started.pop(source_id, None)
                status = read_json(status_path(source_id), {})
                delay = max(10, int(status.get('next_update_seconds') or 60)) if isinstance(status, dict) else 60
                due_epoch = time.time() + delay
                next_due[source_id] = due_epoch
                atomic_write_json(schedule_path(source_id), {'source_id': source_id, 'updated_at': now_iso(), 'next_due_epoch': due_epoch, 'next_due_at': dt.datetime.fromtimestamp(due_epoch, tz=dt.timezone.utc).isoformat().replace('+00:00', 'Z')})
            for source_id in list(workers):
                if source_id not in definitions:
                    workers[source_id].terminate()
                    workers.pop(source_id, None)
                    started.pop(source_id, None)
            for source_id in definitions:
                if source_id in workers or now < next_due.get(source_id, 0) or run_active(source_id):
                    continue
                process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--worker', source_id], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
                workers[source_id] = process
                started[source_id] = time.monotonic()
                next_due[source_id] = float('inf')
                atomic_write_json(schedule_path(source_id), {'source_id': source_id, 'updated_at': now_iso(), 'state': 'running', 'next_due_epoch': 0, 'next_due_at': ''})
            for source_id in list(next_due):
                if source_id not in definitions and source_id not in workers:
                    next_due.pop(source_id, None)
        except Exception as exc:
            log('Coordinator error: ' + str(exc))
        time.sleep(max(0.2, COORDINATOR_HEARTBEAT_SECONDS - (time.monotonic() - loop)))


def _normalize_registry_row(row: Dict[str, Any], source: str) -> Optional[Dict[str,Any]]:
    if not isinstance(row,dict): return None
    registry_id = str(row.get("id") or row.get("registry_id") or row.get("key") or row.get("slug") or "").strip()
    name = str(row.get("name") or row.get("label") or row.get("title") or registry_id).strip()
    cot_type = str(row.get("cot_type") or row.get("cotType") or row.get("type") or "").strip()
    sidc = str(row.get("sidc") or row.get("SIDC") or row.get("symbol_code") or "").strip()
    usericon = str(row.get("usericon") or row.get("user_icon") or row.get("iconsetpath") or row.get("iconset_path") or "").strip()
    if not registry_id: registry_id = _slug(name or cot_type or sidc or usericon)
    if not (name or cot_type or sidc or usericon): return None
    return {"id":registry_id,"name":name or registry_id,"category":str(row.get("category") or row.get("group") or "Other"),"cot_type":cot_type,"sidc":sidc,"usericon":usericon,"aliases":list(row.get("aliases") or []),"source":source,"atak_custom":bool(row.get("atak_custom") or usericon)}


def icon_registry() -> Dict[str, Any]:
    candidates = [
        Path(os.environ.get("TAKGW_TAK_ICON_REGISTRY", "")),
        Path("/var/lib/tak-map/tak-icon-registry.json"), Path("/var/lib/tak-map/icon-registry.json"),
        Path("/opt/tak-map/app/tak_icon_registry.json"), Path("/opt/tak-map/app/static/tak-icon-registry.json"),
        Path("/opt/tak-map/app/static/icon-registry.json"), Path("/opt/tak-map/static/icon-registry.json"),
    ]
    for root in (Path("/opt/tak-map"), Path("/var/lib/tak-map")):
        if not root.is_dir():
            continue
        try:
            for path in root.rglob("*.json"):
                name = path.name.lower().replace("_", "-")
                if "icon" in name and ("registry" in name or "catalog" in name):
                    candidates.append(path)
                if len(candidates) >= 40:
                    break
        except OSError:
            pass
    rows: List[Dict[str,Any]] = []; registry_source = "TAK Gateway fallback registry"
    for path in candidates:
        if not str(path) or not path.is_file(): continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8")); raw_rows = payload if isinstance(payload,list) else payload.get("icons") or payload.get("symbols") or payload.get("entries") or []
            parsed = [_normalize_registry_row(row,str(path)) for row in raw_rows]
            rows = [row for row in parsed if row]
            if rows: registry_source=str(path); break
        except Exception: continue
    if not rows: rows=list(FALLBACK_ICON_REGISTRY)
    rows.sort(key=lambda row:(str(row.get("category")),str(row.get("name"))))
    return {"ok":True,"source":registry_source,"shared_tak_map_registry":registry_source != "TAK Gateway fallback registry","icons":rows,"count":len(rows)}


def _package_definition_bytes(definition: Dict[str, Any]) -> Tuple[bytes, str]:
    # Export is intentionally side-effect free.  Normalize the supplied
    # definition in memory, force it disabled for portability, and never read
    # or write installed definitions, drafts, credentials, audit records, or
    # activation markers.
    definition = normalize_definition(definition)
    definition.pop("configured_secret_names", None)
    definition["enabled"] = False
    filename = f"{_slug(definition['id'])}-{_slug(definition['version'])}.tkgsource"
    files: Dict[str, bytes] = {
        "source-definition.json": (json.dumps(definition, indent=2, sort_keys=True) + "\n").encode(),
        "README.txt": (
            f"TAK Gateway Source Extension\n\n"
            f"Name: {definition['name']}\n"
            f"ID: {definition['id']}\n"
            f"Version: {definition['version']}\n\n"
            "Credentials and secrets are intentionally excluded.\n"
        ).encode(),
    }
    manifest = {
        "schema": PACKAGE_SCHEMA,
        "schema_version": 1,
        "id": definition["id"],
        "name": definition["name"],
        "version": definition["version"],
        "publisher": definition.get("publisher", ""),
        "created_at": now_iso(),
        "gateway_api": 1,
        "executable_code": False,
        "secrets_exported": False,
    }
    files["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    checksums = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n"
        for name, data in sorted(files.items())
    )
    files["CHECKSUMS.sha256"] = checksums.encode()
    with tempfile.SpooledTemporaryFile(max_size=MAX_PACKAGE_BYTES) as handle:
        with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        handle.seek(0)
        return handle.read(), filename


def package_definition_bytes(raw: Dict[str, Any]) -> Tuple[bytes, str]:
    """Build an unsigned package from an unsaved in-memory definition."""
    return _package_definition_bytes(raw)


def package_bytes(source_id: str) -> Tuple[bytes, str]:
    """Build a package for an already installed source definition."""
    return _package_definition_bytes(get_definition(source_id, include_secret_names=False))


def import_package(raw: bytes, actor: str = "administrator") -> Dict[str,Any]:
    if len(raw)>MAX_PACKAGE_BYTES: raise ValueError("Package exceeds the 25 MB import limit.")
    fd,path=tempfile.mkstemp(suffix=".tkgsource")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
        with zipfile.ZipFile(path,"r") as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(infos) > 64: raise ValueError("Package contains too many files.")
            if sum(max(0, int(info.file_size)) for info in infos) > MAX_PACKAGE_BYTES: raise ValueError("Package expands beyond the 25 MB import limit.")
            if any(name.startswith("/") or ".." in Path(name).parts for name in names): raise ValueError("Package contains an unsafe path.")
            if any(((info.external_attr >> 16) & 0o170000) == 0o120000 for info in infos): raise ValueError("Package contains a symbolic link.")
            required={"manifest.json","source-definition.json","CHECKSUMS.sha256"}
            if not required.issubset(names): raise ValueError("Package is missing manifest, definition, or checksums.")
            checks={}
            for line in archive.read("CHECKSUMS.sha256").decode("utf-8","replace").splitlines():
                if "  " in line:
                    digest,name=line.split("  ",1); checks[name.strip()]=digest.strip()
            failures=[]
            for name,digest in checks.items():
                if name not in names or hashlib.sha256(archive.read(name)).hexdigest()!=digest: failures.append(name)
            if failures: raise ValueError("Package checksum validation failed: "+", ".join(failures))
            manifest=json.loads(archive.read("manifest.json")); definition=normalize_definition(json.loads(archive.read("source-definition.json")))
            if manifest.get("schema")!=PACKAGE_SCHEMA: raise ValueError("Unsupported package schema.")
            if manifest.get("executable_code"): raise ValueError("Packages containing executable code are not supported.")
            definition["enabled"]=False
            saved=save_definition(definition,None,actor)
            audit("import",saved["id"],actor,{"signature_status":"unsigned","checksum_valid":True,"publisher":manifest.get("publisher","")})
            return {"ok":True,"definition":saved,"validation":{"schema_compatible":True,"checksum_valid":True,"signature_status":"unsigned","package_integrity":"valid","secrets_present":False,"dry_run_required":True},"permissions":package_permissions(saved)}
    finally:
        try: os.unlink(path)
        except Exception: pass


def package_permissions(definition: Dict[str,Any]) -> Dict[str,Any]:
    parsed=urllib.parse.urlparse(str(definition["connector"].get("url") or ""))
    return {"hosts":[parsed.hostname] if parsed.hostname else [],"method":definition["connector"]["method"],"poll_seconds":definition["retrieval"]["interval_seconds"],"max_response_mb":definition["retrieval"]["max_response_mb"],"private_network":bool(definition["connector"].get("allow_private_network")),"processing":[key for key,value in definition["processing"].items() if value is True],"publication":[key for key,value in definition["publication"].items() if value],"executable_code":False,"raw_cot":False,"secrets_exported":False}


def cli() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker")
    parser.add_argument("--once")
    parser.add_argument("--manual")
    parser.add_argument("--run-token", default="")
    parser.add_argument("--actor", default="system")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    ensure_dirs()
    if args.self_test:
        definition=default_definition(); definition["id"]="self-test"; payload={"type":"FeatureCollection","features":[{"type":"Feature","id":"one","properties":{"name":"One","controllingagency":"Agency"},"geometry":{"type":"Point","coordinates":[-118,34]}}]}
        result=dry_run(definition,{},payload,record_validation=False)
        analysis=analyze_payload(payload)
        by_field={item["field"]:item for item in analysis.get("suggestions",[])}
        analyzer_ok=(by_field.get("mapping.geometry",{}).get("value")=="$.geometry" and by_field.get("mapping.latitude",{}).get("status")=="not_applicable" and by_field.get("mapping.longitude",{}).get("status")=="not_applicable")
        output={"dry_run":result,"analyzer_ok":analyzer_ok,"analyzer_version":analysis.get("analyzer_version","")}
        print(json.dumps(output,sort_keys=True)); return 0 if result.get("valid_count")==1 and analyzer_ok else 1
    if args.worker:
        print(json.dumps(run_cycle(args.worker, run_kind="scheduled", actor="system"), sort_keys=True)); return 0
    if args.once:
        print(json.dumps(run_cycle(args.once, run_kind="manual", actor=args.actor), sort_keys=True)); return 0
    if args.manual:
        print(json.dumps(run_cycle(args.manual, run_kind="manual", actor=args.actor, claimed_token=args.run_token), sort_keys=True)); return 0
    return run_coordinator()


if __name__ == "__main__":
    raise SystemExit(cli())
