from __future__ import annotations

import contextlib
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_gateway_setup_web as web


def test_actual_handler_serves_exact_builder_assets_and_protects_them(tmp_path, monkeypatch):
    token_file = tmp_path / "setup-web.token"
    token_file.write_text("route-test-token\n", encoding="utf-8")
    monkeypatch.setattr(web, "TOKEN_FILE", token_file)
    monkeypatch.setattr(web, "LEGACY_TOKEN_FILE", tmp_path / "legacy-token")
    monkeypatch.setattr(web, "web_auth_complete", lambda: False)

    server = web.TakGatewayThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with contextlib.closing(urllib.request.urlopen(base + "/source-extension-builder.js?token=route-test-token", timeout=5)) as response:
            assert response.status == 200
            assert "application/javascript" in response.headers.get("Content-Type", "")
            assert response.read() == (APP / "source-extension-builder.js").read_bytes()
        with contextlib.closing(urllib.request.urlopen(base + "/source-extension-builder.css?token=route-test-token", timeout=5)) as response:
            assert response.status == 200
            assert "text/css" in response.headers.get("Content-Type", "")
            assert response.read() == (APP / "source-extension-builder.css").read_bytes()
        try:
            urllib.request.urlopen(base + "/source-extension-builder.js", timeout=5)
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        else:
            raise AssertionError("Protected builder asset unexpectedly allowed without a token")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_actual_handler_exports_unsaved_definition_without_save(tmp_path, monkeypatch):
    token_file = tmp_path / "setup-web.token"
    token_file.write_text("route-test-token\n", encoding="utf-8")
    monkeypatch.setattr(web, "TOKEN_FILE", token_file)
    monkeypatch.setattr(web, "LEGACY_TOKEN_FILE", tmp_path / "legacy-token")
    monkeypatch.setattr(web, "web_auth_complete", lambda: False)

    captured = {}
    def package_definition(definition):
        captured["definition"] = definition
        return b"side-effect-free-package", "unsaved-source-1-0-0.tkgsource"
    monkeypatch.setattr(web, "source_extension_package_definition_bytes", package_definition)
    monkeypatch.setattr(web, "source_extension_save_definition", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("save endpoint was invoked")))

    server = web.TakGatewayThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    definition = {"id": "unsaved-source", "name": "Unsaved Source", "version": "1.0.0"}
    request = urllib.request.Request(
        base + "/api/source-extensions/v1/export?token=route-test-token",
        data=json.dumps({"definition": definition}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with contextlib.closing(urllib.request.urlopen(request, timeout=5)) as response:
            assert response.status == 200
            assert response.headers.get("Content-Type") == "application/zip"
            assert "unsaved-source-1-0-0.tkgsource" in response.headers.get("Content-Disposition", "")
            assert response.read() == b"side-effect-free-package"
        assert captured["definition"] == definition
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_actual_handler_accepts_manual_run_and_reports_conflict(tmp_path, monkeypatch):
    token_file = tmp_path / "setup-web.token"
    token_file.write_text("route-test-token\n", encoding="utf-8")
    monkeypatch.setattr(web, "TOKEN_FILE", token_file)
    monkeypatch.setattr(web, "LEGACY_TOKEN_FILE", tmp_path / "legacy-token")
    monkeypatch.setattr(web, "web_auth_complete", lambda: False)
    calls = []
    monkeypatch.setattr(web, "source_extension_request_manual_run", lambda source_id, actor: calls.append((source_id, actor)) or {"ok": True, "accepted": True, "source_id": source_id})

    server = web.TakGatewayThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    request = urllib.request.Request(
        base + "/api/source-extensions/v1/run?token=route-test-token",
        data=json.dumps({"id": "manual-source"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with contextlib.closing(urllib.request.urlopen(request, timeout=5)) as response:
            assert response.status == 202
            body = json.loads(response.read())
            assert body["accepted"] is True
        assert calls and calls[0][0] == "manual-source"

        monkeypatch.setattr(web, "source_extension_request_manual_run", lambda source_id, actor: {"ok": False, "busy": True, "error": "A source cycle is already queued or running."})
        conflict = urllib.request.Request(
            base + "/api/source-extensions/v1/run?token=route-test-token",
            data=json.dumps({"id": "manual-source"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(conflict, timeout=5)
        except urllib.error.HTTPError as exc:
            assert exc.code == 409
            assert "already queued or running" in exc.read().decode("utf-8")
        else:
            raise AssertionError("Overlapping manual run unexpectedly succeeded")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_actual_handler_exposes_installed_edit_session_routes(tmp_path, monkeypatch):
    token_file = tmp_path / "setup-web.token"
    token_file.write_text("route-test-token\n", encoding="utf-8")
    monkeypatch.setattr(web, "TOKEN_FILE", token_file)
    monkeypatch.setattr(web, "LEGACY_TOKEN_FILE", tmp_path / "legacy-token")
    monkeypatch.setattr(web, "web_auth_complete", lambda: False)

    saved = []
    deleted = []
    monkeypatch.setattr(web, "source_extension_get_edit_session", lambda source_id: {"saved_at": "now", "builder_state": {"definition": {"id": source_id}}})
    monkeypatch.setattr(web, "source_extension_save_edit_session", lambda definition, secrets, actor, builder_state, completed_steps: saved.append((definition, secrets, actor, builder_state, completed_steps)) or {"saved_at": "now", "builder_state": builder_state})
    monkeypatch.setattr(web, "source_extension_delete_edit_session", lambda source_id, actor: deleted.append((source_id, actor)))

    server = web.TakGatewayThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with contextlib.closing(urllib.request.urlopen(base + "/api/source-extensions/v1/edit-session?id=installed&token=route-test-token", timeout=5)) as response:
            assert response.status == 200
            body = json.loads(response.read())
            assert body["edit_session"]["builder_state"]["definition"]["id"] == "installed"

        request = urllib.request.Request(
            base + "/api/source-extensions/v1/edit-session/save?token=route-test-token",
            data=json.dumps({"definition": {"id": "installed"}, "secrets": {}, "builder_state": {"definition": {"id": "installed"}}, "completed_steps": [0, 1]}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with contextlib.closing(urllib.request.urlopen(request, timeout=5)) as response:
            assert response.status == 200
        assert saved and saved[0][0]["id"] == "installed" and saved[0][4] == [0, 1]

        request = urllib.request.Request(
            base + "/api/source-extensions/v1/edit-session/delete?token=route-test-token",
            data=json.dumps({"id": "installed"}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with contextlib.closing(urllib.request.urlopen(request, timeout=5)) as response:
            assert response.status == 200
        assert deleted and deleted[0][0] == "installed"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
