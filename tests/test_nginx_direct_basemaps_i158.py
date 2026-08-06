#!/usr/bin/env python3
from __future__ import annotations

import json
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import tak_gateway_auth as auth


def run(cmd):
    proc = subprocess.run(cmd, text=True, capture_output=True)
    if proc.returncode:
        raise RuntimeError(proc.stderr or proc.stdout)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def make_pki(base: Path):
    ca_key, ca_crt = base / "ca.key", base / "ca.crt"
    server_key, server_csr, server_crt, server_ext = base / "server.key", base / "server.csr", base / "server.crt", base / "server.ext"
    client_key, client_csr, client_crt, client_ext = base / "client.key", base / "client.csr", base / "client.crt", base / "client.ext"
    run(["openssl", "genrsa", "-out", str(ca_key), "2048"])
    run(["openssl", "req", "-x509", "-new", "-key", str(ca_key), "-sha256", "-days", "2", "-subj", "/CN=i158 Test CA", "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-out", str(ca_crt)])
    run(["openssl", "genrsa", "-out", str(server_key), "2048"])
    run(["openssl", "req", "-new", "-key", str(server_key), "-out", str(server_csr), "-subj", "/CN=127.0.0.1"])
    server_ext.write_text("subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\nkeyUsage=digitalSignature,keyEncipherment\n")
    run(["openssl", "x509", "-req", "-in", str(server_csr), "-CA", str(ca_crt), "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(server_crt), "-days", "2", "-sha256", "-extfile", str(server_ext)])
    run(["openssl", "genrsa", "-out", str(client_key), "2048"])
    run(["openssl", "req", "-new", "-key", str(client_key), "-out", str(client_csr), "-subj", "/CN=i158-controller-test"])
    client_ext.write_text("extendedKeyUsage=clientAuth\nkeyUsage=digitalSignature,keyEncipherment\n")
    run(["openssl", "x509", "-req", "-in", str(client_csr), "-CA", str(ca_crt), "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(client_crt), "-days", "2", "-sha256", "-extfile", str(client_ext)])
    return ca_crt, server_crt, server_key, client_crt, client_key


class Backend(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        return

    def do_GET(self):
        raw = json.dumps({"ok": True, "path": self.path, "verify": self.headers.get("X-SSL-Client-Verify", "")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def wait_https(url: str, ctx: ssl.SSLContext):
    last = None
    for _ in range(60):
        try:
            with urllib.request.urlopen(url, context=ctx, timeout=1) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404):
                return exc.code
            last = exc
        except Exception as exc:
            last = exc
        time.sleep(0.1)
    raise RuntimeError(f"nginx did not become ready: {last}")


def main() -> int:
    if not Path("/usr/sbin/nginx").exists() and not Path("/usr/bin/nginx").exists():
        print("SKIP: nginx binary unavailable")
        return 0
    with tempfile.TemporaryDirectory(prefix="tak-gateway-nginx-i158-") as td:
        base = Path(td)
        ca_crt, server_crt, server_key, client_crt, client_key = make_pki(base)
        backend_port, https_port = free_port(), free_port()
        backend = ThreadingHTTPServer(("127.0.0.1", backend_port), Backend)
        thread = threading.Thread(target=backend.serve_forever, daemon=True)
        thread.start()

        site = auth.nginx_config_text(https_port)
        site = site.replace(str(auth.SERVER_CERT), str(server_crt))
        site = site.replace(str(auth.SERVER_KEY), str(server_key))
        site = site.replace(str(auth.CA_CERT), str(ca_crt))
        site = site.replace(f"http://{auth.BACKEND_HOST}:{auth.BACKEND_PORT}", f"http://127.0.0.1:{backend_port}")
        conf = base / "nginx.conf"
        conf.write_text(
            f"pid {base / 'nginx.pid'};\n"
            "error_log stderr notice;\n"
            "events { worker_connections 64; }\n"
            "http { access_log off;\n" + site + "\n}\n"
        )
        run(["nginx", "-t", "-c", str(conf), "-p", str(base)])
        nginx = subprocess.Popen(["nginx", "-c", str(conf), "-p", str(base), "-g", "daemon off;"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            no_client = ssl.create_default_context(cafile=str(ca_crt))
            with_client = ssl.create_default_context(cafile=str(ca_crt))
            with_client.load_cert_chain(str(client_crt), str(client_key))
            public_url = f"https://127.0.0.1:{https_port}/basemaps/catalog"
            protected_url = f"https://127.0.0.1:{https_port}/api/controller/v1/health"
            assert wait_https(public_url, no_client) == 200
            with urllib.request.urlopen(public_url, context=no_client, timeout=5) as response:
                assert response.status == 200
                assert response.headers.get("X-TAKGW-Public-Basemap") == "1"
                payload = json.loads(response.read())
                assert payload["verify"] in ("NONE", "")
            try:
                urllib.request.urlopen(protected_url, context=no_client, timeout=5)
                raise AssertionError("protected path unexpectedly accepted no client certificate")
            except urllib.error.HTTPError as exc:
                assert exc.code == 403, exc
            with urllib.request.urlopen(protected_url, context=with_client, timeout=5) as response:
                assert response.status == 200
                payload = json.loads(response.read())
                assert payload["verify"] == "SUCCESS", payload
        finally:
            nginx.terminate()
            try:
                nginx.wait(timeout=5)
            except subprocess.TimeoutExpired:
                nginx.kill(); nginx.wait(timeout=5)
            backend.shutdown(); backend.server_close(); thread.join(timeout=3)
        print("TAK Gateway i158 nginx public-basemap and protected-mTLS integration test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
