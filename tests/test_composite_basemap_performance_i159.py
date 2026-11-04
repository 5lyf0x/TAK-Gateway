#!/usr/bin/env python3
from __future__ import annotations

import inspect
import io
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_gateway_auth as auth
import tak_gateway_basemaps as bm
import tak_gateway_setup_web as web


class ImmediateExecutor:
    class Result:
        def result(self, timeout=None):
            return None

    def submit(self, fn, *args, **kwargs):
        fn(*args, **kwargs)
        return self.Result()


def reset_runtime(cache: Path) -> None:
    bm.CACHE_DIR = cache
    bm._URL_LOCKS.clear()
    bm._TILE_LOCKS.clear()
    bm._LOCK_USERS.clear()
    bm._URL_REFRESHING.clear()
    bm._PREFETCH_PENDING.clear()
    bm._PRUNE_MARKS.clear()
    bm.consume_tile_meta()


def test_cache_single_flight_and_stale_switch() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i159-cache-") as td:
        cache = Path(td)
        reset_runtime(cache)
        original_generation = bm._overlay_generation
        original_render = bm._render_overlay_bytes
        original_prefetch_executor = bm._PREFETCH_EXECUTOR
        try:
            bm._overlay_generation = lambda _source: "g-test"
            count = {"renders": 0}
            count_lock = threading.Lock()

            def render(_source, _z, _x, _y, _generation=""):
                with count_lock:
                    count["renders"] += 1
                time.sleep(0.05)
                return b"single-flight-result"

            bm._render_overlay_bytes = render
            with ThreadPoolExecutor(max_workers=8) as pool:
                rows = list(pool.map(lambda _n: bm.overlay_tile("noaa", 5, 4, 7, prefetch=False), range(8)))
            assert rows == [b"single-flight-result"] * 8, rows
            assert count["renders"] == 1, count
            assert bm.overlay_tile("noaa", 5, 4, 7, prefetch=False) == b"single-flight-result"
            assert count["renders"] == 1, count
            assert not bm._URL_LOCKS and not bm._TILE_LOCKS and not bm._LOCK_USERS, (
                bm._URL_LOCKS, bm._TILE_LOCKS, bm._LOCK_USERS,
            )

            # At a generation boundary, serve the prior completed tile immediately,
            # but render a truly new current-generation tile in the background.
            stale_cache = cache / "stale-generation-case"
            reset_runtime(stale_cache)
            bm._overlay_generation = lambda _source: "g-new"
            old_path = bm._overlay_cache_path("noaa", "g-old", 5, 4, 7)
            bm.write_cache(old_path, b"old-generation")
            bm._render_overlay_bytes = lambda *_args: b"new-generation"
            bm._PREFETCH_EXECUTOR = ImmediateExecutor()
            first = bm.overlay_tile("noaa", 5, 4, 7, prefetch=False)
            assert first == b"old-generation", first
            current_path = bm._overlay_cache_path("noaa", "g-new", 5, 4, 7)
            assert current_path.read_bytes() == b"new-generation"
            second = bm.overlay_tile("noaa", 5, 4, 7, prefetch=False)
            assert second == b"new-generation", second
        finally:
            bm._overlay_generation = original_generation
            bm._render_overlay_bytes = original_render
            bm._PREFETCH_EXECUTOR = original_prefetch_executor


def test_generation_aware_dynamic_source_cache() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i159-source-generation-") as td:
        reset_runtime(Path(td))
        original_http = bm._http_get_bytes
        original_prefetch = bm._PREFETCH_EXECUTOR
        calls = []
        try:
            bm._PREFETCH_EXECUTOR = ImmediateExecutor()
            def fake_http(url, _max_bytes):
                calls.append(url)
                return (b"source-" + str(len(calls)).encode(), 1)
            bm._http_get_bytes = fake_http
            first = bm.fetch_url_bytes("https://source.example/latest.png", 600, cache_variant="g1", cache_category="url-dynamic")
            same = bm.fetch_url_bytes("https://source.example/latest.png", 600, cache_variant="g1", cache_category="url-dynamic")
            next_generation = bm.fetch_url_bytes("https://source.example/latest.png", 600, cache_variant="g2", cache_category="url-dynamic")
            assert first == same == b"source-1", (first, same)
            assert next_generation == b"source-2", next_generation
            assert len(calls) == 2, calls
        finally:
            bm._http_get_bytes = original_http
            bm._PREFETCH_EXECUTOR = original_prefetch


def test_render_helpers_and_worker_bounds() -> None:
    from PIL import Image

    assert bm.DYNAMIC_OVERLAY_TTL_SECONDS == 600
    assert bm.RADAR_CACHE_TTL_SECONDS == 600
    assert bm.GOES_CACHE_TTL_SECONDS == 600
    assert bm.ESRI_CACHE_TTL_SECONDS == 30 * 24 * 60 * 60
    assert 12 <= bm.UPSTREAM_DOWNLOAD_WORKERS <= 32
    assert 0 <= bm.RENDER_WORKERS <= 8
    assert 1 <= bm.PREFETCH_WORKERS <= 4

    source = Image.new("RGB", (512, 512), (30, 80, 140))
    raw = io.BytesIO(); source.save(raw, format="JPEG")
    projected = bm._goes_mesh_overlay_worker(raw.getvalue(), "goes18", 3, 0, 2)
    assert projected.startswith(b"\x89PNG\r\n\x1a\n"), projected[:16]

    base = Image.new("RGB", (256, 256), (20, 20, 20))
    overlay = Image.new("RGBA", (256, 256), (200, 50, 20, 180))
    b1 = io.BytesIO(); base.save(b1, format="JPEG")
    b2 = io.BytesIO(); overlay.save(b2, format="PNG")
    composed = bm._compose_png_worker(b1.getvalue(), b2.getvalue(), 0.9)
    assert composed.startswith(b"\x89PNG\r\n\x1a\n")


def test_tile_http_cache_contract() -> None:
    def handler(headers):
        item = object.__new__(web.Handler)
        item.headers = dict(headers)
        item.command = "GET"
        item.wfile = io.BytesIO()
        item._status = None
        item._headers = {}
        item.send_response = lambda status: setattr(item, "_status", status)
        item.send_header = lambda key, value: item._headers.__setitem__(key, str(value))
        item.end_headers = lambda: None
        return item

    first = handler({})
    first.send_tile(b"test-png", 600, {"cache": "HIT", "render_ms": 2, "upstream_ms": 3, "generation": "g1", "tile_type": "overlay"})
    assert first._status == 200, first._status
    assert first._headers["Cache-Control"] == "public, max-age=600, stale-while-revalidate=600", first._headers
    assert first._headers["X-TAKGW-Tile-Cache"] == "HIT", first._headers
    assert first._headers["X-TAKGW-Tile-Render-Ms"] == "2", first._headers
    assert first.wfile.getvalue() == b"test-png"

    second = handler({"If-None-Match": first._headers["ETag"]})
    second.send_tile(b"test-png", 600, {"cache": "HIT"})
    assert second._status == 304, second._status
    assert second.wfile.getvalue() == b"", second.wfile.getvalue()
    assert second._headers["ETag"] == first._headers["ETag"]


def test_public_catalog_http2_diagnostics_and_enrollment_reload() -> None:
    text = auth.nginx_config_text(9443)
    for token in (
        "listen 9443 ssl http2;",
        "location ^~ /tiles/",
        "X-TAKGW-Tile-Cache",
        "X-TAKGW-Tile-Render-Ms",
        "X-TAKGW-Tile-Upstream-Ms",
        "proxy_set_header X-SSL-Client-Verify $ssl_client_verify;",
    ):
        assert token in text, token

    handler = object.__new__(web.Handler)
    handler.headers = {
        "X-TAKGW-Secure-Proxy": "1",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "gateway.example.test",
        "X-Forwarded-Port": "9443",
        "Host": "gateway.example.test",
    }
    handler.path = "/basemaps/catalog"
    handler.client_address = ("127.0.0.1", 12345)
    captured = {}
    handler.send_json = lambda payload, *args, **kwargs: captured.update(payload=payload)
    handler.send_html = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unexpected HTML"))
    handler.send_redirect = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unexpected redirect"))
    original_complete = web.web_auth_complete
    try:
        web.web_auth_complete = lambda: True
        handler.do_GET()
    finally:
        web.web_auth_complete = original_complete
    catalog = captured["payload"]
    composites = [row for row in catalog["basemaps"] if row["id"].startswith("tg-")]
    assert len(composites) == 10, composites
    for row in composites:
        comp = row.get("client_composition") or {}
        assert comp.get("enabled") is True, row
        assert comp.get("base_url", "").startswith("https://services.arcgisonline.com/"), row
        assert "/tiles/overlay-" in comp.get("overlay_url", ""), row
        assert comp.get("freshness_seconds") == 600, row
    perf = catalog.get("performance") or {}
    assert perf.get("dynamic_overlay_freshness_seconds") == 600, perf
    assert perf.get("http2") is True, perf
    assert perf.get("download_workers") == bm.UPSTREAM_DOWNLOAD_WORKERS, perf
    assert perf.get("backend_request_queue") == 128, perf
    assert web.TakGatewayThreadingHTTPServer.request_queue_size == 128

    enroll_source = (APP / "tak_map_enrollment.py").read_text()
    setup_source = inspect.getsource(web.Handler.do_POST)
    assert "configure_nginx(restart=False" in enroll_source
    assert "--defer-public-basemap-validation" in enroll_source
    assert '"gateway_url": args.gateway_url' in enroll_source
    redirect_at = setup_source.index('self.send_redirect("/setup/")', setup_source.index("tak-map-enrollment-configure"))
    schedule_at = setup_source.index("schedule_delayed_nginx_reload", redirect_at)
    assert redirect_at < schedule_at
    assert "schedule_delayed_nginx_reload(2.0, gateway_url)" in setup_source
    assert "_validate_public_basemaps(gateway_url)" in (APP / "tak_gateway_setup_web.py").read_text()
    assert 'systemctl", "restart", "nginx' not in setup_source

    # Controller API paths and authorization remain untouched.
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
        assert endpoint in (APP / "tak_gateway_setup_web.py").read_text(), endpoint


def main() -> int:
    test_cache_single_flight_and_stale_switch()
    test_generation_aware_dynamic_source_cache()
    test_render_helpers_and_worker_bounds()
    test_tile_http_cache_contract()
    test_public_catalog_http2_diagnostics_and_enrollment_reload()
    print("TAK Gateway i159 composite-basemap performance and enrollment reload tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
