#!/usr/bin/env python3
from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_gateway_auth as auth
import tak_gateway_setup_web as web


def point_auth_at(base: Path) -> None:
    auth.ETC_DIR = base / "etc"
    auth.STATE_DIR = base / "state"
    auth.AUTH_DIR = auth.ETC_DIR / "webgui-auth"
    auth.AUTH_CA_DIR = auth.AUTH_DIR / "ca"
    auth.AUTH_CLIENTS_DIR = auth.AUTH_DIR / "clients"
    auth.AUTH_REPLAY_CLIENTS_DIR = auth.AUTH_DIR / "replay-clients"
    auth.AUTH_TAK_MAP_CLIENTS_DIR = auth.AUTH_DIR / "tak-map-clients"
    auth.AUTH_EXPORTS_DIR = auth.AUTH_DIR / "exports"
    auth.AUTH_STATE_FILE = auth.STATE_DIR / "webgui-auth-state.json"
    auth.CA_CERT = auth.AUTH_CA_DIR / "webgui-client-ca.crt"
    auth.CA_KEY = auth.AUTH_CA_DIR / "webgui-client-ca.key"
    auth.CA_SERIAL = auth.AUTH_CA_DIR / "webgui-client-ca.srl"
    auth.SERVER_KEY = auth.AUTH_CA_DIR / "webgui-server.key"
    auth.SERVER_CSR = auth.AUTH_CA_DIR / "webgui-server.csr"
    auth.SERVER_CERT = auth.AUTH_CA_DIR / "webgui-server.crt"
    auth.SERVER_EXT = auth.AUTH_CA_DIR / "webgui-server.ext"


def test_migration_and_reuse() -> None:
    with tempfile.TemporaryDirectory(prefix="tak-gateway-i158-auth-") as td:
        point_auth_at(Path(td))
        auth.ensure_ca()
        legacy = auth.create_replay_client_cert(
            "takmapserver01",
            p12_password="temporary-test-password",
            gateway_url="https://gateway.example.test:9443",
        )
        old_cert = Path(legacy["crt"]).read_bytes()
        old_key = Path(legacy["key"]).read_bytes()
        old_fp = legacy["fingerprint_sha256"]

        migrated = auth.create_tak_map_client_cert(
            "takmapserver01",
            gateway_url="https://gateway.example.test:9443",
        )
        assert migrated["reused"] is True, migrated
        assert migrated["migrated_from_replay"] is True, migrated
        assert migrated["fingerprint_sha256"] == old_fp, migrated
        assert Path(migrated["crt"]).read_bytes() == old_cert
        assert Path(migrated["key"]).read_bytes() == old_key
        manifest = json.loads(Path(migrated["connection_json"]).read_text())
        assert manifest["role"] == "tak-map-service", manifest
        assert manifest["capabilities"]["future_tak_map_services"] is True, manifest
        assert manifest["public_endpoints"]["basemap_tile_base_url"].endswith("/tiles"), manifest
        assert auth.tak_map_client_authorized(fingerprint=migrated["fingerprint_sha256"])

        reused = auth.create_tak_map_client_cert(
            "takmapserver01",
            gateway_url="https://gateway-renamed.example.test:9443",
        )
        assert reused["reused"] is True and reused["migrated_from_replay"] is True, reused
        updated = json.loads(Path(reused["connection_json"]).read_text())
        assert updated["gateway_url"] == "https://gateway-renamed.example.test:9443", updated
        assert reused["fingerprint_sha256"] == old_fp, reused

        # A mismatched private key is incompatible and must not be reused.
        bad_key = Path(reused["key"])
        auth.run(["openssl", "genrsa", "-out", str(bad_key), "2048"])
        rotated = auth.create_tak_map_client_cert(
            "takmapserver01",
            gateway_url="https://gateway-renamed.example.test:9443",
        )
        assert rotated["reused"] is False, rotated
        assert rotated["migrated_from_replay"] is False, rotated
        assert rotated["fingerprint_sha256"] != old_fp, rotated
        assert "tak-map-clients" in rotated["key"], rotated

        fresh = auth.create_tak_map_client_cert(
            "takmapserver02",
            gateway_url="https://gateway.example.test:9443",
        )
        assert fresh["reused"] is False, fresh
        assert fresh["p12"] == "", fresh
        assert Path(fresh["crt"]).is_file() and Path(fresh["key"]).is_file(), fresh
        assert not (auth.AUTH_EXPORTS_DIR / "tak-map-takmapserver02.p12").exists()


def test_nginx_and_public_catalog() -> None:
    text = auth.nginx_config_text(9443)
    for token in (
        "ssl_verify_client optional;",
        "location ^~ /tiles/",
        "location ^~ /basemaps/xml/",
        "location = /basemaps/catalog",
        "location = /basemaps/catalog.json",
        'add_header Access-Control-Allow-Origin "*" always;',
        "proxy_set_header X-SSL-Client-Verify $ssl_client_verify;",
        "proxy_set_header Host $http_host;",
        "proxy_set_header X-Forwarded-Host $http_host;",
    ):
        assert token in text, token
    # Controller and Replay APIs remain behind the generic mTLS location.
    assert "location ^~ /api/controller/" not in text
    assert "location ^~ /api/replay/" not in text

    handler = object.__new__(web.Handler)
    handler.headers = {
        "X-TAKGW-Secure-Proxy": "1",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "gateway.example.test",
        "X-Forwarded-Port": "9443",
        "Host": "gateway.example.test",
    }
    assert handler.request_base_url() == "https://gateway.example.test:9443"

    captured = {}
    handler.path = "/basemaps/catalog"
    handler.client_address = ("127.0.0.1", 12345)
    handler.send_json = lambda payload, *args, **kwargs: captured.update(payload=payload)
    handler.send_html = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unexpected HTML response"))
    handler.send_redirect = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unexpected redirect"))
    original_complete = web.web_auth_complete
    try:
        web.web_auth_complete = lambda: True
        handler.do_GET()
    finally:
        web.web_auth_complete = original_complete
    catalog = captured["payload"]
    rows = catalog["basemaps"]
    tg = [row for row in rows if row["id"].startswith("tg-")]
    assert len(tg) == 10, [row["id"] for row in tg]
    assert all(row["group"] == "TAK Gateway Composite" for row in tg), tg
    assert all(row["xml_url"].startswith("https://gateway.example.test:9443/basemaps/xml/") for row in tg), tg
    assert catalog["client_certificate_required"] is False, catalog


def test_ui_and_controller_compatibility() -> None:
    source = (APP / "tak_gateway_setup_web.py").read_text()
    card = web.tak_map_enrollment_card_html("test-token", "https://gateway.example.test:9443")
    assert "Configure Security" in card and "Enroll TAK Map Service" in card
    assert "/tak-map-enrollment-configure" in card
    assert 'value="https://gateway.example.test:9443"' in card
    assert "bundle_password" not in card
    assert "direct HTTPS basemap access" in card
    for endpoint in (
        "/api/controller/v1/recording/start",
        "/api/controller/v1/recording/stop",
        "/api/controller/v1/recordings",
        "/api/controller/v1/replay/start",
        "/api/controller/v1/replay/pause",
        "/api/controller/v1/replay/resume",
        "/api/controller/v1/replay/back",
        "/api/controller/v1/replay/stop",
    ):
        assert endpoint in source, endpoint
    # Controller authorization remains controller-only; TAK Map service certs are
    # intentionally accepted only by Replay read and Gateway Data read APIs.
    assert "return bool(auth_controller_client_authorized" in source


def main() -> int:
    test_migration_and_reuse()
    test_nginx_and_public_catalog()
    test_ui_and_controller_compatibility()
    print("TAK Gateway i158 TAK Map enrollment/direct-basemap/controller compatibility tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
