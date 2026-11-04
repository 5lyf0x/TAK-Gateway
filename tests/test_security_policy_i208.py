"""i208 configurable certificate security regression tests."""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import tak_gateway_auth as auth
import tak_gateway_setup_web as web


def make_handler(peer: str = "127.0.0.1", headers: dict | None = None, method: str = "GET"):
    h = object.__new__(web.Handler)
    h.client_address = (peer, 12345)
    h.headers = headers or {}
    h.command = method
    h.gateway_data_api_client_cert_ok = lambda: False
    h.replay_api_client_cert_ok = lambda: False
    h.controller_api_client_cert_ok = lambda: False
    h.secure_client_cert_ok = lambda: False
    h.session_user = lambda: ""
    h.send_html = lambda *a, **kw: None
    return h


def test_persistent_security_policy_defaults_and_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_STATE_FILE", tmp_path / "state" / "auth.json")
    monkeypatch.setattr(auth, "ensure_dirs", lambda: (tmp_path / "state").mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(auth, "require_root", lambda: None)
    monkeypatch.setattr(auth, "list_client_certs", lambda: [])
    assert auth.security_policy() == {
        "web_portal": False, "gateway_data": False,
        "replay_api": True, "controller_api": True,
    }
    choice = {"web_portal": False, "gateway_data": True, "replay_api": False, "controller_api": True}
    assert auth.save_security_policy(choice) == choice
    assert auth.security_policy() == choice
    assert auth.load_state()["certificate_required"] == choice
    assert not auth.load_state().get("client_certs")
    try:
        auth.save_security_policy({**choice, "web_portal": True})
    except ValueError as exc:
        assert "browser" in str(exc).lower() or "certificate" in str(exc).lower()
    else:
        assert False, "should refuse to enable portal mTLS with no certificates issued"
    assert auth.security_policy() == choice
    for invalid in ({**choice, "gateway_data": "false"}, {"web_portal": False}):
        try:
            auth.save_security_policy(invalid)
        except ValueError:
            pass
        else:
            assert False, "invalid certificate requirement should be rejected"


def test_portal_login_session_required_without_client_certificate(monkeypatch):
    monkeypatch.setattr(web, "web_auth_complete", lambda: True)
    monkeypatch.setattr(web, "auth_security_policy", lambda: {**auth.SECURITY_CERT_DEFAULTS})
    h = make_handler()
    h.session_user = lambda: "admin"
    assert h.authorized("")
    h.session_user = lambda: ""
    assert not h.authorized("a-stolen-setup-token")
    h.path = "/login"
    responses = []
    h.send_html = lambda content, *a, **k: responses.append(content)
    h.do_GET()
    assert responses and "login" in responses[0].lower()

    monkeypatch.setattr(web, "auth_security_policy", lambda: {**auth.SECURITY_CERT_DEFAULTS, "web_portal": True})
    responses.clear()
    h.do_GET()
    assert responses and "Client certificate required" in responses[0]
    h.session_user = lambda: "admin"
    assert not h.authorized("")
    h.secure_client_cert_ok = lambda: True
    assert h.authorized("")


def test_data_api_cert_required_overrides_trusted_lan(monkeypatch):
    monkeypatch.setattr(web, "web_auth_complete", lambda: True)
    monkeypatch.setattr(web, "SETUP_FRONTEND", "nginx")
    monkeypatch.setattr(web, "gateway_data_lan_read_enabled", lambda: True)
    monkeypatch.setattr(web, "auth_security_policy", lambda: {**auth.SECURITY_CERT_DEFAULTS, "gateway_data": True})
    h = make_handler("192.168.5.3")
    assert h.reject_nonpublic_direct_http("/api/external-sources/v1/snapshot")
    assert not h.gateway_data_api_access_mode("/api/external-sources/v1/snapshot")
    h.gateway_data_api_client_cert_ok = lambda: True
    assert h.gateway_data_api_access_mode("/api/external-sources/v1/snapshot") == "client-certificate"
    monkeypatch.setattr(web, "auth_security_policy", lambda: {**auth.SECURITY_CERT_DEFAULTS})
    h.gateway_data_api_client_cert_ok = lambda: False
    assert h.gateway_data_api_access_mode("/api/external-sources/v1/snapshot") == "lan-http"


def test_replay_api_only_trusted_nginx_read_mode(monkeypatch):
    h = make_handler(headers={"X-TAKGW-Secure-Proxy": "1", "X-Forwarded-Proto": "https", "X-Real-IP": "192.168.0.100"})
    monkeypatch.setattr(web, "auth_security_policy", lambda: {**auth.SECURITY_CERT_DEFAULTS})
    assert h.replay_api_access_mode() == ""
    monkeypatch.setattr(web, "auth_security_policy", lambda: {**auth.SECURITY_CERT_DEFAULTS, "replay_api": False})
    assert h.replay_api_access_mode() == "trusted-network"
    h.command = "POST"
    assert h.replay_api_access_mode() == ""
    h.command = "GET"
    h.headers["X-Real-IP"] = "8.8.8.8"
    assert h.replay_api_access_mode() == ""
    h.headers["X-Real-IP"] = "192.168.0.100"
    h.client_address = ("8.8.8.8", 12345)  # forged proxy headers
    assert h.replay_api_access_mode() == ""
    h.replay_api_client_cert_ok = lambda: True
    assert h.replay_api_access_mode() == "client-certificate"


def test_controller_optional_requires_administrator_session(monkeypatch):
    h = make_handler(headers={"X-TAKGW-Secure-Proxy": "1", "X-Forwarded-Proto": "https", "X-Real-IP": "8.8.8.8"})
    monkeypatch.setattr(web, "auth_security_policy", lambda: {**auth.SECURITY_CERT_DEFAULTS, "controller_api": False})
    assert not h.controller_api_access_mode()
    h.session_user = lambda: "admin"
    assert h.controller_api_access_mode() == "webgui-session"
    h.client_address = ("8.8.8.8", 12345)
    assert not h.controller_api_access_mode()
    monkeypatch.setattr(web, "auth_security_policy", lambda: {**auth.SECURITY_CERT_DEFAULTS})
    h.client_address = ("127.0.0.1", 12345)
    assert not h.controller_api_access_mode()
    h.controller_api_client_cert_ok = lambda: True
    assert h.controller_api_access_mode() == "client-certificate"


def test_security_card_and_proxy_contract():
    card = web.tak_map_enrollment_card_html("test-token", "https://gateway.example:9443")
    for label in ("Configure Security", "Web Portal", "Gateway Data", "Replay API", "Controller API", "Advanced: TAK Map Service Enrollment"):
        assert label in card, label
    assert "action=\"/security-policy-save\"" in card
    assert "action=\"/tak-map-enrollment-configure\"" in card
    assert card.count("<form") == 3
    assert "TAK Rig Certificate Enrollment" in card
    assert "Issued Certificates" in card
    text = auth.nginx_config_text()
    assert 'ssl_verify_client optional;' in text
    assert 'if ($ssl_client_verify != SUCCESS) { return 403; }' not in text
    assert 'location ^~ /api/external-sources/v1/' in text
    assert 'limit_except GET { deny all; }' in text
    assert 'proxy_set_header X-SSL-Client-Verify $ssl_client_verify;' in text


def test_save_policy_action_requires_authorized_session(monkeypatch):
    entries = []
    h = make_handler()
    h.path = "/security-policy-save"
    h.reject_nonpublic_direct_http = lambda path: False
    h.authorized = lambda token: token == "valid-session"
    h.send_redirect = lambda path, *a, **k: entries.append(("redirect", path))
    h.secure_client_cert_ok = lambda: True
    monkeypatch.setattr(web, "parse_post_form", lambda self: ({
        "token": "valid-session", "cert_web_portal": "optional",
        "cert_gateway_data": "optional", "cert_replay_api": "required",
        "cert_controller_api": "required",
    }, {}))
    monkeypatch.setattr(web, "auth_security_policy", lambda: {**auth.SECURITY_CERT_DEFAULTS})
    monkeypatch.setattr(web, "auth_save_security_policy", lambda values: entries.append(("saved", values)))
    monkeypatch.setattr(web, "write_setup_notice", lambda *a, **k: None)
    h.do_POST()
    assert entries == [
        ("saved", {"web_portal": False, "gateway_data": False, "replay_api": True, "controller_api": True}),
        ("redirect", "/setup/"),
    ]
    entries.clear()
    monkeypatch.setattr(web, "parse_post_form", lambda self: ({"token": "invalid"}, {}))
    monkeypatch.setattr(web, "web_auth_complete", lambda: True)
    h.do_POST()
    assert entries == [("redirect", "/login")]


def test_portal_login_rate_limiting(monkeypatch):
    monkeypatch.setattr(web.time, "time", lambda: 1000.0)
    web.LOGIN_FAILURES.clear()
    for _ in range(web.LOGIN_MAX_FAILURES):
        web.record_login_result("192.168.1.20", False)
    assert web.login_attempt_limited("192.168.1.20")
    assert not web.login_attempt_limited("192.168.1.21")
    web.record_login_result("192.168.1.20", True)
    assert not web.login_attempt_limited("192.168.1.20")
    web.LOGIN_FAILURES.clear()
