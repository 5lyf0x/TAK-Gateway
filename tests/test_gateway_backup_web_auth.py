"""Security and Web UI contract for encrypted admin-only Gateway backups."""

from tak_gateway_setup_web import Handler, backup_restore_card_html


def test_backup_card_requires_actual_admin_session_csrf():
    page = backup_restore_card_html("session-test-csrf")
    assert '/gateway-backup-create' in page
    assert '/gateway-backup-restore' in page
    assert 'Include historical Replay recordings' in page
    assert 'session-test-csrf' in page
    without = backup_restore_card_html("")
    assert '/gateway-backup-create' not in without
    assert '/gateway-backup-restore' not in without


def test_backup_routes_enforce_valid_csrf(monkeypatch):
    import tak_gateway_setup_web as web
    monkeypatch.setattr(web, "web_auth_complete", lambda: True)
    handler = object.__new__(Handler)
    handler.credential_csrf_token = lambda: "secure-session-csrf"
    handler.trusted_nginx_client = lambda: True
    handler.authorized = lambda token: True
    assert handler.gateway_backup_admin_ok() is True  # GET with secure session
    assert handler.gateway_backup_admin_ok("secure-session-csrf") is True
    assert handler.gateway_backup_admin_ok("") is False
    assert handler.gateway_backup_admin_ok("incorrect") is False
    handler.trusted_nginx_client = lambda: False
    assert handler.gateway_backup_admin_ok("secure-session-csrf") is False
