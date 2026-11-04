#!/usr/bin/env python3
"""TAK Gateway Web GUI authentication helper.

Manages the Web GUI client certificate CA, browser/client certificates,
and the first-run auth setup checklist for the secure Web GUI model:

    client certificate + Linux user in tak-gateway-admins

The helper is intentionally local/console oriented. The normal login page
must never expose client certificate downloads after setup is complete.
"""
from __future__ import annotations

import argparse
import datetime as dt
import getpass
import grp
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

ETC_DIR = Path("/etc/tak-gateway")
STATE_DIR = Path("/var/lib/tak-gateway")
AUTH_DIR = ETC_DIR / "webgui-auth"
AUTH_CA_DIR = AUTH_DIR / "ca"
AUTH_CLIENTS_DIR = AUTH_DIR / "clients"
AUTH_REPLAY_CLIENTS_DIR = AUTH_DIR / "replay-clients"
AUTH_TAK_MAP_CLIENTS_DIR = AUTH_DIR / "tak-map-clients"
AUTH_TAK_RIG_CLIENTS_DIR = AUTH_DIR / "tak-rig-clients"
AUTH_EXPORTS_DIR = AUTH_DIR / "exports"
AUTH_STATE_FILE = STATE_DIR / "webgui-auth-state.json"
AUTH_GROUP = "tak-gateway-admins"
CA_CERT = AUTH_CA_DIR / "webgui-client-ca.crt"
CA_KEY = AUTH_CA_DIR / "webgui-client-ca.key"
CA_SERIAL = AUTH_CA_DIR / "webgui-client-ca.srl"
SERVER_KEY = AUTH_CA_DIR / "webgui-server.key"
SERVER_CSR = AUTH_CA_DIR / "webgui-server.csr"
SERVER_CERT = AUTH_CA_DIR / "webgui-server.crt"
SERVER_EXT = AUTH_CA_DIR / "webgui-server.ext"
NGINX_SITE_AVAILABLE = Path("/etc/nginx/sites-available/tak-gateway-webgui.conf")
NGINX_SITE_ENABLED = Path("/etc/nginx/sites-enabled/tak-gateway-webgui.conf")
SECURE_FRONTEND_PORT = 9443
BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8090
CA_SUBJECT = "/CN=TAK Gateway Web GUI Client CA"
CERT_DAYS = 3650

# An absent policy means no client certificate is needed for the portal or
# trusted-network Gateway Data GETs. Replay archives and control remain
# certificate-protected until an authorized administrator changes their mode.
SECURITY_CERT_DEFAULTS = {
    "web_portal": False,
    "gateway_data": False,
    "replay_api": True,
    "controller_api": True,
}


def security_policy() -> Dict[str, bool]:
    saved = load_state().get("certificate_required", {})
    saved = saved if isinstance(saved, dict) else {}
    return {key: saved[key] if type(saved.get(key)) is bool else default
            for key, default in SECURITY_CERT_DEFAULTS.items()}


def save_security_policy(values: Dict[str, bool]) -> Dict[str, bool]:
    require_root()
    if set(values) != set(SECURITY_CERT_DEFAULTS) or any(type(value) is not bool for value in values.values()):
        raise ValueError("Invalid security policy values.")
    if values["web_portal"] and not any(not c.get("revoked") for c in list_client_certs()):
        raise ValueError("Create a valid Web GUI client certificate before requiring certificates for the portal.")
    state = load_state()
    state["certificate_required"] = dict(values)
    save_state(state)
    return security_policy()



def is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def ensure_dirs() -> None:
    for path in (ETC_DIR, STATE_DIR, AUTH_DIR, AUTH_CA_DIR, AUTH_CLIENTS_DIR, AUTH_REPLAY_CLIENTS_DIR, AUTH_TAK_MAP_CLIENTS_DIR, AUTH_TAK_RIG_CLIENTS_DIR, AUTH_EXPORTS_DIR):
        path.mkdir(parents=True, exist_ok=True)
    chmods = {
        AUTH_DIR: 0o700,
        AUTH_CA_DIR: 0o700,
        AUTH_CLIENTS_DIR: 0o700,
        AUTH_REPLAY_CLIENTS_DIR: 0o700,
        AUTH_TAK_MAP_CLIENTS_DIR: 0o700,
        AUTH_TAK_RIG_CLIENTS_DIR: 0o700,
        AUTH_EXPORTS_DIR: 0o700,
        STATE_DIR: 0o750,
    }
    for path, mode in chmods.items():
        try:
            os.chmod(path, mode)
        except Exception:
            pass


def run(cmd: List[str], *, input_text: str | None = None, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=input_text, text=True, capture_output=True, check=check)


def safe_name(value: str) -> str:
    value = (value or "").strip()
    value = re.sub(r"[^A-Za-z0-9_.-]+", "-", value)
    value = value.strip(".-_")
    if not value:
        raise ValueError("Certificate name is required.")
    if value in ("ca", "root", "server"):
        raise ValueError("Choose a more specific client certificate name.")
    return value[:64]


def load_state() -> Dict[str, Any]:
    try:
        if AUTH_STATE_FILE.exists():
            data = json.loads(AUTH_STATE_FILE.read_text(errors="replace") or "{}")
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def save_state(data: Dict[str, Any]) -> None:
    ensure_dirs()
    data["updated_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    tmp = AUTH_STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    try:
        os.chmod(tmp, 0o640)
    except Exception:
        pass
    tmp.replace(AUTH_STATE_FILE)


def group_exists() -> bool:
    try:
        grp.getgrnam(AUTH_GROUP)
        return True
    except KeyError:
        return False


def authorized_linux_users() -> List[str]:
    try:
        group = grp.getgrnam(AUTH_GROUP)
    except KeyError:
        return []
    users = set(group.gr_mem or [])
    for p in pwd.getpwall():
        if p.pw_gid == group.gr_gid:
            users.add(p.pw_name)
    users.discard("root")
    return sorted(users)


def current_real_user() -> str:
    # When run with sudo, SUDO_USER is the user who requested sudo. Fall back to
    # the effective/real account for direct root console recovery.
    sudo_user = os.environ.get("SUDO_USER", "").strip()
    if sudo_user and sudo_user != "root":
        return sudo_user
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        return getpass.getuser()


def user_in_auth_group(username: str) -> bool:
    if username == "root":
        return True
    return username in authorized_linux_users()


def require_root() -> None:
    if not is_root():
        raise PermissionError("Run with sudo/root.")


def require_auth_admin_or_root() -> None:
    require_root()
    user = current_real_user()
    if user != "root" and not user_in_auth_group(user):
        raise PermissionError(f"User {user!r} is not in {AUTH_GROUP}. Add the user first or run from the root console.")


def ensure_auth_group() -> None:
    require_root()
    if not group_exists():
        proc = run(["groupadd", "--system", AUTH_GROUP])
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"Could not create group {AUTH_GROUP}")


def ca_exists() -> bool:
    return CA_CERT.exists() and CA_KEY.exists()


def ca_has_required_extensions() -> bool:
    if not CA_CERT.exists():
        return False
    proc = run(["openssl", "x509", "-in", str(CA_CERT), "-noout", "-text"])
    if proc.returncode != 0:
        return False
    text = proc.stdout or ""
    has_ca = bool(re.search(r"X509v3 Basic Constraints:.*?CA:TRUE", text, re.S | re.I))
    has_usage = bool(re.search(r"X509v3 Key Usage:.*?Certificate Sign", text, re.S | re.I))
    return has_ca and has_usage


def _write_ca_certificate(output: Path) -> None:
    cmd = [
        "openssl", "req", "-x509", "-new", "-key", str(CA_KEY),
        "-sha256", "-days", str(CERT_DAYS), "-subj", CA_SUBJECT,
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        "-addext", "subjectKeyIdentifier=hash",
        "-addext", "authorityKeyIdentifier=keyid:always",
        "-out", str(output),
    ]
    proc = run(cmd)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "Could not create Web GUI client certificate CA.")


def ensure_ca() -> None:
    require_auth_admin_or_root()
    ensure_dirs()
    state = load_state()
    if ca_exists():
        if ca_has_required_extensions():
            return
        # Preserve the existing CA private key and therefore compatibility with
        # previously issued client/server certificates. Reissue only the
        # self-signed CA certificate with modern CA constraints/key usage.
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = AUTH_CA_DIR / f"webgui-client-ca.pre-extension-repair-{stamp}.crt"
        shutil.copy2(CA_CERT, backup)
        tmp = AUTH_CA_DIR / ".webgui-client-ca.repaired.crt"
        try:
            _write_ca_certificate(tmp)
            verify = run(["openssl", "verify", "-CAfile", str(tmp), str(tmp)])
            if verify.returncode != 0:
                raise RuntimeError(verify.stderr.strip() or verify.stdout.strip() or "Repaired CA certificate failed verification.")
            os.chmod(tmp, 0o644)
            tmp.replace(CA_CERT)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
        state["client_ca_extension_repaired_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        state["client_ca_extension_repair_backup"] = str(backup)
        save_state(state)
        return
    proc = run(["openssl", "genrsa", "-out", str(CA_KEY), "4096"])
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "Could not create Web GUI client certificate CA private key.")
    _write_ca_certificate(CA_CERT)
    os.chmod(CA_KEY, 0o600)
    os.chmod(CA_CERT, 0o644)
    state.setdefault("auth_mode", "client-cert-linux-user")
    state["client_ca_created_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    save_state(state)


def client_dir(name: str) -> Path:
    return AUTH_CLIENTS_DIR / safe_name(name)


def replay_client_dir(name: str) -> Path:
    return AUTH_REPLAY_CLIENTS_DIR / safe_name(name)



def local_ip_addresses() -> List[str]:
    """Return IPv4 addresses that should be valid for the Web GUI server cert."""
    ips = {"127.0.0.1"}

    # First use the OS interface list; this catches mobile/LAN addresses such as
    # 192.0.2.101 even when DNS/hostname lookup is incomplete.
    try:
        proc = run(["bash", "-lc", "ip -o -4 addr show 2>/dev/null | awk '{print $4}' | cut -d/ -f1"])
        if proc.returncode == 0:
            for line in (proc.stdout or "").splitlines():
                ip = line.strip()
                if ip and re.match(r"^\d+\.\d+\.\d+\.\d+$", ip):
                    ips.add(ip)
    except Exception:
        pass

    try:
        import socket
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None):
            ip = info[4][0]
            if ":" not in ip:
                ips.add(ip)
    except Exception:
        pass

    try:
        import socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ips.add(sock.getsockname()[0])
        sock.close()
    except Exception:
        pass
    return sorted(ips)


def local_dns_names() -> List[str]:
    names = {"localhost", "tak-gateway", "tak-gateway.local"}
    try:
        import socket
        hostname = (socket.gethostname() or "").strip()
        fqdn = (socket.getfqdn() or "").strip()
        for name in (hostname, fqdn):
            if name and name not in ("localhost", "localhost.localdomain"):
                names.add(name)
                if "." not in name:
                    names.add(f"{name}.local")
    except Exception:
        pass
    return sorted(names)


def _normalize_ip_list(values: Optional[List[str]] = None) -> List[str]:
    out = []
    for value in values or []:
        value = (value or "").strip()
        if not value:
            continue
        if not re.match(r"^\d+\.\d+\.\d+\.\d+$", value):
            raise ValueError(f"Invalid IPv4 address: {value}")
        if value not in out:
            out.append(value)
    return out


def _normalize_dns_list(values: Optional[List[str]] = None) -> List[str]:
    out = []
    for value in values or []:
        value = (value or "").strip().lower().rstrip(".")
        if not value:
            continue
        if not re.match(r"^[a-z0-9][a-z0-9.-]{0,252}$", value):
            raise ValueError(f"Invalid DNS name: {value}")
        if value not in out:
            out.append(value)
    return out


def desired_server_sans(extra_ips: Optional[List[str]] = None, extra_dns: Optional[List[str]] = None) -> Dict[str, List[str]]:
    # Preserve every SAN already issued by the managed Gateway certificate.
    # Enrolling a second hostname must not silently remove the hostname used by
    # an existing TAK Map or browser client.
    current = server_cert_sans() if SERVER_CERT.exists() else {"ips": [], "dns": []}
    ips = set(current.get("ips") or [])
    ips.update(local_ip_addresses())
    ips.update(_normalize_ip_list(extra_ips))
    dns = set(current.get("dns") or [])
    dns.update(local_dns_names())
    dns.update(_normalize_dns_list(extra_dns))
    return {"ips": sorted(ips), "dns": sorted(dns)}


def server_cert_sans() -> Dict[str, List[str]]:
    if not SERVER_CERT.exists():
        return {"ips": [], "dns": []}
    proc = run(["openssl", "x509", "-in", str(SERVER_CERT), "-noout", "-ext", "subjectAltName"])
    if proc.returncode != 0:
        return {"ips": [], "dns": []}
    ips: List[str] = []
    dns: List[str] = []
    for part in re.split(r"[,\n]", proc.stdout or ""):
        part = part.strip()
        if part.startswith("IP Address:"):
            ip = part.split(":", 1)[1].strip()
            if ip and ip not in ips:
                ips.append(ip)
        elif part.startswith("DNS:"):
            name = part.split(":", 1)[1].strip()
            if name and name not in dns:
                dns.append(name)
    return {"ips": sorted(ips), "dns": sorted(dns)}


def server_cert_covers(extra_ips: Optional[List[str]] = None, extra_dns: Optional[List[str]] = None) -> bool:
    if not (SERVER_CERT.exists() and SERVER_KEY.exists()):
        return False
    desired = desired_server_sans(extra_ips, extra_dns)
    current = server_cert_sans()
    return set(desired["ips"]).issubset(set(current["ips"])) and set(desired["dns"]).issubset(set(current["dns"]))


def write_server_ext(ips: List[str], dns: List[str]) -> None:
    san_parts = [f"DNS:{name}" for name in dns] + [f"IP:{ip}" for ip in ips]
    SERVER_EXT.write_text("subjectAltName=" + ",".join(san_parts) + "\nextendedKeyUsage=serverAuth\nkeyUsage=digitalSignature,keyEncipherment\n")


def ensure_server_cert(*, extra_ips: Optional[List[str]] = None, extra_dns: Optional[List[str]] = None, force: bool = False) -> Dict[str, Any]:
    """Create or refresh the HTTPS server certificate used by the nginx Web GUI frontend.

    v102 behavior: this only regenerates the nginx/server HTTPS certificate.
    Existing browser/client .p12 certificates and the client CA are preserved.
    The server certificate is refreshed when the current LAN IP/hostname is
    missing from Subject Alternative Name, which fixes browser errors such as
    ERR_CERT_COMMON_NAME_INVALID when using https://192.0.2.101:9443/setup.
    """
    require_root()
    ensure_ca()
    desired = desired_server_sans(extra_ips, extra_dns)
    if not force and server_cert_covers(extra_ips, extra_dns):
        return {"cert": str(SERVER_CERT), "key": str(SERVER_KEY), "ca": str(CA_CERT), "regenerated": False, **server_cert_sans()}

    ensure_dirs()
    backup_suffix = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    for path in (SERVER_CERT, SERVER_KEY, SERVER_CSR, SERVER_EXT):
        if path.exists():
            try:
                path.rename(path.with_name(f"{path.name}.bak-{backup_suffix}"))
            except Exception:
                pass

    write_server_ext(desired["ips"], desired["dns"])
    commands = [
        ["openssl", "genrsa", "-out", str(SERVER_KEY), "2048"],
        ["openssl", "req", "-new", "-key", str(SERVER_KEY), "-out", str(SERVER_CSR), "-subj", "/CN=TAK Gateway Web GUI"],
        ["openssl", "x509", "-req", "-in", str(SERVER_CSR), "-CA", str(CA_CERT), "-CAkey", str(CA_KEY), "-CAcreateserial", "-out", str(SERVER_CERT), "-days", str(CERT_DAYS), "-sha256", "-extfile", str(SERVER_EXT)],
    ]
    for cmd in commands:
        proc = run(cmd)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"Command failed: {' '.join(cmd)}")
    os.chmod(SERVER_KEY, 0o600)
    os.chmod(SERVER_CERT, 0o644)
    current = server_cert_sans()
    state = load_state()
    state["webgui_server_cert"] = str(SERVER_CERT)
    state["webgui_server_key"] = str(SERVER_KEY)
    state["webgui_server_cert_sans"] = current
    state["webgui_server_cert_regenerated_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    save_state(state)
    return {"cert": str(SERVER_CERT), "key": str(SERVER_KEY), "ca": str(CA_CERT), "regenerated": True, **current}

def create_client_cert(name: str, p12_password: str = "") -> Dict[str, str]:
    require_auth_admin_or_root()
    ensure_auth_group()
    ensure_ca()
    cname = safe_name(name)
    cdir = client_dir(cname)
    cdir.mkdir(parents=True, exist_ok=True)
    os.chmod(cdir, 0o700)
    key = cdir / f"{cname}.key"
    csr = cdir / f"{cname}.csr"
    crt = cdir / f"{cname}.crt"
    p12 = AUTH_EXPORTS_DIR / f"{cname}.p12"
    ext = cdir / f"{cname}.ext"
    ext.write_text("extendedKeyUsage=clientAuth\nkeyUsage=digitalSignature,keyEncipherment\n")
    commands = [
        ["openssl", "genrsa", "-out", str(key), "2048"],
        ["openssl", "req", "-new", "-key", str(key), "-out", str(csr), "-subj", f"/CN={cname}"],
        ["openssl", "x509", "-req", "-in", str(csr), "-CA", str(CA_CERT), "-CAkey", str(CA_KEY), "-CAcreateserial", "-out", str(crt), "-days", str(CERT_DAYS), "-sha256", "-extfile", str(ext)],
    ]
    for cmd in commands:
        proc = run(cmd)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"Command failed: {' '.join(cmd)}")
    pass_arg = f"pass:{p12_password or ''}"
    proc = run(["openssl", "pkcs12", "-export", "-out", str(p12), "-inkey", str(key), "-in", str(crt), "-certfile", str(CA_CERT), "-name", cname, "-passout", pass_arg])
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "Could not create browser .p12 certificate bundle.")
    for path in (key, csr, crt, ext, p12):
        try:
            os.chmod(path, 0o600 if path.suffix in (".key", ".p12") else 0o644)
        except Exception:
            pass
    fingerprint = cert_fingerprint(crt)
    sha1_fingerprint = cert_fingerprint(crt, "sha1")
    state = load_state()
    certs = state.setdefault("client_certs", {})
    certs[cname] = {
        "name": cname,
        "certificate": str(crt),
        "private_key": str(key),
        "p12": str(p12),
        "fingerprint_sha256": fingerprint,
        "fingerprint_sha1": sha1_fingerprint,
        "created_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "revoked": False,
    }
    state.setdefault("auth_mode", "client-cert-linux-user")
    save_state(state)
    return {"name": cname, "crt": str(crt), "key": str(key), "p12": str(p12), "fingerprint_sha256": fingerprint}


def cert_fingerprint(path: Path, algorithm: str = "sha256") -> str:
    alg = str(algorithm or "sha256").strip().lower().replace("-", "")
    if alg not in ("sha1", "sha256"):
        alg = "sha256"
    proc = run(["openssl", "x509", "-in", str(path), "-noout", "-fingerprint", f"-{alg}"])
    if proc.returncode != 0:
        return ""
    text = (proc.stdout or "").strip()
    return text.split("=", 1)[-1].strip().upper() if "=" in text else text.upper()


def list_client_certs() -> List[Dict[str, Any]]:
    state = load_state()
    certs = state.get("client_certs") if isinstance(state.get("client_certs"), dict) else {}
    items = []
    for name, meta in sorted(certs.items()):
        if not isinstance(meta, dict):
            continue
        items.append({"name": name, **meta})
    # Include files if registry is missing.
    for p12 in sorted(AUTH_EXPORTS_DIR.glob("*.p12")):
        name = p12.stem
        if name.startswith(("replay-", "controller-", "tak-rig-")):
            continue
        if not any(item.get("name") == name for item in items):
            items.append({"name": name, "p12": str(p12), "revoked": False})
    return items


def revoke_client_cert(name: str) -> None:
    require_auth_admin_or_root()
    cname = safe_name(name)
    state = load_state()
    certs = state.setdefault("client_certs", {})
    if cname in certs and isinstance(certs[cname], dict):
        certs[cname]["revoked"] = True
        certs[cname]["revoked_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    # Move export out of the way so it cannot be reused accidentally.
    p12 = AUTH_EXPORTS_DIR / f"{cname}.p12"
    if p12.exists():
        revoked = AUTH_EXPORTS_DIR / f"{cname}.revoked-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.p12"
        p12.rename(revoked)
        if cname in certs and isinstance(certs[cname], dict):
            certs[cname]["revoked_p12"] = str(revoked)
    save_state(state)


def create_replay_client_cert(name: str, p12_password: str = "", gateway_url: str = "https://<server-ip>:9443") -> Dict[str, str]:
    """Create an account-less read-only client certificate for the Replay API.

    Replay API clients are separate from Web GUI admin/browser certificates.
    They are signed by the same local TAK Gateway client CA so nginx can
    validate TLS. The setup-web backend authorizes them for read-only
    /api/replay/v1/* and /api/external-sources/v1/* access using this registry.
    """
    require_auth_admin_or_root()
    ensure_ca()
    cname = safe_name(name)
    cdir = replay_client_dir(cname)
    cdir.mkdir(parents=True, exist_ok=True)
    os.chmod(cdir, 0o700)
    key = cdir / f"{cname}.key"
    csr = cdir / f"{cname}.csr"
    crt = cdir / f"{cname}.crt"
    p12 = AUTH_EXPORTS_DIR / f"replay-{cname}.p12"
    ext = cdir / f"{cname}.ext"
    connection = AUTH_EXPORTS_DIR / f"replay-{cname}-connection.json"
    ext.write_text("extendedKeyUsage=clientAuth\nkeyUsage=digitalSignature,keyEncipherment\n")
    commands = [
        ["openssl", "genrsa", "-out", str(key), "2048"],
        ["openssl", "req", "-new", "-key", str(key), "-out", str(csr), "-subj", f"/CN={cname}"],
        ["openssl", "x509", "-req", "-in", str(csr), "-CA", str(CA_CERT), "-CAkey", str(CA_KEY), "-CAcreateserial", "-out", str(crt), "-days", str(CERT_DAYS), "-sha256", "-extfile", str(ext)],
    ]
    for cmd in commands:
        proc = run(cmd)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"Command failed: {' '.join(cmd)}")
    pass_arg = f"pass:{p12_password or ''}"
    proc = run(["openssl", "pkcs12", "-export", "-out", str(p12), "-inkey", str(key), "-in", str(crt), "-certfile", str(CA_CERT), "-name", f"tak-gateway-replay-{cname}", "-passout", pass_arg])
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "Could not create Replay API .p12 certificate bundle.")
    fp_sha1 = cert_fingerprint(crt, "sha1")
    fp_sha256 = cert_fingerprint(crt, "sha256")
    connection_data = {
        "name": cname,
        "gateway_url": gateway_url or "https://<server-ip>:9443",
        "api_base": (gateway_url or "https://<server-ip>:9443").rstrip("/") + "/api/replay/v1",
        "auth": "client_certificate",
        "scope": "replay-read",
        "client_certificate_p12": p12.name,
        "gateway_ca_certificate": str(CA_CERT),
    }
    connection.write_text(json.dumps(connection_data, indent=2, sort_keys=True) + "\n")
    for path in (key, csr, crt, ext, p12, connection):
        try:
            os.chmod(path, 0o600 if path.suffix in (".key", ".p12") else 0o644)
        except Exception:
            pass
    state = load_state()
    clients = state.setdefault("replay_api_clients", {})
    clients[cname] = {
        "name": cname,
        "common_name": cname,
        "scope": "replay-read",
        "certificate": str(crt),
        "private_key": str(key),
        "p12": str(p12),
        "connection_json": str(connection),
        "fingerprint_sha1": fp_sha1,
        "fingerprint_sha256": fp_sha256,
        "created_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "revoked": False,
    }
    save_state(state)
    return {"name": cname, "crt": str(crt), "key": str(key), "p12": str(p12), "connection_json": str(connection), "fingerprint_sha1": fp_sha1, "fingerprint_sha256": fp_sha256, "scope": "replay-read"}


def list_replay_client_certs() -> List[Dict[str, Any]]:
    state = load_state()
    clients = state.get("replay_api_clients") if isinstance(state.get("replay_api_clients"), dict) else {}
    items = []
    for name, meta in sorted(clients.items()):
        if not isinstance(meta, dict):
            continue
        items.append({"name": name, **meta})
    return items


def replay_client_authorized(fingerprint: str = "", common_name: str = "") -> bool:
    return any(item.get("scope", "replay-read") == "replay-read"
               and _identity_match(item, fingerprint, common_name)
               for item in list_replay_client_certs())


def revoke_replay_client_cert(name: str) -> None:
    require_auth_admin_or_root()
    cname = safe_name(name)
    state = load_state()
    clients = state.setdefault("replay_api_clients", {})
    if cname in clients and isinstance(clients[cname], dict):
        clients[cname]["revoked"] = True
        clients[cname]["revoked_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    p12 = AUTH_EXPORTS_DIR / f"replay-{cname}.p12"
    if p12.exists():
        revoked = AUTH_EXPORTS_DIR / f"replay-{cname}.revoked-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.p12"
        p12.rename(revoked)
        if cname in clients and isinstance(clients[cname], dict):
            clients[cname]["revoked_p12"] = str(revoked)
    save_state(state)




def _normalized_fingerprint(value: Any) -> str:
    return re.sub(r"[^0-9A-Fa-f]", "", str(value or "")).upper()


def _identity_match(item: Dict[str, Any], fingerprint: str, common_name: str = "") -> bool:
    """When TLS supplies a fingerprint, *never* fall back to a matching CN.

    A revoked cert must not be accepted merely because another cert with the
    same subject was issued later. CN fallback remains only for old deployments
    where a trusted TLS frontend did not provide a fingerprint.
    """
    if item.get("revoked") or item.get("enabled") is False:
        return False
    fp = _normalized_fingerprint(fingerprint)
    known = {_normalized_fingerprint(item.get("fingerprint_sha1")),
             _normalized_fingerprint(item.get("fingerprint_sha256"))} - {""}
    if fp:
        return fp in known
    if known:
        return False
    return bool(common_name and common_name in
                (str(item.get("common_name") or ""), str(item.get("name") or "")))


def create_tak_rig_client_cert(name: str, p12_password: str, gateway_url: str) -> Dict[str, str]:
    """Issue a TAK Rig read-only identity and password-protected Android P12.

    The P12 contains the private key and signed client certificate. The CA
    certificate and nonsecret connection metadata are packaged at download
    time by the authenticated Web Portal; no private key is included in JSON.
    """
    require_auth_admin_or_root()
    cname = safe_name(name)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", cname) or cname != name.strip():
        raise ValueError("Device name must be 1-64 characters using only letters, numbers, ., _ or -.")
    if not isinstance(p12_password, str) or len(p12_password) < 12 or len(p12_password) > 256:
        raise ValueError("Set a unique PKCS#12 password of at least 12 characters.")
    base = (gateway_url or "").strip().rstrip("/")
    from urllib.parse import urlsplit
    address = urlsplit(base)
    if address.scheme != "https" or not address.hostname or address.username or address.password or address.path or address.query or address.fragment:
        raise ValueError("Gateway URL must be an HTTPS host and optional port, without paths or credentials.")
    ensure_ca()
    state = load_state()
    clients = state.get("tak_rig_clients") or {}
    if cname in clients:
        raise ValueError("Device label already exists. To replace a revoked device, choose a new unique name.")
    subject_cn = "tak-rig-" + cname
    client_path = AUTH_TAK_RIG_CLIENTS_DIR / cname
    if client_path.exists() and any(client_path.iterdir()):
        raise ValueError("Existing device key files found. Choose a new unique device name.")
    client_path.mkdir(parents=True, exist_ok=True)
    os.chmod(client_path, 0o700)
    key = client_path / "client.key"
    csr = client_path / "client.csr"
    crt = client_path / "client.crt"
    ext = client_path / "client.ext"
    p12 = AUTH_EXPORTS_DIR / f"tak-rig-{cname}.p12"
    if p12.exists():
        raise ValueError("An export with this device name already exists. Choose a new name.")
    connection = client_path / "connection.json"
    ext.write_text("extendedKeyUsage=clientAuth\nkeyUsage=digitalSignature,keyEncipherment\n")
    for cmd in (
        ["openssl", "genrsa", "-out", str(key), "3072"],
        ["openssl", "req", "-new", "-key", str(key), "-out", str(csr), "-subj", f"/CN={subject_cn}"],
        ["openssl", "x509", "-req", "-in", str(csr), "-CA", str(CA_CERT), "-CAkey", str(CA_KEY), "-CAcreateserial", "-out", str(crt), "-days", str(CERT_DAYS), "-sha256", "-extfile", str(ext)],
        ["openssl", "pkcs12", "-export", "-out", str(p12), "-inkey", str(key), "-in", str(crt), "-certfile", str(CA_CERT), "-name", subject_cn, "-passout", "stdin"],
    ):
        # Do not put the secret in command-line arguments or logs.
        proc = run(cmd, input_text=(p12_password + "\n") if cmd[1] == "pkcs12" else None)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "TAK Rig certificate generation failed.")
    connection_data = {
        "schema_version": 1,
        "device_name": cname,
        "role": "tak-rig-read-only",
        "gateway_url": base,
        "gateway_data_api_base": base + "/api/external-sources/v1",
        "replay_api_base": base + "/api/replay/v1",
        "client_certificate_p12": p12.name,
        "gateway_ca_certificate": "tak-gateway-ca.crt",
        "certificate_password": "entered during issuance; not stored in this bundle",
        "capabilities": ["gateway-data-read", "replay-read"],
        "controller_api_access": False,
        "note": "Connection settings are reference data, not a TAK Rig auto-import format.",
    }
    connection.write_text(json.dumps(connection_data, indent=2, sort_keys=True) + "\n")
    for item in (key, csr, crt, ext, p12, connection):
        os.chmod(item, 0o600)
    fingerprint_sha1, fingerprint_sha256 = cert_fingerprint(crt, "sha1"), cert_fingerprint(crt, "sha256")
    if not fingerprint_sha1 or not fingerprint_sha256:
        raise RuntimeError("Certificate fingerprint could not be verified.")
    clients[cname] = {
        "name": cname, "common_name": subject_cn, "scope": "tak-rig-read-only",
        "certificate": str(crt), "private_key": str(key), "p12": str(p12),
        "connection_json": str(connection), "fingerprint_sha1": fingerprint_sha1,
        "fingerprint_sha256": fingerprint_sha256,
        "created_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "revoked": False,
    }
    state["tak_rig_clients"] = clients
    save_state(state)
    return {"name": cname, "p12": str(p12), "crt": str(crt), "connection_json": str(connection),
            "fingerprint_sha256": fingerprint_sha256, "scope": "tak-rig-read-only"}


def list_tak_rig_client_certs() -> List[Dict[str, Any]]:
    clients = load_state().get("tak_rig_clients", {})
    return [{"name": name, **meta} for name, meta in sorted(clients.items())
            if isinstance(meta, dict)] if isinstance(clients, dict) else []


def tak_rig_client_authorized(fingerprint: str = "", common_name: str = "") -> bool:
    # Fingerprint is required; the TAK Rig issuer always stores both hashes.
    if not _normalized_fingerprint(fingerprint):
        return False
    return any(_identity_match(item, fingerprint, common_name)
               and item.get("scope") == "tak-rig-read-only"
               for item in list_tak_rig_client_certs())


def list_managed_client_certs() -> List[Dict[str, Any]]:
    """Metadata only: never return raw private keys or P12 passwords to WebUI."""
    entries: List[Dict[str, Any]] = []
    for kind, label, loader in (
        ("web", "Web Portal", list_client_certs),
        ("tak-map", "TAK Map", list_tak_map_client_certs),
        ("tak-rig", "TAK Rig", list_tak_rig_client_certs),
        ("replay", "Replay API", list_replay_client_certs),
        ("controller", "Controller API", list_controller_client_certs),
    ):
        for item in loader():
            cert_path = Path(str(item.get("certificate") or ""))
            exp = ""
            if cert_path.is_file():
                proc = run(["openssl", "x509", "-enddate", "-noout", "-in", str(cert_path)])
                if proc.returncode == 0:
                    exp = (proc.stdout or "").strip().removeprefix("notAfter=")
            entries.append({
                "type": kind, "type_label": label,
                "name": str(item.get("name") or ""),
                "scope": str(item.get("scope") or ("portal-login" if kind == "web" else "")),
                "created_at": str(item.get("created_at") or ""),
                "expires_at": exp,
                "fingerprint_sha256": str(item.get("fingerprint_sha256") or ""),
                "revoked": bool(item.get("revoked")),
                "revoked_at": str(item.get("revoked_at") or ""),
            })
    return entries


def revoke_managed_client_cert(kind: str, name: str) -> None:
    require_auth_admin_or_root()
    cname = safe_name(name)
    if cname != name or kind not in {"web", "tak-map", "tak-rig", "replay", "controller"}:
        raise ValueError("Invalid certificate identity.")
    category_state = {
        "web": "client_certs", "tak-map": "tak_map_service_clients",
        "tak-rig": "tak_rig_clients", "replay": "replay_api_clients",
        "controller": "controller_api_clients",
    }[kind]
    state = load_state()
    registry = state.get(category_state)
    if not isinstance(registry, dict) or cname not in registry or not isinstance(registry[cname], dict):
        raise ValueError("Certificate was not found in the managed registry.")
    if registry[cname].get("revoked"):
        raise ValueError("Certificate is already revoked.")
    if kind == "web" and security_policy()["web_portal"]:
        still_valid = [n for n, m in registry.items() if n != cname and isinstance(m, dict) and not m.get("revoked")]
        if not still_valid:
            raise ValueError("Cannot revoke the last browser certificate while portal certificate enforcement is enabled.")
    if kind == "web":
        revoke_client_cert(cname)
        return
    if kind == "replay":
        revoke_replay_client_cert(cname)
        return
    if kind == "controller":
        revoke_controller_client_cert(cname)
        return
    # TAK Map and TAK Rig revoke by persistent registry flag. The Gateway
    # authorizers check this flag on *every* request.
    meta = registry[cname]
    meta["revoked"] = True
    meta["revoked_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    p12 = Path(str(meta.get("p12") or "")) if meta.get("p12") else None
    if p12 and p12.is_file() and p12.parent == AUTH_EXPORTS_DIR:
        archived = AUTH_EXPORTS_DIR / f"{p12.stem}.revoked-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.p12"
        p12.rename(archived)
        meta["revoked_p12"] = str(archived)
    save_state(state)


def _certificate_is_current(path: Path) -> bool:
    """Return True only when a PEM certificate exists and is not expired."""
    if not path.is_file():
        return False
    proc = run(["openssl", "x509", "-checkend", "0", "-noout", "-in", str(path)])
    return proc.returncode == 0


def _tak_map_credential_is_usable(crt: Path, key: Path) -> bool:
    """Validate expiry, CA trust, clientAuth purpose, and key pairing."""
    if not (_certificate_is_current(crt) and key.is_file() and CA_CERT.is_file()):
        return False
    verify = run(["openssl", "verify", "-CAfile", str(CA_CERT), str(crt)])
    if verify.returncode != 0:
        return False
    cert_pub = run(["openssl", "x509", "-in", str(crt), "-pubkey", "-noout"])
    key_pub = run(["openssl", "pkey", "-in", str(key), "-pubout"])
    if cert_pub.returncode != 0 or key_pub.returncode != 0 or cert_pub.stdout.strip() != key_pub.stdout.strip():
        return False
    purpose = run(["openssl", "x509", "-in", str(crt), "-purpose", "-noout"])
    text = (purpose.stdout or "").lower()
    return purpose.returncode == 0 and "ssl client : yes" in text


def _tak_map_connection_data(name: str, gateway_url: str, p12_name: str = "") -> Dict[str, Any]:
    base = (gateway_url or "https://<server-ip>:9443").rstrip("/")
    return {
        "schema_version": 1,
        "name": name,
        "instance_id": name,
        "role": "tak-map-service",
        "gateway_url": base,
        "auth": "client_certificate",
        "scope": "tak-map-service",
        "api_base": base + "/api/replay/v1",
        "gateway_data_api_url": base + "/api/external-sources/v1",
        "basemap_catalog_url": base + "/basemaps/catalog",
        "basemap_xml_base_url": base + "/basemaps/xml",
        "basemap_tile_base_url": base + "/tiles",
        "client_certificate_p12": p12_name,
        "gateway_ca_certificate": str(CA_CERT),
        "protected_endpoints": {
            "replay_api_base": base + "/api/replay/v1",
            "gateway_data_api_base": base + "/api/external-sources/v1",
        },
        "public_endpoints": {
            "basemap_catalog_url": base + "/basemaps/catalog",
            "basemap_catalog_json_url": base + "/basemaps/catalog.json",
            "basemap_xml_base_url": base + "/basemaps/xml",
            "basemap_tile_base_url": base + "/tiles",
        },
        "capabilities": {
            "replay_read": True,
            "gateway_data_read": True,
            "direct_browser_basemaps": True,
            "future_tak_map_services": True,
        },
    }


def _tak_map_client_result(cname: str, meta: Dict[str, Any], reused: bool, migrated: bool) -> Dict[str, Any]:
    return {
        "name": cname,
        "crt": str(meta.get("certificate") or ""),
        "key": str(meta.get("private_key") or ""),
        "p12": str(meta.get("p12") or ""),
        "connection_json": str(meta.get("connection_json") or ""),
        "fingerprint_sha1": str(meta.get("fingerprint_sha1") or ""),
        "fingerprint_sha256": str(meta.get("fingerprint_sha256") or ""),
        "scope": "tak-map-service",
        "role": "tak-map-service",
        "reused": bool(reused),
        "migrated_from_replay": bool(migrated),
    }


def create_tak_map_client_cert(name: str, gateway_url: str = "https://<server-ip>:9443") -> Dict[str, Any]:
    """Create or reuse the durable service identity for one TAK Map server.

    Existing valid Replay enrollment certificates are migrated in place. The
    X.509 credential already has clientAuth EKU, so migration changes only the
    Gateway authorization registry and endpoint/capability manifest.
    """
    require_auth_admin_or_root()
    ensure_ca()
    cname = safe_name(name)
    state = load_state()
    services = state.setdefault("tak_map_service_clients", {})

    existing = services.get(cname) if isinstance(services.get(cname), dict) else None
    if existing and not existing.get("revoked") and existing.get("enabled") is not False:
        crt = Path(str(existing.get("certificate") or ""))
        key = Path(str(existing.get("private_key") or ""))
        if _tak_map_credential_is_usable(crt, key):
            connection = Path(str(existing.get("connection_json") or (AUTH_EXPORTS_DIR / f"tak-map-{cname}-connection.json")))
            connection_data = _tak_map_connection_data(cname, gateway_url, Path(str(existing.get("p12") or "")).name)
            connection.write_text(json.dumps(connection_data, indent=2, sort_keys=True) + "\n")
            try: os.chmod(connection, 0o644)
            except Exception: pass
            existing.update({"scope": "tak-map-service", "role": "tak-map-service", "connection_json": str(connection), "capabilities": connection_data["capabilities"], "gateway_url": connection_data["gateway_url"], "last_enrolled_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")})
            services[cname] = existing
            save_state(state)
            return _tak_map_client_result(cname, existing, True, bool(existing.get("migrated_from_replay")))

    replay_clients = state.get("replay_api_clients") if isinstance(state.get("replay_api_clients"), dict) else {}
    legacy = replay_clients.get(cname) if isinstance(replay_clients.get(cname), dict) else None
    if legacy and not legacy.get("revoked") and legacy.get("enabled") is not False:
        crt = Path(str(legacy.get("certificate") or ""))
        key = Path(str(legacy.get("private_key") or ""))
        if _tak_map_credential_is_usable(crt, key):
            connection = AUTH_EXPORTS_DIR / f"tak-map-{cname}-connection.json"
            p12 = Path(str(legacy.get("p12") or ""))
            connection_data = _tak_map_connection_data(cname, gateway_url, p12.name if p12.is_file() else "")
            connection.write_text(json.dumps(connection_data, indent=2, sort_keys=True) + "\n")
            try: os.chmod(connection, 0o644)
            except Exception: pass
            meta = dict(legacy)
            meta.update({
                "name": cname, "common_name": cname, "scope": "tak-map-service", "role": "tak-map-service",
                "connection_json": str(connection), "gateway_url": connection_data["gateway_url"],
                "capabilities": connection_data["capabilities"], "migrated_from_replay": True,
                "migrated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                "revoked": False,
            })
            services[cname] = meta
            legacy["migrated_to_tak_map_service"] = True
            legacy["migrated_at"] = meta["migrated_at"]
            save_state(state)
            return _tak_map_client_result(cname, meta, True, True)

    cdir = AUTH_TAK_MAP_CLIENTS_DIR / cname
    cdir.mkdir(parents=True, exist_ok=True)
    os.chmod(cdir, 0o700)
    key, csr, crt = cdir / f"{cname}.key", cdir / f"{cname}.csr", cdir / f"{cname}.crt"
    ext = cdir / f"{cname}.ext"
    p12 = None
    connection = AUTH_EXPORTS_DIR / f"tak-map-{cname}-connection.json"
    ext.write_text("extendedKeyUsage=clientAuth\nkeyUsage=digitalSignature,keyEncipherment\n")
    commands = [
        ["openssl", "genrsa", "-out", str(key), "2048"],
        ["openssl", "req", "-new", "-key", str(key), "-out", str(csr), "-subj", f"/CN={cname}"],
        ["openssl", "x509", "-req", "-in", str(csr), "-CA", str(CA_CERT), "-CAkey", str(CA_KEY), "-CAcreateserial", "-out", str(crt), "-days", str(CERT_DAYS), "-sha256", "-extfile", str(ext)],
    ]
    for cmd in commands:
        proc = run(cmd)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"Command failed: {' '.join(cmd)}")
    fp_sha1, fp_sha256 = cert_fingerprint(crt, "sha1"), cert_fingerprint(crt, "sha256")
    connection_data = _tak_map_connection_data(cname, gateway_url, "")
    connection.write_text(json.dumps(connection_data, indent=2, sort_keys=True) + "\n")
    for path in (key, csr, crt, ext, connection):
        try: os.chmod(path, 0o600 if path.suffix == ".key" else 0o644)
        except Exception: pass
    meta = {
        "name": cname, "common_name": cname, "scope": "tak-map-service", "role": "tak-map-service",
        "certificate": str(crt), "private_key": str(key), "p12": "", "connection_json": str(connection),
        "fingerprint_sha1": fp_sha1, "fingerprint_sha256": fp_sha256, "gateway_url": connection_data["gateway_url"],
        "capabilities": connection_data["capabilities"],
        "created_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "revoked": False,
    }
    services[cname] = meta
    save_state(state)
    return _tak_map_client_result(cname, meta, False, False)


def list_tak_map_client_certs() -> List[Dict[str, Any]]:
    state = load_state()
    clients = state.get("tak_map_service_clients") if isinstance(state.get("tak_map_service_clients"), dict) else {}
    return [{"name": name, **meta} for name, meta in sorted(clients.items()) if isinstance(meta, dict)]


def tak_map_client_authorized(fingerprint: str = "", common_name: str = "") -> bool:
    return any(item.get("scope") == "tak-map-service"
               and _identity_match(item, fingerprint, common_name)
               for item in list_tak_map_client_certs())


def create_controller_client_cert(name: str, p12_password: str = "", gateway_url: str = "https://<server-ip>:9443") -> Dict[str, str]:
    """Create an account-less client certificate for Replay read + controller control."""
    require_auth_admin_or_root()
    ensure_ca()
    cname = safe_name(name)
    cdir = AUTH_DIR / "controller-clients" / cname
    cdir.mkdir(parents=True, exist_ok=True)
    os.chmod(cdir, 0o700)
    key, csr, crt = cdir / f"{cname}.key", cdir / f"{cname}.csr", cdir / f"{cname}.crt"
    ext = cdir / f"{cname}.ext"
    p12 = AUTH_EXPORTS_DIR / f"controller-{cname}.p12"
    connection = AUTH_EXPORTS_DIR / f"controller-{cname}-connection.json"
    ext.write_text("extendedKeyUsage=clientAuth\nkeyUsage=digitalSignature,keyEncipherment\n")
    commands = [
        ["openssl", "genrsa", "-out", str(key), "2048"],
        ["openssl", "req", "-new", "-key", str(key), "-out", str(csr), "-subj", f"/CN={cname}"],
        ["openssl", "x509", "-req", "-in", str(csr), "-CA", str(CA_CERT), "-CAkey", str(CA_KEY), "-CAcreateserial", "-out", str(crt), "-days", str(CERT_DAYS), "-sha256", "-extfile", str(ext)],
    ]
    for cmd in commands:
        proc = run(cmd)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"Command failed: {' '.join(cmd)}")
    proc = run(["openssl", "pkcs12", "-export", "-out", str(p12), "-inkey", str(key), "-in", str(crt), "-certfile", str(CA_CERT), "-name", f"tak-gateway-controller-{cname}", "-passout", f"pass:{p12_password or ''}"])
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "Could not create Controller API .p12 certificate bundle.")
    fp_sha1, fp_sha256 = cert_fingerprint(crt, "sha1"), cert_fingerprint(crt, "sha256")
    connection_data = {
        "name": cname, "gateway_url": gateway_url or "https://<server-ip>:9443",
        "controller_api_base": (gateway_url or "https://<server-ip>:9443").rstrip("/") + "/api/controller/v1",
        "replay_api_base": (gateway_url or "https://<server-ip>:9443").rstrip("/") + "/api/replay/v1",
        "auth": "client_certificate", "scope": "replay-control", "client_certificate_p12": p12.name,
        "gateway_ca_certificate": str(CA_CERT),
    }
    connection.write_text(json.dumps(connection_data, indent=2, sort_keys=True) + "\n")
    for path in (key, csr, crt, ext, connection):
        try: os.chmod(path, 0o600 if path.suffix == ".key" else 0o644)
        except Exception: pass
    state = load_state()
    clients = state.setdefault("controller_api_clients", {})
    clients[cname] = {
        "name": cname, "common_name": cname, "scope": "replay-control", "certificate": str(crt),
        "private_key": str(key), "p12": str(p12), "connection_json": str(connection),
        "fingerprint_sha1": fp_sha1, "fingerprint_sha256": fp_sha256,
        "created_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"), "revoked": False,
    }
    save_state(state)
    return {"name": cname, "crt": str(crt), "key": str(key), "p12": str(p12), "connection_json": str(connection), "fingerprint_sha1": fp_sha1, "fingerprint_sha256": fp_sha256, "scope": "replay-control"}


def list_controller_client_certs() -> List[Dict[str, Any]]:
    state = load_state()
    clients = state.get("controller_api_clients") if isinstance(state.get("controller_api_clients"), dict) else {}
    return [{"name": name, **meta} for name, meta in sorted(clients.items()) if isinstance(meta, dict)]


def controller_client_authorized(fingerprint: str = "", common_name: str = "") -> bool:
    return any(item.get("scope") == "replay-control"
               and _identity_match(item, fingerprint, common_name)
               for item in list_controller_client_certs())


def revoke_controller_client_cert(name: str) -> None:
    require_auth_admin_or_root()
    cname = safe_name(name)
    state = load_state(); clients = state.setdefault("controller_api_clients", {})
    if cname in clients and isinstance(clients[cname], dict):
        clients[cname]["revoked"] = True
        clients[cname]["revoked_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    p12 = AUTH_EXPORTS_DIR / f"controller-{cname}.p12"
    if p12.exists(): p12.rename(AUTH_EXPORTS_DIR / f"controller-{cname}.revoked-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.p12")
    save_state(state)

def auth_prerequisites_complete() -> bool:
    users = authorized_linux_users()
    certs = [c for c in list_client_certs() if not c.get("revoked")]
    state = load_state()
    return bool(group_exists() and users and ca_exists()
                and (not security_policy()["web_portal"] or certs)
                and state.get("recovery_acknowledged"))


def nginx_installed() -> bool:
    return shutil.which("nginx") is not None


def nginx_config_text(port: int = SECURE_FRONTEND_PORT) -> str:
    return f"""# TAK Gateway Web GUI secure frontend
# Managed by tak-gateway-auth. Manual changes may be overwritten.
server {{
    listen {port} ssl http2;
    listen [::]:{port} ssl http2;
    server_name _;

    ssl_certificate {SERVER_CERT};
    ssl_certificate_key {SERVER_KEY};
    ssl_client_certificate {CA_CERT};
    # Request a client certificate but do not require one during the TLS
    # handshake. The backend applies configurable certificate requirements
    # per endpoint; portal sessions still require Linux/PAM authentication.
    ssl_verify_client optional;
    ssl_verify_depth 2;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_prefer_server_ciphers off;

    client_max_body_size 64m;

    location ^~ /tiles/ {{
        proxy_pass http://{BACKEND_HOST}:{BACKEND_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_set_header X-Forwarded-Port {port};
        proxy_set_header X-TAKGW-Secure-Proxy 1;
        proxy_set_header X-SSL-Client-Verify $ssl_client_verify;
        add_header Access-Control-Allow-Origin "*" always;
        add_header Access-Control-Expose-Headers "ETag, X-TAKGW-Tile-Cache, X-TAKGW-Tile-Render-Ms, X-TAKGW-Tile-Upstream-Ms, X-TAKGW-Tile-Generation, X-TAKGW-Tile-Type" always;
        add_header X-TAKGW-Public-Basemap 1 always;
    }}

    location ^~ /basemaps/xml/ {{
        proxy_pass http://{BACKEND_HOST}:{BACKEND_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_set_header X-Forwarded-Port {port};
        proxy_set_header X-TAKGW-Secure-Proxy 1;
        proxy_set_header X-SSL-Client-Verify $ssl_client_verify;
        add_header Access-Control-Allow-Origin "*" always;
        add_header X-TAKGW-Public-Basemap 1 always;
    }}

    location = /basemaps/catalog {{
        proxy_pass http://{BACKEND_HOST}:{BACKEND_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_set_header X-Forwarded-Port {port};
        proxy_set_header X-TAKGW-Secure-Proxy 1;
        proxy_set_header X-SSL-Client-Verify $ssl_client_verify;
        add_header Access-Control-Allow-Origin "*" always;
        add_header X-TAKGW-Public-Basemap 1 always;
    }}

    location = /basemaps/catalog.json {{
        proxy_pass http://{BACKEND_HOST}:{BACKEND_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_set_header X-Forwarded-Port {port};
        proxy_set_header X-TAKGW-Secure-Proxy 1;
        proxy_set_header X-SSL-Client-Verify $ssl_client_verify;
        add_header Access-Control-Allow-Origin "*" always;
        add_header X-TAKGW-Public-Basemap 1 always;
    }}

    # Client-certificate-free Gateway Data reads. The backend checks the actual
    # client address (as supplied by this trusted proxy) and permits anonymous
    # reads only from trusted private/VPN networks. Existing authorized mTLS
    # clients continue to work from any network. No admin/control routes here.
    location ^~ /api/external-sources/v1/ {{
        limit_except GET {{ deny all; }}
        proxy_pass http://{BACKEND_HOST}:{BACKEND_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-TAKGW-Secure-Proxy 1;
        proxy_set_header X-TAKGW-Gateway-Data-Read 1;
        proxy_set_header X-SSL-Client-Verify $ssl_client_verify;
        proxy_set_header X-SSL-Client-S-DN $ssl_client_s_dn;
        proxy_set_header X-SSL-Client-Fingerprint $ssl_client_fingerprint;
    }}

    location / {{
        proxy_pass http://{BACKEND_HOST}:{BACKEND_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_set_header X-Forwarded-Port {port};
        proxy_set_header X-TAKGW-Secure-Proxy 1;
        proxy_set_header X-SSL-Client-Verify $ssl_client_verify;
        proxy_set_header X-SSL-Client-S-DN $ssl_client_s_dn;
        proxy_set_header X-SSL-Client-Fingerprint $ssl_client_fingerprint;
    }}
}}
"""


def configure_nginx(port: int = SECURE_FRONTEND_PORT, restart: bool = True, *, extra_ips: Optional[List[str]] = None, extra_dns: Optional[List[str]] = None) -> Dict[str, Any]:
    """Write and validate the nginx frontend without unnecessary disruption.

    i159 compares the active file and server certificate before deciding that a
    reload is needed. When activation is requested, an already-running nginx is
    gracefully reloaded rather than stopped/restarted.
    """
    require_root()
    if not nginx_installed():
        raise RuntimeError("nginx is not installed. Install it with: sudo apt install -y nginx")
    cert_info = ensure_server_cert(extra_ips=extra_ips, extra_dns=extra_dns)
    NGINX_SITE_AVAILABLE.parent.mkdir(parents=True, exist_ok=True)
    NGINX_SITE_ENABLED.parent.mkdir(parents=True, exist_ok=True)
    desired = nginx_config_text(port)
    previous = ""
    try:
        previous = NGINX_SITE_AVAILABLE.read_text() if NGINX_SITE_AVAILABLE.exists() else ""
    except Exception:
        previous = ""
    config_changed = previous != desired
    if config_changed:
        tmp = NGINX_SITE_AVAILABLE.with_name(NGINX_SITE_AVAILABLE.name + ".tmp")
        tmp.write_text(desired)
        os.chmod(tmp, 0o644)
        os.replace(tmp, NGINX_SITE_AVAILABLE)
    if not NGINX_SITE_ENABLED.exists() and not NGINX_SITE_ENABLED.is_symlink():
        NGINX_SITE_ENABLED.symlink_to(NGINX_SITE_AVAILABLE)
        config_changed = True
    elif NGINX_SITE_ENABLED.is_symlink():
        try:
            if NGINX_SITE_ENABLED.resolve() != NGINX_SITE_AVAILABLE.resolve():
                NGINX_SITE_ENABLED.unlink()
                NGINX_SITE_ENABLED.symlink_to(NGINX_SITE_AVAILABLE)
                config_changed = True
        except Exception:
            pass
    proc = run(["nginx", "-t"])
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "nginx configuration test failed").strip())
    cert_changed = bool(cert_info.get("regenerated"))
    reload_required = bool(config_changed or cert_changed)
    activation = "not-requested"
    if restart:
        run(["systemctl", "enable", "nginx"])
        active = run(["systemctl", "is-active", "--quiet", "nginx"]).returncode == 0
        if active and reload_required:
            proc2 = run(["systemctl", "reload", "nginx"])
            if proc2.returncode != 0:
                raise RuntimeError((proc2.stderr or proc2.stdout or "Could not gracefully reload nginx").strip())
            activation = "graceful-reload"
        elif not active:
            proc2 = run(["systemctl", "start", "nginx"])
            if proc2.returncode != 0:
                raise RuntimeError((proc2.stderr or proc2.stdout or "Could not start nginx").strip())
            activation = "start"
        else:
            activation = "unchanged"
    state = load_state()
    state["secure_frontend"] = {
        "type": "nginx",
        "port": port,
        "config": str(NGINX_SITE_AVAILABLE),
        "enabled_config": str(NGINX_SITE_ENABLED),
        "backend": f"http://{BACKEND_HOST}:{BACKEND_PORT}",
        "http2": True,
        "config_changed": config_changed,
        "certificate_changed": cert_changed,
        "reload_required": reload_required,
        "activation": activation,
        "configured_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    state["auth_mode"] = "client-cert-linux-user" if security_policy()["web_portal"] else "linux-user-session"
    save_state(state)
    return state["secure_frontend"]

def _ss_listening_on(port: int) -> bool:
    proc = run(["bash", "-lc", f"ss -lnt 2>/dev/null | grep -Eq '[:.]{port}\\b'"])
    return proc.returncode == 0


def secure_frontend_ready() -> bool:
    if not nginx_installed():
        return False
    if not NGINX_SITE_AVAILABLE.exists() or not NGINX_SITE_ENABLED.exists():
        return False
    if not (SERVER_CERT.exists() and SERVER_KEY.exists() and CA_CERT.exists()):
        return False
    if not server_cert_covers():
        return False
    proc = run(["nginx", "-t"])
    if proc.returncode != 0:
        return False
    active = run(["systemctl", "is-active", "--quiet", "nginx"])
    return active.returncode == 0 and _ss_listening_on(SECURE_FRONTEND_PORT)

def acknowledge_recovery() -> None:
    require_root()
    state = load_state()
    state["recovery_acknowledged"] = True
    state["auth_mode"] = "client-cert-linux-user" if security_policy()["web_portal"] else "linux-user-session"
    save_state(state)


def reset_webgui_auth() -> None:
    require_root()
    state = load_state()
    state["setup_complete"] = False
    state["recovery_acknowledged"] = False
    state["reset_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    state["auth_mode"] = "client-cert-linux-user"
    save_state(state)


def status() -> Dict[str, Any]:
    users = authorized_linux_users()
    certs = [c for c in list_client_certs() if not c.get("revoked")]
    state = load_state()
    recovery_ack = bool(state.get("recovery_acknowledged"))
    policy = security_policy()
    prereq_complete = bool(group_exists() and users and ca_exists() and recovery_ack
                           and (not policy["web_portal"] or certs))
    frontend_ready = secure_frontend_ready() if prereq_complete else False
    complete = bool(prereq_complete and frontend_ready)
    if bool(state.get("setup_complete")) != complete:
        state["setup_complete"] = complete
        state.setdefault("auth_mode", "client-cert-linux-user")
        try:
            save_state(state)
        except Exception:
            pass
    return {
        "auth_mode": "client-cert-linux-user" if policy["web_portal"] else "linux-user-session",
        "certificate_required": policy,
        "group": AUTH_GROUP,
        "group_exists": group_exists(),
        "authorized_users": users,
        "authorized_user_count": len(users),
        "client_ca_exists": ca_exists(),
        "client_ca_cert": str(CA_CERT),
        "webgui_server_cert_exists": SERVER_CERT.exists() and SERVER_KEY.exists(),
        "webgui_server_cert": str(SERVER_CERT),
        "webgui_server_cert_sans": server_cert_sans(),
        "webgui_server_cert_covers_current_ips": server_cert_covers() if SERVER_CERT.exists() and SERVER_KEY.exists() else False,
        "active_client_cert_count": len(certs),
        "active_client_certs": certs,
        "active_replay_client_cert_count": len([c for c in list_replay_client_certs() if not c.get("revoked")]),
        "active_replay_client_certs": [c for c in list_replay_client_certs() if not c.get("revoked")],
        "active_tak_map_client_cert_count": len([c for c in list_tak_map_client_certs() if not c.get("revoked")]),
        "active_tak_map_client_certs": [c for c in list_tak_map_client_certs() if not c.get("revoked")],
        "public_basemap_https_paths": ["/tiles/", "/basemaps/xml/", "/basemaps/catalog", "/basemaps/catalog.json"],
        "recovery_acknowledged": recovery_ack,
        "auth_prerequisites_complete": prereq_complete,
        "nginx_installed": nginx_installed(),
        "secure_frontend_port": SECURE_FRONTEND_PORT,
        "secure_frontend_configured": NGINX_SITE_AVAILABLE.exists() and NGINX_SITE_ENABLED.exists(),
        "secure_frontend_ready": frontend_ready,
        "secure_frontend_url_hint": f"https://<server-ip>:{SECURE_FRONTEND_PORT}/setup",
        "setup_complete": complete,
        "state_file": str(AUTH_STATE_FILE),
        "exports_dir": str(AUTH_EXPORTS_DIR),
    }


def print_status(args: argparse.Namespace) -> int:
    data = status()
    if getattr(args, "json", False):
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0
    print("TAK Gateway Web GUI Authentication")
    print("===================================")
    print(f"Mode: {data['auth_mode']}")
    print("Client certificate settings: " + ", ".join(f"{key}={int(value)}" for key, value in data["certificate_required"].items()))
    print(f"Group exists: {'yes' if data['group_exists'] else 'no'} ({AUTH_GROUP})")
    print(f"Authorized non-root users: {', '.join(data['authorized_users']) if data['authorized_users'] else 'none'}")
    print(f"Client CA exists: {'yes' if data['client_ca_exists'] else 'no'}")
    print(f"Active client certificates: {data['active_client_cert_count']}")
    print(f"Active Replay API client certificates: {data.get('active_replay_client_cert_count', 0)}")
    print(f"Active TAK Map service certificates: {data.get('active_tak_map_client_cert_count', 0)}")
    print(f"Recovery acknowledged: {'yes' if data['recovery_acknowledged'] else 'no'}")
    print(f"Auth prerequisites complete: {'yes' if data.get('auth_prerequisites_complete') else 'no'}")
    print(f"nginx installed: {'yes' if data.get('nginx_installed') else 'no'}")
    print(f"Secure frontend ready: {'yes' if data.get('secure_frontend_ready') else 'no'} (port {data.get('secure_frontend_port')})")
    sans = data.get("webgui_server_cert_sans") or {}
    if data.get("webgui_server_cert_exists"):
        print(f"Server cert IP SANs: {', '.join(sans.get('ips') or []) or 'none'}")
        print(f"Server cert DNS SANs: {', '.join(sans.get('dns') or []) or 'none'}")
        print(f"Server cert covers current IPs: {'yes' if data.get('webgui_server_cert_covers_current_ips') else 'no'}")
    print(f"Setup complete: {'yes' if data['setup_complete'] else 'no'}")
    return 0


def cmd_create_group(args: argparse.Namespace) -> int:
    ensure_auth_group()
    print(f"Group ready: {AUTH_GROUP}")
    return 0


def cmd_create_client(args: argparse.Namespace) -> int:
    info = create_client_cert(args.name, p12_password=args.p12_password or "")
    print("Client certificate created.")
    print(f"Name: {info['name']}")
    print(f"P12 bundle: {info['p12']}")
    print(f"Certificate: {info['crt']}")
    print(f"Private key: {info['key']}")
    if info.get("fingerprint_sha256"):
        print(f"SHA256 fingerprint: {info['fingerprint_sha256']}")
    print("\nImport the .p12 bundle into the browser/device that will access the TAK Gateway Web GUI.")
    print("Do not make this file available from the normal login screen.")
    return 0


def cmd_create_replay_client(args: argparse.Namespace) -> int:
    password = args.p12_password
    if password is None:
        password = getpass.getpass("Create a password for the Replay certificate bundle: ")
        confirm = getpass.getpass("Confirm Replay certificate bundle password: ")
        if not password:
            raise ValueError("Replay certificate bundle password cannot be empty.")
        if password != confirm:
            raise ValueError("Replay certificate bundle passwords do not match.")
    info = create_replay_client_cert(args.name, p12_password=password, gateway_url=args.gateway_url or "https://<server-ip>:9443")
    print("Replay API client certificate created.")
    print(f"Name: {info['name']}")
    print("Scope: replay-read")
    print(f"P12 bundle: {info['p12']}")
    print(f"Connection JSON: {info['connection_json']}")
    print(f"Certificate: {info['crt']}")
    print(f"Private key: {info['key']}")
    if info.get("fingerprint_sha1"):
        print(f"SHA1 fingerprint: {info['fingerprint_sha1']}")
    if info.get("fingerprint_sha256"):
        print(f"SHA256 fingerprint: {info['fingerprint_sha256']}")
    print("\nImport the .p12 bundle into the browser/device that will connect TAK Map to the TAK Gateway Replay API.")
    print("This certificate is account-less and read-only for Replay and Gateway Data APIs. It does not grant Web GUI admin access.")
    return 0


def cmd_list_replay_clients(args: argparse.Namespace) -> int:
    items = list_replay_client_certs()
    if not items:
        print("No Replay API client certificates found.")
        return 0
    for item in items:
        state = "revoked" if item.get("revoked") else "active"
        print(f"{item.get('name')}\t{state}\treplay-read\t{item.get('p12','')}\t{item.get('fingerprint_sha1','')}")
    return 0


def cmd_revoke_replay_client(args: argparse.Namespace) -> int:
    revoke_replay_client_cert(args.name)
    print(f"Replay API client certificate marked revoked and export removed if present: {safe_name(args.name)}")
    print("Restart/reload nginx after revocation if the client still has an active TLS session.")
    return 0



def cmd_create_controller_client(args: argparse.Namespace) -> int:
    password = args.p12_password
    if password is None:
        password = getpass.getpass("Create a password for the Controller certificate bundle: ")
        confirm = getpass.getpass("Confirm Controller certificate bundle password: ")
        if not password: raise ValueError("Controller certificate bundle password cannot be empty.")
        if password != confirm: raise ValueError("Controller certificate bundle passwords do not match.")
    info = create_controller_client_cert(args.name, password, args.gateway_url or "https://<server-ip>:9443")
    print("Controller API client certificate created.")
    print(f"Name: {info['name']}\nScope: replay-control\nP12 bundle: {info['p12']}\nConnection JSON: {info['connection_json']}")
    print("This certificate grants Replay API read access and Controller API recording/playback control; it does not grant Web GUI admin access.")
    return 0


def cmd_list_controller_clients(args: argparse.Namespace) -> int:
    items = list_controller_client_certs()
    if not items: print("No Controller API client certificates found."); return 0
    for item in items:
        print(f"{item.get('name')}\t{'revoked' if item.get('revoked') else 'active'}\treplay-control\t{item.get('p12','')}\t{item.get('fingerprint_sha1','')}")
    return 0


def cmd_revoke_controller_client(args: argparse.Namespace) -> int:
    revoke_controller_client_cert(args.name)
    print(f"Controller API client certificate marked revoked: {safe_name(args.name)}")
    return 0

def cmd_list(args: argparse.Namespace) -> int:
    items = list_client_certs()
    if not items:
        print("No client certificates found.")
        return 0
    for item in items:
        state = "revoked" if item.get("revoked") else "active"
        print(f"{item.get('name')}\t{state}\t{item.get('p12','')}\t{item.get('fingerprint_sha256','')}")
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    revoke_client_cert(args.name)
    print(f"Client certificate marked revoked and export removed if present: {safe_name(args.name)}")
    print("Restart/reload the Web GUI TLS/reverse-proxy layer after revocation enforcement is enabled.")
    return 0


def cmd_ack(args: argparse.Namespace) -> int:
    acknowledge_recovery()
    print("Emergency recovery instructions acknowledged.")
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    reset_webgui_auth()
    print("Web GUI auth setup state reset. The setup dialog will reappear until completed.")
    return 0


def cmd_configure_nginx(args: argparse.Namespace) -> int:
    info = configure_nginx(port=int(getattr(args, "port", SECURE_FRONTEND_PORT) or SECURE_FRONTEND_PORT), restart=not getattr(args, "no_restart", False))
    print("Secure Web GUI nginx frontend configured.")
    print(f"Listen port: {info.get('port')}")
    print(f"Config: {info.get('config')}")
    print(f"Backend: {info.get('backend')}")
    print(f"Open: https://<server-ip>:{info.get('port')}/setup")
    return 0


def cmd_regenerate_server_cert(args: argparse.Namespace) -> int:
    ips = list(getattr(args, "ip", []) or [])
    dns = list(getattr(args, "dns", []) or [])
    info = ensure_server_cert(extra_ips=ips, extra_dns=dns, force=True)
    print("Web GUI server HTTPS certificate regenerated.")
    print("Existing browser/client .p12 certificates were not changed.")
    print(f"Certificate: {info.get('cert')}")
    print(f"Private key: {info.get('key')}")
    print(f"IP SANs: {', '.join(info.get('ips') or [])}")
    print(f"DNS SANs: {', '.join(info.get('dns') or [])}")
    if not getattr(args, "no_reload", False):
        proc = run(["systemctl", "reload", "nginx"])
        if proc.returncode != 0:
            proc = run(["systemctl", "restart", "nginx"])
        if proc.returncode != 0:
            print("WARNING: Could not reload/restart nginx. Run: sudo systemctl restart nginx", file=sys.stderr)
        else:
            print("nginx reloaded/restarted.")
    print(f"Open: https://<server-ip>:{SECURE_FRONTEND_PORT}/setup")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tak-gateway-auth", description="TAK Gateway Web GUI authentication helper")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status", help="show Web GUI auth setup status")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=print_status)
    s = sub.add_parser("create-group", help=f"create/verify {AUTH_GROUP}")
    s.set_defaults(func=cmd_create_group)
    s = sub.add_parser("create-server-cert", help="create/verify setup-web HTTPS server certificate")
    s.set_defaults(func=lambda args: (print(json.dumps(ensure_server_cert(), indent=2, sort_keys=True)) or 0))
    s = sub.add_parser("regenerate-server-cert", help="regenerate nginx/Web GUI HTTPS server cert with IP/DNS SANs")
    s.add_argument("--ip", action="append", default=[], help="additional IP SAN to include, e.g. --ip 192.0.2.101")
    s.add_argument("--dns", action="append", default=[], help="additional DNS SAN to include, e.g. --dns tak-gateway.local")
    s.add_argument("--no-reload", action="store_true", help="do not reload/restart nginx after regenerating the cert")
    s.set_defaults(func=cmd_regenerate_server_cert)
    s = sub.add_parser("create-client-cert", help="create a browser/client .p12 certificate")
    s.add_argument("name", help="device/user friendly certificate name, e.g. admin-laptop")
    s.add_argument("--p12-password", default="", help="optional import password for the .p12 bundle")
    s.set_defaults(func=cmd_create_client)
    s = sub.add_parser("create-replay-client-cert", help="create an account-less read-only Replay API .p12 certificate")
    s.add_argument("name", help="device/app friendly certificate name, e.g. tak-map-mobile-server")
    s.add_argument("--p12-password", default=None, help="password for the Replay certificate .p12 bundle; prompts securely when omitted")
    s.add_argument("--gateway-url", default="https://<server-ip>:9443", help="Gateway URL to write into the connection JSON")
    s.set_defaults(func=cmd_create_replay_client)
    s = sub.add_parser("create-controller-client-cert", help="create an account-less Replay Controller API .p12 certificate")
    s.add_argument("name", help="device/app friendly certificate name, e.g. atak-controller")
    s.add_argument("--p12-password", default=None, help="password for the Controller certificate .p12 bundle; prompts securely when omitted")
    s.add_argument("--gateway-url", default="https://<server-ip>:9443", help="Gateway URL to write into the connection JSON")
    s.set_defaults(func=cmd_create_controller_client)
    s = sub.add_parser("list-controller-clients", help="list Controller API client certificates")
    s.set_defaults(func=cmd_list_controller_clients)
    s = sub.add_parser("revoke-controller-client", help="revoke a Controller API client certificate")
    s.add_argument("name")
    s.set_defaults(func=cmd_revoke_controller_client)
    s = sub.add_parser("list-replay-clients", help="list Replay API client certificates")
    s.set_defaults(func=cmd_list_replay_clients)
    s = sub.add_parser("revoke-replay-client", help="mark a Replay API client cert revoked and remove the exported .p12")
    s.add_argument("name")
    s.set_defaults(func=cmd_revoke_replay_client)
    s = sub.add_parser("list-client-certs", help="list generated client certificates")
    s.set_defaults(func=cmd_list)
    s = sub.add_parser("revoke-client-cert", help="mark a client cert revoked and remove the exported .p12")
    s.add_argument("name")
    s.set_defaults(func=cmd_revoke)
    s = sub.add_parser("ack-recovery", help="acknowledge emergency recovery instructions")
    s.set_defaults(func=cmd_ack)
    s = sub.add_parser("reset-webgui-auth", help="reset setup-complete state so the auth setup dialog reappears")
    s.set_defaults(func=cmd_reset)
    s = sub.add_parser("configure-nginx", help="configure nginx HTTPS client-certificate frontend on port 9443")
    s.add_argument("--port", type=int, default=SECURE_FRONTEND_PORT)
    s.add_argument("--no-restart", action="store_true", help="write/test config but do not restart nginx")
    s.set_defaults(func=cmd_configure_nginx)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
