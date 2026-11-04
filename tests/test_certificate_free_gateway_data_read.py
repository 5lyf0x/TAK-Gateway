"""Certificate-free live Gateway Data contract; admin and Replay stay protected."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import tak_gateway_auth as auth
import tak_gateway_setup_web as web


def handler(peer='192.168.1.15', headers=None, method='GET', cert=False):
    h = object.__new__(web.Handler)
    h.client_address = (peer, 54321)
    h.headers = headers or {}
    h.command = method
    h.gateway_data_api_client_cert_ok = lambda: cert
    h.send_html = lambda *a, **k: None
    return h


def test_read_only_path_enumeration():
    assert len(web.GATEWAY_DATA_READ_PATHS) == 3
    assert '/api/external-sources/v1/snapshot' in web.GATEWAY_DATA_READ_PATHS
    assert '/api/replay/v1/events' not in web.GATEWAY_DATA_READ_PATHS
    assert '/api/controller/v1/recordings' not in web.GATEWAY_DATA_READ_PATHS
    assert '/api/source-extensions/v1/list' not in web.GATEWAY_DATA_READ_PATHS


def test_trusted_and_untrusted_address_scopes():
    for addr in ('10.0.0.4', '172.16.5.17', '192.168.18.4', '100.102.3.8',
                 '169.254.10.10', 'fc00::1234', 'fe80::7', '::ffff:192.168.1.5'):
        assert web.gateway_data_trusted_address(addr), addr
    for addr in ('8.8.8.8', '1.1.1.1', '2001:4860:4860::8888', 'not-an-ip'):
        assert not web.gateway_data_trusted_address(addr), addr


def test_default_enabled_and_operator_can_disable(tmp_path, monkeypatch):
    cfg = tmp_path / 'gateway-data-access.env'
    monkeypatch.setattr(web, 'GATEWAY_DATA_ACCESS_ENV', cfg)
    assert web.gateway_data_lan_read_enabled()
    cfg.write_text('TAKGW_GATEWAY_DATA_LAN_READ_ENABLE="false"\n')
    assert not web.gateway_data_lan_read_enabled()
    cfg.write_text('TAKGW_GATEWAY_DATA_LAN_READ_ENABLE="true"\n')
    assert web.gateway_data_lan_read_enabled()


def test_lan_plain_http_no_cert_and_only_get(monkeypatch):
    monkeypatch.setattr(web, 'web_auth_complete', lambda: True)
    monkeypatch.setattr(web, 'SETUP_FRONTEND', 'nginx')
    monkeypatch.setattr(web, 'gateway_data_lan_read_enabled', lambda: True)
    h = handler()
    assert not h.reject_nonpublic_direct_http('/api/external-sources/v1/snapshot')
    assert h.gateway_data_api_access_mode('/api/external-sources/v1/snapshot') == 'lan-http'
    # Forged proxy headers cannot grant an internet source access via port 8090.
    forged = handler('8.8.8.8', {'X-TAKGW-Secure-Proxy': '1', 'X-Real-IP': '192.168.1.5'})
    assert forged.direct_plain_http_request()
    assert forged.reject_nonpublic_direct_http('/api/external-sources/v1/snapshot')
    assert not forged.gateway_data_api_access_mode('/api/external-sources/v1/snapshot')
    # No control/history/source-management access, even from trusted LAN.
    for path in ('/api/controller/v1/recordings', '/api/replay/v1/events',
                 '/api/source-extensions/v1/list', '/setup/'):
        assert h.reject_nonpublic_direct_http(path), path
        assert not h.gateway_data_api_access_mode(path)
    post = handler(method='POST')
    assert post.reject_nonpublic_direct_http('/api/external-sources/v1/snapshot')
    assert not post.gateway_data_api_access_mode('/api/external-sources/v1/snapshot')


def test_trusted_proxy_headers_only_from_loopback(monkeypatch):
    monkeypatch.setattr(web, 'gateway_data_lan_read_enabled', lambda: True)
    good = {'X-TAKGW-Secure-Proxy': '1', 'X-TAKGW-Gateway-Data-Read': '1', 'X-Real-IP': '10.2.3.4'}
    assert handler('127.0.0.1', good).gateway_data_api_access_mode('/api/external-sources/v1/snapshot') == 'lan-https'
    assert not handler('127.0.0.1', {'X-TAKGW-Secure-Proxy': '1', 'X-Real-IP': '10.2.3.4'}).gateway_data_api_access_mode('/api/external-sources/v1/snapshot')
    assert not handler('127.0.0.1', {**good, 'X-Real-IP': '8.8.8.8'}).gateway_data_api_access_mode('/api/external-sources/v1/snapshot')
    assert not handler('8.8.8.8', good).gateway_data_api_access_mode('/api/external-sources/v1/snapshot')
    assert handler('127.0.0.1', {**good, 'X-Real-IP': '8.8.8.8'}, cert=True).gateway_data_api_access_mode('/api/external-sources/v1/snapshot') == 'client-certificate'
    assert not handler('127.0.0.1', good, method='POST', cert=True).gateway_data_api_access_mode('/api/external-sources/v1/snapshot')


def test_nginx_read_route_preserves_auth_boundaries():
    config = auth.nginx_config_text()
    assert 'location ^~ /api/external-sources/v1/' in config
    segment = config.split('location ^~ /api/external-sources/v1/', 1)[1].split('location /', 1)[0]
    assert 'limit_except GET { deny all; }' in segment
    assert 'proxy_set_header X-Real-IP $remote_addr;' in segment
    assert 'proxy_set_header X-TAKGW-Gateway-Data-Read 1;' in segment
    assert 'location ^~ /api/replay/v1/' not in config
    assert 'location ^~ /api/controller/v1/' not in config
    assert 'if ($ssl_client_verify != SUCCESS) { return 403; }' not in config


def test_snapshot_access_provenance(monkeypatch):
    monkeypatch.setattr(web, 'EXTERNAL_SNAPSHOT_FILE', Path('/dev/null'))
    h = handler()
    data = h.gateway_data_snapshot_payload(0, 'lan-http')
    assert data['ok'] and data['auth'] == 'none' and data['access_mode'] == 'lan-http'
    assert data['scope'] == 'gateway-data-read'
    legacy = h.gateway_data_snapshot_payload(0)
    assert legacy['auth'] == 'client-certificate'


def test_direct_http_get_snapshot_end_to_end(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(web, 'web_auth_complete', lambda: True)
    monkeypatch.setattr(web, 'SETUP_FRONTEND', 'nginx')
    monkeypatch.setattr(web, 'gateway_data_lan_read_enabled', lambda: True)
    file = tmp_path / 'snapshot.json'
    file.write_text(json.dumps({'revision': 7, 'objects': {}, 'sources': {}, 'deleted': []}))
    monkeypatch.setattr(web, 'EXTERNAL_SNAPSHOT_FILE', file)
    responses = []
    h = handler('192.168.3.9')
    h.path = '/api/external-sources/v1/snapshot?since_revision=0'
    h.send_replay_api_json = lambda payload, status=200: responses.append((status, payload))
    h.do_GET()
    assert len(responses) == 1 and responses[0][0] == 200
    assert responses[0][1]['revision'] == 7
    assert responses[0][1]['auth'] == 'none'
    assert responses[0][1]['access_mode'] == 'lan-http'
