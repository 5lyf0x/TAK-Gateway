"""Certificate issuance and individual revocation, prepared for next Gateway iteration."""
from __future__ import annotations

import io
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import tak_gateway_auth as auth
import tak_gateway_setup_web as web


def configure_temp_auth(monkeypatch, tmp_path):
    paths = {
        "ETC_DIR": tmp_path / "etc", "STATE_DIR": tmp_path / "state",
        "AUTH_DIR": tmp_path / "etc" / "webgui-auth",
        "AUTH_CA_DIR": tmp_path / "etc" / "webgui-auth" / "ca",
        "AUTH_CLIENTS_DIR": tmp_path / "etc" / "webgui-auth" / "clients",
        "AUTH_REPLAY_CLIENTS_DIR": tmp_path / "etc" / "webgui-auth" / "replay-clients",
        "AUTH_TAK_MAP_CLIENTS_DIR": tmp_path / "etc" / "webgui-auth" / "tak-map-clients",
        "AUTH_TAK_RIG_CLIENTS_DIR": tmp_path / "etc" / "webgui-auth" / "tak-rig-clients",
        "AUTH_EXPORTS_DIR": tmp_path / "etc" / "webgui-auth" / "exports",
        "AUTH_STATE_FILE": tmp_path / "state" / "auth.json",
        "CA_CERT": tmp_path / "etc" / "webgui-auth" / "ca" / "webgui-client-ca.crt",
        "CA_KEY": tmp_path / "etc" / "webgui-auth" / "ca" / "webgui-client-ca.key",
        "CA_SERIAL": tmp_path / "etc" / "webgui-auth" / "ca" / "webgui-client-ca.srl",
    }
    for key, value in paths.items():
        monkeypatch.setattr(auth, key, value)
    monkeypatch.setattr(auth, "require_auth_admin_or_root", lambda: None)
    monkeypatch.setattr(auth, "require_root", lambda: None)
    monkeypatch.setattr(auth, "ensure_auth_group", lambda: None)
    return paths


def test_issue_tak_rig_cert_is_valid_password_protected_and_read_only(monkeypatch, tmp_path):
    configure_temp_auth(monkeypatch, tmp_path)
    password = "some-really-long-device-passphrase"
    info = auth.create_tak_rig_client_cert("Mobile-01", password, "https://192.168.1.15:9443")
    assert info["scope"] == "tak-rig-read-only"
    assert auth.tak_rig_client_authorized(info["fingerprint_sha256"])
    assert not auth.tak_rig_client_authorized("", "tak-rig-Mobile-01")
    assert not auth.controller_client_authorized(info["fingerprint_sha256"])
    assert auth.replay_client_authorized(info["fingerprint_sha256"]) is False
    assert auth.tak_map_client_authorized(info["fingerprint_sha256"]) is False
    valid = subprocess.run(["openssl", "pkcs12", "-info", "-noout", "-in", info["p12"],
                            "-passin", "pass:" + password], capture_output=True, text=True)
    assert valid.returncode == 0, valid.stderr
    invalid = subprocess.run(["openssl", "pkcs12", "-info", "-noout", "-in", info["p12"],
                              "-passin", "pass:incorrect"], capture_output=True, text=True)
    assert invalid.returncode != 0
    manifest = Path(info["connection_json"]).read_text()
    assert "gateway-data-read" in manifest and "replay-read" in manifest
    assert password not in manifest and '"controller_api_access": false' in manifest
    assert not any(password in str(x) for x in auth.load_state().values())
    assert auth.CA_CERT.is_file()
    assert len(auth.list_tak_rig_client_certs()) == 1
    assert len(auth.list_managed_client_certs()) == 1

    with pytest.raises(ValueError, match="already exists"):
        auth.create_tak_rig_client_cert("Mobile-01", password, "https://192.168.1.15:9443")
    for bad_name in ("Mobile 02", "../x", "_bad"):
        with pytest.raises(ValueError):
            auth.create_tak_rig_client_cert(bad_name, password, "https://192.168.1.15:9443")
    with pytest.raises(ValueError, match="password"):
        auth.create_tak_rig_client_cert("Mobile-02", "weak", "https://192.168.1.15:9443")
    with pytest.raises(ValueError, match="HTTPS"):
        auth.create_tak_rig_client_cert("Mobile-02", password, "http://192.168.1.15:8090")


def test_revocation_is_individual_and_does_not_allow_fingerprint_cn_fallback(monkeypatch, tmp_path):
    configure_temp_auth(monkeypatch, tmp_path)
    a = auth.create_tak_rig_client_cert("Rig-A", "secure-password-888", "https://gateway.test:9443")
    b = auth.create_tak_rig_client_cert("Rig-B", "secure-password-889", "https://gateway.test:9443")
    assert auth.tak_rig_client_authorized(a["fingerprint_sha256"])
    assert auth.tak_rig_client_authorized(b["fingerprint_sha256"])
    assert not auth.tak_rig_client_authorized("AA:BB:CC:DD", "tak-rig-Rig-A")
    assert not auth._identity_match({"name": "Rig-A", "fingerprint_sha256": a["fingerprint_sha256"]}, "00:11", "Rig-A")
    auth.revoke_managed_client_cert("tak-rig", "Rig-A")
    assert not auth.tak_rig_client_authorized(a["fingerprint_sha256"])
    assert auth.tak_rig_client_authorized(b["fingerprint_sha256"])
    entries = {x["name"]: x for x in auth.list_managed_client_certs()}
    assert entries["Rig-A"]["revoked"] and entries["Rig-A"]["revoked_at"]
    assert not entries["Rig-B"]["revoked"]
    assert not Path(a["p12"]).exists()
    with pytest.raises(ValueError, match="already revoked"):
        auth.revoke_managed_client_cert("tak-rig", "Rig-A")
    with pytest.raises(ValueError):
        auth.revoke_managed_client_cert("tak-rig", "../Rig-B")
    with pytest.raises(ValueError):
        auth.revoke_managed_client_cert("tak-rig", "No-Such-Device")


def test_registry_html_lists_and_escapes_without_private_keys(monkeypatch):
    monkeypatch.setattr(web, "auth_list_managed_client_certs", lambda: [
        {"type": "tak-rig", "type_label": "TAK Rig", "name": "Rig-A", "scope": "tak-rig-read-only",
         "fingerprint_sha256": "AB:CD", "created_at": "2026-11-03", "revoked": False},
        {"type": "web", "type_label": "Web Portal", "name": "admin", "revoked": True,
         "revoked_at": "2026-11-03", "fingerprint_sha256": "12:34"},
    ])
    html = web.managed_certificate_registry_html("csrf-string")
    assert "Rig-A" in html and "Web Portal" in html
    assert "action=\"/security-cert-revoke\"" in html
    assert html.count("<form") == 1
    assert "csrf-string" in html
    assert "private keys and certificate passwords are never shown" in html


def test_certificate_routes_deny_pre_setup_and_without_secure_session(monkeypatch):
    h = object.__new__(web.Handler)
    h.path = "/security-cert-revoke"
    h.headers = {}
    h.client_address = ("127.0.0.1", 12345)
    h.command = "POST"
    h.reject_nonpublic_direct_http = lambda path: False
    h.authorized = lambda token: True
    results = []
    h.send_html = lambda text, status=200: results.append((status, text))
    h.send_redirect = lambda path: results.append((302, path))
    h.session_user = lambda: "admin"
    h.trusted_nginx_client = lambda: True
    h.credential_csrf_token = lambda: "good-session-csrf" if h.session_user() else ""
    monkeypatch.setattr(web, "parse_post_form", lambda handler: ({"token": "good-session-csrf", "cert_kind": "tak-rig", "cert_name": "Rig-01"}, {}))
    monkeypatch.setattr(web, "get_token", lambda: "old-four-digit-pin")
    monkeypatch.setattr(web, "web_auth_complete", lambda: False)
    monkeypatch.setattr(web, "auth_revoke_managed_client_cert", lambda *args: pytest.fail("unsafe revoke"))
    h.do_POST()
    assert results[0][0] == 403
    results.clear()
    monkeypatch.setattr(web, "web_auth_complete", lambda: True)
    h.session_user = lambda: ""
    h.do_POST()
    assert results[0][0] == 403
    results.clear()
    h.session_user = lambda: "admin"
    monkeypatch.setattr(web, "parse_post_form", lambda handler: ({"token": "old-four-digit-pin", "cert_kind": "tak-rig", "cert_name": "Rig-01"}, {}))
    h.do_POST()
    assert results[0][0] == 403
    assert "session or security form token" in results[0][1]
    results.clear()
    h.trusted_nginx_client = lambda: False
    monkeypatch.setattr(web, "parse_post_form", lambda handler: ({"token": "good-session-csrf", "cert_kind": "tak-rig", "cert_name": "Rig-01"}, {}))
    h.do_POST()
    assert results[0][0] == 403


def test_credential_csrf_is_per_session_not_bootstrap_setup_pin(monkeypatch):
    h = object.__new__(web.Handler)
    h.headers = {"Cookie": "takgw_session=admin-session-1"}
    h.client_address = ("127.0.0.1", 12345)
    monkeypatch.setattr(web, "auth_user_in_group", lambda username: username == "admin")
    monkeypatch.setattr(web.time, "time", lambda: 1_000_000)
    monkeypatch.setattr(web, "AUTH_SESSIONS", {
        "admin-session-1": {"user": "admin", "expires_epoch": 1_010_000, "credential_csrf": "long-random-token"},
        "admin-session-2": {"user": "admin", "expires_epoch": 1_010_000, "credential_csrf": "other-random-token"},
    })
    monkeypatch.setattr(web, "get_token", lambda: "1234")
    assert h.credential_csrf_token() == "long-random-token"
    monkeypatch.setattr(web, "get_token", lambda: "5678")
    assert h.credential_csrf_token() == "long-random-token"
    h.headers = {"Cookie": "takgw_session=admin-session-2"}
    assert h.credential_csrf_token() == "other-random-token"
    h.headers = {}
    assert h.credential_csrf_token() == ""


def test_certificate_card_uses_session_csrf_not_setup_pin(monkeypatch):
    monkeypatch.setattr(web, "auth_list_managed_client_certs", lambda: [
        {"type": "tak-rig", "name": "Rig-A", "revoked": False},
    ])
    monkeypatch.setattr(web, "detected_replay_ssh_keys", lambda: [])
    html = web.tak_map_enrollment_card_html(
        "1234", "https://gateway.example:9443", credential_csrf_token="long-session-token"
    )
    import re
    for route in ("tak-rig-cert-create", "security-cert-revoke"):
        m = re.search(r'<form[^>]*action="/' + route + r'".*?</form>', html, re.DOTALL)
        assert m is not None
        assert 'value="long-session-token"' in m.group()
        assert 'value="1234"' not in m.group()
    assert 'action="/security-policy-save"' in html
    assert 'value="1234"' in html  # other legacy forms retain existing setup token


def test_legacy_browser_sha256_metadata_can_match_tls_sha1_fingerprint(monkeypatch, tmp_path):
    configure_temp_auth(monkeypatch, tmp_path)
    info = auth.create_client_cert("browser01", "strong-browser-password")
    sha1 = auth.cert_fingerprint(Path(info["crt"]), "sha1")
    h = object.__new__(web.Handler)
    h.headers = {
        "X-TAKGW-Secure-Proxy": "1", "X-SSL-Client-Verify": "SUCCESS",
        "X-SSL-Client-S-DN": "/CN=browser01",
        "X-SSL-Client-Fingerprint": sha1,
    }
    h.client_address = ("127.0.0.1", 123)
    assert h.secure_client_cert_ok()
    auth.revoke_managed_client_cert("web", "browser01")
    assert not h.secure_client_cert_ok()
    h.headers["X-SSL-Client-Verify"] = "NONE"
    assert not h.secure_client_cert_ok()


def test_web_portal_issues_bundle_and_revokes_via_authenticated_actions(monkeypatch, tmp_path):
    configure_temp_auth(monkeypatch, tmp_path)
    replies = []
    out = []
    h = object.__new__(web.Handler)
    h.command = "POST"
    h.path = "/tak-rig-cert-create"
    h.headers = {}
    h.client_address = ("127.0.0.1", 12345)
    h.reject_nonpublic_direct_http = lambda path: False
    h.authorized = lambda token: True
    h.session_user = lambda: "admin"
    h.trusted_nginx_client = lambda: True
    h.credential_csrf_token = lambda: "good-csrf-token"
    h.send_response = lambda code: replies.append(("status", code))
    h.send_header = lambda key, value: replies.append((key, value))
    h.end_headers = lambda: None
    h.safe_write = lambda raw: out.append(raw)
    h.send_redirect = lambda path: replies.append(("redirect", path))
    h.send_html = lambda html, status=200: replies.append(("html", status))
    monkeypatch.setattr(web, "get_token", lambda: "good-csrf-token")
    monkeypatch.setattr(web, "web_auth_complete", lambda: True)
    monkeypatch.setattr(web, "parse_post_form", lambda handler: ({
        "token": "good-csrf-token", "rig_device_name": "Rig-HTTP",
        "rig_gateway_url": "https://gateway.example:9443", "rig_p12_password": "not-a-weak-password",
    }, {}))
    h.do_POST()
    assert ("status", 200) in replies
    assert ("Cache-Control", "no-store") in replies
    assert ("Content-Type", "application/zip") in replies
    assert len(out) == 1
    with zipfile.ZipFile(io.BytesIO(out[0])) as z:
        assert set(z.namelist()) == {"tak-rig-Rig-HTTP.p12", "tak-gateway-ca.crt", "connection.json"}
        assert z.testzip() is None
        assert b"not-a-weak-password" not in z.read("connection.json")
        assert b'"controller_api_access": false' in z.read("connection.json")
    issued = auth.list_tak_rig_client_certs()[0]
    assert auth.tak_rig_client_authorized(issued["fingerprint_sha1"])
    h.path = "/security-cert-revoke"
    replies.clear()
    monkeypatch.setattr(web, "parse_post_form", lambda handler: ({
        "token": "good-csrf-token", "cert_kind": "tak-rig", "cert_name": "Rig-HTTP",
    }, {}))
    monkeypatch.setattr(web, "write_setup_notice", lambda *args, **kw: None)
    h.do_POST()
    assert ("redirect", "/setup/") in replies
    assert not auth.tak_rig_client_authorized(issued["fingerprint_sha1"])


def test_revoking_other_certificate_types_is_independent(monkeypatch, tmp_path):
    configure_temp_auth(monkeypatch, tmp_path)
    initial = {
        "replay_api_clients": {"Replay01": {"name": "Replay01", "scope": "replay-read", "fingerprint_sha1": "AA:01", "revoked": False}},
        "tak_map_service_clients": {"Map01": {"name": "Map01", "scope": "tak-map-service", "fingerprint_sha1": "BB:02", "revoked": False}},
        "controller_api_clients": {"Control01": {"name": "Control01", "scope": "replay-control", "fingerprint_sha1": "CC:03", "revoked": False}},
    }
    auth.save_state(initial)
    assert auth.replay_client_authorized("AA:01")
    assert auth.tak_map_client_authorized("BB:02")
    assert auth.controller_client_authorized("CC:03")
    assert not auth.replay_client_authorized("00:00", "Replay01")
    auth.revoke_managed_client_cert("replay", "Replay01")
    assert not auth.replay_client_authorized("AA:01")
    assert auth.tak_map_client_authorized("BB:02")
    assert auth.controller_client_authorized("CC:03")
    auth.revoke_managed_client_cert("tak-map", "Map01")
    assert not auth.tak_map_client_authorized("BB:02")
    assert auth.controller_client_authorized("CC:03")
    auth.revoke_managed_client_cert("controller", "Control01")
    assert not auth.controller_client_authorized("CC:03")
    assert len(auth.list_managed_client_certs()) == 3
    assert all(item["revoked"] for item in auth.list_managed_client_certs())
