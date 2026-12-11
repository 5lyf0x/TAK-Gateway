#!/usr/bin/env python3
"""Headless TAK Gateway setup web UI.

Runs on the Linux server and is opened from another computer/phone browser.
It writes the same /etc/tak-gateway config files used by the CLI setup path.
"""
from __future__ import annotations

import base64
import datetime as dt
import email
import html
import hashlib
import io
import zipfile
import ipaddress
import json
import mimetypes
import re
import os
import secrets
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import threading
import traceback
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http import cookies
from pathlib import Path
from urllib.parse import parse_qs, urlparse, unquote
from urllib import request as urllib_request

from tak_gateway_basemaps import (
    DEFAULT_BASEMAPS, PACKAGE_DIR, STATUS_FILE as BASEMAP_STATUS_FILE,
    add_custom_xml, add_custom_xml_url, all_basemap_rows, build_package,
    blank_png, composite_tile, overlay_tile, consume_tile_meta, esri_base_tile, smoke_esri_composite_tile, delete_custom_entry, public_base_url, push_package_to_direct_feed,
    record_basemap_status, xml_for_id, ZOOM_MIN as BASEMAP_ZOOM_MIN, ZOOM_MAX as BASEMAP_ZOOM_MAX,
    RADAR_OPACITY, SATELLITE_OPACITY, RADAR_CACHE_TTL_SECONDS, DYNAMIC_OVERLAY_TTL_SECONDS, ESRI_CACHE_TTL_SECONDS, TILE_TIMEOUT_SECONDS,
    UPSTREAM_DOWNLOAD_WORKERS, RENDER_WORKERS, PREFETCH_WORKERS, PREFETCH_QUEUE_LIMIT,
)

from tak_gateway_runtime_common import (
    read_adsb_watchlist, write_adsb_watchlist, normalize_adsb_watchlist_entry,
    read_ais_watchlist, write_ais_watchlist, normalize_ais_watchlist_entry,
)

from tak_gateway_priority_chain import (
    SOURCE_IDS as PRIORITY_SOURCE_IDS,
    SOURCE_LABELS as PRIORITY_SOURCE_LABELS,
    history_dates as priority_history_dates,
    priority_status as priority_chain_status,
    read_history as read_priority_history,
    read_priority_config,
    valid_coordinate as priority_valid_coordinate,
    write_priority_config,
)

from tak_gateway_replay import (
    REPLAY_SOURCE_KEYS,
    merged_env as replay_merged_env, parse_env as replay_parse_env, write_env as replay_write_env,
    status_summary as replay_status_summary, start_replay_window, stop_playback,
    pause_playback as replay_pause_playback, resume_playback as replay_resume_playback, back_playback as replay_back_playback,
    seek_playback as replay_seek_playback,
    clear_storage as replay_clear_storage, delete_replay_period as replay_delete_period, delete_replay_periods as replay_delete_periods,
    parse_time_input as replay_parse_time_input,
    replay_api_periods, replay_controller_recordings, invalidate_controller_recordings_cache, replay_api_manifest, replay_api_chunk_bytes, replay_api_events, replay_api_search, replay_api_state,
    ensure_replay_period_index, replay_period_index_status, replay_maintenance_status, start_replay_period_index_rebuild,
    default_recording_name, normalize_recording_name, set_recording_enabled, recording_session_status, update_active_recording_name, rename_replay_period, merge_replay_periods,
    replay_daily_periods, rename_replay_daily_period, delete_replay_daily_periods,
)

from tak_gateway_auth import (
    AUTH_GROUP, CA_CERT as AUTH_CA_CERT, ensure_server_cert as auth_ensure_server_cert,
    acknowledge_recovery as auth_acknowledge_recovery,
    configure_nginx as auth_configure_nginx, SECURE_FRONTEND_PORT as AUTH_SECURE_FRONTEND_PORT,
    create_client_cert as auth_create_client_cert,
    status as auth_status, user_in_auth_group as auth_user_in_group,
    list_client_certs as auth_list_client_certs,
    replay_client_authorized as auth_replay_client_authorized,
    list_replay_client_certs as auth_list_replay_client_certs,
    controller_client_authorized as auth_controller_client_authorized,
    tak_map_client_authorized as auth_tak_map_client_authorized,
    list_tak_map_client_certs as auth_list_tak_map_client_certs,
    security_policy as auth_security_policy, save_security_policy as auth_save_security_policy,
    create_tak_rig_client_cert as auth_create_tak_rig_client_cert,
    tak_rig_client_authorized as auth_tak_rig_client_authorized,
    list_managed_client_certs as auth_list_managed_client_certs,
    revoke_managed_client_cert as auth_revoke_managed_client_cert,
)

from tak_gateway_source_extensions import (
    analyze_payload as source_extension_analyze_payload,
    delete_definition as source_extension_delete,
    delete_draft as source_extension_delete_draft,
    delete_edit_session as source_extension_delete_edit_session,
    dry_run as source_extension_dry_run,
    fetch_payload as source_extension_fetch_payload,
    get_definition as source_extension_get_definition,
    get_draft as source_extension_get_draft,
    get_edit_session as source_extension_get_edit_session,
    get_status as source_extension_get_status,
    icon_registry as source_extension_icon_registry,
    import_package as source_extension_import_package,
    list_definitions as source_extension_list_definitions,
    list_drafts as source_extension_list_drafts,
    package_bytes as source_extension_package_bytes,
    package_definition_bytes as source_extension_package_definition_bytes,
    request_manual_run as source_extension_request_manual_run,
    save_definition as source_extension_save_definition,
    save_draft as source_extension_save_draft,
    save_edit_session as source_extension_save_edit_session,
    set_enabled as source_extension_set_enabled,
)
from source_extension_builder_card import source_extension_builder_card_html
from tak_gateway_backup import BackupError, create as gateway_backup_create, verify as gateway_backup_verify, restore_files as gateway_backup_restore_files
from tak_gateway_backup import DEFAULT_STORE as GATEWAY_BACKUP_DIR, ensure_compatible as gateway_backup_ensure_compatible


ETC_DIR = Path("/etc/tak-gateway")
CERT_DIR = ETC_DIR / "certs"
STATE_DIR = Path("/var/lib/tak-gateway")
RUN_DIR = Path("/run/tak-gateway")
TOKEN_FILE = RUN_DIR / "setup-web.token"
LEGACY_TOKEN_FILE = STATE_DIR / "setup-web.token"
OTS_STATUS_FILE = STATE_DIR / "ots-connection-status.json"
DOCS_DIR = Path(os.environ.get("TAK_GATEWAY_DOCS_DIR", "/opt/tak-gateway/docs"))
PACKAGE_DOCS_DIR = Path(__file__).resolve().parents[1] / "docs"
CORE_ENV = ETC_DIR / "tak-gateway.env"
DIRECT_ENV = ETC_DIR / "direct-feed.env"
ADSB_ENV = ETC_DIR / "adsb.env"
MESH_ENV = ETC_DIR / "meshtastic.env"
EXTERNAL_ENV = ETC_DIR / "external-sources.env"
EXTERNAL_STATUS_FILE = STATE_DIR / "external-sources-status.json"
EXTERNAL_SNAPSHOT_FILE = STATE_DIR / "external-sources-snapshot-v1.json"
UI_STATE_FILE = STATE_DIR / "setup-web-ui-state.json"
SETUP_NOTICE_FILE = STATE_DIR / "setup-web-notice.json"
REPLAY_UI_NOTICE_FILE = STATE_DIR / "replay-ui-notice.json"
NWS_REBUILD_REQUEST_FILE = STATE_DIR / "nws-raster-rebuild-request.json"

HOST = os.environ.get("TAK_GATEWAY_SETUP_BIND", "0.0.0.0")
PORT = int(os.environ.get("TAK_GATEWAY_SETUP_PORT", "8090"))
SETUP_FRONTEND = os.environ.get("TAK_GATEWAY_SETUP_FRONTEND", "nginx").strip().lower()
AUTH_SESSIONS = {}
WEB_SESSION_TIMEOUT_SECONDS = 60 * 60
# Client-certificate-free portal access must not allow unlimited PAM guessing.
LOGIN_FAILURE_WINDOW_SECONDS = 5 * 60
LOGIN_MAX_FAILURES = 10
LOGIN_FAILURES: dict[str, list[float]] = {}
LOGIN_FAILURES_LOCK = threading.RLock()


def login_attempt_limited(client_ip: str) -> bool:
    now = time.time()
    with LOGIN_FAILURES_LOCK:
        recent = [t for t in LOGIN_FAILURES.get(client_ip, []) if now - t < LOGIN_FAILURE_WINDOW_SECONDS]
        if recent:
            LOGIN_FAILURES[client_ip] = recent
        else:
            LOGIN_FAILURES.pop(client_ip, None)
        return len(recent) >= LOGIN_MAX_FAILURES


def record_login_result(client_ip: str, ok: bool) -> None:
    with LOGIN_FAILURES_LOCK:
        if ok:
            LOGIN_FAILURES.pop(client_ip, None)
        else:
            LOGIN_FAILURES.setdefault(client_ip, []).append(time.time())

REPLAY_WORKER_LOCK = threading.RLock()
GATEWAY_BACKUP_LOCK = threading.Lock()
GATEWAY_WEB_RESTORE_MAX_UPLOAD = 64 * 1024 * 1024
GATEWAY_BACKUP_WORKER_SERVICES = (
    "tak-direct-feed.service", "tak-input-gateway.service", "tak-replay-recorder.service",
    "tak-fallback-manager.service", "tak-external-sources.service",
    "tak-source-extensions.service", "tak-gateway-meshtastic-geochat.service",
)

# Certificate-free receiving is restricted to private, on-link or overlay-VPN
# networks. Do not use ipaddress.is_private: it includes non-routable ranges
# that are not necessarily trusted LANs. Public clients retain mTLS access.
GATEWAY_DATA_READ_PATHS = frozenset({
    "/api/external-sources/v1/health",
    "/api/external-sources/v1/capabilities",
    "/api/external-sources/v1/snapshot",
})
GATEWAY_DATA_TRUSTED_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in (
    "127.0.0.0/8", "::1/128",
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "169.254.0.0/16", "fe80::/10", "fc00::/7",
    "100.64.0.0/10",  # Tailscale/overlay VPN addresses
))
GATEWAY_DATA_ACCESS_ENV = ETC_DIR / "gateway-data-access.env"


def gateway_data_lan_read_enabled() -> bool:
    raw = parse_env(GATEWAY_DATA_ACCESS_ENV).get("TAKGW_GATEWAY_DATA_LAN_READ_ENABLE", "true")
    return str(raw).strip().lower() in ("true", "1", "on", "yes")


def gateway_data_trusted_address(raw: str) -> bool:
    try:
        address = ipaddress.ip_address(str(raw or "").strip())
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return any(address in cidr for cidr in GATEWAY_DATA_TRUSTED_NETWORKS)
    except ValueError:
        return False


def _validate_public_basemaps(gateway_url: str) -> Dict[str, Any]:
    """Validate the no-client-certificate catalog/XML path after activation."""
    base = str(gateway_url or "").strip().rstrip("/")
    if not base.startswith("https://"):
        raise RuntimeError("Public basemap validation requires an HTTPS Gateway URL.")
    context = ssl.create_default_context(cafile=str(AUTH_CA_CERT))
    request = urllib_request.Request(base + "/basemaps/catalog", headers={"Accept": "application/json", "User-Agent": "TAK-Gateway-Enrollment-Validator/i194"})
    with urllib_request.urlopen(request, context=context, timeout=20) as response:
        catalog = json.loads(response.read(2_000_000).decode("utf-8", errors="replace"))
    rows = catalog.get("basemaps") if isinstance(catalog, dict) else None
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("Public basemap catalog returned no basemaps.")
    xml_url = next((str(row.get("xml_url") or "") for row in rows if isinstance(row, dict) and row.get("xml_url")), "")
    if not xml_url:
        raise RuntimeError("Public basemap catalog did not include an XML URL.")
    request = urllib_request.Request(xml_url, headers={"Accept": "application/xml,text/xml", "User-Agent": "TAK-Gateway-Enrollment-Validator/i194"})
    with urllib_request.urlopen(request, context=context, timeout=20) as response:
        body = response.read(1_000_000)
    if b"<customMapSource" not in body:
        raise RuntimeError("Public basemap XML validation returned unexpected content.")
    return {"catalog_count": len(rows), "xml_url": xml_url}


def schedule_delayed_nginx_reload(delay_seconds: float = 2.0, gateway_url: str = "") -> None:
    """Gracefully activate enrollment changes after the browser reply, then validate."""
    def runner() -> None:
        time.sleep(max(0.5, float(delay_seconds)))
        proc = subprocess.run(["systemctl", "reload", "nginx"], text=True, capture_output=True)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "unknown error").strip()
            sys.stderr.write("TAK Map enrollment nginx graceful reload failed: " + detail + "\n")
            try:
                write_setup_notice("TAK Map Enrollment installed, but nginx could not be reloaded: " + detail, "error", "replay")
            except Exception:
                pass
            return
        try:
            # Give nginx workers a brief moment to accept new connections after
            # the graceful configuration handoff.
            time.sleep(0.5)
            status = _validate_public_basemaps(gateway_url)
            write_setup_notice(
                f"TAK Map Enrollment completed. Protected APIs and direct HTTPS basemap access validated ({status['catalog_count']} catalog entries).",
                "success", "replay",
            )
        except Exception as exc:
            sys.stderr.write("TAK Map enrollment post-reload basemap validation failed: " + str(exc) + "\n")
            try:
                write_setup_notice("TAK Map Enrollment installed, but direct HTTPS basemap validation failed after nginx reload: " + str(exc), "error", "replay")
            except Exception:
                pass
    threading.Thread(target=runner, name="takgw-nginx-delayed-reload", daemon=True).start()
REPLAY_WORKER_THREAD = None



def package_version() -> str:
    try:
        return (Path(__file__).resolve().parents[1] / "VERSION").read_text(errors="replace").strip() or "unknown"
    except Exception:
        return "unknown"


def package_iteration() -> str:
    try:
        return (Path(__file__).resolve().parents[1] / "ITERATION").read_text(errors="replace").strip() or "unknown"
    except Exception:
        return "unknown"


def ensure_dirs() -> None:
    for path in (ETC_DIR, CERT_DIR, STATE_DIR, RUN_DIR):
        path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(CERT_DIR, 0o700)
        os.chmod(RUN_DIR, 0o700)
    except Exception:
        pass


def shell_quote_env(value: str) -> str:
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'


def parse_env(path: Path):
    data = {}
    if not path.exists():
        return data
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
            v = v[1:-1]
        data[k.strip()] = v
    return data


def write_env(path: Path, values, header: str) -> None:
    ensure_dirs()
    lines = [f"# {header}", "# Generated by TAK Gateway setup web UI", ""]
    for key in sorted(values):
        lines.append(f"{key}={shell_quote_env(values[key])}")
    path.write_text("\n".join(lines) + "\n")
    try:
        os.chmod(path, 0o640)
    except Exception:
        pass


def write_new_token() -> str:
    """Generate a new short setup token for this setup-web process start."""
    ensure_dirs()
    token = f"{secrets.randbelow(10000):04d}"
    TOKEN_FILE.write_text(token + "\n")
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except Exception:
        pass
    # Remove the older persistent token file if present so there is only one active source.
    try:
        if LEGACY_TOKEN_FILE.exists():
            LEGACY_TOKEN_FILE.unlink()
    except Exception:
        pass
    return token


def get_token() -> str:
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text().strip()
    return ""


def ui_card_id(title: str) -> str:
    """Stable, simple card ID used for setup-web collapse state."""
    cleaned = []
    for ch in str(title or "").strip().lower():
        if ch.isalnum():
            cleaned.append(ch)
        else:
            cleaned.append("_")
    value = "".join(cleaned).strip("_")
    while "__" in value:
        value = value.replace("__", "_")
    return value or "card"


def load_ui_state() -> dict:
    try:
        if not UI_STATE_FILE.exists():
            return {"cards": {}}
        data = json.loads(UI_STATE_FILE.read_text(errors="replace") or "{}")
        if not isinstance(data, dict):
            return {"cards": {}}
        cards = data.get("cards")
        if not isinstance(cards, dict):
            data["cards"] = {}
        return data
    except Exception:
        return {"cards": {}}


def save_ui_card_state(card_id: str, collapsed: bool) -> dict:
    ensure_dirs()
    safe_id = "".join(ch for ch in str(card_id or "") if ch.isalnum() or ch in "_-.")[:96]
    if not safe_id:
        raise ValueError("Missing card ID.")
    state = load_ui_state()
    cards = state.setdefault("cards", {})
    cards[safe_id] = "collapsed" if collapsed else "expanded"
    state["updated_at"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    tmp = UI_STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    try:
        os.chmod(tmp, 0o640)
    except Exception:
        pass
    tmp.replace(UI_STATE_FILE)
    return state


def ui_card_open(card_id: str, default_open: bool = True) -> bool:
    state = load_ui_state()
    value = str(state.get("cards", {}).get(card_id, "")).strip().lower()
    if value == "collapsed":
        return False
    if value == "expanded":
        return True
    return bool(default_open)


class UploadedFile:
    def __init__(self, filename: str, content: bytes):
        self.filename = filename or ""
        self.content = content or b""


def parse_post_form(handler):
    """Parse urlencoded or multipart/form-data POST without external deps."""
    length = int(handler.headers.get("Content-Length", "0") or 0)
    body = handler.rfile.read(length)
    ctype = handler.headers.get("Content-Type", "")
    fields = {}
    files = {}
    if ctype.startswith("multipart/form-data"):
        msg_bytes = (f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n").encode("utf-8") + body
        msg = BytesParser(policy=email_policy).parsebytes(msg_bytes)
        for part in msg.iter_parts():
            disp = part.get_content_disposition()
            if disp != "form-data":
                continue
            name = part.get_param("name", header="content-disposition")
            filename = part.get_filename()
            payload = part.get_payload(decode=True) or b""
            if not name:
                continue
            if filename:
                files[name] = UploadedFile(filename, payload)
            else:
                charset = part.get_content_charset() or "utf-8"
                value = payload.decode(charset, errors="replace")
                if name in fields:
                    fields[name] = str(fields[name]) + "," + value
                else:
                    fields[name] = value
    else:
        parsed = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
        fields = {k: ",".join(v) if len(v) > 1 else (v[0] if v else "") for k, v in parsed.items()}
    return fields, files


def e(value: str) -> str:
    return html.escape(str(value or ""), quote=True)


def docs_dir() -> Path:
    if DOCS_DIR.exists():
        return DOCS_DIR
    if PACKAGE_DOCS_DIR.exists():
        return PACKAGE_DOCS_DIR
    return DOCS_DIR



def core_from_fields(fields) -> dict:
    # Visible TAK Server/OTS fields are intentionally hidden from the main setup
    # page. Preserve existing config when those fields are not posted, while
    # still allowing OTS assistant/test forms to pass explicit values.
    prev = parse_env(CORE_ENV)
    return {
        "TAK_SERVER_HOST": fields.get("TAK_SERVER_HOST", prev.get("TAK_SERVER_HOST", "")).strip(),
        "TAK_SERVER_PORT": fields.get("TAK_SERVER_PORT", prev.get("TAK_SERVER_PORT", "")).strip(),
        "TAK_SERVER_PROTOCOL": fields.get("TAK_SERVER_PROTOCOL", prev.get("TAK_SERVER_PROTOCOL", "tls")).strip().lower(),
        "TAK_CA_CERT": fields.get("TAK_CA_CERT", prev.get("TAK_CA_CERT", "")).strip(),
        "TAK_CLIENT_CERT": fields.get("TAK_CLIENT_CERT", prev.get("TAK_CLIENT_CERT", "")).strip(),
        "TAK_CLIENT_KEY": fields.get("TAK_CLIENT_KEY", prev.get("TAK_CLIENT_KEY", "")).strip(),
    }


def ots_signature(core: dict) -> str:
    keys = ["TAK_SERVER_HOST", "TAK_SERVER_PORT", "TAK_SERVER_PROTOCOL", "TAK_CA_CERT", "TAK_CLIENT_CERT", "TAK_CLIENT_KEY"]
    return "|".join(str(core.get(k, "") or "") for k in keys)


def load_ots_status() -> dict:
    try:
        if OTS_STATUS_FILE.exists():
            return json.loads(OTS_STATUS_FILE.read_text(errors="replace"))
    except Exception:
        pass
    return {}


def save_ots_status(status: dict) -> None:
    ensure_dirs()
    status = dict(status)
    status["checked_at"] = dt.datetime.now().isoformat(timespec="seconds")
    OTS_STATUS_FILE.write_text(json.dumps(status, indent=2, sort_keys=True) + "\n")
    try:
        os.chmod(OTS_STATUS_FILE, 0o640)
    except Exception:
        pass


def local_file_exists(path: str) -> bool:
    return bool(path and Path(path).expanduser().exists())


def cert_key_match_status(cert_path: str, key_path: str) -> tuple[bool, str]:
    if not cert_path or not key_path:
        return False, "client cert/key path missing"
    cert = Path(cert_path).expanduser()
    key = Path(key_path).expanduser()
    if not cert.exists():
        return False, f"client cert not found: {cert}"
    if not key.exists():
        return False, f"client key not found: {key}"
    rc1, out1, err1 = run_process(["bash", "-lc", f"openssl x509 -in {shlex.quote(str(cert))} -noout -pubkey | openssl pkey -pubin -outform DER | openssl sha256 | awk '{{print $2}}'"], timeout=30)
    rc2, out2, err2 = run_process(["bash", "-lc", f"openssl pkey -in {shlex.quote(str(key))} -pubout -outform DER | openssl sha256 | awk '{{print $2}}'"], timeout=30)
    if rc1 != 0 or rc2 != 0:
        return False, "could not verify cert/key match"
    if out1.strip() and out1.strip() == out2.strip():
        return True, "client cert/key match"
    return False, "client cert and key do not match"


def evaluate_ots_configuration(core: dict) -> dict:
    host = (core.get("TAK_SERVER_HOST") or "").strip()
    port_text = (core.get("TAK_SERVER_PORT") or "").strip()
    proto = (core.get("TAK_SERVER_PROTOCOL") or "tls").strip().lower()
    problems = []
    if not host:
        problems.append("TAK Server / OTS host is missing")
    try:
        port = int(port_text)
        if port < 1 or port > 65535:
            problems.append("TAK CoT port must be between 1 and 65535")
    except Exception:
        port = 0
        problems.append("TAK CoT port is invalid")
    if proto not in ("tls", "tcp"):
        problems.append("Protocol must be TLS or TCP")
    if proto == "tls":
        ca = core.get("TAK_CA_CERT", "")
        cert = core.get("TAK_CLIENT_CERT", "")
        key = core.get("TAK_CLIENT_KEY", "")
        if not local_file_exists(ca):
            problems.append(f"CA cert not found: {ca or '(empty)'}")
        match_ok, match_msg = cert_key_match_status(cert, key)
        if not match_ok:
            problems.append(match_msg)
    return {"configured": not problems, "problems": problems, "host": host, "port": port, "protocol": proto}


def test_ots_connection(core: dict) -> dict:
    core = dict(core)
    evaluation = evaluate_ots_configuration(core)
    sig = ots_signature(core)
    if not evaluation["configured"]:
        return {"ok": False, "state": "failed", "signature": sig, "message": "; ".join(evaluation["problems"]), "details": evaluation}
    host = evaluation["host"]
    port = evaluation["port"]
    proto = evaluation["protocol"]
    try:
        raw = socket.create_connection((host, port), timeout=6)
    except Exception as exc:
        return {"ok": False, "state": "failed", "signature": sig, "message": f"socket cannot connect to {host}:{port}: {exc}", "details": evaluation}
    if proto == "tcp":
        try:
            raw.close()
        except Exception:
            pass
        return {"ok": True, "state": "complete", "signature": sig, "message": f"TCP connection succeeded to {host}:{port}", "details": evaluation}
    try:
        ca = core.get("TAK_CA_CERT", "")
        cert = core.get("TAK_CLIENT_CERT", "")
        key = core.get("TAK_CLIENT_KEY", "")
        ctx = ssl.create_default_context(cafile=ca)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_cert_chain(certfile=cert, keyfile=key)
        with ctx.wrap_socket(raw, server_hostname=host) as ssock:
            ssock.settimeout(6)
        return {"ok": True, "state": "complete", "signature": sig, "message": f"TLS/auth connection succeeded to {host}:{port}", "details": evaluation}
    except Exception as exc:
        try:
            raw.close()
        except Exception:
            pass
        return {"ok": False, "state": "failed", "signature": sig, "message": f"TLS/auth failed: {exc}", "details": evaluation}


def ots_status_for_core(core: dict) -> dict:
    evaluation = evaluate_ots_configuration(core)
    sig = ots_signature(core)
    if not evaluation["configured"]:
        return {"state": "not-configured", "label": "Not Configured", "message": "; ".join(evaluation["problems"]), "checked_at": ""}
    saved = load_ots_status()
    if saved.get("signature") != sig:
        return {"state": "untested", "label": "Configured, Not Tested", "message": "Configuration is present, but this exact TAK Server / OTS connection has not been tested yet.", "checked_at": ""}
    if saved.get("ok"):
        return {"state": "complete", "label": "Complete", "message": saved.get("message", "Connection test succeeded."), "checked_at": saved.get("checked_at", "")}
    return {"state": "failed", "label": "Failed", "message": saved.get("message", "Connection test failed."), "checked_at": saved.get("checked_at", "")}


def ots_status_html(core: dict) -> str:
    status = ots_status_for_core(core)
    state = status.get("state", "untested")
    label = status.get("label", "Configured, Not Tested")
    message = status.get("message", "")
    checked = status.get("checked_at", "")
    checked_html = f'<div class="status-meta">Last tested: {e(checked)}</div>' if checked else ''
    return f'''
<div class="status-card status-{e(state)}">
  <div class="status-row"><span class="status-pill status-{e(state)}">{e(label)}</span><span class="status-title">TAK Server / OTS Connection</span></div>
  <div class="status-message">{e(message)}</div>
  {checked_html}
  <button class="test-button" type="submit" formaction="/ots-test" formmethod="post">Test TAK Server / OTS Connection</button>
</div>
'''


def systemctl_ok(*args: str) -> bool:
    try:
        return subprocess.run(["systemctl", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode == 0
    except Exception:
        return False


def service_exists(name: str) -> bool:
    return systemctl_ok("cat", name)


def service_active(name: str) -> bool:
    return systemctl_ok("is-active", "--quiet", name)


def port_listening(port: str) -> bool:
    try:
        out = subprocess.check_output(["ss", "-lnt"], text=True, timeout=3, stderr=subprocess.DEVNULL)
        return any(f":{port}" in line for line in out.splitlines())
    except Exception:
        return False


def read_json_file(path: Path, default=None):
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(errors="replace"))
    except Exception:
        return default


def write_replay_ui_notice(message: str, level: str = "info") -> None:
    ensure_dirs()
    payload = {
        "message": str(message or "").strip(),
        "level": str(level or "info").strip().lower(),
        "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    tmp = REPLAY_UI_NOTICE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, sort_keys=True) + "\n")
    os.replace(tmp, REPLAY_UI_NOTICE_FILE)


def replay_status_for_ui() -> dict:
    status = replay_status_summary()
    status["periods"] = replay_daily_periods(periods=status.get("periods"))
    playback = status.get("playback_state") if isinstance(status.get("playback_state"), dict) else {}
    active = bool(status.get("playback_active") or playback.get("active"))
    if active:
        if playback.get("paused"):
            playback["phase"] = "paused"
            playback["phase_display"] = "Paused"
        elif playback.get("phase") not in ("preparing", "clearing", "buffering", "seek_pending", "error"):
            playback["phase"] = "playing"
            playback["phase_display"] = "Playing"
        status["playback_state"] = playback
    notice = read_json_file(REPLAY_UI_NOTICE_FILE, {}) or {}
    status["ui_notice"] = notice if isinstance(notice, dict) else {}
    return status


def restart_service_names(*services: str) -> None:
    for svc in services:
        if service_exists(svc):
            subprocess.run(["systemctl", "restart", svc], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def restart_runtime_services() -> None:
    restart_service_names(
        "tak-direct-feed.service",
        "tak-input-gateway.service",
        "tak-fallback-manager.service",
        "tak-external-sources.service",
        "tak-gateway-meshtastic-geochat.service",
    )


def package_example_env(filename: str) -> dict:
    try:
        return parse_env(Path(__file__).resolve().parents[1] / "examples" / filename)
    except Exception:
        return {}


def update_env_value(path: Path, name: str, value: str, header: str, example_filename: str = "") -> None:
    values = {}
    if example_filename:
        values.update(package_example_env(example_filename))
    values.update(parse_env(path))
    values[name] = value
    write_env(path, values, header)


def auto_apply_config_value(name: str, value: str) -> tuple[bool, str]:
    name = (name or "").strip()
    raw_value = (value or "").strip()
    bool_value_text = "true" if raw_value.lower() in ("1", "true", "yes", "on", "enabled") else "false"

    replay_toggle_names = {
        "TAKGW_REPLAY_RECORDING_ENABLE",
        "TAKGW_REPLAY_PLAYBACK_ENABLE",
        "TAKGW_REPLAY_RECORD_EUD_PLI",
        "TAKGW_REPLAY_RECORD_ADSB",
        "TAKGW_REPLAY_RECORD_AIS",
        "TAKGW_REPLAY_RECORD_USGS",
        "TAKGW_REPLAY_RECORD_NWS",
        "TAKGW_REPLAY_RECORD_NIFC",
        "TAKGW_REPLAY_RECORD_FIRMS",
        "TAKGW_REPLAY_RECORD_NHC",
    }
    if name == "TAKGW_REPLAY_RECORDING_NAME":
        values = {}
        values.update(package_example_env("replay.env.example"))
        values.update(replay_merged_env())
        if bool_value(values.get("TAKGW_REPLAY_RECORDING_ENABLE", "false")):
            update_active_recording_name(raw_value)
        else:
            values[name] = normalize_recording_name(raw_value)
            replay_write_env(values)
        return True, "Recording name saved."

    if name in replay_toggle_names:
        values = {}
        values.update(package_example_env("replay.env.example"))
        values.update(replay_merged_env())
        if name == "TAKGW_REPLAY_RECORDING_ENABLE":
            # Recording enable/disable is read dynamically by the Direct Feed
            # recorder. Do not restart tak-direct-feed here; restarting it drops
            # connected ATAK clients unnecessarily.
            set_recording_enabled(bool_value_text == "true", values.get("TAKGW_REPLAY_RECORDING_NAME", ""))
        else:
            values[name] = bool_value_text
            replay_write_env(values)
            # Source-selection changes are configuration changes and still use
            # the existing reload behavior.
            restart_service_names("tak-direct-feed.service")
        return True, f"{name} auto-applied."

    if name == "DIRECT_FEED_ENABLE":
        update_env_value(DIRECT_ENV, name, bool_value_text, "Direct EUD feed configuration", "direct-feed.env.example")
        restart_service_names("tak-direct-feed.service", "tak-input-gateway.service", "tak-fallback-manager.service")
        return True, f"{name} auto-applied."

    if name == "ADSB_ENABLE":
        update_env_value(ADSB_ENV, name, bool_value_text, "ADS-B source configuration", "adsb.env.example")
        restart_service_names("tak-input-gateway.service", "tak-fallback-manager.service")
        return True, f"{name} auto-applied."

    external_bool_toggles = {
        "EXTERNAL_SOURCES_ENABLE",
        "EXTSRC_USGS_EARTHQUAKES_ENABLE",
        "EXTSRC_NWS_ALERTS_ENABLE",
        "EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE",
        "EXTSRC_NASA_FIRMS_ENABLE",
        "EXTSRC_AIS_VESSELS_ENABLE",
        "EXTSRC_NHC_ENABLE",
        "EXTSRC_NHC_TEST_MODE",
        "EXTSRC_NHC_BASIN_ATLANTIC",
        "EXTSRC_NHC_BASIN_EASTERN_PACIFIC",
        "EXTSRC_NHC_BASIN_CENTRAL_PACIFIC",
        "EXTSRC_NHC_PRODUCT_CENTER",
        "EXTSRC_NHC_PRODUCT_TRACK",
        "EXTSRC_NHC_PRODUCT_CONE",
        "EXTSRC_NHC_PRODUCT_WIND_RADII",
    }
    if name in external_bool_toggles:
        update_env_value(EXTERNAL_ENV, name, bool_value_text, "External Sources configuration", "external-sources.env.example")
        restart_service_names("tak-external-sources.service")
        return True, f"{name} auto-applied."

    if name == "EXTSRC_NWS_ALERTS_RASTER_CELL_METERS":
        normalized = normalize_nws_raster_cell_size_gui(raw_value)
        update_env_value(EXTERNAL_ENV, name, normalized, "External Sources configuration", "external-sources.env.example")
        write_nws_rebuild_request(
            reason="raster-cell-size-change",
            raster_cell_meters=normalized,
        )
        return True, f"NWS raster cell size set to {normalized} m; NWS-only rebuild requested."

    if name == "EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE":
        normalized = normalize_nws_polygon_extent_mode_gui(raw_value)
        update_env_value(EXTERNAL_ENV, name, normalized, "External Sources configuration", "external-sources.env.example")
        write_nws_rebuild_request(
            reason="polygon-extent-change",
            polygon_extent_mode=normalized,
        )
        label = "Clip to Range" if normalized == "clip-range" else "Full Original Shape"
        return True, f"NWS polygon extent set to {label}; NWS-only rebuild requested."

    if name == "EXTSRC_AIS_VESSELS_FILTER":
        normalized = normalize_ais_filter_storage_gui(raw_value)
        update_env_value(EXTERNAL_ENV, name, normalized, "External Sources configuration", "external-sources.env.example")
        restart_service_names("tak-external-sources.service")
        return True, f"{name} auto-applied."

    if name in ("MESHTASTIC_ENABLE", "MESHCHAT_ENABLE"):
        update_env_value(MESH_ENV, name, bool_value_text, "Meshtastic configuration", "meshtastic.env.example")
        restart_service_names("tak-gateway-meshtastic-geochat.service")
        return True, f"{name} auto-applied."

    return False, f"{name or 'Unknown field'} is not an auto-apply toggle."


def direct_status_html(direct: dict) -> str:
    enabled = direct.get("DIRECT_FEED_ENABLE", "false").lower() == "true"
    port = direct.get("DIRECT_FEED_PORT", "4242")
    installed = service_exists("tak-direct-feed.service")
    running = service_active("tak-direct-feed.service")
    listening = port_listening(port)
    js = read_json_file(STATE_DIR / "direct-feed-status.json", {}) or {}
    clients = js.get("client_count", 0)
    pli_relay_enabled = direct.get("DIRECT_FEED_EUD_PLI_RELAY_ENABLE", "true").lower() == "true"
    pli_failover_enabled = direct.get("DIRECT_FEED_EUD_PLI_FAILOVER_ENABLE", "true").lower() == "true"
    pli_failover_mode = js.get("eud_pli_failover_mode", "Direct Feed Fallback")
    ots_observer_state = js.get("ots_observer_state", "unknown")
    ots_euds = js.get("ots_observer_eud_count", 0)
    pli_suppressed = js.get("eud_pli_ots_duplicate_suppressed_count", 0)
    pli_cached = js.get("eud_pli_cache_count", 0)
    pli_relayed = js.get("eud_pli_relay_count", 0)
    if enabled and installed and running and listening:
        state, label = "complete", "Complete"
        msg = f"Direct EUD Feed is running and listening on port {port}. Connected EUD clients: {clients}."
    elif not enabled:
        state, label = "not-configured", "Not Configured"
        msg = "Direct EUD Feed is disabled in config."
    elif not installed:
        state, label = "failed", "Service Missing"
        msg = "Direct EUD Feed is enabled, but tak-direct-feed.service is not installed."
    elif not running:
        state, label = "failed", "Service Stopped"
        msg = "Direct EUD Feed is enabled, but tak-direct-feed.service is not running."
    elif not listening:
        state, label = "untested", "Running, Not Listening"
        msg = f"Service is running, but port {port} is not listening yet. Check logs if this does not change after a few seconds."
    else:
        state, label = "untested", "Configured"
        msg = "Direct EUD Feed is configured."
    err = js.get("last_error")
    if err:
        msg += f" Last error: {err}"
    def runtime_badge(value: str, *, mode: bool = False) -> str:
        text = str(value or "")
        normalized = text.strip().lower()
        if mode:
            if normalized == "transition":
                css_class = "runtime-value-warn"
            elif normalized in ("disabled", "disconnected", "failed", "error"):
                css_class = "runtime-value-off"
            else:
                css_class = "runtime-value-mode"
        elif normalized in ("yes", "enabled", "connected"):
            css_class = "runtime-value-ok"
        elif normalized in ("connecting", "reconnecting", "transition", "unknown"):
            css_class = "runtime-value-warn"
        else:
            css_class = "runtime-value-off"
        return f'<span class="{css_class}">{e(text)}</span>'

    installed_badge = runtime_badge("Yes" if installed else "No")
    running_badge = runtime_badge("Yes" if running else "No")
    listening_badge = runtime_badge("Yes" if listening else "No")
    relay_badge = runtime_badge("Enabled" if pli_relay_enabled else "Disabled")
    failover_badge = runtime_badge(pli_failover_mode if pli_failover_enabled else "Disabled", mode=True)
    observer_badge = runtime_badge(ots_observer_state)

    return f'''
<div class="status-card status-{e(state)}">
  <div class="status-row"><span class="status-pill status-{e(state)}">{e(label)}</span><span class="status-title">Direct EUD Feed Runtime</span></div>
  <div class="status-message">{e(msg)}</div>
  <div class="runtime-groups">
    <section class="runtime-group">
      <div class="runtime-group-title">Service</div>
      <table class="runtime-table">
        <tbody>
          <tr><th scope="row">Installed</th><td>{installed_badge}</td></tr>
          <tr><th scope="row">Running</th><td>{running_badge}</td></tr>
          <tr><th scope="row">Listening</th><td>{listening_badge}</td></tr>
          <tr><th scope="row">Clients</th><td><span class="runtime-number">{e(str(clients))}</span></td></tr>
        </tbody>
      </table>
    </section>
    <section class="runtime-group">
      <div class="runtime-group-title">PLI Relay</div>
      <table class="runtime-table">
        <tbody>
          <tr><th scope="row">EUD PLI Relay</th><td>{relay_badge}</td></tr>
          <tr><th scope="row">PLI Failover</th><td>{failover_badge}</td></tr>
          <tr><th scope="row">Cached EUDs</th><td><span class="runtime-number">{e(str(pli_cached))}</span></td></tr>
          <tr><th scope="row">Direct Deliveries</th><td><span class="runtime-number">{e(str(pli_relayed))}</span></td></tr>
          <tr><th scope="row">OTS Duplicates Suppressed</th><td><span class="runtime-number">{e(str(pli_suppressed))}</span></td></tr>
        </tbody>
      </table>
    </section>
    <section class="runtime-group">
      <div class="runtime-group-title">OTS Observer</div>
      <table class="runtime-table">
        <tbody>
          <tr><th scope="row">Observer</th><td>{observer_badge}</td></tr>
          <tr><th scope="row">OTS EUDs</th><td><span class="runtime-number">{e(str(ots_euds))}</span></td></tr>
        </tbody>
      </table>
    </section>
  </div>
</div>
'''


def adsb_status_html() -> str:
    installed = service_exists("tak-input-gateway.service")
    running = service_active("tak-input-gateway.service")
    js = read_json_file(STATE_DIR / "adsb-status.json", {}) or {}
    current = js.get("state", "not-configured")
    if running and current == "running":
        pill, label = "complete", "Running"
    elif installed and running:
        pill, label = "untested", str(current or "Running")
    elif installed:
        pill, label = "failed", "Service Stopped"
    else:
        pill, label = "failed", "Service Missing"
    msg = js.get("message") or js.get("last_error") or f"Installed: {'Yes' if installed else 'No'}. Running: {'Yes' if running else 'No'}."
    provider = js.get("active_provider") or ""
    fallback = "Yes" if js.get("fallback_active") else "No"
    meta = (
        f"Profile: {js.get('profile','')} - Output: {js.get('output','')} - Provider: {provider or '—'} - "
        f"Fallback: {fallback} - Received: {js.get('aircraft_received','')} - "
        f"Filtered: {js.get('aircraft_filter_excluded','')} - Published: {js.get('aircraft_published','')}"
    )
    return f'''
<div class="status-card status-{e(pill)}">
  <div class="status-row"><span class="status-pill status-{e(pill)}">{e(label)}</span><span class="status-title">ADS-B Runtime</span></div>
  <div class="status-message">{e(msg)}</div>
  <div class="status-meta">{e(meta)}</div>
</div>
'''


def save_upload(field, dst_name: str, fallback: str = "") -> str:
    if not field or not getattr(field, "filename", ""):
        return fallback
    ensure_dirs()
    dst = CERT_DIR / dst_name
    with dst.open("wb") as f:
        f.write(field.content)
    try:
        os.chmod(dst, 0o600)
    except Exception:
        pass
    return str(dst)


WEBGUI_LOGO_DATA_URI = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAE0AAABgCAYAAABYO/9YAAA4FUlEQVR4nM29ebBl13Xe99vDme785vf69YBudGMkQciABmpg05ZFySqNKTYTJ448xZbjlJ2UXE6V41RAeCrbZcVO4iiWypZjOa6SBTmOJkuUFRogJZIYSGJsDN3oBnp683iHM+0hf+xzL0AVbVE0SOZUPTS6+3Xfc9ZZe+1vfd+3dsM3/pKPPfaYftfPz/z4j//4T/78//VzN//u3/k7z/3ZP/vnPwRIACEEFy9e1ID4htxpc30jP1z+wi/8gvjYxz5mm5+f+a9//Mf/mz/w8EN/YnFhYenmzZvsHRyxuLhib21sffGFF174R7/xG7/yL4BCCMGHPvQh/dRTT1nAf71v/OsetMcee0w++OCD7wpWcv7P/bk/+d8+cM+FH+v1u72dnR0O9g/tZDKRO3t7tNpdcebUKdK0xdu3br/+xhtX/v4nPvGrPwfk36jgfT2D9iWZdebMmfsuftcf/In3P3jPf3by5Hp3a3uHza0tc3R4qJI0EUkUc/POBnVtAO+Wl5f8qZOnVW0cG9vbL11/89rP/Pqv/8rPAhMh4KMfvaSeeOIJx9cheF/zoP3uzLpw4cLD3/nt33lp7cTqf7e8tNQqipy3375hnLNqbm5OlEVJnET0ez1efvV1tIrCXTqHsdatra7406fPqNGk4ObNm1fv3Ln5T375l3/5Z4Ht5vP0448//jXNvK9Z0H53sJaWls7/6I/+6H/R6/b+ytLiQnJ0dMTNW7eMVlolSSKyVkZdV0ghyIsJL710GWMNZ06fodPtkSYprVaGqWuGo6Hz4M+cvkvFcczW7v7W9evXf/JXf/n//mngGODSpV9QTzzxMQ+49/rZ3vOgPfbYY/Ly5cviiSeesAD333//Nz300EM/sbi49MPrJ9a6w+GQ0WhkxuOxinQkpJQAtDstNjc2+OLzz/PaG1ewxgDQ7Xa49557OX/hHhYXFnDWMh5PMNZSloWL48idveucllKR5/n1629f+5e/9slf+6nioLgJX5vgvWdBu3Tpkrp06RLTzHr44Ye//b577/2T83ODP76+vh5tbW6xtbNjO+2OTJJY7O0d0Om0abVbbGxu8MILz/PW2zeo6xqtNDqKcM5ibfhqZS3OnT3LBz7wARYWFtnb32N4PKTT6VAWhUfgTp06rVaWV3j7xtuHtzc3/+lnn3v2/9i9ffvK9P6eeOIBD4//RwfvPzZo4tKlS/IXf/EXrfehhDz66Ae//b777v6xxYX5H+/3uuxs77CxuWGNcVIqLQaDAWmaUNc1Ozs7vPraq7x94wbGWLTWSClJkoROt4tWitFoRJ7n1HWFtZY0SbnrzBkuXLjA0tIyVV1zeHiI1gpvrVNKuRMn1vXc3BybO7vj23c2//lnf+ez/+v+/uar8CUr4aveNL6qoD322GPyySeRn/rUXzPTYD388CPf88CDD/z5waD3g3P9vrp+/Zo/Pj62SmlVlZUQUjIY9Gm32+zu7vLSKy9zY5pZcYSUijiK6PV6ZFnG/Fwf5zxHx0OqqmIymTAajTCmxhhLmiScvesuzp27m35/gLUGY2q89wiBx3t78uQp3en2uH17o9w/GP785csv/4MrVy4/DwEof/SjH/2qdtzfR9AekxcvPimffPJJK4SYfkjruz78h/7LU+sn/vjC/OCD83MDbt+6zY2bt6xUSkkh8N6xtLiI1pqNrU2uXLnK2zdu4JxD69AIJElKp9NhdXWFNEnZ2Nzife+7l1u3NygmFa12i7IsGA6HHB8fM56MER6MMcRxxOlTp7n77rtZbD6nyHO8h4OjQz/o9ey5c3frujYcHB4Vd3a2fuvmjVv/+KXnP/9vgPqdJHhSPvXUU46voPb9h4ImL126JLa3t8XvChT3P/ToN917/tyPzg16l+YH/fusrdjb3XP7Bwc+jhNp6logBGVZMjc3x8HBHq+9/gZ37mzgvCfSGuc9rVaLwWDA/Pw8cRRhnQMEdV3Tn085Gk5QLiaOI8bjMXVVIQSzJTkaDgGPsWFpn1xf58L586wsr7J/eIhSin63y3A49KPx2J05c0b1uj2OR2N2dvdeFEr/b59/5ou/duPGaxvTZ/Peiw9/+MNqeXnZ//uy8EuC9thjj0lAfvzjH/+SIAGcveeeh+6+69z3r62e+IF2u/XtSgoxPD5gY2PTGmtFFEVyYW7AaDym0+liTc3B4SGXX32Vra1tPB6tNd5DFMfMz83R7/VI0pROu01V1xRlWIZSSPrzMcNxjvYtwOO9YzwZ0261SOKY0XjCcHjM0fExVVkiAGstUkpWV1Y4e/Yuzt51ljRN2dvbozaWoix9t9N2nU5HdDtdiVQUZXW0v3/46a3NO//6rbdu/7sbN964/uVi8vjjj5svFzTx7qhm2fzJb/7mR96ftZOPzC8s/IEk0t/V6bRFWeRsbW6ys7tj8YgkzSR4sjRlMOhTVxW7+/tcvXqVjc0tpJQoKXHeEUUxvV6POElYWVqi3++zsbVFXdcIIZFSYq2lqg2LS232D4+IZZs4jsnzCUpKQFCUOXjodjoUZYkxFfv7+5RFiRBgjMXjWV9b48L588zPL5AkCcPRCCkEtTE451wcJ35ubqC6vQFSSobDUT4cjZ7b2tz41NF4+IkvPPPMS8Dhl820xx57TD7++OPu+37gR77z5Im1SwJxf1EVH9RKdpSA8WjI8dERk3xiiqIS1jrZareEAOI4JopjhIC9nR3evH6dnZ1dpFJopXDOEaehZnU7XZSSOOfpdDrUdUVVG6SU1FVFHMcYZ0mzlMIfUOaWXjpPPinQOsI5h3OWdqtFr9ulKEvwHing8PiIg8NDRqMxpqpQSmKtwznH8tIS99xzgbXV1fDIQmCMpaornPN+Mp44IWAwN6cGgwFKKirrcPg7RV5dHszP/9LqQu//fPzxx8cAmoZ2odebv33zrV86e2pt/s7GBgcH++STiRtPJi6OYhHHkayqWmdZSq/fQwqBUpKyLHnr7be4s7HBaDQmjiKSJMFYQxTHtFot0jRDR5o0TSjLCq01+wf7SCGJ4hhjDLWxOF/S6bWJU8nJu04zOSo43rFASp5XeGdxztFutej3ulR7NWVZMhyNwEOv0yVNMqq6YjwaYV1JHMfsHxzwqU//Nv1ej1OnTnL+7rvRUUyn0+HoaCjKqlLWGpx3fmNjw5Vl4efm5lWapSfmB3MnDna3//Av/6uf/3kP4xByUIBdWV//e2dPnfpLo+GwHOeFlgIplRbtdmu2y6VJQpok1KZmf3+fnZ0d9vcPMMagowgpBc55kiRm0B8QxzFKa4yxOB82pVarRb/XZ29vj6IoSZIYDywszNNppwgFN2/epr/YoyoLpNG0Wm2EUORlyeHBIaau6fW6DAYD8knOeJJTVSXOWQaDAaPRiKIosNYynkyYjEdNiYC6rkjimNWVFU6un0RFMUpK4iRhkudUZYlzDmMMRVE4KaWZ6/dEXdk//dlnPvvPL168qAVA0uvdffbk+ksrS0vJ1ta2UEoJpTVKKbIso6pKyqLEWsPBwQF7+/vUdY2UitAGeRCCLGvRamV0Ox1WlpcZjkZopVBKM8lzjo6P0UrjvKPValPXNa1Wi9XlRTbu3GZzewdDKPgf/egP8errr3Pl1WtoGZFEmvX1dbrdHju7+1hr6PV6DSAWjMZj8kmOVJKqrBBC0O91GY3HjJtNoyhyhBAIBFVV4fG0Wy0WFhaYn5sny1pIpTDWEuCSZzKZuG6nLZVSd3Z2d++9dOnSRABi7eTJf3lq/cSl4+OhVVIq72laGMNoNGYymZDnE2pjEEIG9N1sGUopWu02aZISRRFaSYSUdLtdokhjjUUIgQfG4wllWYZdTqmwg3bbvPTKK1jrWVhcJE5iRpMRH/vYD/PUpz7N9uYhWZJS1RW7Ozsszs9x9uw5bt/ZxHmHUoo4jiiLEo/H1IZ2u81gMKDIJ+wfHKCUYjKZUFUVdV1TFDnGWPAe7wNkwXuSNKHX7dJqtUmSmDRtoaMI76yN40R5z+NPP/3Zj+tWr/e9c/3+R/O8sOPxRCVJglaSN6+9SV3VCCGQMuxsWuuwvwpBkiRETf1KkwQPOOeoaocxNdY5er0ekVI47xFCEMcxZRXSv9Pt0mlnvPDiS6StNnNzc1RVRVlUCA+tpEUcJU3v6RAIVtfWOdjf49q1Nzlz5i6uvX0TY2qSOEZKGe4nTZifnydLM7RSlFXF9s4uWiuiKKbVbpNVLaqypGy+tAggwhjDzu4esIt3nvX1dU6ePMXReCxrY32/1/2LD33woZ/Saysrfz2KIjEajkQUaUJBFKimDzTGAAKHJ1IRSmuyNCOOY7IsxVpLXpREkUZJhXWWwdwceLB1TTtL2dreparKJrAepRQLc31eePFFlpdXSdOU4+GQJEkoq4KVpUV6nS5KhnpodNhhiyLn1KmTbGxscv36NdZPrHP9xk2stXigFUV02m2KPGdrewvnPNYYtFJEOkJKSbfTYTQKNU5HETqKqOsaYwymrlFKhJXhPa12iziOECC8c248nsytL6/9z/rE+uo/PD44+ieAkkIiVfhKkxRnLd5Du9MObynLEFJgraOuK/KmXZmmudaaTqeNUposSxgNx9y8fQfvHEJI4jjc4MkTa2xtbZG1OiE7q5I4jjDWUlUV/X7oO50xCDzeeWpryNKUg8ND4jhmOBzinWEwGHB8fByyxTu8dzjvSZKU3Z2dBlgJyipsAEfHx82y1hjryLJQg23z2VVdk08mtNutWdKkWcZoOBTWWrwQ3yFPrJz4pFLKSCURUngEJHFMHMdIpZBSsbiwwL0XzrGyvMTq8hK+aXescyCaFYsAEWqctYa0gR2mtiEAPgQuTVKUkhwcHdPv9xFCNJQ2SCGw1nLyxCr5JCdOsib7SgSeySSnruqmb424s7lFr9NCIPDOYazDOU+73UYASuumC3EoKamqivFkQlGU2IZ26ve6nFxfY211mbNnTjVlKELraJYMeZ4TJ7E31jAajTb1aDTqj8cTKRBNgZZEUYAYUkqsC4zCW2/d5Nbt2yHjWhlxnIAArRTzgzmkkggEh0dHRFpz5eo1pJLoSOOa9qaqSvrdHgcHh2itZ1xZFIVlCNBKU7q9Lq2sRRwnpGnKZJLjlMK6UNukFCRJTF4UGGNQSqKUIp/kjEZD2q12+FxnUUrTbrVD7dKapcVF8iJne2eHOE64desOb755DWMtD9x7DzS1WQiQUmFt2MiUDCigAbcVUgqq2RtU1LXBN29eCjHDYd1ejyRJwuYgZLMnCGpTY0qLkgoB5HlBFEUh8EpiCUu4tgYpYTicIBANvS2ZTHK0VhjjSJKIleVlKlNTNV2C857aGJRSCCGo6nrW0tR1wGfeh2Xs8RRliTaWOIrRDXSKm65FR5rEJfT7fYqiJM3SkM1NULVSePx0+ZAkCcfHQ7xSKKUY5zl6ffGEuXFj0w9H42ZJWWpjQo/mPR6Bc6HZF0LibACpIhIIISmriqoKD+G9n3WwrVYL5yx1XZOmaciEPCfLssBKxEnIsNrgGvxS1SUnTqyFpVSUVGVFpDVKCpRqMKH3KCFIswxrLVpFtFstirIkyYKGUJQlTlmWlpdClgtJnITOoypLhBDMz82xu7vHcVEgZbhpKcNqm+KpOI5RShHFAbgXk4IsTdG7w0DyZVkWapUPNc350LdJKdjbP8A3f6mxYSfz3pMkEdaEJTbtKZ1zCCnI8wla65CVSjE36DPodpifn6PTCcvF1IbD42PSJAYRAOry0gLjyYSqqmfgOo7jQIHrsLtn3Q7LSwvkkwm9Xo/aWkbHQ2pj2Gl2RuccW1tbdNptWq2M4XBIlqYIEZLA1TXWO4QQdNod6rji5q3bzbOErKprQ1mWgSQoyiaQEdqYsTfGea0VhamaBwXvPAKPbHgxD7P0VTrC+9BqWGtxNhCKWStmMpnM3pS1ljTNGA1H3Ll9m7IsWVtboyxL9vb30VrT6/WQUjU7tWOu38MaQ6uVoZRkNB6ho4jjoyFKSbRSHA9HXH/rLYwx3H32DLduB55OKUW73UaraJblVVUjpUQQ2I+yqmaBMMaE7HIBstTGIaTEe7DO4myos85arLMkSUoUR05HPtZay7iuKydDnoaa5sOi9t4TxzHWOpRUdDrtsCzLgnwyCW2JDHAijWOKosA7N1uqWZqglSLLUkajMVIpVlaW8QSw65rNwAvIshbtToejo2NaDXZSUqGExDlDFCU454i0ZjCYa3iGPvHOPoPBAO89dV2jpkESlrzImeQT+t0uAO12C4Cd3d1QFD3UVYV1obuY9sih3DisDcFP4hhrrbXWteTKqVN7rVZ2ByGkx9uwc4hZjZIyLDvvHR5PWVWMJ+OQrkIglSaOk0DrWEu306HTDlgt0hH7BwfkZbPLacXx0TFxFGqFMQaEQEcRVVmztDCPc5aiyANsEAETDgZ9pAhkjNKBbiqKglaWMhqNsM6G5W7tTLRxzrKytMRi0x2UVWBDRqNw7+1Wi263S6uVQQNmbcOiBPYotH4ycIHeGOPjOFJaiZfkT/3UT209dP7Co51O+zNaaa2Ucs6FtBRS4LzHN7S5956iKGbtVWixBFprnHMkSUyWpkRxFIq8tYExLQrKsiKOYgCOh8cM+r2QYdPaKYLGWZYl7XaHX/m1X+f46JhOu421liRJkCKQlADOewb9Hptb20RRRFVXJEl4GbUxKB2oKCElrVaLqjaMxhN2dvew1hDHMUmc0G61MLUJS/VdyRKWpaOuK9/whmpu0PubTz316R+TFy5cOPvvvvjcd7/4wovf1eomv9RutyRCuGnBnKawaIqrVpo4idGRJo4ivIc8z8knOVVZsX9wwGRS0Ot2iRvY4ayjNjWTyYQkTbh9Z4P5QZ8o0njnSNN36KEsbfHvnvwUW1vb3LjxNgcHe7SyjCQJdTSJY4qyZHVlhaIoyItAUKZJ2jAqikGvR7fToaxKalPjvaPT7jA3CGB6PJ6wu7dHWeY4Z4njiKjRKGYB8w0gl9L3B13TaiV/9KmnPv0/nrv3wn8le72eUMr9hQ9894V/Y6J8I06Ui6LQwkoh8M43tFv4+ZQgn+6KqlHIESF4tTGzACml8N4hpQxLUiuUVMRxwhtX3+SeC+eZm5tjOByhtWJtdZXX3niDy6++Sr/fw3vPa6++hgB63R5FUVDkOasryyzMD3jrxk36vX4DRAOQDsRARF1VHB8PEUiGwyHGhjotGwJiCq7Lum6eQ80yTRCYWSGETdJYRlr/ulmd9B/60H3/Otbx98m1tbUajf6ub/vQR7Ks861WWIP0wnnXCAYeJWUTsCb7fMieSGuSJGZu0MM6x2gymQX04OiYg8MjlNIIKVFKMjcYUJQFSgqMtVy7dp1+r0ttLCdWV7lx4yZPPvkUWTv0gnGc4IXg+Reen4HlXq/H4tyAl196mXa7PRNs4jjGGktV1xwPh4wnE4yx7B/sMxqPG4iUIESoi/gAwg8Pj1BSzmrbbImG6Ik0ixkXo+TbHvzOH7rv/nt/ZDg5nGifedvuJAPnPEKzpFLN5DCfUUJTRF3VNXiIk4i6DkXde49tapb3NKhbUORF2OaFwE5xHYqDgwN63W4joghu3b7N8dERp0+dpChLfvPf/hbd/gAdaVSDBfv9AePRkNdff41Tp07TbmU89/kvkGQZaZI0m4OmrmvG4xHeBxTvCaRC4P8ijDGMTaCZlJAkaaCdkjT0wn66a05XU8gYUVYVIuahvcM9qtLa7iCN9CCOxZvWVnGUWGdd25U1Qopm13QzEcI7R7sV3qwngNjaWPCOqqpmgfENd2asnfVvAhFAsLPoKELgGY3GLCwscHh4xBtXriKkJG216LQ7FEWBaDYYW9UhcJMxt27fJs/DztrvheXb63Y5Ph4ybsB0YCVSFKEDmapcgXm2U10llBXvZy+nKMpAOoQEw+NDMPHk+cRIgUwyLevKokcjJ6QUxuGcd847i3eNihMyySDThChKKasqdARCNpxTwDFaRyGQ1gV1SEpkAzmcd1hjqGtLnMSMRyOqqsJ5j1aBSoKwa4Y3Hl5xWQaWFSCKIzqyS1VVJHHS9KCBZt/d3w+98cwHEjMejd+BDc6Fe1YqBNWawN7mRUNMiKZ3hdA0TtvBAHoR4BzaOxGeT3hkbGJnrW2Bj61zvqprMcVqzrlAD001yQaKSBm6fuc8WimEmDIDAoTEGNtkqm1artAoe++p6nrWXTjvZqqWFOGrqiqiOGJv/4CqromiKBCRJrQ3rVYLpVUo7HjyvECIwLAopQKl01BMs164wXuj8ThgTudnKymKdUNi+hn5GIqaQwohnLXUtelbbzLvKZF4nS1kRPvahw8DZzypSprgSGgCYIwhiSOc8zz00Ps5sbZKVZZkrRZxHONdIPZ8ADqNgjW1IIT7mOKtt99+m9/57OfodjqMJxPqsiKOIsaTCd/0TQ/zvgceoCwLlFIUec4nfuuT6CYLJ3kOhC6lLCvSNOWHf/D7ibVG6oijw0N+4zd/CwHESYIJwjCTSc73f9/3sry0wCQvqKqKNI74nc9+LkiPUs60Au/9LPOccyit0nySZ3EaV0pIqff29jDOCucs3rjwFiLZqDYBr9imcZdSMR4PscawsbGJqU0AtK0WSRQFYs85Ou02k0lOFEVEDQkoG4TtvSefTGaqelVWKB0AaauVcXJ9nc2NDcBTG8v8YMD991zglddeQyuFsS70htbiXOC69nZ3ESI8tDWOoshDJltLWVYYY/lPfuSHWJif48aNmzjnGE8mvPraa9y+fYfB3FxDLYVuQEo5Y6its2ithK2dIPXOWo+M41h4S2WNscZ4gWvkLU+Tyi40rkLMcNhkMglAN9LIhqk1zlGWFcCMHSiKfGbMq42hrk2occ4GJ2NVMnVCjscj3vfggzhjKMqSSV4Agu29PebmBqRJ2O26nQ6tLJupYXVdo3QU9AljUVKE3xOS0WiMUpIf+eEfQArBCy+8iLGW4+Exzz37HLdu3abT7TZi9bvorQZzmNpQVwZTG6JIoZQce++tPjwslbd2iPC5VlI44X3gxzyi4bGAmRQXRRGvvfY6URQFUk9rnA196dqJNS7cfT6IJHHM9vY2z1y/PiMrQ530FHkOQlCVJRB2rpXlZdZWV9nd26WqaqI4wTUbQruVce+F8zz7+S82fJxpLAohg8uiYDRuqKjmvkM71uL7vud7qOuK2xubJGnK8dExzz73HGVV0+/3Z4B7SncZY6irGjltE4XE1hahPKYyHVMbpZ0bC6xyUiiHD21qMKI4pJCz5emsRYhgZhlPJpjhaNYdSCFw1tLr9Zpi64ijmPF4wp2NTVQUNUEPRVkpRa/XC+Rl+EXuu/dehsMhAkGkNS88/wXO3HWO5aVFDg4OmRv0mZvrM8mL0KU0ncZUM5gSiEWeUxaBzPz2D34be/t7VFVFp9Pm8PCIzz39NAhJq91GNlmZZVnYpKoqaLrBSU5L6Rm35gzEWXSEFEanaVpKKdtFVXS850A0xWfq4JleonkTgsDKTvHYlD8vigKlNFJIhuNR0wkIsnabTrszS33fMMBT0Gud5a4zZ4jjiDt3btPt9hiNhmzc2UApzfraKuPRiG6nzX333svnnnmWOI7BCRoYGfTSsiKKIvKy4PTpU3zw276VO3c2sNbgPezvH/D888+jo5gkS2cFXzZlJ44i4jimKPIZ6+GcRwmN9Iq6qkmyKNEqlro4KJQUajKpDofj0VDqOvNJHENDQApEIBUbIOicm0FAKdWMGKzrsHlMnTzG1E2aB0VeNLgnaKMOU3tQoKSi3+uyt7dPFAU+7rXXXidrt9ne2eHatWssLCxQlEGC63W7HDe9qrUWIRVHx0EzraqKfq/PPefPc/PGTTxgjWF3b5fLl18la7eJ4wThp5RPWEVRFBxJoWFn9oKdc5i6pqoMlcmpapk446TcGe3I44Pxld/4lU9f0z7pAKKuDc4Fud4TWNkkSWZ1ZIrV/AxnqZl+GcBo3PBTbkabIwSRjoK+WJZEcVCTTp5cByGapl2zsbHB0fExaZYBcPXNNynLgv39fe5sbHL+3F3hAU2YrwhYMHQwVV1R1xUbm1uoSJPnOVVVceHu8zz44IO4ZllPg6K1ppVlxFGEEIJJPqGq67CqCNaMqjL0uwN//c07PPu5F15O0/RQx91ucmphsGBrkx4eHEXjydh32u3wAc1SEg0RORU3po5GY00TWGaKFXiGw+HMnAKEN1jXKK2DDCcldV3TbmWcOrnO5uYWUsJ4MmZldZVTp88Ep5E1SB3aIQBjHTqKWVqYZ3N7hzRJKMuiYWwrdLNpCTy7O7u0223iSHM0PObUyXXiJOb1N66QJkmwMWjV6B52JtVNWymariCISVYsd094l/mxhEQ+8r736UGn/z1bG9v37+/veyGkmHLns6UJaB3IvF6vR6T1bHlYYxsHToAoeV5Q1RXWGmjqnrOWqgqtizWBHS3LkrN33cXR0SGuacWCMOOxpqbMJ0gRqGjZcP9xpNnd3WNleYmoadIh9Kh5ngfF33kODw956cUXuXHjbYSU7B8csLG5ydxgwH333tNQ7VHDHtvGHFMT67hpBvxs01NSUhsrbt+67V1tPry8tPyw3Nzc3Hz+hRf2jDU+SdOGgmbGcjjnGvo4sLaTyWRmdpnaGKbfO+0rszRjPJ4wyQNboprlPWVBqqpmeXmJdrvF7t4+xlqyNCWOIuqqZDKZECcxVVVh6gopmG08QaXSnFhboaprtA6bUF0btA5dxcuXX0VEETdu3ebll1+h2+kSJwlbW9soIbn3/N1UZc1oNJ71md47amu+1JXswybTuDT9/sGBv3b16uv60UcfzV9/441JnhciUJWIKa1jGo3TGsu4DhQ3HtI0eWcn9O/SE1TgzSaTCVEczb5/ekVRaOBlLVheWmR//wDVuH2uXb/G7u7eLDgztbbpgbudDg888ACdjuJ4OKTVygLzCzOAHIhPSZKkIARxFLO1tYUQgtOnz+C95+DwkCzLOH/+HFfevEaeF0F38L6BVSKocT5sDFPyMui2hXBJdCA//vGPl1EUDUMF8zMm1jnXkEBBJZdSksTBkjBtbKdLbfqgURT8D85Zkjhu2A+oq5ra1JRlQZEXnDp5kiwN2Kg/GODx3NnYxHqQWuOlxIvmC5BKsX94yMHBAQhPVVdIqVhfWwticyOxRXFElgV+LLx46Pb7bG1v89prryKkJIojjKkZDUc89OCD9Pu9ZlPhHfamqYyi+a91jnySB+E4Sm4JgLPnzn2irs1HnHPWe6/a7Yy9vX2cC4AvSd+RzrTWM4d00ajVgpDeeB+Kqwou7Lwokeqd+jddxpEKbAYEw0xRlhgbbKeycXAHJX/KHRPwlnNkjd00UOmevKxoNZmvpKSqa8qqJmu1gYDwjbEU+SSIPpFuft0RRaFsDMf5zI4w7QrarYxet0sUJ4zHE6y1LkkSOej3/nMNEGl9vQpaZ0CvvKMwVRWNkOvfcTTm4UPaWathAkJwizJnNDGzICqtaWVhpw0PGWjyg9EoTNk1GoTSOlA+SjY9b1DpwyYSHD9KJRR5zsHRsAHaQYdNs5T9g6MgMfqwKpIknWkTzgVnQKvdochzJpMcmk3OTUJd7nQ7wS/cEAFSiGAEimOY3buX1hqnNVd1wFzy9emSm9aHwILWqKbQiyZ1TT2bQWjY2VAKtda0251Ar8CMpHTeI5wLN9oEPcuy0Ka9uxR4h/fyS6qwc+9mHCxRHJOkgbZy1oVaZB2dbmdG50yXpXMBYEdRhJLBn5Zm6bs4s1A3p8FtChla6dmPSumGyg9/IIrig/vvf/81DeCEeFEKgdZKWudmS0nrCChpZRllVc2Kpnee2gf1e+p7TeIYpSTj8aQxtPiZ7dTUIfvCbYYXkGUJpiEko0g3qn7wnYlmgGLqBbENM2sbzy+E7HQN5vMNqofw54SQDXgN9zXFb96DazIy6AeCNElntJe1Qe9I0zRADqUaD4f3WkdCK/n2z/3cz+1rgG6rdXkyGhfO+1QK4bXWQggRdsFIMWl6szRNgjrdzvjmRx8l0oEamvZwn3vmWUxjIKnKim/55kc4e/Ycv/2Zz3Dr1i263S5/8EPfhWqC4WzQHK9df4tnn/sCH/zgt3LyxAnyogjGlE6Hl19+hedffJGP/OHvpigKfvszn2UwGPDdf/DDPP/Ci7x57RpnTp/h0T/wMJ988inKssJ7x7d9yzezuLjI73zmMxwfD+n3+3zLo4/w+pUrvP7GFVqtFh/81m/h6PCQl155BefCyxNNpkaRDo6lwEw7QDp4VgjhNSCee+65zVNnzryG42Gk8IDIsiwIHARFyUhJmsRUUrCyvExRFDzz4osNb06YDmlak6qqWF5eZH5uwJU3Xuf82bNsbW1TFAWf+vSnG/b3fRweHHL79m2KsgroG3jjjTd4881rJE1xzxtl6/U33uB9DzyA1hEn1lYp8pyVpUXevnGD9ROr3Lx5s+lfI9ZWT5AmMW9evcrZM2d48ZXL3Llzh89+ruabPvABJuMJp06dZDQa8sxzzyGkptfrBnajKIi7HeIoDgA/ZLKQUhBF0e8ASC5eVEII325nvy2l9FIIV9f1DIimWTrrN4ejMbUJTpz9/X22t3fo9Lq876H384GHP9D4L4Jkdu6uu7h2/S2eee45vLesLi9hjGV3/4DtnR3KomyQ+hZFo2ZNJhMGgz6PfPOjvO997+e+++/Hi2CUuXNng9FoxNm7TrO0sMDVq1eRSnJibZVOp81bN26gtEJHmrvPneWNN67w0iuvkKUpSRyTpGEk8uXLl7n77nOUZcnTTz+LbALmGqI0yzI8gqzVCi8s6KBKCGGWFxc/CyAvToGniv5fAcJ7L5xz1FXVbNFxI26YhhKiqT2aJMs4OjrirWvXiZSCxuuxtDhPu9NmcXGJ7/j278AjOHVyHaUUnXaHdreL8x4pFWmrTZKkWBvY3t29fb74hS/wxS9+gZdffjnolA3NvbW9w8kTJ6jqiivXrnF0NOTsXXdxcHDI7u4+3sPK0hJxFLGyusqjjzyC83DyxBreQ5pl3Lh5k+FwyNtv36Ayhna7FdSxZjOK47ihiSImeYEQwjnnSOLopU996lNXATE9CIQzZ8489crly/t1Xc9LIX1eFCJugiVlcDwmLngpDo+OOLG2xrd9y7cAwd40nkwYTyY4ZzmxtsbOzi4bGxszzu3C+fNhMmVrJ1Dozs5+L6hDQUnq9bq0Wq2ZLLi9vc2Nm7eI44iNzQ3WT6xxcHhIkZdsbm6wuLjA7du3MdbSbrc4efIEt+/cYXd3J6hgWnPu3DkW5ufY2d0jy1qhJ5Yy7PYmOI2ECH7huX5E1mpRV4Gel1I4KaWMouTXvPc88sgjejq6qAB77ty5n6+N/ZiUwnqPXliY5/j4iKIoOTo6mg24GlPP5ommMv54PMF6RxwntLKUw8NDiqJCqtC/LszNhQG0OuiOWRIHV/e7dtg40gHiyCDnee8pygLrgrhblgXdTodJnuN8YDN63TZHx6Ng+YoikkSzt3dAXZsZ7FlaWgzikAj0UaQUVfP7rVYL531owZqR8aWlJY4OjymrGuesj6OIxcXuNz3zzPMvAMGufPHiRfHUU0/R6fSfGI2H/6kxRkAQitM0YKo4ihruvSKOE4oip6oN1dREJwT9Xg+EYHNrmyROZiYWrTWjxgCYxIGWOR6NUUqRpmnDwgiG4zG26XenZhulgk/DAzqKOTg6DhAnSbDWsL27HyymUYSxhuPd43CGR7uNswEkHx4dE0XBm+ucZ1hOglc3C8SlFAJT18wtLTVeu4SiLFFSWgdKa/nc009/8UURmmIrAaZL9N57z38C7+8IgbLWuePhiKQhFOMkYTLJ6TQ1QCpNt9NhbWWFVrsdOP/G57W8uBj8ZCq0KdY5kiSh2+0iVRi36fcHYQK5CdJUCO71uswvzNMfDMiyFmmWNb1vMKd02m2mk4FxFDM3GBBHcVCTPHS6XbrdzsznEbwdKe1WRl2HQp8mKZ12Rt3MaAXneLjXVqvFaDRCCEFtjQ82rPhfCCH8xYsXFXzpZLEGzLlz5/4GQvxVY6yp60qvrqxQlAV1XbO5udU4nmUjRNQzO0CgbESDdxStLGuGIdwM6FobnEimsdwHZT0YB9/NCisZVHsPjWd2yg77ma2KZkOCMNOeNn1lGPCIZz3nZDJpOhBLXhQz7OUaywUCJpOc5aUl0jRlaXGRre1tnHW+Ds7K4ZlT8/d88pNPb03biHf3LQ5gbm7uZ7zzuXNWpUniR6MR/V4fax1zgzCjXlU1zjq6nfaMxpGNtSBJQmaO84KiCNyYMYaqqqnrmjjStNuB4SgbfBZs74FFybKsMdcYtAoAEz+dqQq9qakNWiviJAkHCGStQEpWNUWeMxqNGY3GjYwXnOTvWBxCoOo6DL1ZY0nTlCzLmJubC9yhdRhrrVJKREr94ic/+fTWpUuXFA2D8CVBu3Tpkvr85z9/I0nifymlFMZaW9U1VWPUnXLqAHUzSAaN3SCOEUo1/V7cML5u1mdOGY6DgyOGozFZmsx2ral1oGzY3SSJ6XbajaSmybKQRVO/SBzHgbkoysbMpyjKKgzBKUVZlsRJgEplFdolrd4x7eEDO6saxW1hfj7UUSk5ODiYstBSS2k6nc7fB8QTTzwxC9S7g8YDDzzhAdHv9/+WFLIwxkjnnN/Z2aXTDezn4sJCc7SNCoOyDRNhrQ1DEWkzFKHDlIiONPPzc7Ol12plofBaG/wYRUldG9qtFlmWNo7KgvEkp9UKTHLe+HwDnxV0hrws0TpsJOPxZDaaVBZhBHsyyYNhx79jdqmqmnan09TVYMhJ03RWb8uypKxqjKmN905GkfxXzz333MtNnOyXDdrjj+Pgknz66aevxHH0j5VS0ntsVVYURUm/EUvC0H4Qej2QZmmYYAsjzLMbLMqKyTjn6OiYtOHkXONIjLRiMh7PHvZ4OEQ2FnqlFAhJUVTTFYHzjnAfBc5ZsjQB7xmNRjNqqiorWu2M2pjAhTX83/QFdtqtYO5rdumqqpifn8c6R5ZmHB8fo5TyVVXLNE3qU6fWHgfEY4899iUs+Jc7zEQAXLx4ceHW7duvTSb5XKgFtTxz5gwH+wdIKbh569a7aCRFHMXkjeYZlqJqTiwIc+Rhx2o19cTMJkO89yRxwqTIG30hncmHU+tqUVaz4OIDbR7odmZjOWEs0syCFLTVUPuCW13MnALh/w1zgzmyLGNxcZG9vb3gPykrG0eR6nayf/jKK6/+hXCw0xP23QH6kkxrLn/p0iX51FNP7fZ7vb/eamXSWuuU0ty5fYfFxQWMMaytrs7MedY6JnlO0ljhw1Rc2CCiKGLQ7wcMNRqRN2dnJM3cgXVuJjBPnUplHYbcrAlGmU4zexkGPQR5UTSscdhBk2amaxqg4CoKw2mBwxMNicps5r2Vteh0OrTbbaqyZDwe46x1AkSWJrvr66ceA2RzCsyXXF8uaDTfqH7wB3/wfxeILxhjtBDC6iji8PCI/mCAEIKlxcUwlWun5r3QUtW1Ic9L8qKcnVrQyjIEQfEeTwomRUEc6SbodsbYuoY8Dlb5sFSrZsBVKTkTdtIkDpPAMriWVKOYK60pygLZMC+j8YSyDENv1oTRpLKq6A/6eO/pdrrs7ITpldoYl2Wp7Ha7P/Gbv/mb+5cuXXrHfft7LM/ppQD78MMPf+Do6PjZqq5lHEWyKAtx6tSpZt684Pj4mIOjQ5I4weNJGyV+6q0wJrQrWRaQf9lkiLWeONKzUe6gcBcoJZslGnBbFIUx6vFkErLTBEund35GieNDm2WsIdIRtalJkoDqg+f3ndmAIs9ZW1tDKcWJE+vcunWrmSourZRKJXHy/1y//uaPNide2S8XmP9Q0ICLGp4y9977wF8qq/zvFUVp2u22ruua06fW2d8/QErJxtYWeTM3YL1HImaBmD5gbcIOCYSl1XyPtS5Q0Q1ECD62emYVKIoSrYOqX5TVzGpK0+xPB9oCvChnHYxsVHwdRc2LEpRFyerqClpHLC8vMTw+5vDoCOecc9bRarUOFhdPve/ZZ5/abgLwZU+4+rLL853rKXPx4kX9+uuXf7Ldbv9ynMS6LAsTRRG3bm+wtLSEMYYTq6uBUokjtAyO6Kqum6UZOHglJXkRBlqD4yq4xnWk6HaaYBZFYHOjiLxZ1oHyDp7ad5SvoFFGDZ2dZWmTdc1QRVMnoyieObyNMSwuLZBlGYPBINBQ+/sopbxz3qVpKlut7E88++xTm00y/XuPBPs9ggbNmWLyrjNn/oSAK8YYXZaFFQJu3LjJiRMnqOua9RMn3hmpbmW00tD4WmubJSpnLsVwFobBWkNVBlJz2vQbaxu/Wcim6Xyp81OVPShMIbPCQGxeFM1kcPBmuMZbJ0TQMuuqYn5+rjmVJsCdzc1N4uBSMmma6jRNHn/llVd+tTmx+csuy+n1eyzP2aUAe/78Aw+U1fgzdV31tNZeSilbWcby8jLb29vEUcT1GzdmcCJqfP3TrIpijUCitaSqTbB7KjnTFaZHVEgpGzYlWL4iHTUzp8GZnWVpmB52Hq2CQi+kQDcnzXjnm6Uf5jvnBv1wRluc0O20uXL1GnEcMRqNTJKmutNq/asrV6589Cs9aPj3zLTmshcvXtRXr16+3G51PqZ15Iui9M46PxyO2NjYZHFxkaKsOHvmDFEzd1SbMGodaoygKkP/WZQVcaRptdKZnqpkaO3Eu9+kD8ZpY+pZTxvFUcOy0uyo4Zgb00zZWetmNq9JXjDo9xn0B3gPrSzl2vW3GutEbpIk0XEUf+aDH/zgH/Peq6/0ZOavNNOaK2wM991334+NxuN/VlW1TeJYWudEmiTcdfYMN2/cJEkStnZ2GB4fE8cRIGaQYFa8G0U8TROKssY7F0aImnapNhbdHOdlnSXWejYwNp4UYX5BvjOrNbWmTi1SRVGwurxMFMd0u12SOOba9etEUUxVVUZKqbvdzmvzc3Pf+eyzz+41CfQVnUz6+wwa0FBI99xzz58eT/J/XBSlzbJUeO9lpDVnz97F9vY2tbHk+YS9vT2SJIbmAIFpsKbOwyxJqW1YqnGTRYJgewi9YTwbo1aNDhEOhhLvvIQGhgiCcG2MYXV5GdUcKSGE4K2330YpTV4UJtJaZ2lyZXFx8Q9//vOfv/H7CdhXGzSACKjPnD37p7xz/6QoSh9FkVdKySjSrK+d4Hg4ZJLnFEXB7u7uzJQSLJ/BclpVNUkcYRpMppvBNaUUuslM0wTTWjs7bcp5P8NsU/VdTdmNKGJlZZmyqlhfW8M5z1s3bhIH6GGklDpJkjc67db3XL58+QZNvf79PPxXWtN+91UD+u3r13+2lWV/NEmSuqoqKQS2rg3X3rpOp90mbQ57Orl+gumIz8zz1hgHpx3BNAvjZnDW+tAGtVppAK2RRja+uWaeHOffYTGKIhz/sLAwj/Oes2fPMhxNuP72jSlFVIeAxc/1up0PfbUBg68+06aXBsyDD37gw8fDg1/Mi3JBa2W00rrIc06ePEnWSrlzZ2OmYh0dHzV2hy91kAcjsyONY6IoZGE9HRQTgmo6Ltlwc1PnUDj31rC8vEykNVEcsTi/wMbWNqPRGAG+NsbGcay1VL+1sDB36YUXXjj8agP2XgRtFrgHHnjggbwof7GqqvtrUxutlPbOMzc3x2DQY3tnNyyhomBzayvIa01hny6vqYcjwIeA22pjSKKwmRhrwsBtM9ITjkpUrK6sgIBut0un1eHN69enwNgVRUmWpjJJ0382/91/6M98/md+pub3WcO+FkFjSp985CMfmb92/a1/Op6Mf8haayMdSWutiLTm1OmTjMdjjo+OkSr4YEejCXHctFuA0rIx0Vm88GipZjqDaqQ+KdXMJDjX75NkCVIpVpdWGI9z7ty5E+bRrbMer8KRZdlfufrGG3+7ed7/INr/Sq73JGjNpQArhODee+/9G6Px5K82xj0rpVRCwPLSEq12xtbWTjinzTn2Dg4ATxxFVLZuhvcFlTGoZpxxZulynrqqSdOExfkFqrqmP9djfrDArZt3GA6H4QzKIHrqLE224yj9U9euXfm15v7ek3/k4b0M2vTvE4B74IEHPno8HP1UVVVLQgijI62KvBCtVsbq6gp5PgmnxQg4Hg0ZDofBP6KCm0jqQDX5Zqa0ri3eOvq9PlkrnFe0tLiIQHL92tuNNUw76ywCIeMoenJ+fu5Pvfjii9dpSsh7+ZBfi0sD5pFHHjl9cHD000VZfF9d1yglramNQsDa2iqtVsrh0SFlXSIlHB4dU5kqeGO1CixvGewBvV6XdtaiNuGE0W67y87WHnt7+1OMZpTWWitFmqV//drVq4+JcCr0V13w/33X1ypo8K6bPXf+/H9f5PnH66rOPBgphaqNEa005eTpE9S2Yv9gP4wDacfx5JjDw2OUVMwNBmRxhqlDk76yssJkVHDzrTuErMLZcEysVFJeTbLsz1+/evXf8h7Vry93fS2DBu/gQHfhwpmHJxP3v9Sm/pBzLmSdNcrUhsXleU6cWmRcjBhNhqyc7LO8vozzjjdeuoEtPIN+H19L7tzcZjzOUVJjrTVSCt2c6PCPFhcW/koDJ97T5fi7r6910KZXeAghOLl+6i9bZx8zpm4bY4yOtDKuFjpWnD2/xslz8+wO79BdaONsTTkCVXa4dX2PzVt7hGZJOIEUSkkhhHi93Wr9xLVr1/5N81nv+XL83dfXK2gQss4D/sKFC/cfHx//pMP/EYHAYS3CKy8svUHGd3zvPdz9/kXKsuaZ37rBy8/cpC4tSupwQIOxWuuIOI7+YbfT+R9ef/31Ie/h7vh7XV/PoE0vDRgBnDh9+s8YY/6m92bJWmOlFlJoLyyGD//APdy5ecTLn71DlmXUhbE4obSOEFI8J6T+y1u3bz/Z/J1f8+x69/WNCBq8q9bdf//9Z8bF6B+UVfkjzjuEwgiJXjwjGR86jreNt8a5KIqUEqqUQv3tuf7c37p8+XLF1zG73n19o4I2vWYF++z5038sr8q/7b1bt875/lLE8LD01cjKKI7RQn4qiaK/+NZbt19o/uzXNbvefX2jgwbvyrrz51eXciP+mrHmz+rUyzK3eCu2Ix3/T1u3tn66OclgyuF/XbPr/6/X7J+rXD+z/kfO3L92bf3CyidOXzh9rvllwVdPZb2n1/8HUVVrkqWSV/0AAAAASUVORK5CYII="
ASSET_DIR = Path(__file__).resolve().parent / "assets"
LOGIN_BACKGROUND_PATH = ASSET_DIR / "login-background.png"
LOGIN_BACKGROUND_URL = "/assets/login-background.png"

CSS = """
:root { color-scheme: dark; }
body { margin:0; background:#090d0f; color:#d8e2e6; font-family:Arial, Helvetica, sans-serif; }
.wrap { max-width:1080px; margin:0 auto; padding:24px; }
.card { background:#11191d; border:1px solid #27363d; border-radius:12px; margin:14px 0; padding:16px; box-shadow:0 1px 12px rgba(0,0,0,.35); }
details.card.collapsible-card { padding:0; overflow:hidden; }
h1 { color:#f1f7f9; margin:0 0 4px; }
h2 { color:#9fd3e8; font-size:18px; margin:0 0 10px; }
.collapsible-card h2, .collapsible-card h3 { margin:0; }
.help { color:#9aaab0; font-size:13px; line-height:1.35; margin:4px 0 10px; }
.grid { display:grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap:12px; }
.nws-settings-grid { display:grid; grid-template-columns:repeat(4, minmax(0, 1fr)); gap:12px; align-items:start; }
.nws-polygon-extent-row { display:grid; grid-template-columns:minmax(240px, 1fr) minmax(0, 3fr); gap:12px; align-items:start; margin-top:12px; }
.nws-polygon-extent-row .nws-extent-note { margin:24px 0 0; }
@media (max-width:760px) {
  .nws-settings-grid { grid-template-columns:repeat(2, minmax(0, 1fr)); }
  .nws-polygon-extent-row { grid-template-columns:1fr 1fr; }
}
@media (max-width:520px) {
  .nws-settings-grid, .nws-polygon-extent-row { grid-template-columns:1fr; }
  .nws-polygon-extent-row .nws-extent-note { margin-top:0; }
}
label { display:block; font-size:12px; color:#b8c7cc; margin:8px 0 4px; }
input, select, textarea { width:100%; box-sizing:border-box; background:#0b1114; color:#e6f0f2; border:1px solid #32464e; border-radius:8px; padding:9px 10px; }
.enable-toggle { display:inline-flex; align-items:center; gap:12px; margin:0; color:#d8e2e6; }
.enable-toggle .toggle-input { position:absolute; opacity:0; pointer-events:none; width:1px; height:1px; }
.enable-status { display:inline-flex; align-items:center; justify-content:center; gap:7px; min-width:104px; height:36px; padding:0 10px; border-radius:999px; font-size:11px; font-weight:900; letter-spacing:.06em; text-transform:uppercase; color:#ffcf9c; background:rgba(255,157,30,.09); border:1px solid rgba(255,157,30,.27); }
.tgl-industrial { width:94px; height:36px; position:relative; display:inline-block; cursor:pointer; flex:0 0 auto; }
.tgl-industrial .rail { position:absolute; inset:0; border-radius:8px; background:repeating-linear-gradient(135deg, rgba(255,255,255,.045) 0 2px, transparent 2px 6px), linear-gradient(180deg,#1b2531,#0b0f15); border:1px solid rgba(255,255,255,.14); box-shadow:inset 0 2px 8px rgba(0,0,0,.8), 0 9px 18px rgba(0,0,0,.45); }
.tgl-industrial .rail::before, .tgl-industrial .rail::after { position:absolute; top:10px; font-size:9px; font-weight:900; letter-spacing:.08em; color:rgba(255,255,255,.36); z-index:1; }
.tgl-industrial .rail::before { content:"OFF"; left:8px; color:rgba(255,181,95,.72); }
.tgl-industrial .rail::after { content:"ON"; right:10px; color:rgba(130,255,174,.50); }
.tgl-industrial .block { position:absolute; top:4px; left:5px; width:42px; height:28px; border-radius:6px; background:linear-gradient(180deg,#596474,#222a36 54%,#111822); border:1px solid rgba(255,255,255,.20); box-shadow:0 5px 12px rgba(0,0,0,.65), inset 0 1px 0 rgba(255,255,255,.18); transition:transform .18s ease; z-index:2; }
.tgl-industrial .block::after { content:""; position:absolute; left:11px; right:11px; top:7px; bottom:7px; border-left:1px solid rgba(255,255,255,.22); border-right:1px solid rgba(255,255,255,.22); }
.toggle-word { color:inherit; font-size:11px; text-align:left; }
.toggle-word::before { content:"Disabled"; }
.toggle-dot { width:9px; height:9px; border-radius:50%; background:#ff9d1e; border:1px solid rgba(255,255,255,.35); box-shadow:0 0 10px rgba(255,157,30,.80), inset 0 0 4px rgba(255,255,255,.7); flex:0 0 auto; }
.enable-toggle .toggle-input:checked ~ .tgl-industrial .block { transform:translateX(42px); }
.enable-toggle .toggle-input:checked ~ .enable-status { color:#bbffd2; background:rgba(57,255,136,.08); border-color:rgba(57,255,136,.27); }
.enable-toggle .toggle-input:checked ~ .enable-status .toggle-word::before { content:"Enabled"; }
.enable-toggle .toggle-input:checked ~ .enable-status .toggle-dot { background:#39ff88; box-shadow:0 0 12px rgba(57,255,136,.95), inset 0 0 4px rgba(255,255,255,.8); }
textarea { min-height:420px; font-family:ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size:12px; white-space:pre; }
.adsb-watchlist-row { display:grid; grid-template-columns:minmax(0, 1fr) minmax(0, 1fr); gap:10px; align-items:start; }
.adsb-watchlist { min-height:150px; resize:vertical; width:100%; box-sizing:border-box; }
.adsb-watchlist-note { color:#9aaab0; font-size:12px; line-height:1.35; padding-top:22px; }
.adsb-provider-note { margin:8px 0 10px; padding:9px 10px; border:1px solid #2c4149; border-radius:9px; background:#0b1114; color:#aebdc3; font-size:12px; line-height:1.35; }
.adsb-filter-shell { margin-top:12px; padding-top:12px; border-top:1px solid #26383f; }
.adsb-filter-title { color:#f1f7f9; font-size:12px; font-weight:800; margin:0 0 8px; }
.adsb-altitude-grid { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:9px; margin-bottom:10px; }
.adsb-altitude-value { display:grid; grid-template-columns:minmax(0,1fr) 52px; gap:6px; align-items:center; }
.adsb-altitude-value input { min-width:0; }
.adsb-unit-button { min-height:38px; padding:6px 8px; border-radius:8px; }
.adsb-unit-button:disabled { opacity:.42; cursor:not-allowed; }
.adsb-type-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:7px; }
.adsb-type-card { position:relative; display:grid; grid-template-columns:46px minmax(0,1fr) 24px; gap:8px; align-items:center; min-height:42px; padding:7px 9px; border:1px solid #33464e; border-radius:9px; background:#0b1114; cursor:pointer; user-select:none; }
.adsb-type-card:hover { border-color:#58707a; }
.adsb-type-card input { position:absolute; opacity:0; pointer-events:none; }
.adsb-type-badge { display:grid; place-items:center; min-height:25px; border-radius:6px; border:1px solid #53656d; color:#e9f1f4; background:#1c292f; font-size:10px; font-weight:900; letter-spacing:.06em; }
.adsb-type-name { color:#dce6ea; font-size:12px; font-weight:800; }
.adsb-type-check { color:#48d985; font-size:16px; font-weight:900; text-align:center; }
.adsb-type-card.is-off { opacity:.48; }
.adsb-type-card.is-off .adsb-type-check { color:#617078; }
.adsb-filter-help { color:#8fa0a7; font-size:11px; line-height:1.35; margin:8px 0 0; }
.output-text { font-size:12px; min-height:320px; }
details.advanced { border:1px solid #27363d; border-radius:10px; padding:10px; margin-top:12px; background:#0b1114; }
details.advanced summary { cursor:pointer; color:#9fd3e8; font-weight:700; }
details.source-card { background:#11191d; border:1px solid #27363d; border-radius:12px; margin:14px 0; padding:0; box-shadow:0 1px 12px rgba(0,0,0,.35); overflow:hidden; }
.card-header { cursor:pointer; list-style:none; display:grid; grid-template-columns:auto 1fr; gap:14px; align-items:center; min-height:68px; padding:13px 15px; border-bottom:1px solid rgba(255,255,255,.08); background:linear-gradient(180deg, rgba(255,255,255,.055), rgba(0,0,0,.08)); }
.card-header::-webkit-details-marker { display:none; }
.collapsible-card:not([open]) .card-header { border-bottom-color:transparent; }
.chev { width:34px; height:34px; border-radius:10px; display:grid; place-items:center; color:#ffb487; background:rgba(0,0,0,.24); border:1px solid rgba(255,255,255,.12); box-shadow:inset 0 1px 0 rgba(255,255,255,.08); }
.chev::before { content:"▸"; font-size:20px; }
.collapsible-card[open] .chev::before { content:"▾"; }
.title-block { min-width:0; display:grid; gap:4px; }
.title-row { display:flex; align-items:center; justify-content:space-between; gap:14px; min-width:0; }
.title-row h2 { color:#9fd3e8; font-size:18px; letter-spacing:.02em; }
.title-row h3 { color:#f1f7f9; font-size:15px; letter-spacing:.02em; }
.source-title-row { align-items:flex-start; }
.source-title-with-status { display:flex; flex-wrap:wrap; align-items:center; gap:8px; min-width:0; }
.source-header-status { display:inline-flex; flex-wrap:wrap; align-items:center; gap:6px; min-width:0; }
.source-status-pill { display:inline-flex; align-items:center; border-radius:999px; padding:3px 8px; font-size:11px; font-weight:900; letter-spacing:.02em; white-space:nowrap; border:1px solid #56616a; background:#20272c; color:#c7d0d6; }
.source-status-pill.ok { border-color:#2d7a4f; background:#12351f; color:#99f2b1; }
.source-status-pill.no-results { border-color:#2d7a4f; background:#12351f; color:#99f2b1; }
.source-status-pill.warning { border-color:#8a6a2c; background:#3a2c12; color:#ffd27a; }
.source-status-pill.error { border-color:#8a3434; background:#3a1515; color:#ffb4b4; }
.source-status-pill.degraded { border-color:#8a6a2c; background:#3a2c12; color:#ffd27a; }
.source-status-meta { color:#8fa2aa; font-size:11px; font-weight:700; white-space:nowrap; }
.source-cycle-timing { color:#91a9b2; font-size:10px; font-weight:700; white-space:nowrap; }
.card-desc { color:#9aaab0; font-size:12px; line-height:1.35; padding-right:230px; }
.header-controls { display:inline-flex; align-items:center; justify-content:flex-end; gap:12px; flex:0 0 auto; }
.card-body { overflow:hidden; }
.body-inner { padding:16px; }
.source-section { border:1px solid #27363d; border-radius:10px; padding:0; margin:12px 0; background:#0b1114; overflow:hidden; }
.source-section .card-header { min-height:62px; padding:11px 13px; background:linear-gradient(180deg, rgba(255,255,255,.035), rgba(0,0,0,.10)); }
.source-section .body-inner { padding:12px; }
.source-section .help { margin-bottom:8px; }

.ais-filter-box { grid-column:1/-1; margin-top:12px; border:1px solid #27363d; background:linear-gradient(180deg, rgba(255,255,255,.025), rgba(0,0,0,.07)), #081014; border-radius:10px; padding:10px; box-shadow:inset 0 1px 4px rgba(0,0,0,.55); }
.ais-filter-head { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:8px; }
.ais-filter-title { color:#c9d4d8; font-size:12px; font-weight:900; letter-spacing:.01em; }
.ais-filter-actions { display:flex; gap:5px; flex-wrap:wrap; }
.ais-filter-actions button { padding:6px 8px; font-size:10px; border-radius:8px; }
.ais-category-grid { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:7px; }
.ais-category-card { border:1px solid #27363d; background:#0b1114; border-radius:9px; padding:8px; box-shadow:inset 0 1px 0 rgba(255,255,255,.035); }
.ais-category-head { display:flex; align-items:center; justify-content:space-between; gap:6px; margin-bottom:5px; }
.ais-category-head strong { color:#f1f7f9; font-size:11.5px; }
.ais-category-count { color:#9aaab0; font-size:10px; white-space:nowrap; }
.ais-category-items { display:flex; flex-wrap:wrap; gap:4px; }
.ais-chip { position:relative; display:inline-flex; align-items:center; min-height:20px; border-radius:999px; padding:3px 7px; font-size:9.5px; font-weight:850; cursor:pointer; user-select:none; transition:background .12s ease, border-color .12s ease, color .12s ease, opacity .12s ease; }
.ais-chip input { position:absolute; opacity:0; pointer-events:none; width:1px; height:1px; }
.ais-chip-label { display:inline-flex; align-items:center; }
.ais-chip-label::before { content:""; width:5px; height:5px; border-radius:999px; margin-right:5px; opacity:.9; }
.ais-chip:has(input:checked) { border:1px solid rgba(95,108,116,.52); background:linear-gradient(180deg, rgba(95,108,116,.20), rgba(24,31,35,.25)); color:#dbe3e7; }
.ais-chip:has(input:checked) .ais-chip-label::before { background:#87949a; box-shadow:0 0 5px rgba(135,148,154,.28); }
.ais-chip:not(:has(input:checked)) { border:1px solid #233137; background:#070c0f; color:#6f7e85; opacity:.78; }
.ais-chip:not(:has(input:checked)) .ais-chip-label::before { background:#344047; }
.ais-filter-summary { margin-top:8px; color:#8fa2aa; font-size:10.5px; line-height:1.35; }
@media (max-width:760px) { .ais-category-grid { grid-template-columns:1fr; } }
@media (max-width:760px) { .card-header { grid-template-columns:auto 1fr; gap:10px; } .title-row { align-items:flex-start; flex-wrap:wrap; } .source-title-row { gap:8px; } .source-title-with-status { width:100%; } .header-controls { justify-content:flex-start; width:100%; } .card-desc { padding-right:0; } .enable-toggle { flex-wrap:wrap; } }
.mini-grid { display:grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap:8px; }
.nhc-section-title { margin:0 0 10px; color:#f1f7f9; font-size:13px; font-weight:800; letter-spacing:.02em; }
.nhc-grid-2 { display:grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap:12px; margin-bottom:12px; }
.nhc-grid-3 { display:grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap:12px; margin-bottom:12px; }
.nhc-group { border:1px solid rgba(255,255,255,.08); background:rgba(255,255,255,.025); border-radius:10px; padding:12px; }
.source-column-stack { display:grid; gap:12px; align-content:start; }
.nhc-group-title { color:#f1f7f9; font-size:12px; font-weight:800; margin:0 0 8px; }
.ais-diagnostics { min-height:150px; }
.ais-diagnostic-message { font-weight:800; color:#f3c2c2; margin:2px 0 10px; line-height:1.35; }
.ais-diagnostic-message.ok { color:#9af0bf; }
.ais-diagnostic-grid { display:grid; grid-template-columns:1fr; gap:7px; font-size:12px; color:#b8c7ce; }
.ais-diagnostic-row { display:flex; justify-content:space-between; gap:12px; border-top:1px solid rgba(255,255,255,.06); padding-top:7px; }
.ais-diagnostic-row strong { color:#e7eff2; text-align:right; overflow-wrap:anywhere; }
.nhc-time-section { display:grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap:12px; margin-top:12px; }
.nhc-time-grid { display:grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap:8px; }
@media (max-width:760px) { .nhc-grid-2, .nhc-grid-3, .nhc-time-section { grid-template-columns:1fr; } .adsb-altitude-grid { grid-template-columns:1fr; } }
.inline-check { display:flex; align-items:center; gap:8px; margin-top:8px; }
.inline-check input { width:auto; }
input[type=file] { padding:7px; }
button { position:relative; background:linear-gradient(180deg, rgba(235,242,246,.20), rgba(79,90,98,.08)), linear-gradient(180deg, #8f9da6 0%, #54626a 100%); color:#eff5f8; border:1px solid #8f9da6; border-radius:10px; padding:10px 14px; cursor:pointer; font-weight:800; font-size:13px; letter-spacing:.015em; box-shadow:inset 0 1px 0 rgba(255,255,255,.18), inset 0 -1px 0 rgba(0,0,0,.20), 0 6px 12px rgba(0,0,0,.22); transition:background .12s ease, border-color .12s ease, color .12s ease, box-shadow .12s ease, transform .12s ease; backdrop-filter:blur(6px); }
button:hover { border-color:#c4d0d7; color:#ffffff; background:linear-gradient(180deg, rgba(245,250,252,.24), rgba(93,103,112,.12)), linear-gradient(180deg, #b9c4cb 0%, #66757e 100%); box-shadow:inset 0 1px 0 rgba(255,255,255,.24), 0 0 0 1px rgba(220,229,234,.12), 0 8px 14px rgba(0,0,0,.22); }
button:active { transform:translateY(1px); }
.button-link { display:inline-block; text-decoration:none; background:linear-gradient(180deg, rgba(235,242,246,.20), rgba(79,90,98,.08)), linear-gradient(180deg, #8f9da6 0%, #54626a 100%); color:#eff5f8; border:1px solid #8f9da6; border-radius:10px; padding:10px 14px; cursor:pointer; font-weight:800; font-size:13px; margin-top:8px; letter-spacing:.015em; box-shadow:inset 0 1px 0 rgba(255,255,255,.18), inset 0 -1px 0 rgba(0,0,0,.20), 0 6px 12px rgba(0,0,0,.22); transition:background .12s ease, border-color .12s ease, color .12s ease, box-shadow .12s ease, transform .12s ease; backdrop-filter:blur(6px); }
.button-link:hover { border-color:#c4d0d7; color:#ffffff; background:linear-gradient(180deg, rgba(245,250,252,.24), rgba(93,103,112,.12)), linear-gradient(180deg, #b9c4cb 0%, #66757e 100%); box-shadow:inset 0 1px 0 rgba(255,255,255,.24), 0 0 0 1px rgba(220,229,234,.12), 0 8px 14px rgba(0,0,0,.22); }
.button-link:active { transform:translateY(1px); }
.topbar { display:flex; justify-content:space-between; align-items:flex-start; gap:16px; margin-bottom:8px; }
.brandbar { display:flex; align-items:flex-start; gap:14px; min-width:0; }
.tg-logo { height:96px; width:auto; display:block; flex:0 0 auto; filter: drop-shadow(0 4px 14px rgba(0,0,0,.35)); }
.titleblock { min-width:0; padding-top:4px; }
.doc-actions { display:flex; flex-wrap:wrap; justify-content:flex-end; align-items:flex-start; gap:8px; margin-top:2px; }
.doc-button, .doc-menu > summary { display:inline-block; white-space:nowrap; text-decoration:none; color:#fff; border:1px solid #d35b5b; border-radius:10px; padding:9px 12px; font-weight:800; font-size:13px; background:linear-gradient(135deg,#7a1e1e 0%,#b91c1c 50%,#e85d5d 100%); box-shadow:0 2px 10px rgba(185,28,28,.28); cursor:pointer; list-style:none; }
.doc-button:hover, .doc-menu > summary:hover { filter:brightness(1.12); }
.logout-button { display:inline-flex; align-items:center; justify-content:center; gap:7px; min-height:34px; white-space:nowrap; text-decoration:none; color:#d8e0e5; border:1px solid #40515c; border-radius:9px; padding:6px 10px; font-weight:800; font-size:12px; letter-spacing:.02em; background:linear-gradient(180deg,#26343e 0%,#172128 100%); box-shadow:inset 0 1px rgba(255,255,255,.04),0 2px 10px rgba(0,0,0,.28); }
.logout-button:hover { color:#fff; border-color:#607783; background:linear-gradient(180deg,#344651 0%,#202e36 100%); box-shadow:inset 0 1px rgba(255,255,255,.06),0 0 0 1px rgba(143,157,166,.08),0 4px 14px rgba(0,0,0,.32); }
.logout-button:focus-visible { outline:2px solid #8fa0aa; outline-offset:2px; }
.logout-button svg { width:15px; height:15px; fill:none; stroke:currentColor; stroke-width:2; stroke-linecap:round; stroke-linejoin:round; flex:0 0 auto; }

.doc-menu { position:relative; display:inline-block; }
.doc-menu > summary::-webkit-details-marker { display:none; }
.doc-menu > summary::after { content:" ▾"; color:#ffd0d0; font-size:11px; }
.doc-menu[open] > summary { border-bottom-left-radius:6px; border-bottom-right-radius:6px; }
.doc-menu-list { position:absolute; right:0; top:calc(100% + 6px); z-index:40; min-width:292px; padding:8px; border:1px solid #32464e; border-radius:12px; background:linear-gradient(180deg,#11191d 0%,#0b1114 100%); box-shadow:0 18px 36px rgba(0,0,0,.55); }
.doc-menu-list a { display:block; text-decoration:none; color:#e6f0f2; border:1px solid rgba(255,255,255,.08); border-radius:10px; padding:10px 11px; margin:0 0 7px; background:rgba(255,255,255,.035); }
.doc-menu-list a:last-child { margin-bottom:0; }
.doc-menu-list a:hover { background:rgba(159,211,232,.10); border-color:rgba(159,211,232,.30); }
.doc-menu-title { display:block; font-weight:900; font-size:13px; color:#fff; }
.doc-menu-desc { display:block; margin-top:2px; font-size:11px; color:#9aaab0; line-height:1.25; }
@media (max-width:760px) { .topbar { flex-direction:column; } .brandbar { width:100%; } .tg-logo { height:72px; } .doc-actions { justify-content:flex-start; width:100%; } .doc-menu-list { left:0; right:auto; min-width:min(320px, calc(100vw - 40px)); } .logout-button { width:36px; min-width:36px; padding:6px; } .logout-button span { display:none; } }
.status-card { margin:10px 0 14px; border:1px solid #33464e; border-radius:12px; padding:12px; background:#0b1114; }
.status-row { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin-bottom:6px; }
.status-title { color:#d8e2e6; font-weight:800; font-size:13px; }
.status-message { color:#b8c7cc; font-size:12px; line-height:1.35; }
.status-meta { color:#8fa2aa; font-size:11px; margin-top:4px; }
.status-pill { display:inline-block; border-radius:999px; padding:4px 9px; font-size:11px; font-weight:900; letter-spacing:.02em; text-transform:uppercase; }
.status-not-configured { border-color:#56616a; }
.status-pill.status-not-configured { background:#20272c; color:#c7d0d6; border:1px solid #56616a; }
.status-untested { border-color:#8a6a2c; }
.status-pill.status-untested { background:#3a2c12; color:#ffd27a; border:1px solid #8a6a2c; }
.status-complete { border-color:#2d7a4f; }
.status-pill.status-complete { background:#12351f; color:#99f2b1; border:1px solid #2d7a4f; }
.status-failed { border-color:#8a3434; }
.status-pill.status-failed { background:#3a1515; color:#ffb4b4; border:1px solid #8a3434; }
.runtime-groups { display:grid; grid-template-columns:.86fr 1.35fr .86fr; gap:10px; margin-top:11px; }
.runtime-group { overflow:hidden; border:1px solid #27363d; border-radius:9px; background:#091014; min-width:0; }
.runtime-group-title { padding:8px 10px; color:#9fd3e8; font-size:11px; font-weight:900; letter-spacing:.045em; text-transform:uppercase; background:linear-gradient(180deg, rgba(255,255,255,.035), rgba(0,0,0,.08)); border-bottom:1px solid #27363d; }
.runtime-table { width:100%; border-collapse:collapse; table-layout:fixed; }
.runtime-table th, .runtime-table td { padding:7px 10px; border-bottom:1px solid rgba(255,255,255,.055); font-size:11px; line-height:1.2; }
.runtime-table tr:last-child th, .runtime-table tr:last-child td { border-bottom:none; }
.runtime-table th { width:64%; color:#8fa2aa; text-align:left; font-weight:700; }
.runtime-table td { color:#d8e2e6; text-align:right; font-weight:800; white-space:nowrap; }
.runtime-value-ok, .runtime-value-mode, .runtime-value-warn, .runtime-value-off { display:inline-flex; align-items:center; justify-content:center; min-height:20px; padding:2px 7px; border-radius:999px; font-size:10px; font-weight:900; }
.runtime-value-ok { border:1px solid #2d7a4f; background:#12351f; color:#99f2b1; }
.runtime-value-mode { border:1px solid #36515a; background:#0c1519; color:#bdeaff; }
.runtime-value-warn { border:1px solid #8a6a2c; background:#3a2c12; color:#ffd27a; }
.runtime-value-off { border:1px solid #56616a; background:#20272c; color:#c7d0d6; }
.runtime-number { font-variant-numeric:tabular-nums; color:#e6f0f2; }
@media (max-width:840px) { .runtime-groups { grid-template-columns:1fr; } }
.test-button { margin-top:10px; font-size:12px; padding:8px 11px; }
.setup-note { border:1px solid #3b2c2c; background:linear-gradient(180deg,#151719 0%,#101417 100%); border-left:4px solid #b91c1c; border-radius:10px; padding:10px 12px; margin:10px 0 12px; color:#c9d4d8; font-size:13px; line-height:1.38; }
.small { font-size:12px; color:#8fa2aa; }
.assistant-box { border:1px solid #3a7f94; background:#0b1519; border-radius:10px; padding:14px; margin-top:12px; }
.cert-button { margin-top:8px; }
.badge { display:inline-block; border:1px solid #36515a; border-radius:999px; padding:4px 8px; font-size:12px; color:#bdeaff; background:#0c1519; margin-right:6px; }
.warn { color:#ffcd73; }
.ok { color:#99f2b1; }
.danger { color:#ff9a9a; }
.basemap-table { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:10px 12px; margin:10px 0 12px; }
.basemap-cell { border:1px solid #27363d; border-radius:9px; padding:10px; background:#0b1114; min-width:0; }
.basemap-row { display:flex; align-items:flex-start; justify-content:space-between; gap:10px; }
.basemap-check { display:flex; align-items:flex-start; gap:8px; margin:0; color:#d8e2e6; font-size:13px; min-width:0; }
.basemap-check input[type=checkbox] { width:auto; margin:2px 0 0; flex:0 0 auto; }
.basemap-check-copy { min-width:0; }
.basemap-check-title { display:block; color:#e4edf1; font-weight:800; line-height:1.25; }
.basemap-check-help { display:block; margin-top:3px; color:#8fa2aa; font-size:11px; line-height:1.3; }
@media (max-width:760px) { .basemap-table { grid-template-columns:1fr; } }
.delete-x { width:24px; height:24px; padding:0; border-radius:999px; background:#501111; border-color:#a83232; color:#ffb4b4; font-size:18px; line-height:20px; }
.add-basemap-grid { display:grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap:12px; align-items:start; }
.add-basemap-panel { border:1px solid #27363d; border-radius:10px; padding:10px; background:#0b1114; }
.add-basemap-panel h3 { margin:0 0 6px; color:#f1f7f9; font-size:15px; }
hr { border:0; border-top:1px solid #27363d; margin:16px 0; }

.replay-card .card-header { background:linear-gradient(180deg, rgba(255,255,255,.06), rgba(0,0,0,.09)), linear-gradient(90deg, rgba(185,28,28,.08), transparent 45%, rgba(54,81,90,.08)); }
.replay-header-badges { display:flex; flex-wrap:wrap; gap:7px; justify-content:flex-end; }
.replay-status-badge { display:inline-flex; align-items:center; gap:7px; border:1px solid #36515a; border-radius:999px; padding:5px 9px; background:#0c1519; color:#bdeaff; font-size:11px; font-weight:900; text-transform:uppercase; letter-spacing:.03em; }
.replay-status-badge .replay-dot { width:8px; height:8px; border-radius:999px; background:#39ff88; box-shadow:0 0 12px rgba(57,255,136,.9); }
.replay-status-badge.off .replay-dot { background:#ff4d4d; box-shadow:0 0 12px rgba(255,77,77,.75); }
.replay-layout { display:grid; grid-template-columns:minmax(0, 1fr) minmax(0, 1fr); gap:14px; }
.replay-panel { border:1px solid rgba(255,255,255,.08); background:rgba(255,255,255,.025); border-radius:12px; padding:14px; box-shadow:inset 0 1px 0 rgba(255,255,255,.035); }
.replay-panel-head { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:12px; }
.replay-panel-head h3 { margin:0; color:#f1f7f9; font-size:14px; font-weight:900; letter-spacing:.02em; }
.replay-panel-subtitle { margin:2px 0 0; color:#8fa2aa; font-size:11px; line-height:1.35; }
.replay-small-toggle { position:relative; display:inline-flex; align-items:center; gap:8px; user-select:none; margin:0; }
.replay-toggle-input { position:absolute !important; opacity:0; pointer-events:none; width:1px !important; height:1px !important; }
.replay-mini-status { display:inline-flex; align-items:center; gap:7px; border:1px solid rgba(57,255,136,.27); background:rgba(57,255,136,.08); color:#bbffd2; border-radius:999px; padding:4px 8px; min-width:61px; justify-content:center; font-size:10px; font-weight:900; letter-spacing:.03em; text-transform:uppercase; }
.replay-mini-status .replay-lamp { width:7px; height:7px; border-radius:999px; background:#39ff88; box-shadow:0 0 12px rgba(57,255,136,.95), inset 0 0 4px rgba(255,255,255,.8); }
.replay-mini-switch { position:relative; display:inline-block; width:52px; height:24px; border-radius:999px; border:1px solid #31464e; background:linear-gradient(180deg,#091013,#05090b); box-shadow:inset 0 1px 5px rgba(0,0,0,.65); }
.replay-mini-switch::before { content:""; position:absolute; top:3px; left:3px; width:18px; height:18px; border-radius:999px; background:linear-gradient(180deg,#fbfbfb,#9aaab0); box-shadow:0 2px 6px rgba(0,0,0,.65); transition:transform .15s ease; }
.replay-toggle-input:checked ~ .replay-mini-switch::before { transform:translateX(28px); }
.replay-toggle-input:not(:checked) ~ .replay-mini-status { color:#ffb4b4; background:rgba(255,77,77,.08); border-color:rgba(255,77,77,.28); }
.replay-toggle-input:not(:checked) ~ .replay-mini-status .replay-lamp { background:#ff4d4d; box-shadow:0 0 12px rgba(255,77,77,.75), inset 0 0 4px rgba(255,255,255,.55); }
.replay-toggle-input:not(:checked) ~ .replay-mini-status .state-on { display:none; }
.replay-toggle-input:checked ~ .replay-mini-status .state-off { display:none; }
.replay-storage-meter { height:11px; border-radius:999px; border:1px solid #27363d; background:#060a0c; overflow:hidden; margin-top:8px; }
.replay-storage-meter span { display:block; height:100%; background:linear-gradient(90deg,#275f49,#39ff88); box-shadow:0 0 14px rgba(57,255,136,.35); }
.replay-storage-meter.unlimited span { background:linear-gradient(90deg,#1f5365,#9fd3e8); }
.replay-period-scroll-shell { position:relative; display:grid; grid-template-columns:minmax(0, 1fr) 15px; gap:8px; border:1px solid #27363d; background:linear-gradient(180deg, rgba(255,255,255,.025), rgba(0,0,0,.08)), #081014; border-radius:10px; padding:8px 7px 8px 8px; box-shadow:inset 0 1px 4px rgba(0,0,0,.55); }
.replay-period-toolbar { display:flex; align-items:center; justify-content:space-between; gap:10px; margin-bottom:6px; }
.replay-period-toolbar label { margin:0; }
.replay-select-all-button { height:29px; padding:0 11px; border:1px solid #53666f; border-radius:6px; background:#1a252b; color:#dce8ed; font-size:11px; font-weight:800; cursor:pointer; }
.replay-select-all-button:hover { background:#24343b; }
.replay-period-viewport { height:456px; min-height:456px; max-height:456px; overflow:auto; scrollbar-width:none; -ms-overflow-style:none; }
.replay-period-viewport::-webkit-scrollbar { display:none; width:0; height:0; }
.replay-period-list { display:grid; gap:7px; }
.replay-period-row { display:grid; grid-template-columns:16px minmax(0,1fr) auto; gap:7px; align-items:center; padding:7px 8px; border:1px solid #27363d; background:#0b1114; border-radius:9px; color:#d8e2e6; min-height:46px; }
.replay-period-row:hover { border-color:#496470; background:#0d171b; }
.replay-period-row.selected { border-color:rgba(57,255,136,.45); background:rgba(57,255,136,.065); box-shadow:0 0 10px rgba(57,255,136,.10); }
.replay-period-gap-row { display:flex; align-items:center; gap:7px; min-height:22px; padding:3px 8px; border:1px solid #31505c; background:#102027; border-radius:7px; color:#a8cedb; font-size:10px; font-weight:850; letter-spacing:.01em; text-align:center; }
.replay-period-gap-row::before, .replay-period-gap-row::after { content:""; flex:1; height:1px; background:#31505c; opacity:.8; }
.replay-period-gap-label { white-space:nowrap; }
.replay-period-merge-check { display:flex; align-items:center; justify-content:center; margin:0; padding:0; }
.replay-period-merge-check input { width:15px; height:15px; margin:0; accent-color:#39ff88; }
.replay-period-main { min-width:0; }
.replay-period-main strong { display:block; color:#f1f7f9; font-size:12px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.replay-period-main span { display:block; color:#8fa2aa; font-size:10.5px; margin-top:2px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.replay-period-right { display:flex; align-items:center; gap:5px; }
.replay-period-meta { color:#eef5f8; background:#1b2b31; border-radius:999px; padding:2px 5px; font-size:10.5px; font-weight:900; white-space:nowrap; }
.replay-period-actions { display:flex; align-items:center; gap:3px; }
.replay-period-rename, .replay-period-delete-x { width:23px; height:23px; display:flex; align-items:center; justify-content:center; padding:0; border-radius:6px; cursor:pointer; line-height:1; }
.replay-period-rename { border:1px solid #334851; background:#19252b; color:#e1edf1; font-size:11px; }
.replay-period-delete-x { border:1px solid rgba(232,93,93,.60); color:#ffd0d0; background:#3b2225; font-family:Arial,Helvetica,sans-serif; font-size:14px; font-weight:900; }
.replay-period-rename:hover { border-color:#5f7a85; background:#1d2d34; }
.replay-period-delete-x:hover { color:#fff; border-color:rgba(232,93,93,.95); background:#4a262b; }
.replay-period-rename-row { display:none; grid-column:2/-1; gap:5px; align-items:center; margin-top:2px; }
.replay-period-row.renaming .replay-period-main, .replay-period-row.renaming .replay-period-right { display:none; }
.replay-period-row.renaming .replay-period-rename-row { display:flex; }
.replay-period-rename-input { min-width:0; flex:1; height:28px; padding:0 8px; border:1px solid #38525c; border-radius:6px; background:#0b1215; color:#eff8fb; font-size:11px; }
.replay-period-rename-save, .replay-period-rename-cancel { height:28px; padding:0 8px; border-radius:6px; font-size:10.5px; font-weight:800; cursor:pointer; }
.replay-period-rename-save { border:1px solid #35694f; background:#123a28; color:#d0f9e0; }
.replay-period-rename-cancel { border:1px solid #45565e; background:#1a252a; color:#c8d5da; }
.replay-merge-footer { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-top:8px; }
.replay-merge-actions { display:flex; align-items:center; gap:8px; }
.replay-merge-selection { flex:1; color:#8fa2aa; font-size:10.5px; }
.replay-merge-button { height:31px; padding:0 12px; border:1px solid #35694f; border-radius:6px; background:#123a28; color:#d0f9e0; font-family:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif; font-size:12px; font-weight:700; letter-spacing:0; cursor:pointer; white-space:nowrap; }
.replay-merge-button:hover { background:#194932; }
.replay-merge-button:disabled { border-color:#33434a; background:#192126; color:#6f838c; cursor:not-allowed; }
.replay-delete-selected-button { border-color:#7b4a4a; background:#3a1e22; color:#ffd9dd; }
.replay-delete-selected-button:hover { background:#4a252b; }
.replay-delete-selected-button:disabled { border-color:#33434a; background:#192126; color:#6f838c; }
.replay-merge-message,.replay-index-message { display:none; margin-top:8px; border:1px solid rgba(232,93,93,.55); background:rgba(80,17,17,.20); color:#ffdada; border-radius:8px; padding:7px 9px; font-size:10.5px; font-weight:800; }
.replay-merge-message.show,.replay-index-message.show { display:block; }
.replay-rebuild-button { border-color:#496873; background:#132b34; color:#d7f5ff; }
.replay-rebuild-button:hover { background:#1b3944; }
.replay-index-status-panel { border:1px solid #27363d; background:#0b1114; border-radius:10px; padding:10px; margin-top:12px; box-shadow:inset 0 1px 0 rgba(255,255,255,.04), 0 1px 5px rgba(0,0,0,.25); }
.replay-index-status-head { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:8px; }
.replay-index-status-head strong { color:#f1f7f9; font-size:12px; font-weight:900; }
.replay-index-status-auto { color:#8fa2aa; font-size:9.5px; font-weight:800; }
.replay-index-status-list { display:grid; gap:6px; }
.replay-index-status-row { border:1px solid #31434c; background:#0c1519; border-radius:8px; padding:7px 8px; }
.replay-index-status-line { display:flex; align-items:center; justify-content:space-between; gap:10px; min-width:0; }
.replay-index-status-label { color:#d8e2e6; font-size:10.5px; font-weight:850; }
.replay-index-state { display:inline-flex; align-items:center; gap:5px; color:#c7d0d6; font-size:9.5px; font-weight:950; letter-spacing:.025em; text-transform:uppercase; white-space:nowrap; }
.replay-index-state::before { content:""; width:6px; height:6px; flex:0 0 auto; border-radius:999px; background:#718087; box-shadow:0 0 7px rgba(113,128,135,.35); }
.replay-index-state.ready { color:#a8f4c2; }
.replay-index-state.ready::before { background:#39ff88; box-shadow:0 0 8px rgba(57,255,136,.70); }
.replay-index-state.working { color:#ffe58b; }
.replay-index-state.working::before { background:#ffd95a; box-shadow:0 0 8px rgba(255,217,90,.55); }
.replay-index-state.error { color:#ffb4b4; }
.replay-index-state.error::before { background:#ff4d4d; box-shadow:0 0 8px rgba(255,77,77,.58); }
.replay-index-progress { display:none; height:6px; margin-top:6px; overflow:hidden; border-radius:999px; background:#263239; }
.replay-index-progress.show { display:block; }
.replay-index-progress span { display:block; height:100%; width:0%; border-radius:999px; background:linear-gradient(90deg,#9b842c,#ffe36b); transition:width .2s ease; }
.replay-index-status-detail { display:none; justify-content:space-between; gap:8px; margin-top:5px; color:#8fa2aa; font-size:9.5px; font-weight:750; }
.replay-index-status-detail.show { display:flex; }
.replay-index-metrics { display:grid; grid-template-columns:repeat(2, minmax(0,1fr)); gap:6px; margin-top:7px; }
.replay-index-metric { border:1px solid #27363d; border-radius:8px; background:rgba(255,255,255,.018); padding:6px 8px; min-width:0; }
.replay-index-metric span { display:block; color:#8fa2aa; font-size:9px; font-weight:800; }
.replay-index-metric strong { display:block; margin-top:2px; color:#f1f7f9; font-size:10.5px; font-weight:900; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.replay-tak-scrollbar { position:relative; border-radius:999px; background:linear-gradient(180deg, #142229 0%, #091014 52%, #05090b 100%); border:1px solid #2c3d45; box-shadow:inset 0 1px 0 rgba(255,255,255,.08), inset 0 -1px 0 rgba(0,0,0,.85), inset 0 0 8px rgba(0,0,0,.70); min-height:100%; }
.replay-tak-scrollbar::before, .replay-tak-scrollbar::after { content:""; position:absolute; left:50%; width:5px; height:5px; transform:translateX(-50%); border-radius:999px; background:#3f4d52; box-shadow:inset 0 0 4px rgba(0,0,0,.75); }
.replay-tak-scrollbar::before { top:5px; }
.replay-tak-scrollbar::after { bottom:5px; }
.replay-tak-scrollbar.active::before { background:#39ff88; box-shadow:0 0 9px rgba(57,255,136,.7); }
.replay-tak-thumb { position:absolute; left:2px; right:2px; top:16px; min-height:36px; border-radius:999px; border:1px solid #b7c9cf; background:repeating-linear-gradient(90deg, rgba(255,255,255,.16) 0 1px, transparent 1px 4px), linear-gradient(180deg, #d3dde1 0%, #85949b 48%, #56636a 52%, #2f3a40 100%); box-shadow:inset 0 1px 0 rgba(255,255,255,.42), inset 0 -1px 0 rgba(0,0,0,.55), 0 2px 7px rgba(0,0,0,.65), 0 0 8px rgba(159,211,232,.12); cursor:grab; }
.replay-tak-thumb:active { cursor:grabbing; }
.replay-btn { position:relative; border-radius:9px; cursor:pointer; font-weight:900; letter-spacing:.015em; text-shadow:none; color:#eff5f8; background:linear-gradient(180deg, rgba(235,242,246,.20), rgba(79,90,98,.08)), linear-gradient(180deg, #8f9da6 0%, #54626a 100%); border:1px solid #8f9da6; box-shadow:inset 0 1px 0 rgba(255,255,255,.18), inset 0 -1px 0 rgba(0,0,0,.20), 0 6px 12px rgba(0,0,0,.22); transition:background .12s ease, border-color .12s ease, color .12s ease, box-shadow .12s ease, transform .12s ease; padding:8px 10px; font-size:11px; white-space:nowrap; backdrop-filter:blur(6px); }
.replay-btn:hover { border-color:#c4d0d7; color:#ffffff; background:linear-gradient(180deg, rgba(245,250,252,.24), rgba(93,103,112,.12)), linear-gradient(180deg, #b9c4cb 0%, #66757e 100%); box-shadow:inset 0 1px 0 rgba(255,255,255,.24), 0 0 0 1px rgba(220,229,234,.12), 0 8px 14px rgba(0,0,0,.22); }
.replay-btn:active { transform:translateY(1px); }
.replay-btn.secondary { color:#eef5f8; background:linear-gradient(180deg, rgba(214,223,228,.12), rgba(64,74,82,.06)), linear-gradient(180deg, #66737c 0%, #39454d 100%); border-color:#6f7d86; }
.replay-btn.green { color:#eff5f8; background:linear-gradient(180deg, rgba(245,250,252,.24), rgba(93,103,112,.12)), linear-gradient(180deg, #b9c4cb 0%, #66757e 100%); border-color:#c4d0d7; box-shadow:inset 0 1px 0 rgba(255,255,255,.24), 0 0 0 1px rgba(220,229,234,.12), 0 8px 14px rgba(0,0,0,.22); }
.replay-btn.red { color:#fdecef; background:linear-gradient(180deg, rgba(228,231,234,.12), rgba(86,74,79,.12)), linear-gradient(180deg, #70666a 0%, #5a4f54 100%); border-color:#85777c; box-shadow:inset 0 1px 0 rgba(255,255,255,.10), 0 6px 12px rgba(0,0,0,.22); }
.replay-unit-row { display:grid; grid-template-columns:minmax(72px, 0.55fr) 44px 44px; align-items:center; gap:7px; }
.replay-unit-row input { min-width:0; height:38px; }
.replay-unit-btn { width:44px; height:42px; padding:0; display:grid; place-items:center; border-radius:9px; font-size:11px; font-weight:950; letter-spacing:.035em; text-transform:uppercase; color:#3f494f; }
.replay-unit-btn:hover { color:#3f494f; }
.replay-unit-btn.selected { color:#3f494f; background:linear-gradient(180deg, rgba(245,250,252,.24), rgba(93,103,112,.12)), linear-gradient(180deg, #b9c4cb 0%, #66757e 100%); border-color:#c4d0d7; box-shadow:inset 0 1px 0 rgba(255,255,255,.24), 0 0 0 1px rgba(220,229,234,.12), 0 8px 14px rgba(0,0,0,.22); }
.replay-unit-light { position:absolute; top:5px; right:5px; width:7px; height:7px; border-radius:999px; background:#56616a; box-shadow:none; }
.replay-unit-btn.selected .replay-unit-light { background:#39ff88; box-shadow:0 0 5px rgba(57,255,136,.95), 0 0 12px rgba(57,255,136,.78), inset 0 0 3px rgba(255,255,255,.72); }
.replay-source-select { display:grid; grid-template-columns:repeat(4, minmax(0, 1fr)); gap:7px; margin-top:8px; }
.replay-source-btn { display:flex; align-items:center; justify-content:center; gap:6px; min-height:30px; padding:6px 8px; font-size:11px; }
.replay-source-btn::before { content:""; width:7px; height:7px; flex:0 0 auto; border-radius:999px; background:#56616a; }
.replay-source-btn.active { color:#eff5f8; background:linear-gradient(180deg, rgba(245,250,252,.24), rgba(93,103,112,.12)), linear-gradient(180deg, #b9c4cb 0%, #66757e 100%); border-color:#c4d0d7; box-shadow:inset 0 1px 0 rgba(255,255,255,.24), 0 0 0 1px rgba(220,229,234,.12), 0 8px 14px rgba(0,0,0,.22); }
.replay-source-btn.active::before { background:#edf4f7; box-shadow:0 0 8px rgba(255,255,255,.20); }
.replay-source-btn.inactive { color:#8d9ca5; border-color:#36474f; background:linear-gradient(180deg, rgba(186,197,204,.08), rgba(42,50,57,.04)), linear-gradient(180deg, #66737c 0%, #39454d 100%); }
.replay-source-btn.inactive::before { background:#56616a; box-shadow:none; }
.replay-custom-only { margin-top:10px; display:grid; grid-template-columns:1fr; }
.replay-custom-only .replay-btn { width:100%; min-height:36px; color:#3f494f; }
.replay-custom-only .replay-btn:hover { color:#3f494f; }
.replay-slider-box { border:1px solid #27363d; background:#0b1114; border-radius:10px; padding:12px; margin-top:12px; box-shadow:inset 0 1px 0 rgba(255,255,255,.04), 0 1px 5px rgba(0,0,0,.25); }
.replay-slider-head { display:flex; justify-content:space-between; align-items:center; gap:12px; color:#c9d4d8; font-size:12px; font-weight:900; margin-bottom:12px; }
.replay-speed-value { border:1px solid rgba(57,255,136,.34); background:rgba(57,255,136,.08); color:#caffda; border-radius:999px; padding:4px 9px; min-width:74px; text-align:center; }
.replay-armored-shell { position:relative; padding:10px 12px; border-radius:8px; border:1px solid #2c3d45; background:linear-gradient(180deg, #142229 0%, #091014 52%, #05090b 100%); box-shadow:inset 0 1px 0 rgba(255,255,255,.08), inset 0 -1px 0 rgba(0,0,0,.85), inset 0 0 10px rgba(0,0,0,.72); }
.replay-armored-shell::before, .replay-armored-shell::after { content:""; position:absolute; top:8px; width:7px; height:20px; border-radius:2px; background:linear-gradient(180deg, #263942, #0b1114); border:1px solid rgba(255,255,255,.08); box-shadow:inset 0 1px 0 rgba(255,255,255,.08), 0 1px 2px rgba(0,0,0,.4); }
.replay-armored-shell::before { left:6px; }
.replay-armored-shell::after { right:6px; }
.replay-speed-slider { width:100%; appearance:none; -webkit-appearance:none; outline:none; padding:0; display:block; height:13px; border-radius:4px; border:1px solid #496470; background:linear-gradient(180deg, #5e7882 0%, #283c45 48%, #101a20 52%, #0a1115 100%); box-shadow:inset 0 1px 0 rgba(255,255,255,.18), inset 0 -1px 0 rgba(0,0,0,.8), 0 0 8px rgba(159,211,232,.08); }
.replay-speed-slider::-webkit-slider-thumb { -webkit-appearance:none; appearance:none; cursor:pointer; width:28px; height:26px; border-radius:5px; border:1px solid #b7c9cf; background:repeating-linear-gradient(90deg, rgba(255,255,255,.16) 0 1px, transparent 1px 4px), linear-gradient(180deg, #d3dde1 0%, #85949b 48%, #56636a 52%, #2f3a40 100%); box-shadow:inset 0 1px 0 rgba(255,255,255,.42), inset 0 -1px 0 rgba(0,0,0,.55), 0 2px 7px rgba(0,0,0,.65), 0 0 8px rgba(159,211,232,.12); }
.replay-speed-slider::-moz-range-thumb { cursor:pointer; width:28px; height:26px; border-radius:5px; border:1px solid #b7c9cf; background:repeating-linear-gradient(90deg, rgba(255,255,255,.16) 0 1px, transparent 1px 4px), linear-gradient(180deg, #d3dde1 0%, #85949b 48%, #56636a 52%, #2f3a40 100%); box-shadow:inset 0 1px 0 rgba(255,255,255,.42), inset 0 -1px 0 rgba(0,0,0,.55), 0 2px 7px rgba(0,0,0,.65), 0 0 8px rgba(159,211,232,.12); }
.replay-speed-labels { display:flex; justify-content:space-between; color:#8fa2aa; font-size:10px; font-weight:800; margin-top:8px; text-transform:uppercase; }

.replay-speed-box { --speed-gap:5px; border:1px solid #27363d; background:#0b1114; border-radius:10px; padding:10px; margin-top:12px; box-shadow:inset 0 1px 0 rgba(255,255,255,.04), 0 1px 5px rgba(0,0,0,.25); }
.replay-speed-head { display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:8px; color:#c9d4d8; font-size:12px; font-weight:900; }
.replay-speed-note { color:#8fa2aa; font-size:10px; font-weight:800; }
.replay-speed-grid, .replay-speed-custom-grid { display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:var(--speed-gap); }
.replay-speed-custom-grid { margin-top:7px; }
.replay-speed-btn { width:100%; min-height:29px; border:1px solid #6f7d86; background:linear-gradient(180deg, rgba(186,197,204,.08), rgba(42,50,57,.04)), linear-gradient(180deg, #66737c 0%, #39454d 100%); color:#dbe4e8; border-radius:8px; padding:6px 5px; font-size:11px; font-weight:900; cursor:pointer; letter-spacing:.01em; text-align:center; box-shadow:inset 0 1px 0 rgba(255,255,255,.08), inset 0 -1px 0 rgba(0,0,0,.28), 0 6px 12px rgba(0,0,0,.26); transition:background .12s ease, border-color .12s ease, color .12s ease, box-shadow .12s ease; }
.replay-speed-btn:hover { border-color:#8f9da6; background:linear-gradient(180deg, rgba(214,223,228,.12), rgba(64,74,82,.06)), linear-gradient(180deg, #72808a 0%, #46535c 100%); }
.replay-speed-btn.active { border-color:#c4d0d7; background:linear-gradient(180deg, rgba(245,250,252,.24), rgba(93,103,112,.12)), linear-gradient(180deg, #b9c4cb 0%, #66757e 100%); color:#eff5f8; box-shadow:inset 0 1px 0 rgba(255,255,255,.24), 0 0 0 1px rgba(220,229,234,.12), 0 8px 14px rgba(0,0,0,.22); }
.replay-custom-speed-control { grid-column:span 2; display:grid; grid-template-columns:minmax(0,1fr) 18px auto; align-items:center; min-height:29px; border:1px solid rgba(95,108,116,.58); background:linear-gradient(180deg, rgba(95,108,116,.14), rgba(8,13,16,.30)); border-radius:8px; overflow:hidden; box-shadow:inset 0 1px 0 rgba(255,255,255,.04); }
.replay-custom-speed-input { min-width:0; height:27px; border:0; border-right:1px solid rgba(95,108,116,.42); background:#060a0d; color:#f1f7f9; font-weight:900; font-size:12px; padding:5px 5px; text-align:right; outline:none; appearance:textfield; -moz-appearance:textfield; }
.replay-custom-speed-input::-webkit-outer-spin-button, .replay-custom-speed-input::-webkit-inner-spin-button { -webkit-appearance:none; margin:0; }
.replay-custom-speed-input:focus { box-shadow:inset 0 0 0 2px rgba(150,165,172,.12); }
.replay-custom-speed-steppers { display:grid; grid-template-rows:1fr 1fr; width:18px; height:27px; }
.replay-speed-stepper { position:relative; display:grid; place-items:center; width:18px; height:13.5px; border:0; padding:0; margin:0; cursor:pointer; background:linear-gradient(180deg, rgba(95,108,116,.22), rgba(24,31,35,.30)); color:#cbd6da; }
.replay-speed-stepper:first-child { border-bottom:1px solid rgba(0,0,0,.45); }
.replay-speed-stepper:hover { background:linear-gradient(180deg, rgba(135,150,158,.30), rgba(35,45,50,.36)); color:#f1f7f9; }
.replay-speed-stepper.up::before { content:""; width:0; height:0; border-left:4px solid transparent; border-right:4px solid transparent; border-bottom:5px solid currentColor; }
.replay-speed-stepper.down::before { content:""; width:0; height:0; border-left:4px solid transparent; border-right:4px solid transparent; border-top:5px solid currentColor; }
.replay-speed-suffix { display:grid; place-items:center; height:27px; padding:0 7px; color:#dbe3e7; font-size:12px; font-weight:900; border-left:1px solid rgba(0,0,0,.35); background:rgba(255,255,255,.025); }
.replay-estimate-box { margin-top:8px; display:grid; gap:5px; }
.replay-estimate-line { color:#c9d4d8; font-size:11px; border:1px solid #27363d; background:#0b1114; border-radius:8px; padding:7px 8px; }
.replay-estimate-line strong { color:#f1f7f9; }
.replay-estimate-line.emphasis { border-color:rgba(95,108,116,.52); background:rgba(95,108,116,.075); }
.replay-progress-box { margin-top:12px; border:1px solid #27363d; background:#0b1114; border-radius:10px; padding:11px 12px; box-shadow:inset 0 1px 0 rgba(255,255,255,.04), 0 1px 5px rgba(0,0,0,.25); }
.replay-progress-top { display:flex; justify-content:space-between; align-items:flex-start; gap:10px; color:#c9d4d8; font-size:12px; font-weight:900; margin-bottom:9px; }
.replay-progress-status { display:grid; gap:2px; }
.replay-progress-status span { display:block; color:#8fa2aa; font-size:10.5px; font-weight:850; }
.replay-progress-state { display:inline-flex; align-items:center; gap:7px; border:1px solid rgba(57,255,136,.28); background:rgba(57,255,136,.08); color:#caffda; border-radius:999px; padding:4px 8px; font-size:10px; font-weight:950; text-transform:uppercase; letter-spacing:.03em; white-space:nowrap; }
.replay-progress-state.off { color:#ffb4b4; background:rgba(255,77,77,.08); border-color:rgba(255,77,77,.28); }
.replay-progress-track { position:relative; height:16px; border-radius:999px; border:1px solid #3d4b54; background:linear-gradient(180deg, #3a4750 0%, #1b242a 40%, #11191d 100%); overflow:hidden; box-shadow:inset 0 4px 7px rgba(0,0,0,.44), inset 0 1px 0 rgba(255,255,255,.07); cursor:pointer; }
.replay-progress-fill { position:absolute; inset:0 auto 0 0; display:block; width:0%; border-radius:999px; transition:width .2s ease; }
.replay-progress-fill::after { content:""; position:absolute; left:0; right:0; top:0; height:48%; border-radius:999px; background:linear-gradient(180deg, rgba(255,255,255,.38), rgba(255,255,255,.04)); pointer-events:none; }
.replay-buffer-fill { z-index:1; background:linear-gradient(180deg,#b77cff 0%,#7c3fd0 48%,#4b1f83 100%); box-shadow:0 0 10px rgba(159,94,255,.42), inset 0 -2px 0 rgba(0,0,0,.22); }
.replay-played-fill { z-index:2; background:linear-gradient(180deg,#72ffad 0%,#31c86f 48%,#167a42 100%); box-shadow:0 0 10px rgba(57,255,136,.42), inset 0 -2px 0 rgba(0,0,0,.22); }
.replay-card-status-message { margin:0 0 10px; border:1px solid rgba(159,94,255,.35); background:rgba(111,52,173,.11); color:#e7d4ff; border-radius:9px; padding:8px 10px; font-size:11px; font-weight:900; letter-spacing:.02em; }
.replay-card-status-message.error { border-color:rgba(232,93,93,.62); background:rgba(185,28,28,.12); color:#ffd5d5; }
.replay-card-status-message.success { border-color:rgba(57,255,136,.35); background:rgba(57,255,136,.08); color:#caffda; }
.replay-transport-actions { display:flex; align-items:center; justify-content:center; margin-top:10px; min-height:45px; }
.replay-segmented-transport { display:flex; align-items:center; justify-content:center; gap:0; width:max-content; max-width:100%; padding:4px; border-radius:10px; background:linear-gradient(180deg,#2f3b45,#0b1015); border:1px solid #485865; box-shadow:inset 0 2px 4px rgba(0,0,0,.72),0 3px 7px rgba(0,0,0,.36); color:#eef3f7; }
.replay-transport-btn { display:flex; align-items:center; justify-content:center; width:50px; height:36px; min-width:0; padding:0; margin:0; border:0; border-right:1px solid rgba(255,255,255,.08); border-radius:0; color:inherit; background:linear-gradient(180deg,#202a32,#0c1217); box-shadow:inset 0 1px rgba(255,255,255,.045); cursor:pointer; }
.replay-transport-btn:first-child { border-radius:6px 0 0 6px; }
.replay-transport-btn.play-pause { width:58px; background:linear-gradient(180deg,#25313a,#0e151b); }
.replay-transport-btn:last-child { border-right:0; border-radius:0 6px 6px 0; }
.replay-transport-btn:hover { color:#fff; background:linear-gradient(180deg,#2b3741,#121920); }
.replay-transport-btn:active { transform:translateY(1px); box-shadow:inset 0 3px 6px rgba(0,0,0,.7); }
.replay-transport-btn:disabled { cursor:not-allowed; opacity:.42; transform:none; box-shadow:inset 0 1px rgba(255,255,255,.035); }
.replay-transport-icon { display:flex; align-items:center; justify-content:center; width:23px; height:23px; }
.replay-transport-btn.play-pause .replay-transport-icon { width:26px; height:26px; }
.replay-transport-btn[data-mode="play"] .replay-icon-pause { display:none; }
.replay-transport-btn[data-mode="pause"] .replay-icon-play { display:none; }
.replay-transport-icon svg { display:block; width:100%; height:100%; fill:currentColor; }
.replay-back30-icon { position:relative; }
.replay-back30-icon::after { content:"30"; position:absolute; left:50%; top:50%; transform:translate(-50%,-42%); color:#eef3f7; font-size:6px; line-height:1; font-weight:950; letter-spacing:-.03em; }
.replay-footer-actions { display:flex; justify-content:flex-end; align-items:center; gap:12px; margin-top:14px; padding-top:14px; border-top:1px solid rgba(255,255,255,.08); }
.start-area { display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); justify-content:flex-end; align-items:center; gap:8px; width:min(100%, 560px); }
.start-area .replay-btn { min-width:0; width:100%; padding-left:8px; padding-right:8px; }
.replay-custom-popup { margin-top:12px; border:1px solid #36515a; background:#10181c; border-radius:12px; box-shadow:0 14px 40px rgba(0,0,0,.38), inset 0 1px 0 rgba(255,255,255,.05); overflow:hidden; display:none; }
.replay-custom-popup.open { display:block; }
.replay-custom-popup-header { display:flex; justify-content:space-between; align-items:flex-start; gap:12px; padding:13px 14px; border-bottom:1px solid rgba(255,255,255,.08); background:linear-gradient(180deg, rgba(255,255,255,.06), rgba(0,0,0,.10)), linear-gradient(90deg, rgba(185,28,28,.10), transparent 60%); }
.replay-custom-popup-title { margin:0; font-size:14px; font-weight:950; color:#f1f7f9; letter-spacing:.02em; }
.replay-custom-popup-subtitle { margin:3px 0 0; color:#8fa2aa; font-size:11px; line-height:1.35; }
.replay-custom-close { width:30px; height:30px; padding:0; border-radius:9px; border:1px solid #496470; background:rgba(255,255,255,.04); color:#ffb4b4; display:flex; align-items:center; justify-content:center; font-family:Arial, Helvetica, sans-serif; font-size:21px; line-height:1; font-weight:950; text-align:center; }
.replay-custom-close .close-glyph { display:block; line-height:1; transform:translateY(-1px); }
.replay-custom-body { padding:14px; }
.replay-custom-footer { display:flex; justify-content:space-between; align-items:center; gap:10px; padding:13px 14px; border-top:1px solid rgba(255,255,255,.08); background:rgba(255,255,255,.018); }
.replay-custom-footer-actions { display:flex; gap:8px; }
.replay-split-layout { display:grid; grid-template-columns:1.05fr .95fr; gap:12px; }
.replay-calendar { border:1px solid #27363d; border-radius:10px; overflow:hidden; background:#0b1114; }
.replay-cal-head { display:flex; justify-content:space-between; align-items:center; padding:10px; border-bottom:1px solid #27363d; color:#e6f0f2; font-size:12px; font-weight:950; }
.replay-cal-arrow { width:25px; height:25px; border-radius:8px; border:1px solid #3d555f; display:grid; place-items:center; color:#9fd3e8; background:#0d171b; }
.replay-cal-week, .replay-cal-days { display:grid; grid-template-columns:repeat(7, 1fr); }
.replay-cal-week span { color:#8fa2aa; font-size:10px; font-weight:900; text-align:center; padding:8px 0 5px; }
.replay-day { min-height:32px; display:grid; place-items:center; border-top:1px solid rgba(255,255,255,.035); border-left:1px solid rgba(255,255,255,.035); color:#c9d4d8; font-size:11px; font-weight:800; }
.replay-day.dim { color:#49585f; }
.replay-day.selected-start, .replay-day.selected-end { color:#d6ffe3; background:rgba(57,255,136,.12); box-shadow:inset 0 0 0 1px rgba(57,255,136,.52), 0 0 10px rgba(57,255,136,.12); }
.replay-day.in-range { background:rgba(159,211,232,.08); color:#dbeef5; }
.replay-time-stack { display:grid; gap:10px; align-content:start; }
.replay-time-card { border:1px solid #27363d; background:#0b1114; border-radius:10px; padding:10px; }
.replay-time-card h4 { margin:0 0 8px; color:#f1f7f9; font-size:12px; letter-spacing:.02em; }
.replay-time-row { display:grid; grid-template-columns:1fr 1fr; gap:7px; }
.replay-delete-modal { position:fixed; inset:0; z-index:100; display:none; align-items:center; justify-content:center; padding:24px; background:radial-gradient(circle at 50% 30%, rgba(232,93,93,.12), transparent 30rem), rgba(0,0,0,.70); backdrop-filter:blur(3px); }
.replay-delete-modal.show { display:flex; }
.replay-delete-dialog { width:min(520px, 100%); border-radius:12px; background:linear-gradient(180deg,#142229 0%,#0b1114 42%,#080d10 100%); border:1px solid #4a5f68; box-shadow:0 24px 70px rgba(0,0,0,.65), 0 0 0 1px rgba(232,93,93,.08), inset 0 1px 0 rgba(255,255,255,.075); overflow:hidden; }
.replay-delete-dialog-header { display:flex; align-items:center; gap:12px; padding:14px 15px; border-bottom:1px solid rgba(255,255,255,.08); background:linear-gradient(180deg, rgba(255,255,255,.07), rgba(0,0,0,.12)), linear-gradient(90deg, rgba(185,28,28,.20), transparent 58%); }
.replay-delete-warning-icon { width:34px; height:34px; border-radius:10px; display:grid; place-items:center; color:#ffd0d0; border:1px solid rgba(232,93,93,.62); background:rgba(185,28,28,.16); box-shadow:0 0 14px rgba(232,93,93,.18); font-weight:1000; }
.replay-delete-dialog-title h3 { margin:0; color:#f1f7f9; font-size:15px; letter-spacing:.02em; }
.replay-delete-dialog-title p { margin:3px 0 0; color:#8fa2aa; font-size:11px; }
.replay-delete-dialog-body { padding:15px; }
.replay-delete-summary { border:1px solid rgba(232,93,93,.32); background:rgba(185,28,28,.10); border-radius:10px; padding:11px 12px; }
.replay-delete-summary strong { display:block; color:#fff1f1; font-size:13px; margin-bottom:4px; }
.replay-delete-summary span { color:#ffd0d0; font-size:12px; }
.replay-delete-dialog-body .warning-copy { margin:10px 0 0; color:#c9d4d8; font-size:12px; line-height:1.4; }
.replay-delete-dialog-footer { display:flex; justify-content:space-between; align-items:center; gap:10px; padding:13px 15px; border-top:1px solid rgba(255,255,255,.08); background:rgba(255,255,255,.018); }
.replay-delete-dialog-footer .left-note { color:#8fa2aa; font-size:11px; }
.replay-delete-actions { display:flex; gap:8px; }

.release-footer { display:flex; align-items:center; justify-content:center; gap:10px; width:100%; margin:24px 0 4px; padding:15px 10px 4px; border-top:1px solid rgba(255,255,255,.07); color:#798990; font-size:11px; font-weight:850; letter-spacing:.08em; text-align:center; text-transform:uppercase; }
.release-footer .release-divider { color:#46545b; font-size:9px; }
@media (max-width:860px) { .replay-layout { grid-template-columns:1fr; } .replay-footer-actions { justify-content:flex-start; } .start-area { justify-content:flex-start; } .replay-header-badges { justify-content:flex-start; } }
@media (max-width:560px) { .replay-period-viewport { height:min(456px, 55vh); min-height:190px; max-height:456px; } .replay-transport-actions { grid-template-columns:1fr; } .start-area { grid-template-columns:1fr; width:100%; } .replay-source-select { grid-template-columns:repeat(2, minmax(0, 1fr)); } .replay-period-row { grid-template-columns:15px minmax(0,1fr) auto; } .replay-period-meta { display:none; } .replay-split-layout, .replay-time-row { grid-template-columns:1fr; } .replay-custom-footer, .replay-delete-dialog-footer { align-items:flex-start; flex-direction:column; } }

.auth-setup-card { border:1px solid #4a3322; background:linear-gradient(180deg,#151719 0%,#101417 100%); border-left:4px solid #ff9d5c; border-radius:12px; padding:13px 14px; margin:12px 0 14px; box-shadow:0 8px 24px rgba(0,0,0,.22), inset 0 1px 0 rgba(255,255,255,.045); }
.auth-setup-card h2 { margin:0 0 7px; color:#fff2e8; font-size:17px; }
.auth-setup-card p { color:#c9d4d8; font-size:12px; line-height:1.42; margin:6px 0; }
.enroll-card { border-color:#32464e; background:linear-gradient(180deg,#11191d,#0b1114); }
.enroll-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
.enroll-actions { display:flex; justify-content:flex-end; gap:10px; margin-top:14px; }
.enroll-button { width:auto; min-width:210px; border:1px solid rgba(57,255,136,.36); background:linear-gradient(180deg,rgba(57,255,136,.13),rgba(57,255,136,.05)); color:#caffda; font-weight:900; cursor:pointer; }
.enroll-note { border-left:3px solid #ff9d1e; background:rgba(255,157,30,.06); padding:10px 12px; border-radius:8px; color:#c9d4d8; font-size:12px; line-height:1.4; }
.enroll-secret { -webkit-text-security:disc; }
.enroll-help { color:#93a5ab; font-size:11px; line-height:1.4; margin-top:5px; }
.enroll-key-custom[hidden] { display:none !important; }
.enroll-key-option { font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; }
@media(max-width:760px){ .enroll-grid{grid-template-columns:1fr;} .enroll-button{width:100%;} }
.auth-steps { display:grid; gap:8px; margin-top:10px; }
.auth-step { display:grid; grid-template-columns:86px minmax(0,1fr); gap:10px; align-items:start; border:1px solid #27363d; background:#0b1114; border-radius:10px; padding:9px 10px; }
.auth-step-state { display:inline-flex; align-items:center; justify-content:center; border-radius:999px; padding:4px 7px; font-size:10px; font-weight:950; text-transform:uppercase; letter-spacing:.03em; border:1px solid #36515a; color:#bdeaff; background:#0c1519; }
.auth-step-state.ok { color:#bbffd2; border-color:rgba(57,255,136,.30); background:rgba(57,255,136,.08); }
.auth-step-state.todo { color:#ffd0d0; border-color:rgba(232,93,93,.45); background:rgba(185,28,28,.11); }
.auth-step strong { display:block; color:#f1f7f9; font-size:12px; margin-bottom:3px; }
.auth-step code { white-space:normal; word-break:break-word; }
.auth-mini-form { display:flex; flex-wrap:wrap; gap:8px; align-items:end; margin:6px 0 0; }
.auth-mini-form label { margin:0; }
.auth-mini-form input { max-width:220px; }
@media (max-width:680px) { .auth-step { grid-template-columns:1fr; } .auth-step-state { justify-content:flex-start; width:max-content; } }


"""


PRIORITY_CHAIN_CSS = """
.priority-chain-layout { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:14px; }
.priority-chain-column { min-width:0; padding:14px; border:1px solid rgba(255,255,255,.08); border-radius:10px; background:rgba(255,255,255,.025); }
.priority-chain-column-title { margin:0 0 12px; color:#c8d8dd; font-size:11px; font-weight:900; letter-spacing:.08em; text-transform:uppercase; }
.priority-top-fields { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
.priority-field-actions { display:grid; gap:6px; }
.priority-field-actions > input { padding-right:10px; }
.priority-inline-actions { display:flex; justify-content:flex-end; gap:4px; }
.priority-mini-button { min-height:30px; padding:5px 9px; border-radius:7px; font-size:11px; }
.priority-section-label { margin:14px 0 7px; color:#f1f7f9; font-size:12px; font-weight:800; }
.priority-callsign-list { display:grid; gap:8px; }
.priority-callsign-row { display:grid; grid-template-columns:22px 22px minmax(150px,46%) minmax(135px,1fr); gap:7px; align-items:center; border-radius:8px; }
.priority-callsign-row.dragging { opacity:.62; background:rgba(159,211,232,.07); outline:1px dashed rgba(159,211,232,.45); }
.priority-drag-handle { display:grid; place-items:center; width:22px; height:30px; min-height:0; padding:0; margin:0; border:0; border-radius:6px; background:transparent; box-shadow:none; color:#788a92; cursor:grab; font-size:16px; line-height:1; letter-spacing:-3px; }
.priority-drag-handle:hover { background:rgba(255,255,255,.05); border-color:transparent; box-shadow:none; color:#c9d6db; }
.priority-drag-handle:active { cursor:grabbing; transform:none; }
.priority-callsign-number { color:#90a0a7; font-size:12px; text-align:right; font-weight:800; }
.priority-live-status { display:flex; align-items:center; gap:7px; color:#cfdadd; font-size:11px; white-space:nowrap; min-width:0; }
.priority-dot { width:8px; height:8px; border-radius:50%; flex:0 0 auto; background:#68777e; }
.priority-dot.live { background:#39ff88; box-shadow:0 0 9px rgba(57,255,136,.75); }
.priority-dot.last-known { background:#ffd27a; box-shadow:0 0 9px rgba(255,210,122,.55); }
.priority-dot.invalid { background:#ff6f6f; box-shadow:0 0 9px rgba(255,111,111,.55); }
.priority-source-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; padding:10px; border:1px solid #27363d; border-radius:9px; background:#081014; }
.priority-source-check { display:flex; align-items:center; justify-content:center; gap:7px; min-height:30px; margin:0; border:1px solid rgba(255,255,255,.045); border-radius:7px; background:rgba(255,255,255,.018); color:#c7d2d7; font-size:12px; }
.priority-source-check input { width:auto; accent-color:#6f858e; }
.priority-status-area { display:grid; grid-template-columns:1fr 1fr; gap:18px; margin:2px 0 4px; padding:2px 0 10px; }
.priority-status-label { margin-bottom:5px; color:#b8c7cc; font-size:12px; }
.priority-status-value-row { display:flex; align-items:center; flex-wrap:wrap; gap:8px; min-height:34px; }
.priority-status-value { color:#f2f7f8; font-size:14px; font-weight:800; overflow-wrap:anywhere; }
.priority-text-action { padding:5px 9px; font-size:11px; border-radius:7px; }
.priority-group { margin-top:12px; padding:11px; border:1px solid rgba(255,255,255,.07); border-radius:9px; background:rgba(0,0,0,.13); }
.priority-group-title { margin:0 0 8px; color:#dce6e9; font-size:12px; font-weight:800; }
.priority-setting-row { display:grid; grid-template-columns:minmax(0,1fr) 108px; gap:10px; align-items:center; margin-top:8px; }
.priority-setting-row:first-of-type { margin-top:0; }
.priority-group input[type=number]::-webkit-inner-spin-button, .priority-group input[type=number]::-webkit-outer-spin-button { opacity:1; margin:0; padding:0; }
.priority-setting-label { color:#bdcbd0; font-size:12px; line-height:1.3; }
.priority-checkline { display:flex; align-items:center; gap:8px; margin:0; color:#c7d2d7; font-size:12px; }
.priority-checkline input { width:auto; accent-color:#6f858e; }
.priority-history-controls { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:8px; align-items:end; }
.priority-history-text { margin-top:9px; min-height:150px; max-height:240px; overflow:auto; padding:10px; border:1px solid #2c3c43; border-radius:8px; background:#080d10; color:#c3d0d4; font:12.75px/1.62 Consolas,Monaco,monospace; white-space:pre-wrap; }
.priority-card-actions { display:flex; justify-content:flex-end; margin-top:14px; padding-top:14px; border-top:1px solid rgba(255,255,255,.07); }
.priority-map-overlay { position:fixed; inset:0; z-index:120; display:none; align-items:center; justify-content:center; padding:18px 0; background:rgba(0,0,0,.74); backdrop-filter:blur(2px); }
.priority-map-overlay.open { display:flex; }
.priority-map-window { width:min(1080px,calc(100vw - 48px)); max-height:calc(100vh - 36px); overflow:hidden; border:1px solid #32464e; border-radius:12px; background:#11191d; box-shadow:0 20px 60px rgba(0,0,0,.72); }
.priority-map-header { display:flex; align-items:center; justify-content:space-between; gap:12px; padding:13px 15px; border-bottom:1px solid rgba(255,255,255,.08); background:linear-gradient(180deg,rgba(255,255,255,.055),rgba(0,0,0,.08)); }
.priority-map-title { margin:0; color:#9fd3e8; font-size:17px; }
.priority-map-subtitle { margin-top:4px; color:#9aaab0; font-size:11px; }
.priority-map-body { padding:14px; }
.priority-map-viewport { position:relative; width:100%; height:min(62vh,590px); min-height:400px; overflow:hidden; cursor:grab; border:1px solid #34474f; border-radius:10px; background:#1b2428; touch-action:none; }
.priority-map-viewport.selecting { cursor:crosshair; }
.priority-map-viewport.dragging { cursor:grabbing; }
.priority-map-tiles { position:absolute; inset:0; overflow:hidden; }
.priority-map-tile { position:absolute; width:256px; height:256px; user-select:none; -webkit-user-drag:none; opacity:0; transition:opacity .08s linear; }
.priority-map-tile.loaded { opacity:1; }
.priority-map-marker { position:absolute; left:50%; top:50%; width:24px; height:30px; transform:translate(-50%,-100%); pointer-events:none; z-index:6; }
.priority-map-marker::before { content:""; position:absolute; left:3px; top:0; width:17px; height:17px; border-radius:50% 50% 50% 0; transform:rotate(-45deg); background:#ff755f; border:2px solid #fff3ed; box-shadow:0 3px 10px rgba(0,0,0,.65); }
.priority-map-marker::after { content:""; position:absolute; left:9px; top:6px; width:6px; height:6px; border-radius:50%; background:#5d130b; z-index:2; }
.priority-map-controls { position:absolute; left:10px; top:10px; z-index:8; display:grid; gap:5px; }
.priority-map-controls button { width:36px; height:36px; padding:0; font-size:20px; }
.priority-map-coordinate-bar { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-top:10px; padding:10px 12px; border:1px solid #2c3c43; border-radius:8px; background:#080d10; font-size:12px; }
.priority-map-coordinate-value { color:#f2f7f8; font-weight:800; }
.priority-map-footer { display:flex; justify-content:flex-end; gap:10px; padding:0 14px 14px; }
.priority-hidden { display:none !important; }
@media(max-width:760px) {
  .priority-chain-layout { grid-template-columns:1fr; }
  .priority-top-fields,.priority-status-area { grid-template-columns:1fr; }
  .priority-callsign-row { grid-template-columns:22px 22px minmax(0,1fr); }
  .priority-live-status { grid-column:3; }
  .priority-source-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .priority-setting-row { grid-template-columns:1fr; }
  .priority-map-window { width:calc(100vw - 20px); }
  .priority-map-viewport { min-height:340px; }
}
"""


def cert_assistant_inline(token: str) -> str:
    core = parse_env(CORE_ENV)
    tak_host = core.get("TAK_SERVER_HOST", "")
    return f"""
<hr><div class="assistant-box"><h2>OTS Certificate Setup</h2>
<p class="help">For OpenTAKServer, use the OTS-specific assistant. It searches the standard OTS CA paths, can reuse existing matching certs from a previous setup, or generate a new matching TAK Gateway client cert/key pair. It copies only the client cert/key and ca.pem to this Gateway and fills in the TLS config paths. The CA private key remains on the OTS server.</p>
<a class="button-link" href="/ots-cert?token={e(token)}&host={e(tak_host)}">Configure for OTS</a>
<p class="help small">Expected OTS paths are built from the OTS Linux user, for example <code>/home/&lt;user&gt;/ots/ca</code>, <code>ca.pem</code>, <code>ca-do-not-share.key</code>, and <code>certs/&lt;client&gt;/</code>.</p>
</div>
"""


def bool_value(current: str, default: str = "false") -> bool:
    return (current or default or "false").strip().lower() == "true"


def bool_select(name: str, current: str, default: str = "false") -> str:
    checked = bool_value(current, default)
    field_id = "toggle_" + "".join(ch if ch.isalnum() else "_" for ch in name)
    checked_attr = "checked" if checked else ""
    posted_value = "true" if checked else "false"
    return (
        f'<input type="hidden" id="{e(field_id)}_value" name="{e(name)}" value="{posted_value}">'
        f'<label class="enable-toggle" for="{e(field_id)}">'
        f'<input id="{e(field_id)}" class="toggle-input" type="checkbox" {checked_attr} '
        f'onchange="document.getElementById(\'{e(field_id)}_value\').value=this.checked?\'true\':\'false\';">'
        f'<span class="enable-status" aria-hidden="true"><span class="toggle-dot"></span><span class="toggle-word"></span></span>'
        f'<span class="tgl-industrial" aria-hidden="true"><span class="rail"></span><span class="block"></span></span>'
        f'</label>'
    )




def checkbox_bool(name: str, label: str, current: str, default: str = "true", help_text: str = "") -> str:
    checked = bool_value(current, default)
    field_id = "check_" + "".join(ch if ch.isalnum() else "_" for ch in name)
    checked_attr = "checked" if checked else ""
    help_html = f'<p class="help">{e(help_text)}</p>' if help_text else ''
    return (
        f'<label class="inline-check" for="{e(field_id)}">'
        f'<input type="hidden" id="{e(field_id)}_value" name="{e(name)}" value="{"true" if checked else "false"}">'
        f'<input id="{e(field_id)}" class="auto-apply-checkbox" type="checkbox" {checked_attr} '
        f'onchange="document.getElementById(\'{e(field_id)}_value\').value=this.checked?\'true\':\'false\';">'
        f'<span>{e(label)}</span></label>{help_html}'
    )

def collapsible_card_start(title: str, description: str = "", toggle_html: str = "", enabled: bool = False, open: bool = True, extra_class: str = "", card_id: str = "") -> str:
    cid = card_id or ui_card_id(title)
    resolved_open = ui_card_open(cid, open)
    open_attr = " open" if resolved_open else ""
    enabled_class = " enabled" if enabled else ""
    extra = f" {extra_class}" if extra_class else ""
    controls = f'<div class="header-controls">{toggle_html}</div>' if toggle_html else ""
    desc_html = f'<div class="card-desc">{e(description)}</div>' if description else ""
    return (
        f'<details class="card collapsible-card{enabled_class}{extra}" data-card-id="{e(cid)}"{open_attr}>'
        f'<summary class="card-header"><span class="chev" aria-hidden="true"></span>'
        f'<div class="title-block"><div class="title-row"><h2>{e(title)}</h2>{controls}</div>{desc_html}</div></summary>'
        f'<div class="card-body"><div class="body-inner">'
    )


def collapsible_source_start(title: str, description: str, toggle_html: str, enabled: bool = False, open: bool = True, card_id: str = "", status_html: str = "") -> str:
    cid = card_id or ui_card_id(title)
    resolved_open = ui_card_open(cid, open)
    open_attr = " open" if resolved_open else ""
    enabled_class = " enabled" if enabled else ""
    controls = f'<div class="header-controls">{toggle_html}</div>' if toggle_html else ""
    desc_html = f'<div class="card-desc">{e(description)}</div>' if description else ""
    return (
        f'<details class="source-section collapsible-card{enabled_class}" data-card-id="{e(cid)}"{open_attr}>'
        f'<summary class="card-header"><span class="chev" aria-hidden="true"></span>'
        f'<div class="title-block"><div class="title-row source-title-row"><div class="source-title-with-status"><h3>{e(title)}</h3>{status_html}</div>{controls}</div>{desc_html}</div></summary>'
        f'<div class="card-body"><div class="body-inner">'
    )


def collapsible_close() -> str:
    return '</div></div></details>'


def option_select(name: str, current: str, options, default: str = "") -> str:
    value = str(current or default or "")
    html_parts = [f'<select name="{e(name)}">']
    for option_value, label in options:
        html_parts.append(f'<option value="{e(option_value)}" {"selected" if value == option_value else ""}>{e(label)}</option>')
    html_parts.append('</select>')
    return "".join(html_parts)


def text_input(name: str, label: str, value: str, help_text: str = "", input_type: str = "text") -> str:
    help_html = f'<p class="help">{e(help_text)}</p>' if help_text else ''
    return f'<div><label>{e(label)}</label><input type="{e(input_type)}" name="{e(name)}" value="{e(value)}">{help_html}</div>'


def replay_bool_select(name: str, current: str, default: str = "false") -> str:
    checked = bool_value(current, default)
    field_id = "replay_toggle_" + "".join(ch if ch.isalnum() else "_" for ch in name)
    checked_attr = "checked" if checked else ""
    posted_value = "true" if checked else "false"
    return (
        f'<input type="hidden" id="{e(field_id)}_value" name="{e(name)}" value="{posted_value}">'
        f'<label class="replay-small-toggle" for="{e(field_id)}">'
        f'<input id="{e(field_id)}" class="replay-toggle-input" type="checkbox" {checked_attr} '
        f'onchange="document.getElementById(\'{e(field_id)}_value\').value=this.checked?\'true\':\'false\';">'
        f'<span class="replay-mini-status" aria-hidden="true"><span class="replay-lamp"></span><span class="state-on">ON</span><span class="state-off">OFF</span></span>'
        f'<span class="replay-mini-switch" aria-hidden="true"></span>'
        f'</label>'
    )


def replay_speed_value(value: str) -> str:
    """Normalize replay playback speed for storage/runtime.

    Preserves legacy slider index values, accepts numeric custom values, and
    returns a display/runtime value with an x suffix. The GUI shows 1x for
    real-time playback but still accepts old real-time strings.
    """
    legacy = {"0": "1x", "1": "2x", "2": "5x", "3": "10x", "4": "15x"}
    text = str(value or "2x").strip().lower()
    if text in legacy:
        return legacy[text]
    if text in ("real", "real time", "realtime"):
        return "1x"
    if text.endswith("x"):
        text = text[:-1].strip()
    try:
        num = float(text)
    except Exception:
        return "2x"
    num = max(0.25, min(120.0, num))
    if abs(num - round(num)) < 0.0001:
        return f"{int(round(num))}x"
    return f"{num:.2f}".rstrip("0").rstrip(".") + "x"


def replay_speed_number(value: str) -> str:
    text = replay_speed_value(value).rstrip("x")
    return "1" if text == "real time" else text


def replay_speed_estimate_display(duration_seconds: int | float, speed: str) -> str:
    try:
        seconds = max(0.0, float(duration_seconds))
        multiplier = max(0.25, float(replay_speed_number(speed)))
    except Exception:
        seconds, multiplier = 0.0, 1.0
    total = int(round(seconds / multiplier))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def replay_size_ui_parts(value: str, default_value: str = "500", default_unit: str = "MB") -> tuple[str, str]:
    text = str(value or "").strip()
    if not text:
        return default_value, default_unit
    if text.lower() in ("0", "none", "no limit", "unlimited"):
        return "0", default_unit
    import re as _re
    m = _re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([kmgt]?i?b?)?$", text, flags=_re.I)
    if not m:
        return text, default_unit
    num = m.group(1)
    unit = (m.group(2) or default_unit).upper().replace("IB", "B")
    if unit in ("M", "MB"):
        unit = "MB"
    elif unit in ("G", "GB"):
        unit = "GB"
    else:
        unit = default_unit
    return num, unit


def replay_value_unit_picker(env_value: str, env_name: str, js_id: str, units: tuple[str, str], default_value: str, default_unit: str, duration: bool = False) -> str:
    if duration:
        num, unit = replay_duration_ui_parts(env_value, default_value, default_unit)
    else:
        num, unit = replay_size_ui_parts(env_value, default_value, default_unit)
    unit = unit.upper()
    selected = {u: " selected" if unit == u else "" for u in units}
    hidden_value = "0" if str(num).strip() == "0" else f"{num}{unit}"
    buttons = "".join(
        f'<button class="replay-btn replay-unit-btn{selected.get(u, "")}" type="button" data-replay-unit-group="{e(js_id)}" data-replay-unit="{e(u)}"><span class="replay-unit-light"></span>{e(u)}</button>'
        for u in units
    )
    return (
        f'<div class="replay-unit-row">'
        f'<input id="{e(js_id)}Value" name="{e(env_name)}_VALUE" value="{e(num)}" placeholder="0">'
        f'<input type="hidden" id="{e(js_id)}Unit" name="{e(env_name)}_UNIT" value="{e(unit)}">'
        f'<input type="hidden" id="{e(js_id)}Combined" name="{e(env_name)}" value="{e(hidden_value)}">'
        f'{buttons}</div>'
    )


def replay_duration_ui_parts(value: str, default_value: str = "6", default_unit: str = "H") -> tuple[str, str]:
    text = str(value or "").strip()
    if not text:
        return default_value, default_unit
    import re as _re
    m = _re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([dh])?$", text, flags=_re.I)
    if not m:
        return text, default_unit
    num = m.group(1)
    unit = (m.group(2) or default_unit).upper()
    if unit not in ("D", "H"):
        unit = default_unit
    return num, unit


def replay_source_env_name(source: str) -> str:
    return "TAKGW_REPLAY_RECORD_" + source.upper().replace("-", "_")


def replay_default_source_enabled(source: str, direct: dict, adsb: dict, external: dict) -> bool:
    master_external = bool_value(external.get("EXTERNAL_SOURCES_ENABLE", "false"))
    if source == "EUD_PLI":
        return bool_value(direct.get("DIRECT_FEED_ENABLE", "false"), False) or True
    if source == "ADSB":
        return bool_value(adsb.get("ADSB_ENABLE", "false"), False) and adsb.get("ADSB_OUTPUT", "direct-feed") != "disabled"
    if source == "AIS":
        return master_external and bool_value(external.get("EXTSRC_AIS_VESSELS_ENABLE", "false"), False)
    if source == "USGS":
        return master_external and bool_value(external.get("EXTSRC_USGS_EARTHQUAKES_ENABLE", "false"), False)
    if source == "NWS":
        return master_external and bool_value(external.get("EXTSRC_NWS_ALERTS_ENABLE", "false"), False)
    if source == "NIFC":
        return master_external and bool_value(external.get("EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE", "false"), False)
    if source == "FIRMS":
        return master_external and bool_value(external.get("EXTSRC_NASA_FIRMS_ENABLE", "false"), False)
    if source == "NHC":
        return master_external and bool_value(external.get("EXTSRC_NHC_ENABLE", "false"), False)
    return False


def replay_source_selected(source: str, replay: dict, direct: dict, adsb: dict, external: dict) -> bool:
    key = replay_source_env_name(source)
    if key in replay:
        return bool_value(replay.get(key), True)
    return replay_default_source_enabled(source, direct, adsb, external)


def replay_source_buttons(replay: dict, direct: dict, adsb: dict, external: dict) -> str:
    rows = []
    for source, label in (("EUD_PLI", "EUD PLI"), ("ADSB", "ADS-B"), ("AIS", "AIS"), ("NWS", "NWS"), ("NIFC", "NIFC"), ("FIRMS", "FIRMS"), ("USGS", "USGS"), ("NHC", "NHC")):
        selected = replay_source_selected(source, replay, direct, adsb, external)
        value = "true" if selected else "false"
        cls = "active" if selected else "inactive"
        key = replay_source_env_name(source)
        rows.append(f'<input type="hidden" name="{e(key)}" value="{value}"><button class="replay-btn replay-source-btn {cls}" type="button" data-replay-source="{e(key)}">{e(label)}</button>')
    return '<div class="replay-source-select" aria-label="Recording source selector">' + "".join(rows) + '</div>'


def replay_save_env_from_fields(fields) -> None:
    current = replay_merged_env()
    def val(name, default=""):
        return fields.get(name, current.get(name, default))

    def combined_unit_value(name: str, current_default: str, allowed_units: tuple[str, ...]) -> str:
        value = fields.get(f"{name}_VALUE", "").strip()
        unit = fields.get(f"{name}_UNIT", "").strip().upper()
        existing = current.get(name, current_default)
        if f"{name}_VALUE" not in fields:
            return val(name, existing)
        if not value:
            return existing
        if value == "0":
            return "0"
        if unit in allowed_units:
            return f"{value}{unit}"
        return existing

    retention = combined_unit_value("TAKGW_REPLAY_RETENTION", "6h", ("D", "H"))
    max_disk = combined_unit_value("TAKGW_REPLAY_MAX_DISK", "500MB", ("MB", "GB"))
    min_free = combined_unit_value("TAKGW_REPLAY_MIN_FREE", "1GB", ("MB", "GB"))

    values = {
        "TAKGW_REPLAY_RECORDING_ENABLE": val("TAKGW_REPLAY_RECORDING_ENABLE", "false"),
        "TAKGW_REPLAY_RECORDING_NAME": normalize_recording_name(val("TAKGW_REPLAY_RECORDING_NAME", "")),
        "TAKGW_REPLAY_PLAYBACK_ENABLE": val("TAKGW_REPLAY_PLAYBACK_ENABLE", "false"),
        "TAKGW_REPLAY_DIR": val("TAKGW_REPLAY_DIR", "/var/lib/tak-gateway/replay"),
        "TAKGW_REPLAY_RETENTION": retention,
        "TAKGW_REPLAY_MAX_DISK": max_disk,
        "TAKGW_REPLAY_MIN_FREE": min_free,
        "TAKGW_REPLAY_COMPRESS": "true",
        "TAKGW_REPLAY_DIRECT_INGEST_HOST": current.get("TAKGW_REPLAY_DIRECT_INGEST_HOST", "127.0.0.1"),
        "TAKGW_REPLAY_DIRECT_INGEST_PORT": current.get("TAKGW_REPLAY_DIRECT_INGEST_PORT", "4243"),
        "TAKGW_REPLAY_PLAYBACK_SPEED": replay_speed_value(val("TAKGW_REPLAY_PLAYBACK_SPEED", "2x")),
    }
    for source in ("EUD_PLI", "ADSB", "AIS", "USGS", "NWS", "NIFC", "FIRMS", "NHC"):
        key = replay_source_env_name(source)
        values[key] = val(key, current.get(key, "true"))
    replay_write_env(values)

def replay_period_gap_seconds(newer: dict, older: dict) -> int:
    """Return the real chronological gap between adjacent newest-first periods."""
    try:
        newer_start = replay_parse_time_input(str((newer or {}).get("start_utc") or ""))
        older_end = replay_parse_time_input(str((older or {}).get("end_utc") or ""))
        if newer_start is None or older_end is None:
            return 0
        return max(0, int(round((newer_start - older_end).total_seconds())))
    except Exception:
        return 0


def replay_gap_duration_display(total_seconds: int) -> str:
    seconds = max(0, int(total_seconds or 0))
    if seconds <= 0:
        return ""
    parts = []
    for unit_seconds, singular, plural in ((86400, "day", "days"), (3600, "hour", "hours"), (60, "minute", "minutes")):
        value, seconds = divmod(seconds, unit_seconds)
        if value:
            parts.append(f"{value} {singular if value == 1 else plural}")
    if seconds or not parts:
        parts.append(f"{seconds} {'second' if seconds == 1 else 'seconds'}")
    return " ".join(parts)


def replay_gap_row_html(newer: dict, older: dict) -> str:
    gap_seconds = replay_period_gap_seconds(newer, older)
    if gap_seconds <= 0:
        return ""
    label = replay_gap_duration_display(gap_seconds) + " gap"
    return f'<div class="replay-period-gap-row" data-replay-gap-row data-gap-seconds="{gap_seconds}" aria-label="{e(label)}"><span class="replay-period-gap-label">{e(label)}</span></div>'


def replay_mode_card_html(token: str) -> str:
    replay = replay_merged_env()
    replay_saved = replay_parse_env()
    status = replay_status_for_ui()
    direct = parse_env(DIRECT_ENV)
    adsb = parse_env(ADSB_ENV)
    external = parse_env(EXTERNAL_ENV)
    recording_on = bool_value(replay.get("TAKGW_REPLAY_RECORDING_ENABLE", "false"))
    recording_session = recording_session_status()
    recording_name = str((recording_session.get("name") if recording_on else "") or default_recording_name())
    playback_active = bool(status.get("playback_active"))
    rec_badge_class = "" if recording_on else " off"
    play_badge_class = "" if playback_active else " off"
    play_badge_text = "Playback Running" if playback_active else "Playback Off"
    windows = status.get("windows") or []
    periods = status.get("periods") or []
    display_periods = list(reversed(periods))
    period_rows = []
    if display_periods:
        for idx, item in enumerate(display_periods):
            start = str(item.get("start", ""))
            end = str(item.get("end", ""))
            display_start = str(item.get("display_start") or start)
            display_end = str(item.get("display_end") or end)
            size_display = str(item.get("size_display", ""))
            duration_display = str(item.get("duration_display", ""))
            chunks = item.get("chunk_count", "")
            start_utc = str(item.get("start_utc", ""))
            end_utc = str(item.get("end_utc", ""))
            custom_start = start.replace(" ", "T")
            custom_end = end.replace(" ", "T")
            selected = " selected" if idx == 0 else ""
            duration_seconds = int(item.get("duration_seconds") or 0)
            period_name = str(item.get("name") or display_start)
            parent_start = str(item.get("parent_start_utc") or start_utc)
            parent_end = str(item.get("parent_end_utc") or end_utc)
            safe_to_delete = bool(item.get("daily_chunk_safe"))
            delete_disabled_attr = "" if safe_to_delete else " disabled"
            period_rows.append(
                f'<div class="replay-period-row{selected}" data-replay-period-row data-start-utc="{e(start_utc)}" data-end-utc="{e(end_utc)}" data-parent-start-utc="{e(parent_start)}" data-parent-end-utc="{e(parent_end)}" data-chunk-safe="{int(safe_to_delete)}" data-custom-start="{e(custom_start)}" data-custom-end="{e(custom_end)}" data-duration-seconds="{e(str(duration_seconds))}" data-period-label="{e(period_name)}" data-size-display="{e(size_display)}">'
                f'<label class="replay-period-merge-check" title="Select recording"><input type="checkbox" class="replay-merge-select" aria-label="Select recording"></label>'
                f'<div class="replay-period-main"><strong>{e(period_name)}</strong><span>{e(display_start)} - {e(display_end)} · {e(duration_display)}</span></div>'
                f'<div class="replay-period-right"><div class="replay-period-meta">{e(size_display)}</div><div class="replay-period-actions"><button class="replay-period-rename" type="button" aria-label="Rename replay period" title="Rename">✎</button><button class="replay-period-delete-x" type="button" aria-label="Delete replay period" title="Delete"{delete_disabled_attr}>×</button></div></div>'
                f'<div class="replay-period-rename-row"><input class="replay-period-rename-input" maxlength="100" value="{e(period_name)}" aria-label="Recording name"><button class="replay-period-rename-save" type="button">Save</button><button class="replay-period-rename-cancel" type="button">Cancel</button></div>'
                f'</div>'
            )
            if idx + 1 < len(display_periods):
                gap_row = replay_gap_row_html(item, display_periods[idx + 1])
                if gap_row:
                    period_rows.append(gap_row)
        period_html = "\n".join(period_rows)
        custom_range_text = f'{periods[0].get("display_start", periods[0].get("start", ""))} - {periods[-1].get("display_end", periods[-1].get("end", ""))}'
    else:
        period_html = '<div class="replay-period-row" data-duration-seconds="0"><span></span><div class="replay-period-main"><strong>No replay data available yet</strong><span>Continuous recorded periods will appear here.</span></div><div class="replay-period-meta">0 B</div></div>'
        custom_range_text = "none"
    max_display = status.get("max_display", "No limit")
    used_display = status.get("used_display", "0 B")
    if status.get("max_bytes", 0):
        storage_text = f'{used_display} / {max_display}. Oldest chunk: {status.get("oldest_chunk", "") or "none"}. Newest chunk: {status.get("newest_chunk", "") or "none"}.'
        meter_width = max(0, min(100, float(status.get("used_percent") or 0)))
        meter_class = ""
    else:
        storage_text = f'{used_display} / No limit. Disk free: {status.get("disk_free_display", "unknown")}. Oldest chunk: {status.get("oldest_chunk", "") or "none"}. Newest chunk: {status.get("newest_chunk", "") or "none"}.'
        meter_width = 100
        meter_class = " unlimited"
    speed_label = replay_speed_value(replay.get("TAKGW_REPLAY_PLAYBACK_SPEED", "2x"))
    speed_number = replay_speed_number(speed_label)
    selected_duration_seconds = int(periods[0].get("duration_seconds") or 0) if periods else 0
    selected_estimated_playback = replay_speed_estimate_display(selected_duration_seconds, speed_label)
    selected_duration_display = periods[0].get("duration_display", "00:00:00") if periods else "00:00:00"
    playback_state_raw = status.get("playback_state") if isinstance(status.get("playback_state"), dict) else {}
    # Completed/stopped session data is retained on disk for diagnostics, but it
    # must never populate the live Replay controls after login or refresh.
    playback_state = playback_state_raw if playback_active else {}
    progress_percent = max(0, min(100, float(playback_state.get("progress_percent") or 0)))
    progress_percent_display = playback_state.get("progress_percent_display") or f"{int(round(progress_percent))}%"
    progress_current = playback_state.get("current_display") or "00:00:00"
    progress_total = playback_state.get("total_display") or selected_duration_display
    progress_speed = playback_state.get("speed") or speed_label
    progress_state_text = "Paused" if playback_state.get("paused") else ("Playing" if playback_active else "Stopped")
    progress_state_class = "" if playback_active else " off"
    playback_phase = str(playback_state.get("phase") or "")
    play_pause_is_pause = bool(playback_active and not playback_state.get("paused") and playback_phase == "playing")
    play_pause_mode = "pause" if play_pause_is_pause else "play"
    play_pause_action = "/replay-pause" if play_pause_is_pause else "/replay-resume"
    play_pause_label = "Pause" if play_pause_is_pause else "Play"
    transport_disabled = bool((not playback_active) or playback_phase in ("preparing", "clearing", "buffering", "seek_pending", "error"))
    transport_disabled_attr = " disabled" if transport_disabled else ""
    replay_notice = status.get("ui_notice") if isinstance(status.get("ui_notice"), dict) else {}
    replay_notice_text = str(replay_notice.get("message") or playback_state.get("phase_display") or progress_state_text)
    replay_notice_level = str(replay_notice.get("level") or "info")
    replay_notice_class = " error" if replay_notice_level == "error" else (" success" if replay_notice_level == "success" else "")
    cid = ui_card_id("Replay Mode")
    open_attr = " open" if ui_card_open(cid, True) else ""
    source_buttons = replay_source_buttons(replay_saved, direct, adsb, external)
    max_disk_picker = replay_value_unit_picker(replay.get('TAKGW_REPLAY_MAX_DISK', '500MB'), 'TAKGW_REPLAY_MAX_DISK', 'replayMaxDisk', ('MB', 'GB'), '500', 'MB')
    retention_picker = replay_value_unit_picker(replay.get('TAKGW_REPLAY_RETENTION', '6h'), 'TAKGW_REPLAY_RETENTION', 'replayRetention', ('D', 'H'), '6', 'H', duration=True)
    min_free_picker = replay_value_unit_picker(replay.get('TAKGW_REPLAY_MIN_FREE', '1GB'), 'TAKGW_REPLAY_MIN_FREE', 'replayMinFree', ('MB', 'GB'), '1', 'GB')
    custom_end_dt = dt.datetime.now().astimezone().replace(second=0, microsecond=0)
    custom_start_dt = custom_end_dt - dt.timedelta(minutes=30)
    custom_start_date = custom_start_dt.strftime("%Y-%m-%d")
    custom_start_time = custom_start_dt.strftime("%H:%M")
    custom_end_date = custom_end_dt.strftime("%Y-%m-%d")
    custom_end_time = custom_end_dt.strftime("%H:%M")
    custom_calendar_label = custom_end_dt.strftime("%B %Y")
    custom_calendar_year = custom_end_dt.year
    custom_calendar_month = custom_end_dt.month - 1
    custom_calendar_day = custom_end_dt.day
    period_index = status.get("period_index") if isinstance(status.get("period_index"), dict) else replay_period_index_status()
    index_rebuilding = bool(period_index.get("rebuild_in_progress") or period_index.get("state") == "rebuilding")
    index_button_text = "Rebuilding..." if index_rebuilding else "Rebuild Index"
    index_button_disabled = " disabled" if index_rebuilding else ""
    index_initial_message = str(period_index.get("rebuild_message") or "") if index_rebuilding else ""
    index_initial_class = " show" if index_initial_message else ""
    maintenance = status.get("maintenance") if isinstance(status.get("maintenance"), dict) else replay_maintenance_status()
    search_maintenance = maintenance.get("search_index") if isinstance(maintenance.get("search_index"), dict) else {}
    checkpoint_maintenance = maintenance.get("state_checkpoints") if isinstance(maintenance.get("state_checkpoints"), dict) else {}

    def _index_ui_state(state_value: str, ready: bool, running: bool = False, progress: float = 0.0) -> tuple[str, str]:
        state_name = str(state_value or "unknown").strip().lower()
        if ready or state_name in ("ready", "ready-with-warnings"):
            return "READY", "ready"
        if state_name in ("extending", "pruning"):
            return state_name.upper(), "working"
        if running or state_name in ("queued", "rebuilding", "updating"):
            suffix = f" · {max(0.0, min(100.0, float(progress or 0.0))):.1f}%" if progress else ""
            return f"REBUILDING{suffix}", "working"
        if state_name in ("error", "failed", "repair-required"):
            return "ERROR", "error"
        if state_name in ("missing", "not-built", "not_built"):
            return "NOT BUILT", "missing"
        return state_name.replace("_", " ").upper() or "UNKNOWN", "missing"

    def _status_time(value: object) -> str:
        text = str(value or "").strip()
        if not text:
            return "—"
        try:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.astimezone().strftime("%m/%d/%Y %I:%M %p")
        except Exception:
            return text

    period_label, period_class = _index_ui_state(
        str(period_index.get("state") or "unknown"), bool(period_index.get("ready")),
        bool(period_index.get("rebuild_in_progress")), float(period_index.get("rebuild_progress_percent") or 0.0),
    )
    search_progress = float(search_maintenance.get("progress_percent") or 0.0)
    search_label, search_class = _index_ui_state(
        str(search_maintenance.get("state") or "unknown"), bool(search_maintenance.get("ready")),
        bool(search_maintenance.get("running")), search_progress,
    )
    checkpoint_progress = float(checkpoint_maintenance.get("progress_percent") or 0.0)
    checkpoint_label, checkpoint_class = _index_ui_state(
        str(checkpoint_maintenance.get("state") or "unknown"), bool(checkpoint_maintenance.get("ready")),
        bool(checkpoint_maintenance.get("running")), checkpoint_progress,
    )
    search_progress_class = " show" if search_class == "working" else ""
    search_detail_class = " show" if search_class == "working" else ""
    checkpoint_progress_class = " show" if checkpoint_class == "working" else ""
    checkpoint_detail_class = " show" if checkpoint_class == "working" else ""
    search_chunks = int(search_maintenance.get("chunk_count") or 0)
    search_total_chunks = int(search_maintenance.get("total_chunk_count") or period_index.get("chunk_count") or 0)
    search_identity_count = int(search_maintenance.get("identity_count") or 0)
    search_alias_count = int(search_maintenance.get("alias_count") or 0)
    checkpoint_count = int(checkpoint_maintenance.get("checkpoint_count") or 0)
    search_last_successful = _status_time(search_maintenance.get("last_successful_at"))
    return f'''
<details class="card collapsible-card replay-card" data-card-id="{e(cid)}"{open_attr}>
<summary class="card-header"><span class="chev" aria-hidden="true"></span>
<div class="title-block"><div class="title-row"><h2>Replay Mode</h2><div class="replay-header-badges"><span id="replayHeaderRecordingBadge" class="replay-status-badge{rec_badge_class}"><span class="replay-dot"></span>Recording {'On' if recording_on else 'Off'}</span><span id="replayHeaderPlaybackBadge" class="replay-status-badge{play_badge_class}"><span class="replay-dot"></span>{e(play_badge_text)}</span></div></div>
<div class="card-desc">Record selected TAK Gateway sources and EUD PLI for later Direct Feed playback.</div></div></summary>
<div class="card-body"><div class="body-inner">
<div class="replay-layout">
  <div class="replay-panel">
    <div class="replay-panel-head"><div><h3>Recording</h3><p class="replay-panel-subtitle">Default selection follows currently enabled sources. Click a source to include or exclude it from replay recording.</p></div>{replay_bool_select("TAKGW_REPLAY_RECORDING_ENABLE", replay.get("TAKGW_REPLAY_RECORDING_ENABLE", "false"))}</div>
    <div class="grid">
      <div class="full"><label>Recording name</label><div class="replay-name-save-row"><input id="replayRecordingName" name="TAKGW_REPLAY_RECORDING_NAME" value="{e(recording_name)}" placeholder="{e(default_recording_name())}" maxlength="100"><button class="replay-btn" type="button" id="replayRecordingNameSave">Save</button></div><p class="help">Blank uses the date and time.</p></div>
      <div class="full"><label>Replay storage path</label><input name="TAKGW_REPLAY_DIR" value="{e(replay.get('TAKGW_REPLAY_DIR','/var/lib/tak-gateway/replay'))}"><p class="help">Storage location for replay chunks.</p></div>
      <div><label>Retention</label>{retention_picker}<p class="help">Choose days or hours.</p></div>
      <div><label>Max disk use</label>{max_disk_picker}<p class="help">Use 0 for no limit.</p></div>
      <div><label>Minimum free disk</label>{min_free_picker}<p class="help">Recording pauses below this free-space threshold.</p></div>
    </div>
    <div class="setup-note"><strong>Record sources:</strong> Select which currently available sources should be saved for replay. EUD PLI is included by default so replay can show team movement context.</div>
    {source_buttons}
    <label style="margin-top:14px;">Replay storage used</label>
    <div id="replayStorageMeter" class="replay-storage-meter{meter_class}"><span id="replayStorageFill" style="width:{meter_width:.1f}%"></span></div>
    <p class="help" id="replayStorageText">{e(storage_text)}</p>
  </div>

  <div class="replay-panel">
    <div class="replay-panel-head"><div><h3>Playback</h3><p class="replay-panel-subtitle">Select a 24-hour recording window for playback; select all days of two recordings to merge.</p></div></div>
    <div class="replay-period-toolbar"><label>Available replay data</label><button class="replay-select-all-button" type="button" id="replaySelectAll">Select All</button></div>
    <div class="replay-period-scroll-shell">
      <div class="replay-period-viewport" id="replayPeriodViewport"><div class="replay-period-list" id="replayPeriodList">{period_html}</div></div>
      <div class="replay-tak-scrollbar active" id="replayPeriodScrollbar"><div class="replay-tak-thumb" id="replayPeriodThumb"></div></div>
    </div>
    <div class="replay-merge-footer"><span class="replay-merge-selection" id="replayMergeSelection">Select recordings for delete or merge.</span><div class="replay-merge-actions"><button class="replay-merge-button replay-delete-selected-button" type="button" id="replayDeleteSelected" disabled>Delete Selected</button><button class="replay-merge-button replay-rebuild-button" type="button" id="replayRebuildIndex"{index_button_disabled}>{e(index_button_text)}</button><button class="replay-merge-button" type="button" id="replayMergeSelected">Merge Selected</button></div></div>
    <div class="replay-index-message{index_initial_class}" id="replayIndexMessage" role="status" aria-live="polite">{e(index_initial_message)}</div>
    <div class="replay-merge-message" id="replayMergeMessage" role="status" aria-live="polite"></div>
    <div class="replay-index-status-panel" id="replayIndexStatusPanel" aria-label="Replay index status">
      <div class="replay-index-status-head"><strong>Replay Index Status</strong><span class="replay-index-status-auto">Auto-refresh</span></div>
      <div class="replay-index-status-list">
        <div class="replay-index-status-row">
          <div class="replay-index-status-line"><span class="replay-index-status-label">Period Index</span><span id="replayPeriodIndexState" class="replay-index-state {e(period_class)}">{e(period_label)}</span></div>
        </div>
        <div class="replay-index-status-row">
          <div class="replay-index-status-line"><span class="replay-index-status-label">Search Index</span><span id="replaySearchIndexState" class="replay-index-state {e(search_class)}">{e(search_label)}</span></div>
          <div id="replaySearchIndexProgress" class="replay-index-progress{search_progress_class}"><span id="replaySearchIndexProgressFill" style="width:{max(0.0,min(100.0,search_progress)):.1f}%"></span></div>
          <div id="replaySearchIndexDetail" class="replay-index-status-detail{search_detail_class}"><span id="replaySearchIndexChunkText">{search_chunks:,} / {search_total_chunks:,} chunks</span><span id="replaySearchIndexIdentityText">{search_identity_count:,} identities</span></div>
        </div>
        <div class="replay-index-status-row">
          <div class="replay-index-status-line"><span class="replay-index-status-label">State Checkpoints</span><span id="replayStateCheckpointState" class="replay-index-state {e(checkpoint_class)}">{e(checkpoint_label)}</span></div>
          <div id="replayStateCheckpointProgress" class="replay-index-progress{checkpoint_progress_class}"><span id="replayStateCheckpointProgressFill" style="width:{max(0.0,min(100.0,checkpoint_progress)):.1f}%"></span></div>
          <div id="replayStateCheckpointDetail" class="replay-index-status-detail{checkpoint_detail_class}"><span id="replayStateCheckpointCountText">{checkpoint_count:,} checkpoints</span><span id="replayStateCheckpointMessage">{e(str(checkpoint_maintenance.get('message') or ''))}</span></div>
        </div>
      </div>
      <div class="replay-index-metrics">
        <div class="replay-index-metric"><span>Search aliases</span><strong id="replaySearchAliasCount">{search_alias_count:,}</strong></div>
        <div class="replay-index-metric"><span>Last successful</span><strong id="replaySearchLastSuccessful">{e(search_last_successful)}</strong></div>
      </div>
    </div>
    <div class="replay-custom-popup" id="replayCustomPopup">
      <div class="replay-custom-popup-header"><div><h4 class="replay-custom-popup-title">Custom Replay Window</h4><p class="replay-custom-popup-subtitle">Select a date range and exact playback times.</p></div><button class="replay-custom-close" type="button" id="replayCustomClose" aria-label="Close custom replay window" title="Close"><span class="close-glyph" aria-hidden="true">×</span></button></div>
      <div class="replay-custom-body">
        <div class="replay-split-layout">
          <div class="replay-calendar">
            <div class="replay-cal-head"><span class="replay-cal-arrow">‹</span><span>{e(custom_calendar_label)}</span><span class="replay-cal-arrow">›</span></div>
            <div class="replay-cal-week"><span>S</span><span>M</span><span>T</span><span>W</span><span>T</span><span>F</span><span>S</span></div>
            <div class="replay-cal-days" id="replayCalendarDays"></div>
          </div>
          <div class="replay-time-stack">
            <div class="replay-time-card"><h4>Start</h4><div class="replay-time-row"><div><label>Date</label><input id="replayCustomStartDate" type="date" value="{e(custom_start_date)}"></div><div><label>Time</label><input id="replayCustomStartTime" type="time" value="{e(custom_start_time)}"></div></div></div>
            <div class="replay-time-card"><h4>End</h4><div class="replay-time-row"><div><label>Date</label><input id="replayCustomEndDate" type="date" value="{e(custom_end_date)}"></div><div><label>Time</label><input id="replayCustomEndTime" type="time" value="{e(custom_end_time)}"></div></div></div>
            <p class="help" id="replayCustomDuration">Selected duration: -</p>
          </div>
        </div>
      </div>
      <div class="replay-custom-footer"><div class="help">Available replay data: <span id="replayCustomRangeText">{e(custom_range_text)}</span></div><div class="replay-custom-footer-actions"><button class="replay-btn" type="button" id="replayCustomCancel">Cancel</button><button class="replay-btn green" type="button" data-replay-action="/replay-start" name="replay_range" value="custom">Use Window</button></div></div>
      <input type="hidden" id="replayCustomStartCombined" name="TAKGW_REPLAY_CUSTOM_START">
      <input type="hidden" id="replayCustomEndCombined" name="TAKGW_REPLAY_CUSTOM_END">
    </div>
    <div class="replay-speed-box">
      <div class="replay-speed-head"><span>Speed</span><span class="replay-speed-note">Custom: number only</span></div>
      <input type="hidden" id="replaySpeedValueInput" name="TAKGW_REPLAY_PLAYBACK_SPEED" value="{e(speed_label)}">
      <div class="replay-speed-grid" id="replaySpeedPresetGrid">
        <button class="replay-speed-btn" type="button" data-replay-speed="1">1x</button>
        <button class="replay-speed-btn" type="button" data-replay-speed="2">2x</button>
        <button class="replay-speed-btn" type="button" data-replay-speed="5">5x</button>
        <button class="replay-speed-btn" type="button" data-replay-speed="10">10x</button>
        <button class="replay-speed-btn" type="button" data-replay-speed="15">15x</button>
        <button class="replay-speed-btn" type="button" data-replay-speed="30">30x</button>
      </div>
      <div class="replay-speed-custom-grid">
        <button class="replay-speed-btn" type="button" data-replay-speed="50">50x</button>
        <div class="replay-custom-speed-control">
          <input class="replay-custom-speed-input" id="replayCustomSpeedInput" type="number" value="{e(speed_number)}" min="0.25" max="120" step="0.25" inputmode="decimal" aria-label="Custom playback speed">
          <div class="replay-custom-speed-steppers" aria-hidden="true">
            <button class="replay-speed-stepper up" id="replaySpeedUp" type="button" title="Increase speed"></button>
            <button class="replay-speed-stepper down" id="replaySpeedDown" type="button" title="Decrease speed"></button>
          </div>
          <span class="replay-speed-suffix">x</span>
        </div>
      </div>
      <div class="replay-estimate-box">
        <div class="replay-estimate-line">Recording length: <strong id="replayEstimateDuration">{e(str(selected_duration_display))}</strong></div>
        <div class="replay-estimate-line emphasis" id="replayEstimateLine">Speed <strong>{e(speed_label)}</strong> · Estimated playback <strong>{e(selected_estimated_playback)}</strong></div>
      </div>
    </div>
    <div class="replay-progress-box">
      <div class="replay-card-status-message{replay_notice_class}" id="replayCardStatusMessage">{e(replay_notice_text)}</div>
      <div class="replay-progress-top"><div class="replay-progress-status"><strong id="replayProgressPlaying">Playing: {e(progress_current)} of {e(progress_total)}</strong><span id="replayProgressPercentText">Progress: {e(str(progress_percent_display))}</span><span id="replayProgressSpeedText">Speed: {e(str(progress_speed))}</span><span id="replayProgressEstimateText">Estimated playback: {e(replay_speed_estimate_display(playback_state.get("total_seconds") or selected_duration_seconds, progress_speed))}</span><span id="replayLoadText">Buffered ahead: {e(str(playback_state.get("buffer_ahead_display") or "00:00:00"))} · {e(str(playback_state.get("buffer_events") or 0))} events ready</span></div><span class="replay-progress-state{progress_state_class}" id="replayProgressState">{e(str(playback_state.get("phase_display") or progress_state_text))}</span></div>
      <div class="replay-progress-track" id="replayProgressTrack" title="Purple = buffered data · Green = played data · Click to seek"><span class="replay-progress-fill replay-buffer-fill" id="replayLoadFill" style="width:{max(0, min(100, float(playback_state.get('buffer_percent') or playback_state.get('load_percent') or 0))):.1f}%"></span><span class="replay-progress-fill replay-played-fill" id="replayProgressFill" style="width:{progress_percent:.1f}%"></span></div>
      <div class="replay-transport-actions"><div class="replay-segmented-transport" role="group" aria-label="Replay playback controls"><button id="replayBackButton" class="replay-transport-btn back" type="button" data-replay-action="/replay-back" title="Back 30 seconds of real playback time" aria-label="Back 30 seconds of real playback time"{transport_disabled_attr}><span class="replay-transport-icon replay-back30-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M12 5a7 7 0 1 1-6.2 3.75H3l3.7-3.7 3.7 3.7H7.9A5 5 0 1 0 12 7V5z"/></svg></span></button><button id="replayPlayPauseButton" class="replay-transport-btn play-pause" data-mode="{e(play_pause_mode)}" data-replay-action="{e(play_pause_action)}" type="button" title="{e(play_pause_label)}" aria-label="{e(play_pause_label)}"{transport_disabled_attr}><span class="replay-transport-icon replay-icon-play" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg></span><span class="replay-transport-icon replay-icon-pause" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M7 5h4v14H7zM13 5h4v14h-4z"/></svg></span></button></div></div>
    </div>
    <div class="setup-note"><strong>Playback Warning: TAK Gateway pauses live gateway output, clears known live gateway objects from connected Direct Feed clients, and displays replay data only until playback stops. To restore live data, you must click Stop Playback.</strong></div>
    <div class="replay-footer-actions"><div class="start-area"><button class="replay-btn green" type="button" data-replay-action="/replay-start" name="replay_range" value="selected">Start Playback</button><button class="replay-btn red" type="button" data-replay-action="/replay-stop">Stop Playback</button><button class="replay-btn red" type="button" data-replay-action="/replay-clear" data-replay-confirm="Clear all replay storage files? This cannot be undone.">Clear Replay Storage</button></div></div>
    <div class="replay-delete-modal" id="replayDeleteModal" role="dialog" aria-modal="true" aria-labelledby="replayDeleteTitle">
      <div class="replay-delete-dialog">
        <div class="replay-delete-dialog-header"><div class="replay-delete-warning-icon">!</div><div class="replay-delete-dialog-title"><h3 id="replayDeleteTitle">Delete replay data?</h3><p>This permanently deletes only the selected day's recorded chunks.</p></div></div>
        <div class="replay-delete-dialog-body"><div class="replay-delete-summary"><strong id="replayDeletePeriodLabel">Replay period</strong><span id="replayDeleteSizeLabel">Replay data will be deleted.</span></div><p class="warning-copy">This action cannot be undone. Active playback should be stopped before deleting retained replay data.</p></div>
        <div class="replay-delete-dialog-footer"><div class="left-note">Replay storage cleanup</div><div class="replay-delete-actions"><button class="replay-btn" type="button" id="replayDeleteCancel">Cancel</button><button class="replay-btn red" type="button" data-replay-action="/replay-delete-period">Delete Period</button></div></div>
      </div>
    </div>
    <input type="hidden" id="replaySelectedStart" name="TAKGW_REPLAY_SELECTED_START">
    <input type="hidden" id="replaySelectedEnd" name="TAKGW_REPLAY_SELECTED_END">
    <input type="hidden" id="replayDeleteStart" name="TAKGW_REPLAY_DELETE_START">
    <input type="hidden" id="replayDeleteEnd" name="TAKGW_REPLAY_DELETE_END">
    <input type="hidden" name="TAKGW_REPLAY_DELETE_VIEW" value="daily">
    <input type="hidden" id="replaySeekPercent" name="TAKGW_REPLAY_SEEK_PERCENT">
    <button type="button" id="replaySeekSubmit" data-replay-action="/replay-seek" style="display:none">Seek</button>
  </div>
</div>
</div></div></details>
'''

def update_interval_fields(cfg: dict, prefix: str, defaults: tuple[str, str, str, str]) -> str:
    dd, hh, mm, ss = defaults
    return f'''
<div><label>Update Days</label><input name="{prefix}_UPDATE_DAYS" value="{e(cfg.get(prefix + '_UPDATE_DAYS', dd))}"></div>
<div><label>Update Hours</label><input name="{prefix}_UPDATE_HOURS" value="{e(cfg.get(prefix + '_UPDATE_HOURS', hh))}"></div>
<div><label>Update Minutes</label><input name="{prefix}_UPDATE_MINUTES" value="{e(cfg.get(prefix + '_UPDATE_MINUTES', mm))}"></div>
<div><label>Update Seconds</label><input name="{prefix}_UPDATE_SECONDS" value="{e(cfg.get(prefix + '_UPDATE_SECONDS', ss))}"></div>
'''


def stale_time_fields(cfg: dict, prefix: str, defaults: tuple[str, str, str]) -> str:
    dd, hh, mm = defaults
    return f'''
<div><label>Stale Days</label><input name="{prefix}_STALE_DAYS" value="{e(cfg.get(prefix + '_STALE_DAYS', dd))}"></div>
<div><label>Stale Hours</label><input name="{prefix}_STALE_HOURS" value="{e(cfg.get(prefix + '_STALE_HOURS', hh))}"></div>
<div><label>Stale Minutes</label><input name="{prefix}_STALE_MINUTES" value="{e(cfg.get(prefix + '_STALE_MINUTES', mm))}"></div>
'''


def safe_int(value, default: int = 0) -> int:
    try:
        return int(float(str(value).strip()))
    except Exception:
        return default


def compact_update_group(cfg: dict, prefix: str, defaults: tuple[str, str, str, str]) -> str:
    dd, hh, mm, ss = defaults
    total_hours = safe_int(cfg.get(prefix + '_UPDATE_DAYS', dd), safe_int(dd)) * 24 + safe_int(cfg.get(prefix + '_UPDATE_HOURS', hh), safe_int(hh))
    minutes = safe_int(cfg.get(prefix + '_UPDATE_MINUTES', mm), safe_int(mm))
    return f"""
<div class="nhc-group"><div class="nhc-group-title">Update Interval</div>
<input type="hidden" name="{prefix}_UPDATE_DAYS" value="0">
<input type="hidden" name="{prefix}_UPDATE_SECONDS" value="0">
<div class="nhc-time-grid">
<div><label>Hours</label><input name="{prefix}_UPDATE_HOURS" value="{e(str(total_hours))}"></div>
<div><label>Minutes</label><input name="{prefix}_UPDATE_MINUTES" value="{e(str(minutes))}"></div>
</div>
</div>
"""


def compact_stale_group(cfg: dict, prefix: str, defaults: tuple[str, str, str]) -> str:
    dd, hh, mm = defaults
    total_hours = safe_int(cfg.get(prefix + '_STALE_DAYS', dd), safe_int(dd)) * 24 + safe_int(cfg.get(prefix + '_STALE_HOURS', hh), safe_int(hh))
    minutes = safe_int(cfg.get(prefix + '_STALE_MINUTES', mm), safe_int(mm))
    return f"""
<div class="nhc-group"><div class="nhc-group-title">Stale Time</div>
<input type="hidden" name="{prefix}_STALE_DAYS" value="0">
<div class="nhc-time-grid">
<div><label>Hours</label><input name="{prefix}_STALE_HOURS" value="{e(str(total_hours))}"></div>
<div><label>Minutes</label><input name="{prefix}_STALE_MINUTES" value="{e(str(minutes))}"></div>
</div>
</div>
"""


def compact_time_section(cfg: dict, prefix: str, update_defaults: tuple[str, str, str, str], stale_defaults: tuple[str, str, str]) -> str:
    return f"""
<div class="nhc-time-section">
{compact_update_group(cfg, prefix, update_defaults)}
{compact_stale_group(cfg, prefix, stale_defaults)}
</div>
"""


def nhc_test_center_latlon_value(cfg: dict) -> str:
    lat = str(cfg.get("EXTSRC_NHC_TEST_CENTER_LAT", "29.859597")).strip() or "29.859597"
    lon = str(cfg.get("EXTSRC_NHC_TEST_CENTER_LON", "-64.576780")).strip() or "-64.576780"
    return f"{lat}, {lon}"


def source_enabled_count(cfg: dict) -> int:
    keys = (
        "EXTSRC_USGS_EARTHQUAKES_ENABLE",
        "EXTSRC_NWS_ALERTS_ENABLE",
        "EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE",
        "EXTSRC_NASA_FIRMS_ENABLE",
        "EXTSRC_NHC_ENABLE",
        "EXTSRC_AIS_VESSELS_ENABLE",
    )
    return sum(1 for key in keys if str(cfg.get(key, "false")).lower() == "true")


def external_status_html(cfg: dict) -> str:
    enabled = str(cfg.get("EXTERNAL_SOURCES_ENABLE", "false")).lower() == "true"
    count = source_enabled_count(cfg)
    firms_key = cfg.get("EXTSRC_NASA_FIRMS_MAP_KEY", "")
    installed = service_exists("tak-external-sources.service")
    running = service_active("tak-external-sources.service")
    js = read_json_file(EXTERNAL_STATUS_FILE, {}) or {}
    state_raw = js.get("state", "")

    if running and state_raw == "configured-waiting-for-adapters":
        state, label = "untested", "Runtime Running"
        msg = js.get("message") or "External Sources runtime is running."
    elif running and state_raw:
        state = "not-configured" if state_raw in ("disabled", "enabled-no-sources") else "untested"
        label = str(state_raw).replace("-", " ").title()
        msg = js.get("message") or "External Sources runtime is running."
    elif installed and not running:
        state, label = "failed", "Service Stopped"
        msg = "tak-external-sources.service is installed but not running."
    elif not installed:
        state, label = "failed", "Service Missing"
        msg = "tak-external-sources.service is not installed yet."
    elif enabled and count:
        state, label = "untested", "Configured"
        msg = f"External Sources are configured in the web GUI. Enabled sources: {count}."
    else:
        state, label = "not-configured", "Disabled"
        msg = "External Sources are disabled or all individual source toggles are Off."

    return f'''
<div class="status-card status-{e(state)}">
  <div class="status-row"><span class="status-pill status-{e(state)}">{e(label)}</span><span class="status-title">External Sources</span></div>
  <div class="status-message">{e(msg)}</div>
  <div class="status-meta">Installed: {'Yes' if installed else 'No'} - Running: {'Yes' if running else 'No'} - Enabled Sources: {e(str(js.get('enabled_source_count', count)))} - NASA FIRMS MAP_KEY Configured: {'Yes' if firms_key else 'No'} - Center: EUD / Priority Chain</div>
</div>
'''




def external_source_status_by_id(status: dict, source_id: str) -> dict:
    sources = status.get("sources") if isinstance(status, dict) else []
    if isinstance(sources, list):
        for src in sources:
            if isinstance(src, dict) and src.get("id") == source_id:
                return src
    return {}


def parse_status_timestamp(value) -> dt.datetime | None:
    if not value:
        return None
    try:
        text = str(value).strip().replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return None


def age_label(value) -> str:
    parsed = parse_status_timestamp(value)
    if not parsed:
        return ""
    now = dt.datetime.now(dt.timezone.utc)
    seconds = max(0, int((now - parsed).total_seconds()))
    if seconds < 90:
        return "Updated just now"
    minutes = seconds // 60
    if minutes < 60:
        return f"Updated {minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"Updated {hours} hr ago"
    days = hours // 24
    return f"Updated {days} d ago"


def source_feature_count_text(source_id: str, src: dict) -> str:
    def intval(key: str) -> int:
        try:
            return int(src.get(key) or 0)
        except Exception:
            return 0
    count = intval("features_published")
    if source_id == "nws_alerts":
        count = intval("polygons_published") or count
        return f"{count} Alert{'s' if count != 1 else ''}"
    if source_id == "nifc_fire_perimeters":
        count = intval("incidents_published") or intval("gateway_data_incidents_published") or count
        return f"{count} Fire Incident{'s' if count != 1 else ''}"
    if source_id == "nasa_firms":
        fetched = intval("features_received")
        return f"{count} Published · {fetched} Fetched"
    if source_id == "nhc_tropical":
        storms = intval("active_storm_count") or len(src.get("storms") or [])
        return f"{storms} Storm{'s' if storms != 1 else ''}"
    if source_id == "ais_vessels":
        vessels = intval("vessels_published") or count
        return f"{vessels} Vessel{'s' if vessels != 1 else ''}"
    if source_id == "usgs_earthquakes":
        return f"{count} Event{'s' if count != 1 else ''}"
    return f"{count} Feature{'s' if count != 1 else ''}"


def format_source_cycle_duration(value) -> str:
    try:
        seconds = max(0.0, float(value))
    except Exception:
        return ""
    if seconds < 10:
        return f"{seconds:.1f}s"
    total = int(round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def source_cycle_timing_text(src: dict) -> str:
    state = str(src.get("state") or "").strip().lower()
    refreshing = bool(src.get("refreshing"))
    refresh_started = parse_status_timestamp(src.get("refresh_started_at"))
    started = parse_status_timestamp(src.get("cycle_started_at") or src.get("fetch_started_at"))
    completed = parse_status_timestamp(src.get("cycle_completed_at") or src.get("fetch_completed_at"))
    if refreshing and refresh_started:
        elapsed = max(0.0, (dt.datetime.now(dt.timezone.utc) - refresh_started).total_seconds())
        phase = str(src.get("refresh_state") or "refreshing").replace("-", " ").title()
        return f"{phase}: {format_source_cycle_duration(elapsed)} elapsed · last completed result retained"
    if src.get("last_refresh_error"):
        attempt_completed = parse_status_timestamp(src.get("last_attempt_completed_at") or src.get("refresh_failed_at"))
        if attempt_completed:
            age_seconds = max(0.0, (dt.datetime.now(dt.timezone.utc) - attempt_completed).total_seconds())
            return f"Last attempt failed {format_source_cycle_duration(age_seconds)} ago · last completed result retained"
        return "Last attempt failed · last completed result retained"
    if state in ("fetching", "building") and started:
        elapsed = max(0.0, (dt.datetime.now(dt.timezone.utc) - started).total_seconds())
        return f"Current cycle: {format_source_cycle_duration(elapsed)} elapsed"
    duration = src.get("total_cycle_duration_seconds")
    if duration not in (None, ""):
        fetch = format_source_cycle_duration(src.get("fetch_duration_seconds")) if src.get("fetch_duration_seconds") not in (None, "") else ""
        processing = format_source_cycle_duration(src.get("processing_duration_seconds")) if src.get("processing_duration_seconds") not in (None, "") else ""
        publication = format_source_cycle_duration(src.get("publication_duration_seconds")) if src.get("publication_duration_seconds") not in (None, "") else ""
        breakdown = ", ".join(filter(None, [f"fetch {fetch}" if fetch else "", f"process {processing}" if processing else "", f"publish {publication}" if publication else ""]))
        suffix = f" ({breakdown})" if breakdown else ""
        return f"Last fetch + prepare: {format_source_cycle_duration(duration)}{suffix}"
    if completed and started:
        elapsed = max(0.0, (completed - started).total_seconds())
        return f"Last fetch + prepare: {format_source_cycle_duration(elapsed)}"
    return "No completed cycle yet"


def source_status_header_html(status: dict, source_id: str) -> str:
    src = external_source_status_by_id(status, source_id)
    if not src:
        return ""
    # Enabled/disabled is already represented by the toggle and light. Avoid a redundant On/Off pill.
    if not bool(src.get("enabled")):
        return ""
    state = str(src.get("state") or "").strip().lower()
    test_mode = bool(src.get("test_mode")) or state.startswith("test-sample")

    css_class = "warning"
    label = "Waiting"
    if state in ("publishing", "test-sample-publishing"):
        css_class = "ok"
        label = "OK"
        if test_mode:
            label += " · Simulation"
        label += f" · {source_feature_count_text(source_id, src)}"
    elif state.startswith("ok-no-") or state in ("ok-no-results",):
        # A clean fetch with zero matching results is healthy, so use the green OK chip.
        css_class = "ok"
        if source_id == "nasa_firms":
            label = "OK · " + source_feature_count_text(source_id, src)
        elif source_id == "ais_vessels":
            label = "OK · No Vessels"
        else:
            label = "OK · No Results"
        if test_mode:
            label = "OK · Simulation · No Results"
    elif state == "error":
        css_class = "error"
        label = "ERROR"
    elif state == "degraded":
        css_class = "degraded"
        label = "DEGRADED"
        count_text = source_feature_count_text(source_id, src)
        if not count_text.startswith("0 "):
            label += f" · {count_text}"
    elif state in ("fetching",):
        css_class = "warning"
        label = "Fetching"
    elif state in ("no-center",):
        css_class = "warning"
        label = "Waiting for Center"
    elif state in ("missing-map-key",):
        css_class = "warning"
        label = "Needs MAP_KEY"
    elif state in ("missing-api-key",):
        css_class = "warning"
        label = "Needs API Key"
    elif state in ("configured-waiting-for-adapter", "enabled-waiting-for-first-fetch", "enabled"):
        css_class = "warning"
        if state == "configured-waiting-for-adapter":
            label = "Adapter Not Active"
        elif state == "enabled-waiting-for-first-fetch":
            label = "Waiting for First Fetch"
        else:
            label = "Waiting"
    elif state:
        css_class = "warning"
        label = state.replace("-", " ").title()

    if bool(src.get("refreshing")) and "REFRESHING" not in label:
        label += " · REFRESHING"

    updated = src.get("last_attempt_completed_at") or src.get("refresh_failed_at") or src.get("last_fetch") or src.get("last_success") or src.get("refresh_started_at") or status.get("updated_at")
    age = age_label(updated)
    age_html = f'<span class="source-status-meta">{e(age)}</span>' if age else ""
    timing = source_cycle_timing_text(src)
    timing_html = f'<span class="source-cycle-timing">{e(timing)}</span>' if timing else ""
    return f'<span class="source-header-status"><span class="source-status-pill {e(css_class)}">{e(label)}</span>{age_html}{timing_html}</span>'

def shapely_available_gui(status: dict) -> tuple[bool, str]:
    if "shapely_available" in status:
        ok = bool(status.get("shapely_available"))
        return ok, str(status.get("shapely_import_error") or "")
    try:
        import shapely  # noqa: F401
        return True, ""
    except Exception as exc:
        return False, str(exc)


def shapely_warning_html(source_name: str, missing_text: str, status: dict) -> str:
    ok, err = shapely_available_gui(status)
    if ok:
        return ""
    extra = f" Error: {err}" if err else ""
    return f'<div class="setup-note"><strong>Warning:</strong> Shapely is not available. {e(missing_text)}{e(extra)}</div>'



def smoke_status_details_html(status: dict) -> str:
    if not isinstance(status, dict) or not status:
        return ''
    parts = []
    def add(label: str, value) -> None:
        if value is not None and value != '':
            parts.append(f"{e(label)}: {e(str(value))}")
    add('State', status.get('state'))
    add('Center', status.get('center_source'))
    add('Display Mode', status.get('display_mode'))
    add('Source polygons', status.get('polygons_total_fetched'))
    add('In range', status.get('polygons_in_range'))
    add('AirNow monitors', status.get('airnow_points_in_range'))
    selected = status.get('selected_source') if isinstance(status.get('selected_source'), dict) else {}
    if selected:
        add('Selected source', selected.get('source_type'))
        add('Archive date', selected.get('archive_date'))
        add('Latest report UTC', selected.get('latest_report_utc'))
        add('Fallback age hours', selected.get('fallback_age_hours'))
    add('Lookback hours', status.get('archive_fallback_lookback_hours'))
    add('Updated', status.get('updated_at'))
    if not parts:
        return ''
    return '<div class="status-meta">' + ' - '.join(parts) + '</div>'



def smoke_tile_status_html(tile_status: dict) -> str:
    if not isinstance(tile_status, dict) or not tile_status:
        return ''
    last = tile_status.get('last_tile') if isinstance(tile_status.get('last_tile'), dict) else {}
    parts = []
    def add(label: str, value) -> None:
        if value is not None and value != '':
            parts.append(f"{e(label)}: {e(str(value))}")
    add('Tile requests', tile_status.get('tile_request_count'))
    add('Rendered', tile_status.get('tile_render_count'))
    add('Cache hits', tile_status.get('tile_cache_hit_count'))
    add('Blank', tile_status.get('tile_blank_count'))
    add('Exceptions', tile_status.get('tile_exception_count'))
    if last:
        add('Last z/x/y', f"{last.get('z')}/{last.get('x')}/{last.get('y')}")
        add('Last reason', last.get('reason'))
    if not parts:
        return ''
    return '<p class="help"><strong>Smoke tile diagnostics:</strong> ' + ' - '.join(parts) + '</p>'


def smoke_source_attempts_html(status: dict) -> str:
    attempts = status.get('source_attempts') if isinstance(status, dict) else []
    if not isinstance(attempts, list) or not attempts:
        return ''
    rows = []
    for item in attempts[:6]:
        if not isinstance(item, dict):
            continue
        label = item.get('source_type') or 'source'
        count = item.get('polygons')
        raw = item.get('raw_polygons')
        archive_date = item.get('archive_date') or ''
        err = item.get('error') or ''
        suffix = f" ({archive_date})" if archive_date else ''
        msg = f"{label}{suffix}: {count} polygons"
        if raw not in (None, '') and raw != count:
            msg += f" / {raw} raw"
        if err:
            msg += f" - {err}"
        rows.append(e(msg))
    if not rows:
        return ''
    return '<p class="help"><strong>Smoke source attempts:</strong> ' + ' | '.join(rows) + '</p>'


AIS_FILTER_ORDER_GUI = ("merchant", "cargo", "oil", "passenger", "ferry", "fishing", "trawler", "drifter", "dredge", "tug", "towing", "law", "leisure", "hovercraft")
AIS_FILTER_LABELS_GUI = {
    "merchant": "Merchant",
    "cargo": "Cargo",
    "oil": "Oil",
    "passenger": "Passenger",
    "ferry": "Ferry",
    "fishing": "Fishing",
    "trawler": "Trawler",
    "drifter": "Drifter",
    "dredge": "Dredge",
    "tug": "Tug",
    "towing": "Towing",
    "law": "Law",
    "leisure": "Leisure",
    "hovercraft": "Hovercraft",
}
AIS_FILTER_ALIAS_GUI = {
    "": "all", "all": "all", "none": "none", "off": "none",
    "merchant": "merchant", "cargo": "cargo", "oil": "oil", "tanker": "oil", "oiltanker": "oil", "oil_tanker": "oil",
    "passenger": "passenger", "ferry": "ferry", "fishing": "fishing", "trawler": "trawler", "drifter": "drifter",
    "dredge": "dredge", "tug": "tug", "towing": "towing", "law": "law", "le": "law", "lawenforcement": "law", "law_enforcement": "law",
    "leisure": "leisure", "hovercraft": "hovercraft",
}
AIS_FILTER_GROUPS_GUI = (
    ("Commercial", ("merchant", "cargo", "oil", "passenger", "ferry")),
    ("Workboats", ("dredge", "tug", "towing", "trawler", "drifter")),
    ("Fishing", ("fishing",)),
    ("Other", ("law", "leisure", "hovercraft")),
)

def normalize_ais_filter_storage_gui(value) -> str:
    raw_parts = str(value if value is not None else "all").replace(";", ",").split(",")
    selected = []
    explicit_none = False
    for part in raw_parts:
        key = str(part or "").strip().lower().replace("-", "_").replace(" ", "_")
        canonical = AIS_FILTER_ALIAS_GUI.get(key, "")
        if canonical == "all":
            return "all"
        if canonical == "none":
            explicit_none = True
            continue
        if canonical and canonical not in selected:
            selected.append(canonical)
    if selected:
        ordered = [key for key in AIS_FILTER_ORDER_GUI if key in selected]
        ordered.extend([key for key in selected if key not in ordered])
        return ",".join(ordered)
    return "none" if explicit_none else "all"

def ais_filter_selected_set_gui(value) -> set[str]:
    stored = normalize_ais_filter_storage_gui(value)
    if stored == "all":
        return set(AIS_FILTER_ORDER_GUI)
    if stored == "none":
        return set()
    return {part for part in stored.split(",") if part in AIS_FILTER_ORDER_GUI}

def ais_vessel_filter_html(cfg: dict) -> str:
    selected = ais_filter_selected_set_gui(cfg.get("EXTSRC_AIS_VESSELS_FILTER", "all"))
    cards = []
    for group_label, keys in AIS_FILTER_GROUPS_GUI:
        selected_count = sum(1 for key in keys if key in selected)
        chips = []
        for key in keys:
            checked = " checked" if key in selected else ""
            label = AIS_FILTER_LABELS_GUI.get(key, key.title())
            chips.append(f'<label class="ais-chip"><input type="checkbox" name="EXTSRC_AIS_VESSELS_FILTER" value="{e(key)}"{checked}><span class="ais-chip-label">{e(label)}</span></label>')
        cards.append(f'<div class="ais-category-card"><div class="ais-category-head"><strong>{e(group_label)}</strong><span class="ais-category-count" data-ais-group-count>{selected_count} of {len(keys)}</span></div><div class="ais-category-items">{"".join(chips)}</div></div>')
    selected_total = len(selected)
    summary = "All vessel types selected" if selected_total == len(AIS_FILTER_ORDER_GUI) else ("No vessel types selected" if selected_total == 0 else f"{selected_total} of {len(AIS_FILTER_ORDER_GUI)} vessel types selected")
    return f"""<div class="ais-filter-box" data-ais-filter-box>
<div class="ais-filter-head"><span class="ais-filter-title">AIS Vessel Type Filter</span><div class="ais-filter-actions"><button type="button" class="ais-select-all">All</button><button type="button" class="ais-select-none">None</button></div></div>
<input type="hidden" name="EXTSRC_AIS_VESSELS_FILTER" value="none">
<div class="ais-category-grid">{"".join(cards)}</div>
<div class="ais-filter-summary" data-ais-filter-summary>{e(summary)}</div>
</div>"""

def ais_diagnostics_html(status: dict) -> str:
    src = external_source_status_by_id(status, "ais_vessels")
    if not src or not bool(src.get("enabled")):
        return '<div class="nhc-group ais-diagnostics"><div class="nhc-group-title">AIS Status</div><p class="help">AIS is disabled.</p></div>'
    state = str(src.get("state") or "").strip().lower()
    diagnostic = str(src.get("diagnostic_message") or src.get("message") or src.get("last_error") or "Waiting for the first AIS connection attempt.")
    message_class = "ok" if state in ("publishing", "ok-no-vessels") else ""
    last_success = str(src.get("last_successful_connection") or src.get("last_success") or "")
    last_attempt = str(src.get("last_attempt") or src.get("last_fetch") or "")
    next_retry = str(src.get("next_retry_at") or "")
    attempt = int(src.get("retry_backoff_attempt") or 0)
    cached_count = int(src.get("cached_vessels_count") or 0)
    retained = bool(src.get("cached_vessels_retained"))
    retained_until = str(src.get("cached_vessels_retained_until") or "")
    cached_text = "None"
    if cached_count:
        cached_text = f"{cached_count} retained until {retained_until}" if retained and retained_until else f"{cached_count} cached; stale expiry reached"
    retry_text = next_retry or ("Normal update interval" if state in ("publishing", "ok-no-vessels") else "Not scheduled")
    provider_rows = []
    providers = src.get("providers") if isinstance(src.get("providers"), dict) else {}
    for key, label in (("aisstream", "AISstream.io"), ("openwaters", "Open Waters AIScast")):
        info = providers.get(key) if isinstance(providers.get(key), dict) else {}
        if not providers:
            continue
        provider_state = "Connected" if info.get("connected") else str(info.get("state") or "Waiting").replace("-", " ").title()
        last_message = str(info.get("last_received") or "No reports yet")
        count = int(info.get("positions") or 0)
        provider_error = str(info.get("last_error") or "")
        provider_rows.append(f'<div class="ais-diagnostic-row"><span>{e(label)}</span><strong>{e(provider_state)} · {count} reports</strong></div>'
                             f'<div class="ais-diagnostic-row"><span>Last message</span><strong>{e(last_message)}</strong></div>' +
                             (f'<div class="ais-diagnostic-row"><span>Provider warning</span><strong>{e(provider_error)}</strong></div>' if provider_error else ''))
    provider_html = "".join(provider_rows)
    return f'''<div class="nhc-group ais-diagnostics">
<div class="nhc-group-title">Connection Status</div>
<div class="ais-diagnostic-message {e(message_class)}">{e(diagnostic)}</div>
<div class="ais-diagnostic-grid">
<div class="ais-diagnostic-row"><span>Last successful connection</span><strong>{e(last_success or "None yet")}</strong></div>
<div class="ais-diagnostic-row"><span>Last attempt</span><strong>{e(last_attempt or "None yet")}</strong></div>
<div class="ais-diagnostic-row"><span>Next retry</span><strong>{e(retry_text)}</strong></div>
<div class="ais-diagnostic-row"><span>Backoff attempt</span><strong>{e(str(attempt))}</strong></div>
<div class="ais-diagnostic-row"><span>Cached vessels</span><strong>{e(cached_text)}</strong></div>
{provider_html}
</div>
</div>'''


NWS_RASTER_CELL_PRESETS_GUI = (
    ("125", "125 m - Highest Detail"),
    ("200", "200 m - High Detail"),
    ("250", "250 m - Balanced Detail"),
    ("300", "300 m - Recommended"),
    ("500", "500 m - Fastest"),
)
NWS_RASTER_CELL_VALUES_GUI = {value for value, _label in NWS_RASTER_CELL_PRESETS_GUI}

NWS_POLYGON_EXTENT_PRESETS_GUI = (
    ("clip-range", "Clip to Range - Recommended"),
    ("full-original", "Full Original Shape"),
)
NWS_POLYGON_EXTENT_VALUES_GUI = {value for value, _label in NWS_POLYGON_EXTENT_PRESETS_GUI}


def normalize_nws_raster_cell_size_gui(value: str) -> str:
    text = str(value or "").strip()
    return text if text in NWS_RASTER_CELL_VALUES_GUI else "300"


def normalize_nws_polygon_extent_mode_gui(value: str) -> str:
    text = str(value or "").strip().lower()
    return text if text in NWS_POLYGON_EXTENT_VALUES_GUI else "clip-range"


def write_nws_rebuild_request(
    *,
    reason: str,
    raster_cell_meters: str = "",
    polygon_extent_mode: str = "",
) -> None:
    ensure_dirs()
    payload = {
        "reason": str(reason or "configuration-change"),
        "requested_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    if raster_cell_meters:
        payload["raster_cell_meters"] = int(
            normalize_nws_raster_cell_size_gui(raster_cell_meters)
        )
    if polygon_extent_mode:
        payload["polygon_extent_mode"] = normalize_nws_polygon_extent_mode_gui(
            polygon_extent_mode
        )
    tmp = NWS_REBUILD_REQUEST_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, sort_keys=True) + "\n")
    os.replace(tmp, NWS_REBUILD_REQUEST_FILE)


def external_sources_card_html(cfg: dict) -> str:
    firms_configured = "Yes" if cfg.get("EXTSRC_NASA_FIRMS_MAP_KEY", "") else "No"
    ais_key_configured = "Yes" if cfg.get("EXTSRC_AIS_VESSELS_API_KEY", "") else "No"
    ais_watchlist_text = "\n".join(read_ais_watchlist())
    firms_sensor_value = str(cfg.get("EXTSRC_NASA_FIRMS_SENSOR", "VIIRS_NOAA20_NRT")).strip().upper()
    if firms_sensor_value in ("VIIRS", "VIIRS_NRT", "VIIRS_SNPP", "SNPP"):
        firms_sensor_value = "VIIRS_SNPP_NRT"
    if firms_sensor_value not in ("VIIRS_NOAA20_NRT", "VIIRS_NOAA21_NRT", "VIIRS_SNPP_NRT", "MODIS_NRT"):
        firms_sensor_value = "VIIRS_NOAA20_NRT"
    firms_confidence_value = str(cfg.get("EXTSRC_NASA_FIRMS_CONFIDENCE", "nominal")).strip().lower()
    if firms_confidence_value not in ("low", "nominal", "high"):
        firms_confidence_value = "nominal"
    status = read_json_file(EXTERNAL_STATUS_FILE, {}) or {}
    nws_raster_cell_value = normalize_nws_raster_cell_size_gui(
        cfg.get("EXTSRC_NWS_ALERTS_RASTER_CELL_METERS", "300")
    )
    nws_polygon_extent_value = normalize_nws_polygon_extent_mode_gui(
        cfg.get("EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE", "clip-range")
    )
    ais_diagnostics = ais_diagnostics_html(status)
    nws_shapely_warning = shapely_warning_html("NWS Weather Alerts", "NWS polygon merge/dissolve is disabled, so adjacent same-alert zones may appear as separate polygons.", status)
    nifc_shapely_warning = shapely_warning_html("NIFC Fire Perimeters", "NIFC geometry validation/adaptive simplification is limited, so complex or invalid fire perimeters may be skipped.", status)
    return f'''
{collapsible_card_start("External Sources", "External source feeds with always-visible enable status.", bool_select("EXTERNAL_SOURCES_ENABLE", cfg.get("EXTERNAL_SOURCES_ENABLE", "false")), bool_value(cfg.get("EXTERNAL_SOURCES_ENABLE", "false")), open=True, extra_class="source-card")}
<p class="help">Configure live TAK external source feeds including USGS Earthquakes, NWS Weather Alerts, NIFC/WFIGS Fire Perimeters, NASA FIRMS Heat Detections, NOAA NHC Tropical Cyclones, and AIS Vessels. AIS vessels use fixed upright vessel badges: light green for standard vessels and purple for law-enforcement vessels. Icons are not rotated by heading/course. Source status is shown inside each individual source header.</p>
<div class="grid">
<div><label>Output Mode</label>{option_select("EXTERNAL_SOURCES_OUTPUT", cfg.get("EXTERNAL_SOURCES_OUTPUT", "direct-feed"), [("tak-server","TAK Server / OTS Only"),("direct-feed","Direct EUD Feed Only"),("failover-direct-feed","Failover to Direct EUD Feed"),("disabled","Disabled")], "direct-feed")}</div>
<div><label>Center</label><input value="EUD / Priority Chain" readonly><input type="hidden" name="EXTERNAL_SOURCES_CENTER_SOURCE" value="eud-priority-chain"></div>
<div><label>Default Range, miles</label><input name="EXTERNAL_SOURCES_DEFAULT_RANGE_MILES" value="{e(cfg.get('EXTERNAL_SOURCES_DEFAULT_RANGE_MILES','100'))}"></div>
</div>
<hr>
{compact_time_section(cfg, "EXTERNAL_SOURCES_DEFAULT", ("0","0","15","0"), ("0","2","0"))}

{collapsible_source_start("USGS Earthquakes", "Earthquake point layer filtered by magnitude, range, and timeframe.", bool_select("EXTSRC_USGS_EARTHQUAKES_ENABLE", cfg.get("EXTSRC_USGS_EARTHQUAKES_ENABLE","false")), bool_value(cfg.get("EXTSRC_USGS_EARTHQUAKES_ENABLE","false")), open=True, status_html=source_status_header_html(status, "usgs_earthquakes"))}
<p class="help">Earthquake point layer. Future display target: size/severity marker based on magnitude. Remarks: magnitude, depth, place, time, and tsunami flag when present.</p>
<div class="grid">
{text_input("EXTSRC_USGS_EARTHQUAKES_RANGE_MILES", "Range Radius (mi)", cfg.get("EXTSRC_USGS_EARTHQUAKES_RANGE_MILES","250"))}
{text_input("EXTSRC_USGS_EARTHQUAKES_MIN_MAGNITUDE", "Minimum Magnitude", cfg.get("EXTSRC_USGS_EARTHQUAKES_MIN_MAGNITUDE","2.5"))}
{text_input("EXTSRC_USGS_EARTHQUAKES_TIMEFRAME_HOURS", "Timeframe Hours", cfg.get("EXTSRC_USGS_EARTHQUAKES_TIMEFRAME_HOURS","24"))}
{text_input("EXTSRC_USGS_EARTHQUAKES_MAX_FEATURES", "Max Events", cfg.get("EXTSRC_USGS_EARTHQUAKES_MAX_FEATURES","100"))}
</div>
{compact_time_section(cfg, "EXTSRC_USGS_EARTHQUAKES", ("0","0","5","0"), ("1","0","0"))}
{collapsible_close()}

{collapsible_source_start("NWS Weather Alerts", "Active alert polygons with severity threshold filtering.", bool_select("EXTSRC_NWS_ALERTS_ENABLE", cfg.get("EXTSRC_NWS_ALERTS_ENABLE","false")), bool_value(cfg.get("EXTSRC_NWS_ALERTS_ENABLE","false")), open=True, status_html=source_status_header_html(status, "nws_alerts"))}
<p class="help">Live NWS active alert layer. Publishes matching alert geometry as TAK polygon/freeform shapes from inline NWS geometry or resolved affected-zone geometry. Polygon fill is 90% transparent and labels are center-only. Polygons with at least 80% same-area coverage are combined into one shared extent, including across different hazards; the most severe active hazard controls the color.</p>
{nws_shapely_warning}
<div class="nws-settings-grid">
{text_input("EXTSRC_NWS_ALERTS_RANGE_MILES", "Range Radius (mi)", cfg.get("EXTSRC_NWS_ALERTS_RANGE_MILES","100"))}
<div><label>Minimum Severity</label>{option_select("EXTSRC_NWS_ALERTS_MIN_SEVERITY", cfg.get("EXTSRC_NWS_ALERTS_MIN_SEVERITY","Advisory"), (("Advisory", "Advisory"), ("Watch", "Watch"), ("Warning", "Warning"), ("Emergency", "Emergency")), "Advisory")}</div>
{text_input("EXTSRC_NWS_ALERTS_MAX_FEATURES", "Max Alerts", cfg.get("EXTSRC_NWS_ALERTS_MAX_FEATURES","100"))}
<div><label>Raster Cell Size</label><select class="auto-apply-select" name="EXTSRC_NWS_ALERTS_RASTER_CELL_METERS" data-auto-apply-message="NWS raster cell size saved; NWS-only rebuild requested.">{''.join(f'<option value="{e(value)}" {"selected" if nws_raster_cell_value == value else ""}>{e(label)}</option>' for value, label in NWS_RASTER_CELL_PRESETS_GUI)}</select><p class="help">Smaller cells can require a lot of CPU/RAM.</p></div>
</div>
<div class="nws-polygon-extent-row">
<div><label>Polygon Extent</label><select class="auto-apply-select" name="EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE" data-auto-apply-message="NWS polygon extent saved; NWS-only rebuild requested.">{''.join(f'<option value="{e(value)}" {"selected" if nws_polygon_extent_value == value else ""}>{e(label)}</option>' for value, label in NWS_POLYGON_EXTENT_PRESETS_GUI)}</select></div>
<p class="help nws-extent-note">Clip to Range cuts displayed polygons at the configured radius plus smoothing halo. Full Original Shape keeps the complete NWS extent after range selection; Gaussian smoothing and display merging still apply, and large zones can require substantially more CPU/RAM.</p>
</div>
{compact_time_section(cfg, "EXTSRC_NWS_ALERTS", ("0","0","5","0"), ("0","2","0"))}
{collapsible_close()}

{collapsible_source_start("NIFC Fire Perimeters", "Current WFIGS wildfire perimeters with manual center support.", bool_select("EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE", cfg.get("EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE","false")), bool_value(cfg.get("EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE","false")), open=True, status_html=source_status_header_html(status, "nifc_fire_perimeters"))}
<p class="help">Live NIFC/WFIGS Current Interagency Fire Perimeters. Repairs and dissolves same-incident geometry, fills interior holes, filters individual polygon components under 10 acres, publishes one logical Polygon/MultiPolygon per incident, and shows one label on the largest polygon for each normalized fire name. Stale time is measured from the WFIGS perimeter update timestamp—not from each Gateway refresh—so expired source records are removed before publication. Uses geometryPrecision=5 and a hard 1000-mile range cap.</p>
{nifc_shapely_warning}
<div class="setup-note"><strong>Range warning:</strong> WFIGS/ArcGIS has a 2000 record max. Keep range reasonable, or set a manual center near the area of interest, to stay under the service limit. TAK Gateway caps NIFC range at 1000 miles.</div>
<div class="grid">
{text_input("EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES", "Range Radius (mi)", cfg.get("EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES","200"), "Runtime cap: 1000 miles.")}
{text_input("EXTSRC_NIFC_FIRE_PERIMETERS_CENTER_LATLON", "Manual Center Lat/Lon", cfg.get("EXTSRC_NIFC_FIRE_PERIMETERS_CENTER_LATLON",""), "Optional. Enter as 34.000000,-118.000000. This manual point is used when NIFC is not selected in the Priority Chain card; when NIFC is selected, the resolved Priority Chain center is authoritative.")}
<div><label>Include Prescribed Fires</label>{option_select("EXTSRC_NIFC_FIRE_PERIMETERS_INCLUDE_PRESCRIBED", cfg.get("EXTSRC_NIFC_FIRE_PERIMETERS_INCLUDE_PRESCRIBED","false"), (("false", "False - wildfire only"), ("true", "True - wildfire and prescribed fire perimeters")), "false")}<p class="help">Controls whether prescribed fire perimeters are included with wildfire perimeters.</p></div>
{text_input("EXTSRC_NIFC_FIRE_PERIMETERS_MAX_FEATURES", "Max Fire Incidents", cfg.get("EXTSRC_NIFC_FIRE_PERIMETERS_MAX_FEATURES","100"), "Applied after incident grouping; multipart geometry does not consume extra incident slots.")}
<input type="hidden" name="EXTSRC_NIFC_FIRE_PERIMETERS_MAX_POLYGON_VERTICES" value="{e(cfg.get("EXTSRC_NIFC_FIRE_PERIMETERS_MAX_POLYGON_VERTICES","500"))}">
</div>
{compact_time_section(cfg, "EXTSRC_NIFC_FIRE_PERIMETERS", ("0","0","15","0"), ("1","0","0"))}
{collapsible_close()}

{collapsible_source_start("NASA FIRMS Heat Detections", "Satellite heat detections filtered by range, lookback, sensor, and confidence.", bool_select("EXTSRC_NASA_FIRMS_ENABLE", cfg.get("EXTSRC_NASA_FIRMS_ENABLE","false")), bool_value(cfg.get("EXTSRC_NASA_FIRMS_ENABLE","false")), open=True, status_html=source_status_header_html(status, "nasa_firms"))}
<p class="help">Live NASA FIRMS satellite heat-detection point layer. Publishes recent satellite heat detections as purple ATAK Spot Map dot markers, filtered by range, lookback hours, sensor, confidence, and max detections. MAP_KEY is stored but not displayed after save.</p>
<div class="setup-note"><strong>Range/API warning:</strong> NASA FIRMS range is capped at 1000 miles by TAK Gateway. NASA FIRMS MAP_KEY usage is limited to 5000 transactions per 10-minute interval; larger requests may count as multiple transactions.</div>
<div class="grid">
{text_input("EXTSRC_NASA_FIRMS_RANGE_MILES", "Range Radius (mi)", cfg.get("EXTSRC_NASA_FIRMS_RANGE_MILES","100"), "Runtime cap: 1000 miles.")}
{text_input("EXTSRC_NASA_FIRMS_LOOKBACK_HOURS", "Lookback Hours", cfg.get("EXTSRC_NASA_FIRMS_LOOKBACK_HOURS","24"), "Only publish detections acquired within this many hours. FIRMS queries are requested in day blocks, then TAK Gateway filters locally to this exact hour window.")}
<div><label>Sensor</label>{option_select("EXTSRC_NASA_FIRMS_SENSOR", firms_sensor_value, (("VIIRS_NOAA20_NRT", "VIIRS_NOAA20_NRT"), ("VIIRS_NOAA21_NRT", "VIIRS_NOAA21_NRT"), ("VIIRS_SNPP_NRT", "VIIRS_SNPP_NRT"), ("MODIS_NRT", "MODIS_NRT")), "VIIRS_NOAA20_NRT")}<p class="help">Recommended: VIIRS_NOAA20_NRT or VIIRS_SNPP_NRT for near-real-time heat detections. MODIS_NRT is coarser but still useful.</p></div>
<div><label>Confidence Filter</label>{option_select("EXTSRC_NASA_FIRMS_CONFIDENCE", firms_confidence_value, (("low", "Low - include low, nominal, and high"), ("nominal", "Nominal - include nominal and high"), ("high", "High - high confidence only")), "nominal")}<p class="help">Minimum confidence. VIIRS uses Low / Nominal / High. MODIS uses 0–100% confidence; TAK Gateway maps Nominal to 30%+ and High to 80%+.</p></div>
{text_input("EXTSRC_NASA_FIRMS_MAX_FEATURES", "Max Detections", cfg.get("EXTSRC_NASA_FIRMS_MAX_FEATURES","500"))}
<div><label>NASA FIRMS MAP_KEY</label><input name="EXTSRC_NASA_FIRMS_MAP_KEY" value="" placeholder="{'Configured - leave blank to keep existing' if cfg.get('EXTSRC_NASA_FIRMS_MAP_KEY','') else 'Enter MAP_KEY'}"><p class="help">Configured: {firms_configured}. Raw key is not shown after save.</p></div>
</div>
{compact_time_section(cfg, "EXTSRC_NASA_FIRMS", ("0","0","15","0"), ("1","0","0"))}
{collapsible_close()}

{collapsible_source_start("AIS Vessels", "AISstream + Open Waters vessel fusion filtered by range, speed, and max vessels.", bool_select("EXTSRC_AIS_VESSELS_ENABLE", cfg.get("EXTSRC_AIS_VESSELS_ENABLE","false")), bool_value(cfg.get("EXTSRC_AIS_VESSELS_ENABLE","false")), open=True, status_html=source_status_header_html(status, "ais_vessels"))}
<div class="nhc-grid-2">
<div class="source-column-stack">
<div class="nhc-group"><div class="nhc-group-title">Connection</div>
<div><label>AISstream API Key</label><input name="EXTSRC_AIS_VESSELS_API_KEY" value="" placeholder="{'Configured - leave blank to keep existing' if cfg.get('EXTSRC_AIS_VESSELS_API_KEY','') else 'Enter API key'}"><p class="help">Configured: {ais_key_configured}. Raw key is not shown after save.</p></div>
<div><label>Open Waters AIScast Token (optional)</label><input name="EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN" value="" placeholder="{'Configured - leave blank to keep existing' if cfg.get('EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN','') else 'Anonymous access - no token needed'}"><p class="help">Uses a second concurrent WebSocket feed; token is optional for anonymous tier and never exposed after saving.</p></div>
<div><label>WebSocket Connection Mode</label>{option_select("EXTSRC_AIS_VESSELS_CONNECTION_MODE", cfg.get("EXTSRC_AIS_VESSELS_CONNECTION_MODE","timed"), (("timed","Timed - use collection window and interval"),("continuous","Continuous - keep sockets open")), "timed")}<p class="help">Both providers use WebSockets. Continuous reconnects on interruption; Timed uses the existing connection window and update interval.</p></div>
</div>
<div class="nhc-group"><div class="nhc-group-title">Area / Limits</div>
{text_input("EXTSRC_AIS_VESSELS_RANGE_MILES", "Range Radius (mi)", cfg.get("EXTSRC_AIS_VESSELS_RANGE_MILES","100"), "Runtime cap: 500 miles.")}
{text_input("EXTSRC_AIS_VESSELS_MAX_FEATURES", "Max Vessels", cfg.get("EXTSRC_AIS_VESSELS_MAX_FEATURES","1000"))}
{text_input("EXTSRC_AIS_VESSELS_MIN_SPEED_KN", "Minimum Speed (kn)", cfg.get("EXTSRC_AIS_VESSELS_MIN_SPEED_KN","0"))}
</div>
{ais_diagnostics}
</div>
<div class="source-column-stack">
<div class="nhc-group"><div class="nhc-group-title">Timing</div>
<div class="nhc-time-grid">
{ais_vessel_filter_html(cfg)}
<div><label>Collection Window (s)</label><input name="EXTSRC_AIS_VESSELS_COLLECTION_WINDOW_SECONDS" value="{e(cfg.get('EXTSRC_AIS_VESSELS_COLLECTION_WINDOW_SECONDS', '45'))}"></div>
<div><label>Vessel Stale Time (m)</label><input name="EXTSRC_AIS_VESSELS_STALE_MINUTES" value="{e(cfg.get('EXTSRC_AIS_VESSELS_STALE_MINUTES', '10'))}"></div>
</div>
</div>
<div class="nhc-group"><div class="nhc-group-title">Update Interval</div>
<input type="hidden" name="EXTSRC_AIS_VESSELS_UPDATE_DAYS" value="0">
<input type="hidden" name="EXTSRC_AIS_VESSELS_UPDATE_SECONDS" value="0">
<input type="hidden" name="EXTSRC_AIS_VESSELS_STALE_DAYS" value="0">
<input type="hidden" name="EXTSRC_AIS_VESSELS_STALE_HOURS" value="0">
<div class="nhc-time-grid">
<div><label>Hours</label><input name="EXTSRC_AIS_VESSELS_UPDATE_HOURS" value="{e(cfg.get('EXTSRC_AIS_VESSELS_UPDATE_HOURS', '0'))}"></div>
<div><label>Minutes</label><input name="EXTSRC_AIS_VESSELS_UPDATE_MINUTES" value="{e(cfg.get('EXTSRC_AIS_VESSELS_UPDATE_MINUTES', '5'))}"></div>
</div>
</div>
<div class="nhc-group"><div class="nhc-group-title">Watchlist</div>
<div class="adsb-watchlist-row"><div><label>Watchlist</label><textarea class="adsb-watchlist" name="EXTSRC_AIS_VESSELS_WATCHLIST_TEXT">{e(ais_watchlist_text)}</textarea></div><div class="adsb-watchlist-note">Enter MMSI, vessel name, callsign for vessels. Use one line per vessel, capitalization does not matter.</div></div>
</div>
</div>
</div>
{collapsible_close()}

{collapsible_source_start("NOAA NHC Tropical Cyclones", "Active tropical cyclone centers, forecast points, cone of uncertainty, and wind radii.", bool_select("EXTSRC_NHC_ENABLE", cfg.get("EXTSRC_NHC_ENABLE","false")), bool_value(cfg.get("EXTSRC_NHC_ENABLE","false")), open=True, status_html=source_status_header_html(status, "nhc_tropical"))}
<p class="help">Live NOAA National Hurricane Center tropical cyclone layer. Publishes storm center points, red forecast advisory points, light purple cone polygons, and optional wind radii polygons.</p>
<div class="nhc-section-title">Testing / Validation</div>
{checkbox_bool("EXTSRC_NHC_TEST_MODE", "Simulation Mode Enabled", cfg.get("EXTSRC_NHC_TEST_MODE","false"), "false")}
<div class="nhc-grid-2">
<div><label>Test Center Mode</label>{option_select("EXTSRC_NHC_TEST_CENTER_MODE", cfg.get("EXTSRC_NHC_TEST_CENTER_MODE","priority_center"), (("priority_center","Priority Chain / EUD Center"),("manual","Manual Lat/Lon")), "priority_center")}</div>
<div><label>Test Center Lat/Lon</label><input name="EXTSRC_NHC_TEST_CENTER_LATLON" value="{e(nhc_test_center_latlon_value(cfg))}"></div>
</div>
<hr>
<div class="nhc-grid-3">
{text_input("EXTSRC_NHC_RANGE_MILES", "Range Radius (mi)", cfg.get("EXTSRC_NHC_RANGE_MILES","1500"))}
{text_input("EXTSRC_NHC_MAX_STORMS", "Max Storms", cfg.get("EXTSRC_NHC_MAX_STORMS","10"))}
{text_input("EXTSRC_NHC_MAX_FEATURES", "Max Features", cfg.get("EXTSRC_NHC_MAX_FEATURES","500"))}
</div>
<div class="nhc-grid-2">
<div class="nhc-group"><div class="nhc-group-title">Basins</div>
{checkbox_bool("EXTSRC_NHC_BASIN_ATLANTIC", "Atlantic", cfg.get("EXTSRC_NHC_BASIN_ATLANTIC","true"), "true")}
{checkbox_bool("EXTSRC_NHC_BASIN_EASTERN_PACIFIC", "Eastern Pacific", cfg.get("EXTSRC_NHC_BASIN_EASTERN_PACIFIC","true"), "true")}
{checkbox_bool("EXTSRC_NHC_BASIN_CENTRAL_PACIFIC", "Central Pacific", cfg.get("EXTSRC_NHC_BASIN_CENTRAL_PACIFIC","true"), "true")}
</div>
<div class="nhc-group"><div class="nhc-group-title">Products</div>
{checkbox_bool("EXTSRC_NHC_PRODUCT_CENTER", "Storm Center", cfg.get("EXTSRC_NHC_PRODUCT_CENTER","true"), "true")}
{checkbox_bool("EXTSRC_NHC_PRODUCT_TRACK", "Forecast Points", cfg.get("EXTSRC_NHC_PRODUCT_TRACK","true"), "true")}
{checkbox_bool("EXTSRC_NHC_PRODUCT_CONE", "Forecast Cone", cfg.get("EXTSRC_NHC_PRODUCT_CONE","true"), "true")}
{checkbox_bool("EXTSRC_NHC_PRODUCT_WIND_RADII", "Wind Radii Polygons", cfg.get("EXTSRC_NHC_PRODUCT_WIND_RADII","true"), "true")}
</div>
</div>
<div class="nhc-time-section">
<div class="nhc-group"><div class="nhc-group-title">Update Interval</div>
<input type="hidden" name="EXTSRC_NHC_UPDATE_DAYS" value="0">
<input type="hidden" name="EXTSRC_NHC_UPDATE_SECONDS" value="0">
<div class="nhc-time-grid">
<div><label>Hours</label><input name="EXTSRC_NHC_UPDATE_HOURS" value="{e(cfg.get('EXTSRC_NHC_UPDATE_HOURS', '0'))}"></div>
<div><label>Minutes</label><input name="EXTSRC_NHC_UPDATE_MINUTES" value="{e(cfg.get('EXTSRC_NHC_UPDATE_MINUTES', '10'))}"></div>
</div>
</div>
<div class="nhc-group"><div class="nhc-group-title">Stale Time</div>
<input type="hidden" name="EXTSRC_NHC_STALE_DAYS" value="0">
<div class="nhc-time-grid">
<div><label>Hours</label><input name="EXTSRC_NHC_STALE_HOURS" value="{e(cfg.get('EXTSRC_NHC_STALE_HOURS', '12'))}"></div>
<div><label>Minutes</label><input name="EXTSRC_NHC_STALE_MINUTES" value="{e(cfg.get('EXTSRC_NHC_STALE_MINUTES', '0'))}"></div>
</div>
</div>
</div>
{collapsible_close()}

{collapsible_close()}
'''



def basemap_status_html() -> str:
    js = read_json_file(BASEMAP_STATUS_FILE, {}) or {}
    if not js:
        return '<div class="status-card status-not-configured"><div class="status-row"><span class="status-pill status-not-configured">Ready</span><span class="status-title">TAK Basemaps / Overlays</span></div><div class="status-message">Select one or more basemaps/overlays below, then push them to connected EUDs.</div></div>'
    state = str(js.get("state", "ready"))
    names = ", ".join(js.get("selected_names") or [])
    urls = [str(item.get("url", "")) for item in (js.get("xml_items") or []) if item.get("url")]
    url = js.get("package_url") or (urls[0] if urls else "")
    error = js.get("error") or js.get("message") or ""
    delivery = js.get("delivery_mode", "")
    if state == "push-sent":
        pill = "complete"
        label = "Successful"
        if delivery == "individual-xml":
            count = int(js.get("xml_count") or len(js.get("xml_items") or []) or 0)
            msg = f"Last push sent {count} unzipped basemap XML file(s) to connected EUDs."
        elif delivery in ("tak-data-package-mapsources", "tak-data-package-missionpackage-v2-mapsources", "tak-data-package-fileshare-missionpackage-v2-mapsources"):
            if delivery == "tak-data-package-fileshare-missionpackage-v2-mapsources":
                msg = f"Last push sent a real fileshare CoT data-package announcement plus All Chat notice. Package: {url}"
            else:
                msg = f"Last push sent a TAK data package with XMLs under atak/imagery/mobile/mapsources/. Package: {url}"
        else:
            msg = f"Last push was sent to connected EUDs. Package: {url}"
    elif state in ("push-failed", "failed") or "failed" in state:
        pill = "failed"
        label = "Failed"
        msg = error or "Last push failed."
        if url:
            msg = f"{msg} Link: {url}"
    elif state == "xml-built":
        pill = "untested"
        label = "Ready"
        msg = js.get("message") or "Basemap XML files were prepared but not pushed yet."
    elif state == "package-built":
        pill = "untested"
        label = "Ready"
        msg = f"Package built but not pushed yet: {url}"
    else:
        pill = "not-configured"
        label = "Ready"
        msg = error or state.replace("-", " ").title()
    meta = f"Selected: {names or 'none'}"
    if js.get("updated_at"):
        meta += f" - Updated: {js.get('updated_at','')}"
    if js.get("pushed_at"):
        meta += f" - Pushed: {js.get('pushed_at','')}"
    return f'''<div class="status-card status-{e(pill)}"><div class="status-row"><span class="status-pill status-{e(pill)}">{e(label)}</span><span class="status-title">TAK Basemaps / Overlays</span></div><div class="status-message">{e(msg)}</div><div class="status-meta">{e(meta)}</div></div>'''

def basemaps_card_html(token: str, base_url: str) -> str:
    cells = []
    for row in all_basemap_rows():
        bid = row.get("id", "")
        name = row.get("name", "")
        helper = row.get("helper", "")
        builtin = bool(row.get("builtin"))
        delete_html = ""
        if not builtin:
            delete_html = f'<button class="delete-x" type="submit" formaction="/basemaps-delete" formmethod="post" name="delete_basemap_id" value="{e(bid)}" title="Delete this basemap">&times;</button>'
        helper_html = f'<span class="basemap-check-help">{e(helper)}</span>' if helper else ""
        cells.append(f'<div class="basemap-cell"><div class="basemap-row"><label class="basemap-check"><input type="checkbox" name="basemap_select" value="{e(bid)}"><span class="basemap-check-copy"><span class="basemap-check-title">{e(name)}</span>{helper_html}</span></label>{delete_html}</div></div>')
    grid = "\n".join(cells)
    return f'''
{collapsible_card_start("TAK Basemaps / Overlays", "Grouped weather-source basemaps plus custom XML generation and fileshare transfer.", "", False, open=True)}
{basemap_status_html()}
<div class="basemap-table">{grid}</div>
<button type="submit" formaction="/basemaps-push" formmethod="post">Push to Connected EUDs</button>
<p class="help">Each grouped ESRI weather entry pushes two ATAK basemaps: one Street and one Imagery.</p>
<hr>
<div class="add-basemap-grid">
  <div class="add-basemap-panel"><h3>Add XML File</h3>
  <p class="help">Choose how the basemap is named in ATAK. The same name becomes the checkbox label above.</p>
  <div><label>Basemap Name</label><input name="custom_basemap_file_name" placeholder="My Custom Basemap"></div>
  <div><label>XML File</label><input type="file" name="custom_basemap_file" accept=".xml,text/xml"></div>
  <button type="submit" formaction="/basemaps-add-file" formmethod="post">Add XML File</button></div>
  <div class="add-basemap-panel"><h3>Add XML URL</h3>
  <p class="help">Enter a URL that points directly to a MOBAC/ATAK map source XML file. TAK Gateway stores a local copy for future pushes.</p>
  <div><label>Basemap Name</label><input name="custom_basemap_url_name" placeholder="My URL Basemap"></div>
  <div><label>XML URL</label><input name="custom_basemap_url" placeholder="https://example.com/map.xml"></div>
  <button type="submit" formaction="/basemaps-add-url" formmethod="post">Add XML URL</button></div>
</div>
{collapsible_close()}
'''



def webgui_auth_setup_html(token: str) -> str:
    try:
        st = auth_status()
    except Exception as exc:
        return f'<div class="auth-setup-card"><h2>Web GUI Secure Authentication Setup</h2><p>Could not read auth setup status: {e(str(exc))}</p></div>'
    if st.get("setup_complete"):
        return ""

    def state(ok: bool) -> str:
        label = "Done" if ok else "Needed"
        cls = "ok" if ok else "todo"
        return f'<span class="auth-step-state {cls}">{label}</span>'

    users = st.get("authorized_users") or []
    users_text = ", ".join(users) if users else "No authorized non-root users yet"
    cert_count = int(st.get("active_client_cert_count") or 0)
    ca_text = st.get("client_ca_cert") or "/etc/tak-gateway/webgui-auth/ca/webgui-client-ca.crt"
    export_dir = st.get("exports_dir") or "/etc/tak-gateway/webgui-auth/exports"
    secure_port = int(st.get("secure_frontend_port") or AUTH_SECURE_FRONTEND_PORT)
    frontend_ready = bool(st.get("secure_frontend_ready"))
    prereq_complete = bool(st.get("auth_prerequisites_complete"))
    server_sans = st.get("webgui_server_cert_sans") or {}
    ip_sans = ", ".join(server_sans.get("ips") or []) or "none"
    dns_sans = ", ".join(server_sans.get("dns") or []) or "none"
    return f"""
<div class="auth-setup-card">
  <h2>Web GUI Secure Authentication Setup</h2>
  <p>TAK Gateway Web GUI requires an authorized <strong>Linux user login</strong>. A browser/client certificate is optional unless enabled under Configure Security. HTTPS uses a server certificate. Access the portal at <code>https://&lt;server-ip&gt;:9443/setup</code>.</p>
  <div class="auth-steps">
    <div class="auth-step">{state(bool(st.get('group_exists')))}<div><strong>1. Create/verify Linux admin group</strong><p>Required group: <code>{e(AUTH_GROUP)}</code></p><p>Installer creates this group automatically. Manual command: <code>sudo tak-gateway-auth create-group</code></p></div></div>
    <div class="auth-step">{state(bool(users))}<div><strong>2. Add at least one non-root Linux admin user</strong><p>Current authorized users: <code>{e(users_text)}</code></p><p>Add a user manually: <code>sudo usermod -aG {e(AUTH_GROUP)} &lt;linux-user&gt;</code></p><p>The user may need to log out/back in or reboot before new group membership applies.</p></div></div>
    <div class="auth-step">{state(bool(st.get('client_ca_exists')))}<div><strong>3. Create/verify Web GUI client certificate CA</strong><p>CA certificate path: <code>{e(ca_text)}</code></p><p>The CA private key stays root-owned under <code>/etc/tak-gateway/webgui-auth/ca</code>.</p></div></div>
    <div class="auth-step">{state(True)}<div><strong>4. Optional browser/client certificate</strong><p>Active client certificates: <code>{cert_count}</code>. Generated .p12 bundles are exported under <code>{e(export_dir)}</code>.</p>
      <form class="auth-mini-form" method="post" action="/auth-create-client-cert">
        <input type="hidden" name="token" value="{e(token)}">
        <label>Certificate Name<input name="client_cert_name" value="admin-laptop"></label>
        <label>Optional P12 Password<input name="client_cert_p12_password" value="" type="password" autocomplete="new-password"></label>
        <button type="submit">Generate &amp; Download .p12</button>
      </form>
      <p>Console command for additional devices: <code>sudo tak-gateway-auth create-client-cert admin-laptop</code></p>
    </div></div>
    <div class="auth-step">{state(bool(st.get('recovery_acknowledged')))}<div><strong>5. Acknowledge emergency recovery</strong><p>If you lose access, use the Linux console/SSH recovery command: <code>sudo tak-gateway-auth reset-webgui-auth</code></p>
      <form class="auth-mini-form" method="post" action="/auth-ack-recovery">
        <input type="hidden" name="token" value="{e(token)}">
        <button type="submit">I understand the recovery command</button>
      </form>
    </div></div>
    <div class="auth-step">{state(frontend_ready)}<div><strong>6. Secure HTTPS frontend</strong><p>Required URL after setup: <code>https://&lt;server-ip&gt;:{secure_port}/setup</code></p><p>Status: <code>{'ready' if frontend_ready else 'not ready'}</code>. Manual command: <code>sudo tak-gateway-auth configure-nginx</code></p><p>Server certificate IP SANs: <code>{e(ip_sans)}</code>. DNS SANs: <code>{e(dns_sans)}</code>.</p><p>If Chrome reports <code>ERR_CERT_COMMON_NAME_INVALID</code>, regenerate only the server HTTPS certificate: <code>sudo tak-gateway-auth regenerate-server-cert --ip &lt;server-ip&gt;</code></p><p>When this step becomes ready, restart setup-web: <code>sudo tak-gateway setup-web restart</code>.</p></div></div>
  </div>
</div>"""


def detected_replay_ssh_keys() -> list[dict]:
    """Return secure private-key candidates visible to the root setup service."""
    candidates = []
    seen = set()
    roots = [Path("/root/.ssh")]
    home_root = Path("/home")
    if home_root.is_dir():
        try:
            roots.extend(sorted((entry / ".ssh") for entry in home_root.iterdir() if entry.is_dir()))
        except OSError:
            pass
    preferred = {"id_ed25519": 0, "id_ecdsa": 1, "id_rsa": 2}
    for directory in roots:
        if not directory.is_dir():
            continue
        try:
            entries = list(directory.iterdir())
        except OSError:
            continue
        for path in entries:
            try:
                if path.name.endswith(".pub") or path.is_symlink() or not path.is_file():
                    continue
                mode = path.stat().st_mode & 0o777
                if mode & 0o077:
                    continue
                lower = path.name.lower()
                if not (lower.startswith("id_") or "private" in lower or lower.endswith(".pem") or lower.endswith(".key")):
                    continue
                header = path.read_bytes()[:160]
                if not any(marker in header for marker in (
                    b"BEGIN OPENSSH PRIVATE KEY",
                    b"BEGIN RSA PRIVATE KEY",
                    b"BEGIN EC PRIVATE KEY",
                    b"BEGIN PRIVATE KEY",
                    b"BEGIN ENCRYPTED PRIVATE KEY",
                )):
                    continue
                resolved = str(path.resolve())
                if resolved in seen:
                    continue
                seen.add(resolved)
                owner = path.parent.parent.name or "root"
                candidates.append({"path": resolved, "owner": owner, "mode": f"{mode:04o}", "rank": preferred.get(path.name, 10)})
            except OSError:
                continue
    candidates.sort(key=lambda item: (item["rank"], item["owner"].lower(), item["path"].lower()))
    return candidates


def tak_map_enrollment_label_error(label: str) -> str:
    value = (label or "").strip()
    if not value:
        return "Label for TAK Map server is required."
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value):
        return "TAK Map server label must be 1-64 characters and use only letters, numbers, period, underscore, or hyphen."
    # A label uniquely identifies one TAK Map server record. Reusing the same
    # label is permitted for a failed enrollment retry or certificate rotation;
    # the existing record is replaced rather than creating a duplicate.
    return ""


def security_policy_card_html(token: str) -> str:
    policy = auth_security_policy()
    rows = (
        ("web_portal", "Web Portal", "HTTPS 9443 /setup and login. Without a client certificate, Linux username/password and session are still mandatory."),
        ("gateway_data", "Gateway Data (TAK Map / TAK Rig / XTAK)", "Read-only snapshot, capabilities and health. Without a client certificate, trusted LAN/VPN readers can connect."),
        ("replay_api", "Replay API", "Read-only recorded data. Without a client certificate, trusted LAN/VPN readers can connect."),
        ("controller_api", "Controller API", "Recording and Replay controls. Without a client certificate, a logged-in Web Portal administrator session is still mandatory."),
    )
    options = []
    for key, title, description in rows:
        required = policy[key]
        options.append(
            f'<div class="enroll-note" style="margin-bottom:12px">'
            f'<label for="cert-{e(key)}"><strong>{e(title)}</strong></label>'
            f'<select id="cert-{e(key)}" name="cert_{e(key)}">'
            f'<option value="required"{" selected" if required else ""}>Client certificate required</option>'
            f'<option value="optional"{" selected" if not required else ""}>No client certificate required</option>'
            f'</select><div class="enroll-help">{e(description)}</div></div>'
        )
    return (
        '<form method="post" action="/security-policy-save">'
        f'<input type="hidden" name="token" value="{e(token)}">'
        '<h3>Client Certificate Requirements</h3>'
        '<p class="enroll-help">Settings take effect immediately; no gateway reinstall is needed. '
        'Client certificates remain supported when optional. HTTPS continues using its server certificate.</p>'
        + "".join(options)
        + '<p class="enroll-help">When enabling portal certificate enforcement, first install an authorized '
        'browser certificate; enabling it without one can lock out your browser. '
        'The Gateway never removes the Linux administrator login.</p>'
        + '<div class="enroll-actions"><button class="enroll-button" type="submit">Save Security Settings</button></div>'
        '</form>'
    )



def tak_rig_certificate_card_html(token: str, gateway_url: str) -> str:
    base = (gateway_url or "").strip().rstrip("/")
    if not base.startswith("https://"):
        base = "https://<server-ip>:9443"
    return f"""
<h3>TAK Rig Certificate Enrollment (Android)</h3>
<p class="enroll-help">Issue a separate, password-protected PKCS#12 identity for each device. Certificate access is read-only: Gateway Data and Replay. It does not allow Controller API operations or Web Portal login.</p>
<form method="post" action="/tak-rig-cert-create" autocomplete="off">
<input type="hidden" name="token" value="{e(token)}">
<div class="enroll-grid">
  <div><label for="tak-rig-device">Device Name</label><input id="tak-rig-device" required name="rig_device_name" maxlength="64" pattern="[A-Za-z0-9][A-Za-z0-9._-]*" placeholder="TAK-Rig-01"></div>
  <div><label for="tak-rig-password">Certificate Bundle Password</label><input id="tak-rig-password" required type="password" minlength="12" maxlength="256" name="rig_p12_password" autocomplete="new-password"></div>
  <div><label for="tak-rig-base">Gateway HTTPS URL</label><input id="tak-rig-base" required name="rig_gateway_url" value="{e(base)}"></div>
</div>
<div class="enroll-note">The password is never stored. The initial ZIP download contains a .p12 certificate, the Gateway CA certificate, and reference JSON connection settings. Store it securely. TAK Rig supports manual certificate/trust imports; one-step ZIP enrollment requires a later TAK Rig update.</div>
<div class="enroll-actions"><button class="enroll-button" type="submit">Generate &amp; Download TAK Rig Certificate Bundle</button></div>
</form>
"""


def managed_certificate_registry_html(token: str) -> str:
    certs = auth_list_managed_client_certs()
    rows = []
    for item in certs:
        kind = str(item.get("type") or "")
        name = str(item.get("name") or "")
        revoked = bool(item.get("revoked"))
        status = "REVOKED" if revoked else "ACTIVE"
        timestamp = item.get("revoked_at") if revoked else item.get("created_at")
        fingerprint = str(item.get("fingerprint_sha256") or "")
        if not fingerprint:
            fingerprint = "Not recorded (legacy)"
        revoke_button = (
            '<span class="enroll-help">Revoked</span>' if revoked else
            f'<form method="post" action="/security-cert-revoke" onsubmit="return confirm(\'Revoke {e(kind)} certificate {e(name)}? Existing clients using this certificate will lose authenticated API access.\')">'
            f'<input type="hidden" name="token" value="{e(token)}">'
            f'<input type="hidden" name="cert_kind" value="{e(kind)}">'
            f'<input type="hidden" name="cert_name" value="{e(name)}">'
            '<button class="enroll-button" type="submit">Revoke</button></form>'
        )
        rows.append(
            '<tr>'
            f'<td><strong>{e(item.get("type_label") or kind)}</strong><div class="enroll-help">{e(item.get("scope") or "")}</div></td>'
            f'<td>{e(name)}</td><td>{e(status)}<div class="enroll-help">{e(timestamp or "")}</div></td>'
            f'<td><div style="overflow-wrap:anywhere">{e(fingerprint)}</div><div class="enroll-help">Expires: {e(item.get("expires_at") or "unknown")}</div></td>'
            f'<td>{revoke_button}</td></tr>'
        )
    tbody = "".join(rows) if rows else '<tr><td colspan="5">No managed client certificates have been issued.</td></tr>'
    return (
        '<h3>Issued Certificates &amp; Individual Revocation</h3>'
        '<p class="enroll-help">Registry includes Web Portal, TAK Map, TAK Rig, Replay, and Controller client certificates. '
        'Only metadata is displayed; private keys and certificate passwords are never shown. '
        'Revocation immediately removes an identity from Gateway certificate authorization on subsequent requests. '
        'It does not block certificate-free trusted-network API reads or connections already established elsewhere.</p>'
        '<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse"><thead>'
        '<tr><th>Purpose</th><th>Name</th><th>Status</th><th>SHA-256 fingerprint / expiry</th><th>Action</th></tr>'
        '</thead><tbody>' + tbody + '</tbody></table></div>'
    )


def tak_map_enrollment_card_html(token: str, base_url: str = "", *, credential_csrf_token: str = "") -> str:
    # Certificate issuance/revocation use per-login-session CSRF tokens, not
    # the short bootstrap PIN which may rotate independently of login sessions.
    credential_csrf_token = credential_csrf_token or ""
    detected_keys = detected_replay_ssh_keys()
    gateway_default = str(base_url or "").strip().rstrip("/")
    if not gateway_default.startswith("https://"):
        gateway_default = f"https://{socket.getfqdn()}:9443"
    if detected_keys:
        key_options = "".join(
            f'<option class="enroll-key-option" value="{e(item["path"])}">{e(item["path"])} · owner {e(item["owner"])} · mode {e(item["mode"])}</option>'
            for item in detected_keys
        )
        key_options += '<option value="__custom__">Custom path…</option>'
        key_note = f"{len(detected_keys)} usable private key(s) detected on this TAK Gateway server."
    else:
        key_options = '<option value="" selected>No usable private keys detected</option><option value="__custom__">Custom path…</option>'
        key_note = "No private key with secure permissions was detected. Choose Custom path… or use password authentication."
    return f"""
<details class="card collapsible-card enroll-card" data-card-id="configure-security"{" open" if ui_card_open("configure-security", ui_card_open("tak-map-enrollment", True)) else ""}>
<summary class="card-header"><span class="chev" aria-hidden="true"></span><div class="title-block"><div class="title-row"><h2>Configure Security</h2><span class="badge">Certificate Requirements</span></div><div class="card-desc">Choose which connections require client certificates. The Web Portal always requires an authorized Linux user login.</div></div></summary>
<div class="card-body"><div class="body-inner">
{security_policy_card_html(token)}
<hr style="margin:18px 0">
{tak_rig_certificate_card_html(credential_csrf_token, gateway_default)}
<hr style="margin:18px 0">
{managed_certificate_registry_html(credential_csrf_token)}
<details class="enroll-advanced" style="margin-top:18px"><summary style="cursor:pointer;font-weight:700;margin:8px 0 16px">Advanced: TAK Map Service Enrollment (SSH)</summary>
<p class="enroll-help">Use this optional SSH setup to enable direct HTTPS basemap access and install a TAK Map service identity when desired.</p>
<form method="post" action="/tak-map-enrollment-configure" autocomplete="off">
<input type="hidden" name="token" value="{e(token)}">
<div class="enroll-grid">
<div><label>TAK Map Server IP or Hostname</label><input required name="enroll_host" placeholder="takmap.example.internal"></div>
<div><label>SSH Port</label><input required name="enroll_port" value="22" inputmode="numeric"></div>
<div><label>SSH Username</label><input required name="enroll_user" placeholder="adminuser"></div>
<div><label>SSH Authentication</label><select name="enroll_auth" id="enrollAuth"><option value="password">Password</option><option value="key">SSH Private Key</option></select></div>
<div><label>SSH Password</label><input class="enroll-secret" type="password" name="enroll_ssh_password" autocomplete="new-password"></div>
<div><label>SSH Private Key on Gateway</label><select name="enroll_key_choice" id="enrollKeyChoice">{key_options}</select><div class="enroll-help">{e(key_note)} Private-key contents are never displayed or sent to the browser.</div><div class="enroll-key-custom" id="enrollKeyCustom" hidden><label>Custom SSH Private Key Path</label><input name="enroll_key_file_custom" id="enrollKeyCustomInput" placeholder="/home/adminuser/.ssh/id_ed25519"></div></div>
<div><label>Sudo Method</label><select name="enroll_sudo_mode"><option value="passwordless">Passwordless sudo</option><option value="ssh-password">Use SSH password for sudo</option><option value="separate-password">Separate sudo password</option></select></div>
<div><label>Sudo Password</label><input class="enroll-secret" type="password" name="enroll_sudo_password" autocomplete="new-password"></div>
<div><label>TAK Gateway URL</label><input required name="enroll_gateway_url" value="{e(gateway_default)}"></div>
<div><label>TAK Map Server Label</label><input required name="enroll_label" maxlength="64" pattern="[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}" placeholder="takmapserver01"><div class="enroll-help">This durable identity represents one TAK Map server across Replay, Gateway Data, and future protected TAK Map services.</div><div class="enroll-help">Reusing an existing label migrates or refreshes that server in place. A valid existing Replay certificate is reused rather than replaced.</div></div>
</div>
<div class="enroll-note">SSH and sudo credentials are used only for this enrollment operation. They are not saved to disk or written to TAK Gateway configuration.</div>
<div class="enroll-note">The browser-facing basemap catalog, XML, and tile paths use the Gateway HTTPS server certificate and do not require a browser client certificate. Client browsers must trust that server certificate.</div><div class="enroll-actions"><button class="enroll-button" type="submit">Enroll TAK Map Service</button></div>
</form>
</details>
<script>
(function () {{
  var auth = document.getElementById('enrollAuth');
  var choice = document.getElementById('enrollKeyChoice');
  var custom = document.getElementById('enrollKeyCustom');
  var customInput = document.getElementById('enrollKeyCustomInput');
  function refreshKeyChoice() {{
    if (!choice || !custom) return;
    var showCustom = choice.value === '__custom__';
    custom.hidden = !showCustom;
    if (customInput) customInput.required = !!(showCustom && auth && auth.value === 'key');
  }}
  if (choice) choice.addEventListener('change', refreshKeyChoice);
  if (auth) auth.addEventListener('change', refreshKeyChoice);
  refreshKeyChoice();
}})();
</script></div></div></details>
"""

def write_setup_notice(message: str, level: str = "success", card: str = "") -> None:
    try:
        write_json_file(SETUP_NOTICE_FILE, {
            "message": str(message or "").strip(),
            "level": str(level or "success"),
            "card": str(card or ""),
            "updated": dt.datetime.now(dt.timezone.utc).isoformat(),
        })
    except Exception:
        pass


def consume_setup_notice() -> dict:
    try:
        notice = read_json_file(SETUP_NOTICE_FILE, {}) or {}
        try:
            SETUP_NOTICE_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        return notice if isinstance(notice, dict) else {}
    except Exception:
        return {}



def _priority_form_bool(fields: dict, name: str, default: bool) -> bool:
    value = fields.get(name)
    if value is None:
        return bool(default)
    return str(value).strip().lower() in ("1", "true", "yes", "on", "enabled")


def _priority_parse_latlon(value: str) -> tuple[float | None, float | None]:
    text = str(value or "").strip()
    if not text:
        return None, None
    parts = [part.strip() for part in text.split(",")]
    if len(parts) != 2:
        raise ValueError("Fallback must contain latitude and longitude separated by a comma.")
    try:
        lat = float(parts[0])
        lon = float(parts[1])
    except Exception as exc:
        raise ValueError("Fallback latitude and longitude must be numeric.") from exc
    if not priority_valid_coordinate(lat, lon):
        raise ValueError("Fallback must be a valid latitude from -90 to 90 and longitude from -180 to 180.")
    return lat, lon


def priority_chain_config_from_fields(fields: dict) -> dict:
    current = read_priority_config()
    fallback_lat, fallback_lon = _priority_parse_latlon(fields.get("PRIORITY_FALLBACK_LATLON", ""))
    callsigns = []
    for index in range(1, 6):
        value = re.sub(r"\\s+", " ", str(fields.get(f"PRIORITY_CALLSIGN_{index}", "") or "").strip()).upper()
        if value and value not in callsigns:
            callsigns.append(value)
    sources = {}
    for source_id in PRIORITY_SOURCE_IDS:
        sources[source_id] = _priority_form_bool(
            fields,
            f"PRIORITY_SOURCE_{source_id.upper()}",
            bool((current.get("sources") or {}).get(source_id, True)),
        )
    config = {
        "version": 2,
        "name": str(fields.get("PRIORITY_CHAIN_NAME", current.get("name", "Operations")) or "Operations"),
        "priority": callsigns,
        "fallback": {"lat": fallback_lat, "lon": fallback_lon},
        "sources": sources,
        "freshness": {
            "live_max_age_seconds": fields.get("PRIORITY_LIVE_MAX_AGE_SECONDS", (current.get("freshness") or {}).get("live_max_age_seconds", 60)),
            "allow_last_known": _priority_form_bool(fields, "PRIORITY_ALLOW_LAST_KNOWN", bool((current.get("freshness") or {}).get("allow_last_known", True))),
            "last_known_max_age_minutes": fields.get("PRIORITY_LAST_KNOWN_MAX_AGE_MINUTES", (current.get("freshness") or {}).get("last_known_max_age_minutes", 30)),
        },
        "validation": {
            "reject_invalid_coordinates": _priority_form_bool(fields, "PRIORITY_REJECT_INVALID_COORDINATES", bool((current.get("validation") or {}).get("reject_invalid_coordinates", True))),
            "reject_sudden_movement": _priority_form_bool(fields, "PRIORITY_REJECT_SUDDEN_MOVEMENT", bool((current.get("validation") or {}).get("reject_sudden_movement", True))),
            "max_jump_miles": fields.get("PRIORITY_MAX_JUMP_MILES", (current.get("validation") or {}).get("max_jump_miles", 100)),
            "require_valid_updates_after_jump": _priority_form_bool(fields, "PRIORITY_REQUIRE_VALID_UPDATES_AFTER_JUMP", bool((current.get("validation") or {}).get("require_valid_updates_after_jump", True))),
            "recovery_valid_updates": fields.get("PRIORITY_RECOVERY_VALID_UPDATES", (current.get("validation") or {}).get("recovery_valid_updates", 2)),
        },
    }
    return write_priority_config(config)


def _priority_hidden_checkbox(name: str, label: str, checked: bool, css_class: str = "priority-checkline") -> str:
    field_id = "priority_" + re.sub(r"[^A-Za-z0-9_]", "_", name.lower())
    checked_attr = " checked" if checked else ""
    current = "true" if checked else "false"
    return (
        f'<input type="hidden" id="{e(field_id)}_value" name="{e(name)}" value="{current}">'
        f'<label class="{e(css_class)}" for="{e(field_id)}">'
        f'<input id="{e(field_id)}" type="checkbox"{checked_attr} '
        f'onchange="document.getElementById(\'{e(field_id)}_value\').value=this.checked?\'true\':\'false\';">'
        f'<span>{e(label)}</span></label>'
    )


def priority_chain_card_html(token: str) -> str:
    config = read_priority_config()
    status = priority_chain_status()
    priority = list(config.get("priority") or [])[:5]
    rows_by_callsign = {str(row.get("callsign") or "").upper(): row for row in (status.get("callsigns") or [])}
    callsign_rows = []
    for index in range(5):
        callsign = priority[index] if index < len(priority) else ""
        row = rows_by_callsign.get(callsign.upper()) if callsign else None
        state = str((row or {}).get("display_state") or "offline")
        text = str((row or {}).get("display_text") or ("Not configured" if not callsign else "Not seen"))
        reason = str((row or {}).get("reason") or "")
        callsign_rows.append(
            f'<div class="priority-callsign-row" title="{e(reason)}">'
            f'<button type="button" class="priority-drag-handle" draggable="true" aria-label="Drag priority callsign {index + 1}" title="Drag to reorder">⋮⋮</button>'
            f'<span class="priority-callsign-number">{index + 1}.</span>'
            f'<input type="text" name="PRIORITY_CALLSIGN_{index + 1}" value="{e(callsign.lower())}" maxlength="64" autocomplete="off">'
            f'<div class="priority-live-status"><span class="priority-dot {e(state)}"></span><span class="priority-live-text">{e(text)}</span></div>'
            f'</div>'
        )

    fallback = config.get("fallback") or {}
    fallback_text = ""
    if priority_valid_coordinate(fallback.get("lat"), fallback.get("lon")):
        fallback_text = f'{float(fallback["lat"]):.6f}, {float(fallback["lon"]):.6f}'

    source_checks = []
    source_state = config.get("sources") or {}
    for source_id in PRIORITY_SOURCE_IDS:
        source_checks.append(
            _priority_hidden_checkbox(
                f"PRIORITY_SOURCE_{source_id.upper()}",
                PRIORITY_SOURCE_LABELS.get(source_id, source_id.upper()),
                bool(source_state.get(source_id, True)),
                "priority-source-check",
            )
        )

    freshness = config.get("freshness") or {}
    validation = config.get("validation") or {}
    active_key = str(status.get("active_key") or "none")
    active_label = "Fallback" if active_key == "fallback" else ("No center available" if active_key == "none" else active_key)
    active_state = str(status.get("active_state") or "offline")
    active_dot_state = "live" if active_state == "live" else ("last-known" if active_state in ("last-known", "fallback") else "offline")
    resolved = str(status.get("resolved_center") or "Not available")
    resolved_dot_state = active_dot_state if resolved != "Not available" else "offline"
    history_list = priority_history_dates()
    history_options = "".join(f'<option value="{e(date)}">{e(date)}</option>' for date in history_list)
    if not history_options:
        history_options = '<option value="">No history files</option>'
    history_text = ""
    if history_list:
        try:
            history_text = read_priority_history(history_list[0])
        except Exception:
            history_text = ""
    if not history_text:
        history_text = "No resolution history has been recorded yet."

    card_js_path = Path(__file__).with_name("priority_chain_card.js")
    try:
        card_js = card_js_path.read_text(errors="replace").replace("__TOKEN_JSON__", json.dumps(token))
    except Exception:
        card_js = ""

    return f'''
{collapsible_card_start("Priority Chain", "Configure one ordered callsign priority chain and monitor the shared live center used by selected Gateway sources.", "", False, open=True, card_id="priority-chain")}
<div id="priorityChainCard" class="priority-chain-layout">
  <section class="priority-chain-column">
    <h3 class="priority-chain-column-title">Priority Chain Configuration</h3>
    <div class="priority-top-fields">
      <div><label>Priority Chain Name</label><input type="text" name="PRIORITY_CHAIN_NAME" value="{e(config.get('name', 'Operations'))}" maxlength="64"></div>
      <div><label>Fallback</label><div class="priority-field-actions"><input id="priorityFallback" type="text" name="PRIORITY_FALLBACK_LATLON" value="{e(fallback_text)}" placeholder="34.625781, -116.823463"><div class="priority-inline-actions priority-fallback-actions"><button type="button" class="priority-mini-button" id="priorityCopyFallback">Copy</button><button type="button" class="priority-mini-button" id="priorityChooseFallbackMap">Map</button></div></div></div>
    </div>
    <div class="priority-section-label">Priority Callsigns</div>
    <div class="priority-callsign-list">{''.join(callsign_rows)}</div>
    <p class="help">The highest-priority eligible callsign controls the shared center. A lower-priority center takes over immediately when the current center becomes ineligible.</p>
    <div class="priority-section-label">Sources</div>
    <div class="priority-source-grid">{''.join(source_checks)}</div>
    <p class="help">Checked sources follow the dynamic Priority Callsign center. Unchecked sources retain the configured fixed fallback center.</p>
  </section>

  <section class="priority-chain-column">
    <h3 class="priority-chain-column-title">Live Resolution and Advanced Controls</h3>
    <div class="priority-status-area">
      <div><div class="priority-status-label">Current Active Center</div><div class="priority-status-value-row"><span id="priorityActiveDot" class="priority-dot {e(active_dot_state)}"></span><span id="priorityActiveCenter" class="priority-status-value">{e(active_label)}</span></div></div>
      <div><div class="priority-status-label">Resolved Center</div><div class="priority-status-value-row"><span id="priorityResolvedDot" class="priority-dot {e(resolved_dot_state)}"></span><span id="priorityResolvedCenter" class="priority-status-value">{e(resolved)}</span><button type="button" class="priority-text-action" id="priorityCopyResolved">Copy</button><button type="button" class="priority-text-action" id="priorityViewResolvedMap">Map</button></div></div>
    </div>

    <div class="priority-group">
      <div class="priority-group-title">Configurable Freshness Policy</div>
      <div class="priority-setting-row"><div class="priority-setting-label">Live position maximum age (seconds)</div><input type="number" name="PRIORITY_LIVE_MAX_AGE_SECONDS" value="{e(freshness.get('live_max_age_seconds', 60))}" min="5" max="3600" step="5"></div>
      <div class="priority-setting-row">{_priority_hidden_checkbox('PRIORITY_ALLOW_LAST_KNOWN', 'Allow last-known positions', bool(freshness.get('allow_last_known', True)))}<span></span></div>
      <div class="priority-setting-row"><div class="priority-setting-label">Last-known maximum age (minutes)</div><input type="number" name="PRIORITY_LAST_KNOWN_MAX_AGE_MINUTES" value="{e(freshness.get('last_known_max_age_minutes', 30))}" min="1" max="10080" step="1"></div>
      <p class="help">After a live PLI expires, its most recently accepted coordinates may remain eligible only until this age limit is reached.</p>
    </div>

    <div class="priority-group">
      <div class="priority-group-title">Position Validation</div>
      {_priority_hidden_checkbox('PRIORITY_REJECT_INVALID_COORDINATES', 'Reject invalid coordinates', bool(validation.get('reject_invalid_coordinates', True)))}
      <div class="priority-setting-row">{_priority_hidden_checkbox('PRIORITY_REJECT_SUDDEN_MOVEMENT', 'Reject sudden movement over (miles)', bool(validation.get('reject_sudden_movement', True)))}<input type="number" name="PRIORITY_MAX_JUMP_MILES" value="{e(validation.get('max_jump_miles', 100))}" min="1" max="20000" step="1"></div>
      <div class="priority-setting-row">{_priority_hidden_checkbox('PRIORITY_REQUIRE_VALID_UPDATES_AFTER_JUMP', 'Require valid updates after a rejected jump', bool(validation.get('require_valid_updates_after_jump', True)))}<input type="number" name="PRIORITY_RECOVERY_VALID_UPDATES" value="{e(validation.get('recovery_valid_updates', 2))}" min="1" max="10" step="1"></div>
    </div>

    <div class="priority-group">
      <div class="priority-group-title">Recent Resolution History</div>
      <div class="priority-history-controls"><div><label>History Date</label><select id="priorityHistoryDate">{history_options}</select></div><button type="button" id="priorityDownloadHistory">Download</button></div>
      <div id="priorityHistoryText" class="priority-history-text">{e(history_text)}</div>
    </div>
  </section>
</div>
<div class="priority-card-actions"><button type="submit">Save Priority Chain</button></div>

<div class="priority-map-overlay" id="priorityMapOverlay" aria-hidden="true">
  <section class="priority-map-window" role="dialog" aria-modal="true" aria-labelledby="priorityMapTitle">
    <header class="priority-map-header"><div><h2 class="priority-map-title" id="priorityMapTitle">Choose Fallback Location</h2><div class="priority-map-subtitle" id="priorityMapSubtitle">Click the map, review the coordinates, then confirm.</div></div><button type="button" class="secondary" id="priorityCloseMap">Close</button></header>
    <div class="priority-map-body"><div class="priority-map-viewport" id="priorityMapViewport"><div class="priority-map-tiles" id="priorityMapTiles"></div><span class="priority-map-marker" id="priorityMapMarker"></span><div class="priority-map-controls"><button type="button" id="priorityMapZoomIn" aria-label="Zoom in">+</button><button type="button" id="priorityMapZoomOut" aria-label="Zoom out">−</button></div></div><div class="priority-map-coordinate-bar"><span id="priorityMapInstruction">Selected coordinates</span><span class="priority-map-coordinate-value" id="priorityMapCoordinates">{e(fallback_text or resolved)}</span></div></div>
    <footer class="priority-map-footer"><button type="button" class="secondary" id="priorityCancelMap">Cancel</button><button type="button" id="priorityConfirmMap">Confirm Location</button></footer>
  </section>
</div>
<script>{card_js}</script>
{collapsible_close()}
'''

def backup_restore_card_html(admin_csrf: str) -> str:
    """Separate forms outside the main setup form; never expose private secrets."""
    if not admin_csrf:
        return '<div class="card"><h2>Backup &amp; Restore</h2><p>Sign in to the secure administrator portal to access encrypted backups.</p></div>'
    history = []
    try:
        for file in sorted(GATEWAY_BACKUP_DIR.glob("*.takgwb"), key=lambda x: x.stat().st_mtime, reverse=True)[:8]:
            if file.is_file() and not file.is_symlink():
                history.append(f'<li><a href="/gateway-backup-download?name={e(file.name)}">{e(file.name)}</a> &nbsp; <span class="help">{file.stat().st_size / (1024*1024):.1f} MB</span></li>')
    except OSError:
        history = []
    history_html = '<ul>' + ''.join(history) + '</ul>' if history else '<p class="help">No local encrypted backups yet.</p>'
    return f"""
<details class="card" id="gateway-backup-restore" open>
<summary class="card-header"><span class="chev" aria-hidden="true"></span><div class="title-block"><div class="title-row"><h2>Backup &amp; Restore</h2><span class="badge">Encrypted</span></div><div class="card-desc">Gateway settings, passwords, tokens, CA/private keys, issued and revoked certificates, source definitions and saved state. Independent of TAK Map and NDM.</div></div></summary>
<div class="grid">
<div>
 <h3>Create Backup</h3>
 <form method="post" action="/gateway-backup-create" autocomplete="off">
  <input type="hidden" name="token" value="{e(admin_csrf)}">
  <label>Backup encryption password</label><input type="password" name="backup_password" minlength="12" autocomplete="new-password" required>
  <label>Confirm password</label><input type="password" name="backup_password_confirm" minlength="12" autocomplete="new-password" required>
  <label style="display:flex;gap:8px;align-items:center;margin:12px 0;"><input type="checkbox" name="include_replay_history" value="yes" style="width:auto;"> Include historical Replay recordings (pauses active Gateway workers; may be large)</label>
  <button type="submit">Create &amp; Download Encrypted Backup</button>
 </form>
</div>
<div>
 <h3>Restore Backup</h3>
 <p class="help">Restores all saved Gateway credentials without re-entering them. The original encryption password is required. Restoring restarts Gateway services and ends the current portal session.</p>
 <form method="post" action="/gateway-backup-restore" enctype="multipart/form-data" autocomplete="off" onsubmit="return confirm('Replace this TAK Gateway server configuration with the selected backup? A safety copy will be retained on the server.');">
  <input type="hidden" name="token" value="{e(admin_csrf)}">
  <label>Encrypted backup file (.takgwb)</label><input type="file" name="backup_file" accept=".takgwb" required>
  <label>Backup encryption password</label><input type="password" name="backup_password" autocomplete="off" minlength="12" required>
  <label>Type RESTORE to confirm</label><input name="confirm_restore" autocomplete="off" placeholder="RESTORE" required>
  <button class="secondary" type="submit">Verify &amp; Restore</button>
 </form>
 <p class="help">Web restore supports files up to 64 MB. For larger archives, use <code>sudo tak-gateway backup restore FILE --apply</code>.</p>
</div>
</div>
<hr><h3>Saved encrypted backups</h3>
{history_html}
<p class="help">Copy backups to storage outside this server. Passwords are never included unencrypted and are not stored in the portal. Generated NWS shapes, tile caches and temporary data are excluded.</p>
</details>
"""


def form_html(token: str, message: str = "", base_url: str = "", credential_csrf_token: str = "") -> str:
    if not message:
        message = str(consume_setup_notice().get("message") or "")
    core = parse_env(CORE_ENV)
    direct = parse_env(DIRECT_ENV)
    adsb = parse_env(ADSB_ENV)
    mesh = parse_env(MESH_ENV)
    external = parse_env(EXTERNAL_ENV)
    adsb_watchlist_text = "\n".join(read_adsb_watchlist())
    adsb_alt_mode = str(adsb.get("ADSB_FILTER_ALTITUDE_MODE") or "all").strip().lower()
    if adsb_alt_mode not in ("all", "above", "below"):
        adsb_alt_mode = "all"
    adsb_alt_unit = str(adsb.get("ADSB_FILTER_ALTITUDE_UNIT") or "ft").strip().lower()
    if adsb_alt_unit not in ("ft", "m"):
        adsb_alt_unit = "ft"
    try:
        adsb_alt_ft = max(0.0, float(str(adsb.get("ADSB_FILTER_ALTITUDE_FT") or "10000").strip()))
    except Exception:
        adsb_alt_ft = 10000.0
    adsb_alt_value = adsb_alt_ft if adsb_alt_unit == "ft" else adsb_alt_ft * 0.3048
    adsb_alt_value_text = str(int(round(adsb_alt_value)))
    adsb_range_mode = str(adsb.get("ADSB_RANGE_MODE") or "manual").strip().lower()
    if adsb_range_mode not in ("manual", "default"):
        adsb_range_mode = "manual"
    adsb_range_text = str(adsb.get("ADSB_RANGE_MILES") or adsb.get("ADSB_RANGE_NM") or "10").strip()
    try:
        adsb_range_value = float(adsb_range_text)
        if not (1.0 <= adsb_range_value <= 288.0):
            raise ValueError
        adsb_range_text = (f"{adsb_range_value:.3f}").rstrip("0").rstrip(".")
    except Exception:
        adsb_range_text = "10"
    base_url = base_url or public_base_url("")
    custom_js_dt = dt.datetime.now().astimezone().replace(second=0, microsecond=0)
    custom_calendar_year = custom_js_dt.year
    custom_calendar_month = custom_js_dt.month - 1
    custom_calendar_day = custom_js_dt.day
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>TAK Gateway Setup</title><style>{CSS}{PRIORITY_CHAIN_CSS}.auto-apply-toast {{ position:fixed; right:18px; bottom:18px; z-index:9999; max-width:min(420px, calc(100vw - 36px)); padding:12px 14px; border-radius:12px; color:#dce7ec; background:rgba(10,16,20,.92); border:1px solid rgba(143,157,166,.45); box-shadow:0 12px 28px rgba(0,0,0,.38); font-size:12px; font-weight:800; letter-spacing:.02em; opacity:0; transform:translateY(8px); pointer-events:none; transition:opacity .18s ease, transform .18s ease; }}
.auto-apply-toast.show {{ opacity:1; transform:translateY(0); }}
.auto-apply-toast.error {{ color:#ffdada; border-color:rgba(232,93,93,.62); background:rgba(28,12,14,.94); }}
.replay-name-save-row{{display:flex;gap:8px;align-items:center}}.replay-name-save-row input{{flex:1;min-width:0}}
.adsb-range-edit-row{{display:grid;grid-template-columns:minmax(0,1fr) 58px;gap:7px;align-items:center}}.adsb-range-auto-button{{height:38px;border:1px solid #53666f;border-radius:8px;background:#1a252b;color:#dce8ed;font-weight:850;cursor:pointer}}.adsb-range-auto-button.selected{{border-color:#8f9da6;background:linear-gradient(180deg,#b9c4cb 0%,#66757e 100%);color:#263238}}
</style></head>
<body><div class="wrap">
<div class="topbar"><div class="brandbar"><img class="tg-logo" src="{WEBGUI_LOGO_DATA_URI}" alt="TAK Gateway logo"><div class="titleblock"><h1>TAK Gateway Setup</h1>
<p class="help">Headless web setup UI. Use this page from another computer or phone to configure TAK Gateway on this server.</p>
</div></div><div class="doc-actions"><a class="doc-button" target="_blank" href="/docs/TAKGATE-GETTING-STARTED-v1.1.0.pdf?token={e(token)}">Getting Started</a><a class="doc-button" target="_blank" href="/docs/TAKGATE-LINUX-COMMAND-REFERENCE-v1.1.0.pdf?token={e(token)}">Linux Reference</a><a class="logout-button" href="/logout" aria-label="Log out of TAK Gateway" title="Log out of TAK Gateway"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M10 4H5v16h5"></path><path d="M14 8l4 4-4 4"></path><path d="M8 12h10"></path></svg><span>Log Out</span></a></div></div>
<div class="setup-note">TAK Gateway requires an OTS account/login to operate through OTS. For best separation, create an account used exclusively by TAK Gateway. Suggested examples: <code>takgate</code> or <code>takgateway</code>.</div>
<span class="badge">No desktop required</span><span class="badge">Writes /etc/tak-gateway</span><span class="badge">Temporary setup token protected</span>
{f'<div class="card"><strong class="ok">{e(message)}</strong></div>' if message else ''}
{webgui_auth_setup_html(token)}
<form method="post" action="/setup/" enctype="multipart/form-data">
<input type="hidden" name="token" value="{e(token)}">
{collapsible_card_start("TAK Server / OTS Connection", "TAK Server / OTS connection is managed through the OTS Certificate Setup assistant below.", "", False, open=True)}
{ots_status_html(core)}
{cert_assistant_inline(token)}
{collapsible_close()}

{collapsible_card_start("Direct EUD Feed", "ATAK/EUD clients connect directly to TAK Gateway to receive CoT data.", bool_select("DIRECT_FEED_ENABLE", direct.get("DIRECT_FEED_ENABLE", "false")), bool_value(direct.get("DIRECT_FEED_ENABLE", "false")), open=True)}
{direct_status_html(direct)}
<div class="grid">
<div><label>Bind Address</label><input name="DIRECT_FEED_BIND" value="{e(direct.get('DIRECT_FEED_BIND','0.0.0.0'))}"></div>
<div><label>Port</label><input name="DIRECT_FEED_PORT" value="{e(direct.get('DIRECT_FEED_PORT','4242'))}"></div>
<div><label>TLS</label><select name="DIRECT_FEED_TLS"><option value="off" {'selected' if direct.get('DIRECT_FEED_TLS','off')=='off' else ''}>OFF</option><option value="on" {'selected' if direct.get('DIRECT_FEED_TLS')=='on' else ''}>ON</option></select></div>
</div>
{collapsible_close()}

{priority_chain_card_html(token)}

{replay_mode_card_html(token)}

{basemaps_card_html(token, base_url)}

{collapsible_card_start("ADS-B Source", "Airplanes.live primary ADS-B with automatic ADSB.lol fallback.", bool_select("ADSB_ENABLE", adsb.get("ADSB_ENABLE", "false")), bool_value(adsb.get("ADSB_ENABLE", "false")), open=True)}
{adsb_status_html()}
<input type="hidden" name="ADSB_SOURCE_TYPE" value="airplanes_live">
<input type="hidden" name="ADSB_SOURCE_URL" value="https://api.airplanes.live/v2/point/{{lat}}/{{lon}}/{{radius_nm}}">
<input type="hidden" name="ADSB_SOURCE_PARSER" value="airplanes_live">
<input type="hidden" name="ADSB_FALLBACK_ENABLE" value="true">
<input type="hidden" name="ADSB_FALLBACK_URL" value="https://api.adsb.lol/v2/point/{{lat}}/{{lon}}/{{radius_nm}}">
<input type="hidden" name="ADSB_PRIMARY_RETRY_SECONDS" value="600">
<input type="hidden" name="ADSB_DYNAMIC_URL_ENABLE" value="true">
<input type="hidden" name="ADSB_CENTER_SOURCE" value="eud-priority-chain">
<input type="hidden" name="ADSB_MANUAL_CENTER" value="">
<input type="hidden" name="ADSB_SOURCE_TIMEOUT_SECONDS" value="{e(adsb.get('ADSB_SOURCE_TIMEOUT_SECONDS','10'))}">
<input type="hidden" name="ADSB_SOURCE_HEADER_1_NAME" value="">
<input type="hidden" name="ADSB_SOURCE_HEADER_1_VALUE" value="">
<div class="adsb-provider-note"><strong>Provider policy:</strong> Airplanes.live is primary. On transport/TLS/timeout/non-2xx/invalid response, TAK Gateway uses ADSB.lol and probes Airplanes.live again after 10 minutes. A valid empty aircraft response does not trigger fallback.</div>
<div class="nhc-grid-2">
<div class="nhc-group"><div class="nhc-group-title">Aircraft Publishing</div>
<div><label>Output</label><select name="ADSB_OUTPUT">{''.join([f'<option value="{v}" {"selected" if adsb.get("ADSB_OUTPUT","direct-feed")==v else ""}>{label}</option>' for v,label in [('tak-server','TAK Server / OTS Only'),('direct-feed','Direct EUD Feed Only'),('failover-direct-feed','Failover to Direct EUD Feed'),('disabled','Disabled')]])}</select></div>
<div><label>Range (mi)</label><div class="adsb-range-edit-row"><input id="adsbRangeMilesI206" name="ADSB_RANGE_MILES" type="number" min="1" max="288" step="0.1" inputmode="decimal" value="{e(adsb_range_text)}"><button id="adsbRangeAutoI206" class="adsb-range-auto-button{' selected' if adsb_range_mode=='default' else ''}" type="button">Auto</button><input id="adsbRangeModeI206" type="hidden" name="ADSB_RANGE_MODE" value="{e(adsb_range_mode)}"></div><p class="help">Enter 1–288 miles. Auto uses the selected Profile default; editing the field switches back to manual range.</p></div>
<div><label>Profile</label>{option_select("ADSB_PROFILE", adsb.get("ADSB_PROFILE","all"), (("all", "All"), ("tactical", "Tactical"), ("quiet", "Quiet"), ("mil", "Military"), ("heli", "Helicopters"), ("watch", "Watchlist")), "all")}</div>
<div class="adsb-filter-shell">
<div class="adsb-filter-title">Publishing Filters</div>
<div class="adsb-altitude-grid">
<label><span>Filter</span><select id="adsbAltitudeModeI203" name="ADSB_FILTER_ALTITUDE_MODE"><option value="all" {'selected' if adsb_alt_mode=='all' else ''}>All</option><option value="above" {'selected' if adsb_alt_mode=='above' else ''}>Above</option><option value="below" {'selected' if adsb_alt_mode=='below' else ''}>Below</option></select></label>
<label><span>Altitude</span><span class="adsb-altitude-value"><input id="adsbAltitudeValueI203" name="ADSB_FILTER_ALTITUDE_VALUE" type="number" min="0" step="1" inputmode="numeric" value="{e(adsb_alt_value_text)}" {'disabled' if adsb_alt_mode=='all' else ''}><button id="adsbAltitudeUnitI203" class="adsb-unit-button" type="button" {'disabled' if adsb_alt_mode=='all' else ''}>{e(adsb_alt_unit)}</button><input id="adsbAltitudeUnitHiddenI203" type="hidden" name="ADSB_FILTER_ALTITUDE_UNIT" value="{e(adsb_alt_unit)}"></span></label>
</div>
<div class="adsb-type-grid">
{''.join([f'<label class="adsb-type-card {"" if bool_value(adsb.get(key,"true"), True) else "is-off"}" data-adsb-filter-card="{code}"><input id="{field_id}" type="checkbox" {"checked" if bool_value(adsb.get(key,"true"), True) else ""}><span class="adsb-type-badge">{code}</span><span class="adsb-type-name">{label}</span><span class="adsb-type-check">{"✓" if bool_value(adsb.get(key,"true"), True) else "–"}</span><input type="hidden" name="{key}" value="{"true" if bool_value(adsb.get(key,"true"), True) else "false"}"></label>' for field_id,key,code,label in [('adsbFilterCivilI203','ADSB_FILTER_CIVIL','CIV','Civil'),('adsbFilterGovernmentI203','ADSB_FILTER_GOVERNMENT','GOV','Government'),('adsbFilterMilitaryI203','ADSB_FILTER_MILITARY','MIL','Military'),('adsbFilterUnknownI203','ADSB_FILTER_UNKNOWN','UNK','Unknown')]])}
</div>
<p class="adsb-filter-help">These controls filter live TAK publication after the selected Profile. Aircraft excluded only by these controls remain eligible for Replay recording when ADS-B Replay recording is enabled.</p>
</div>
<div class="adsb-watchlist-row"><div><label>Watchlist</label><textarea class="adsb-watchlist" name="ADSB_WATCHLIST_TEXT">{e(adsb_watchlist_text)}</textarea></div><div class="adsb-watchlist-note">Enter ICAO hex, registration/tail number, callsign/flight number for aircraft. Use one line per aircraft, capitalization does not matter.</div></div>
</div>
<div class="nhc-group"><div class="nhc-group-title">Timing</div>
<div><label>Aircraft Refresh Interval (s)</label><input name="ADSB_SOURCE_REFRESH_SECONDS" value="{e(adsb.get('ADSB_SOURCE_REFRESH_SECONDS','10'))}"></div>
<div><label>Aircraft Stale Time (s)</label><input name="ADSB_AIRCRAFT_STALE_SECONDS" value="{e(adsb.get('ADSB_AIRCRAFT_STALE_SECONDS','70'))}"></div>
<input type="hidden" name="ADSB_CENTER_REFRESH_SECONDS" value="{e(adsb.get('ADSB_CENTER_REFRESH_SECONDS','90'))}">
</div>
</div>
<script>
(function(){{
  const mode=document.getElementById('adsbAltitudeModeI203'), value=document.getElementById('adsbAltitudeValueI203'), unit=document.getElementById('adsbAltitudeUnitI203'), hidden=document.getElementById('adsbAltitudeUnitHiddenI203');
  function syncAltitude(){{const off=!mode||mode.value==='all';if(value)value.disabled=off;if(unit)unit.disabled=off;}}
  if(mode)mode.addEventListener('change',syncAltitude);
  if(unit)unit.addEventListener('click',function(){{if(!value||!hidden)return;let n=Number(value.value);if(!Number.isFinite(n)||n<0)n=0;if(hidden.value==='ft'){{value.value=String(Math.round(n*0.3048));hidden.value='m';unit.textContent='m';}}else{{value.value=String(Math.round(n/0.3048));hidden.value='ft';unit.textContent='ft';}}}});
  document.querySelectorAll('[data-adsb-filter-card]').forEach(function(card){{const cb=card.querySelector('input[type=checkbox]'), hid=card.querySelector('input[type=hidden]'), mark=card.querySelector('.adsb-type-check');if(!cb||!hid)return;function sync(){{hid.value=cb.checked?'true':'false';card.classList.toggle('is-off',!cb.checked);if(mark)mark.textContent=cb.checked?'✓':'–';}}cb.addEventListener('change',sync);sync();}});
  const rangeInput=document.getElementById('adsbRangeMilesI206'), rangeAuto=document.getElementById('adsbRangeAutoI206'), rangeMode=document.getElementById('adsbRangeModeI206');
  function syncRangeMode(){{if(rangeAuto&&rangeMode)rangeAuto.classList.toggle('selected',rangeMode.value==='default');}}
  if(rangeInput)rangeInput.addEventListener('input',function(){{if(rangeMode)rangeMode.value='manual';syncRangeMode();}});
  if(rangeAuto)rangeAuto.addEventListener('click',function(){{if(!rangeMode)return;rangeMode.value=rangeMode.value==='default'?'manual':'default';syncRangeMode();}});
  syncRangeMode();
  syncAltitude();
}})();
</script>
{collapsible_close()}
{external_sources_card_html(external)}

{source_extension_builder_card_html(token, collapsible_card_start, collapsible_close)}

{collapsible_card_start("Meshtastic", "Optional Meshtastic integration. Serial is common for USB-connected nodes.", bool_select("MESHTASTIC_ENABLE", mesh.get("MESHTASTIC_ENABLE", "false")), bool_value(mesh.get("MESHTASTIC_ENABLE", "false")), open=True)}
<div class="grid">
<div><label>Connection</label><select name="MESHTASTIC_CONNECTION"><option value="serial" {'selected' if mesh.get('MESHTASTIC_CONNECTION','serial')=='serial' else ''}>Serial</option><option value="tcp" {'selected' if mesh.get('MESHTASTIC_CONNECTION')=='tcp' else ''}>TCP</option></select></div>
<div><label>Serial Device</label><input name="MESHTASTIC_SERIAL_DEVICE" value="{e(mesh.get('MESHTASTIC_SERIAL_DEVICE','/dev/ttyUSB0'))}"></div>
<div><label>TCP Host</label><input name="MESHTASTIC_TCP_HOST" value="{e(mesh.get('MESHTASTIC_TCP_HOST','192.168.1.200'))}"></div>
<div><label>TCP Port</label><input name="MESHTASTIC_TCP_PORT" value="{e(mesh.get('MESHTASTIC_TCP_PORT','4403'))}"></div>
</div><hr>
<div class="grid">
<div><label>MeshChat Enable</label>{bool_select("MESHCHAT_ENABLE", mesh.get("MESHCHAT_ENABLE", "false"))}</div>
<div><label>MeshChat Channel Name</label><input name="MESHCHAT_CHANNEL_NAME" value="{e(mesh.get('MESHCHAT_CHANNEL_NAME','MeshChat'))}"></div>
<div><label>MeshChat Channel Index</label><input name="MESHCHAT_CHANNEL_INDEX" value="{e(mesh.get('MESHCHAT_CHANNEL_INDEX','2'))}"></div>
<div><label>Trusted Nodes</label><input name="MESHCHAT_TRUSTED_NODES" value="{e(mesh.get('MESHCHAT_TRUSTED_NODES',''))}"></div>
</div>
{collapsible_close()}

<div class="card"><button type="submit">Save</button><p class="help">After saving, run <code>sudo tak-gateway validate</code> and <code>sudo tak-gateway test</code> from SSH/terminal.</p></div>
</form>
{tak_map_enrollment_card_html(token, base_url, credential_csrf_token=credential_csrf_token)}
{backup_restore_card_html(credential_csrf_token)}
<footer class="release-footer" aria-label="TAK Gateway release information"><span>{e(package_version())}</span><span class="release-divider" aria-hidden="true">◆</span><span>{e(package_iteration())}</span></footer>
</div>
<script>
document.addEventListener('DOMContentLoaded', function () {{
  if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
  var setupToken = {json.dumps(token)};
  var autoApplyToastTimer = null;
  function showAutoApplyToast(message, isError) {{
    var toast = document.getElementById('autoApplyToast');
    if (!toast) {{
      toast = document.createElement('div');
      toast.id = 'autoApplyToast';
      toast.className = 'auto-apply-toast';
      document.body.appendChild(toast);
    }}
    toast.textContent = message || '';
    toast.classList.toggle('error', !!isError);
    toast.classList.add('show');
    if (autoApplyToastTimer) window.clearTimeout(autoApplyToastTimer);
    autoApplyToastTimer = window.setTimeout(function () {{ toast.classList.remove('show'); }}, isError ? 5200 : 2400);
  }}
  function autoApplyNamedValue(name, value, successMessage) {{
    var params = new URLSearchParams();
    params.set('token', setupToken);
    params.set('name', name || '');
    params.set('value', value || '');
    return fetch('/toggle-apply', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/x-www-form-urlencoded'}},
      body: params.toString()
    }}).then(function (resp) {{
      return resp.json().catch(function () {{ return {{ok:false, error:'Auto-apply failed.'}}; }});
    }}).then(function (data) {{
      if (!data || !data.ok) throw new Error((data && data.error) || 'Auto-apply failed.');
      showAutoApplyToast(successMessage || 'Toggle auto-applied.');
      return data;
    }});
  }}
  function syncHiddenForToggle(cb) {{
    var hidden = cb ? document.getElementById(cb.id + '_value') : null;
    if (hidden) hidden.value = cb.checked ? 'true' : 'false';
    return hidden;
  }}
  function autoApplyCheckboxToggle(cb) {{
    if (!cb) return;
    var hidden = syncHiddenForToggle(cb);
    var name = hidden ? hidden.name : cb.name;
    var value = cb.checked ? 'true' : 'false';
    var previous = !cb.checked;
    cb.disabled = true;
    var beforeToggle = Promise.resolve();
    if (name === 'TAKGW_REPLAY_RECORDING_ENABLE' && cb.checked) {{
      var recordingNameInput = document.getElementById('replayRecordingName');
      beforeToggle = autoApplyNamedValue('TAKGW_REPLAY_RECORDING_NAME', recordingNameInput ? recordingNameInput.value : '', 'Recording name saved.');
    }}
    beforeToggle.then(function () {{ return autoApplyNamedValue(name, value, 'Toggle auto-applied.'); }}).then(function () {{
      var recordingNameInput = document.getElementById('replayRecordingName');
      if (String(name || '').indexOf('TAKGW_REPLAY_') === 0 && window.requestReplayRefresh) window.requestReplayRefresh(true);
    }}).catch(function (err) {{
      cb.checked = previous;
      syncHiddenForToggle(cb);
      var card = cb.closest('.collapsible-card');
      if (card) card.classList.toggle('enabled', cb.checked);
      showAutoApplyToast(err.message || 'Toggle auto-apply failed.', true);
    }}).finally(function () {{ cb.disabled = false; }});
  }}
  window.showAutoApplyToast = showAutoApplyToast;
  window.autoApplyNamedValue = autoApplyNamedValue;
  function saveCardState(card) {{
    if (!card || !card.dataset || !card.dataset.cardId) return;
    var params = new URLSearchParams();
    params.set('token', setupToken);
    params.set('card_id', card.dataset.cardId);
    params.set('collapsed', card.open ? 'false' : 'true');
    fetch('/setup-ui-state', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/x-www-form-urlencoded'}},
      body: params.toString(),
      keepalive: true
    }}).catch(function () {{}});
  }}
  document.querySelectorAll('.header-controls').forEach(function (el) {{
    el.addEventListener('click', function (ev) {{ ev.stopPropagation(); }});
  }});
  document.querySelectorAll('.collapsible-card[data-card-id]').forEach(function (card) {{
    card.addEventListener('toggle', function () {{ saveCardState(card); }});
  }});
  document.querySelectorAll('.toggle-input').forEach(function (cb) {{
    var card = cb.closest('.collapsible-card');
    if (card) card.classList.toggle('enabled', cb.checked);
    cb.addEventListener('change', function () {{
      syncHiddenForToggle(cb);
      var c = cb.closest('.collapsible-card');
      if (c) c.classList.toggle('enabled', cb.checked);
      autoApplyCheckboxToggle(cb);
    }});
  }});
  document.querySelectorAll('.replay-toggle-input').forEach(function (cb) {{
    cb.addEventListener('change', function () {{
      syncHiddenForToggle(cb);
      autoApplyCheckboxToggle(cb);
    }});
  }});
  document.querySelectorAll('.auto-apply-checkbox').forEach(function (cb) {{
    cb.addEventListener('change', function () {{
      syncHiddenForToggle(cb);
      autoApplyCheckboxToggle(cb);
    }});
  }});
  document.querySelectorAll('.auto-apply-select').forEach(function (select) {{
    select.dataset.previousValue = select.value;
    select.addEventListener('change', function () {{
      var previous = select.dataset.previousValue || select.value;
      var message = select.dataset.autoApplyMessage || 'Setting auto-applied.';
      select.disabled = true;
      autoApplyNamedValue(select.name, select.value, message).then(function () {{
        select.dataset.previousValue = select.value;
      }}).catch(function (err) {{
        select.value = previous;
        showAutoApplyToast(err.message || 'Setting auto-apply failed.', true);
      }}).finally(function () {{ select.disabled = false; }});
    }});
  }});
  var replaySpeedHidden = document.getElementById('replaySpeedValueInput');
  var replayCustomSpeedInput = document.getElementById('replayCustomSpeedInput');
  var replayEstimateDuration = document.getElementById('replayEstimateDuration');
  var replayEstimateLine = document.getElementById('replayEstimateLine');
  var replaySelectedDurationSeconds = 0;
  function replayClampSpeed(v) {{
    if (!isFinite(v)) v = 2;
    return Math.min(120, Math.max(0.25, v));
  }}
  function replayFormatSpeed(v) {{
    v = replayClampSpeed(v);
    return Math.abs(v - Math.round(v)) < 0.0001 ? String(Math.round(v)) : String(Number(v.toFixed(2)));
  }}
  function replayFormatHms(seconds) {{
    seconds = Math.max(0, Math.round(Number(seconds) || 0));
    var h = Math.floor(seconds / 3600);
    var m = Math.floor((seconds % 3600) / 60);
    var s = seconds % 60;
    return String(h).padStart(2, '0') + ':' + String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
  }}
  function replayFormatDuration(seconds) {{
    seconds = Math.max(0, Math.round(Number(seconds) || 0));
    if (seconds <= 0) return '00:00:00';
    return replayFormatHms(seconds);
  }}
  function replayCurrentSpeedNumber() {{
    return replayClampSpeed(Number(replayCustomSpeedInput ? replayCustomSpeedInput.value : 2));
  }}
  function replayMarkSpeedButtons(speed) {{
    document.querySelectorAll('[data-replay-speed]').forEach(function (btn) {{
      var preset = Number(btn.getAttribute('data-replay-speed') || 0);
      btn.classList.toggle('active', Math.abs(preset - speed) < 0.001);
    }});
  }}
  function replaySetSpeed(value) {{
    var speed = replayClampSpeed(Number(value));
    var text = replayFormatSpeed(speed);
    if (replayCustomSpeedInput) replayCustomSpeedInput.value = text;
    if (replaySpeedHidden) replaySpeedHidden.value = text + 'x';
    replayMarkSpeedButtons(speed);
    replayUpdateEstimate();
  }}
  function replayUpdateEstimate(durationSeconds) {{
    if (typeof durationSeconds === 'number' && isFinite(durationSeconds)) replaySelectedDurationSeconds = Math.max(0, durationSeconds);
    var speed = replayCurrentSpeedNumber();
    if (replaySpeedHidden) replaySpeedHidden.value = replayFormatSpeed(speed) + 'x';
    replayMarkSpeedButtons(speed);
    if (replayEstimateDuration) replayEstimateDuration.textContent = replayFormatDuration(replaySelectedDurationSeconds);
    if (replayEstimateLine) replayEstimateLine.innerHTML = 'Speed <strong>' + replayFormatSpeed(speed) + 'x</strong> · Estimated playback <strong>' + replayFormatHms(replaySelectedDurationSeconds / speed) + '</strong>';
  }}
  document.querySelectorAll('[data-replay-speed]').forEach(function (btn) {{
    btn.addEventListener('click', function () {{ replaySetSpeed(Number(btn.getAttribute('data-replay-speed') || 2)); }});
  }});
  var replaySpeedUp = document.getElementById('replaySpeedUp');
  var replaySpeedDown = document.getElementById('replaySpeedDown');
  if (replaySpeedUp) replaySpeedUp.addEventListener('click', function () {{ replaySetSpeed(replayCurrentSpeedNumber() + 1); }});
  if (replaySpeedDown) replaySpeedDown.addEventListener('click', function () {{ replaySetSpeed(replayCurrentSpeedNumber() - 1); }});
  if (replayCustomSpeedInput) {{
    replayCustomSpeedInput.addEventListener('input', function () {{ replayUpdateEstimate(); }});
    replayCustomSpeedInput.addEventListener('blur', function () {{ replaySetSpeed(replayCurrentSpeedNumber()); }});
    replaySetSpeed(replayCustomSpeedInput.value || 2);
  }}
  function updateReplayUnitGroup(group) {{
    var valueEl = document.getElementById(group + 'Value');
    var unitEl = document.getElementById(group + 'Unit');
    var combinedEl = document.getElementById(group + 'Combined');
    if (!valueEl || !unitEl || !combinedEl) return;
    var value = String(valueEl.value || '').trim();
    var unit = String(unitEl.value || '').trim().toUpperCase();
    combinedEl.value = value === '' ? '' : (value === '0' ? '0' : (value + unit));
  }}
  document.querySelectorAll('[data-replay-unit-group]').forEach(function (btn) {{
    btn.addEventListener('click', function () {{
      var row = btn.closest('.replay-unit-row');
      if (!row) return;
      row.querySelectorAll('.replay-unit-btn').forEach(function (b) {{ b.classList.remove('selected'); }});
      btn.classList.add('selected');
      var group = btn.getAttribute('data-replay-unit-group') || '';
      var unitEl = document.getElementById(group + 'Unit');
      if (unitEl) unitEl.value = btn.getAttribute('data-replay-unit') || '';
      updateReplayUnitGroup(group);
    }});
  }});
  ['replayMaxDisk','replayRetention','replayMinFree'].forEach(function (group) {{
    var valueEl = document.getElementById(group + 'Value');
    if (valueEl) {{
      valueEl.addEventListener('input', function () {{ updateReplayUnitGroup(group); }});
      updateReplayUnitGroup(group);
    }}
  }});
  var customOpen = document.getElementById('replayCustomOpen');
  var customPopup = document.getElementById('replayCustomPopup');
  function replaySetCustomOpen(open) {{ if (customPopup) customPopup.classList.toggle('open', !!open); }}
  if (customOpen) customOpen.addEventListener('click', function () {{ replaySetCustomOpen(true); }});
  ['replayCustomClose','replayCustomCancel'].forEach(function (id) {{
    var el = document.getElementById(id);
    if (el) el.addEventListener('click', function () {{ replaySetCustomOpen(false); }});
  }});
  function pad2(n) {{ return String(n).padStart(2, '0'); }}
  function localDateValue(d) {{ return d.getFullYear() + '-' + pad2(d.getMonth()+1) + '-' + pad2(d.getDate()); }}
  function localTimeValue(d) {{ return pad2(d.getHours()) + ':' + pad2(d.getMinutes()); }}
  var startDate = document.getElementById('replayCustomStartDate');
  var startTime = document.getElementById('replayCustomStartTime');
  var endDate = document.getElementById('replayCustomEndDate');
  var endTime = document.getElementById('replayCustomEndTime');
  var startCombined = document.getElementById('replayCustomStartCombined');
  var endCombined = document.getElementById('replayCustomEndCombined');
  var selectedStart = document.getElementById('replaySelectedStart');
  var selectedEnd = document.getElementById('replaySelectedEnd');
  var durationEl = document.getElementById('replayCustomDuration');
  function updateReplayCustomCombined() {{
    if (startCombined && startDate && startTime) startCombined.value = (startDate.value && startTime.value) ? (startDate.value + 'T' + startTime.value) : '';
    if (endCombined && endDate && endTime) endCombined.value = (endDate.value && endTime.value) ? (endDate.value + 'T' + endTime.value) : '';
    if (durationEl && startCombined && endCombined && startCombined.value && endCombined.value) {{
      var start = new Date(startCombined.value);
      var end = new Date(endCombined.value);
      var mins = Math.round((end - start) / 60000);
      durationEl.textContent = mins > 0 ? ('Selected duration: ' + (mins >= 60 ? ((mins / 60).toFixed(mins % 60 ? 1 : 0) + ' hours') : (mins + ' minutes'))) : 'Selected duration: -';
      var customSeconds = Math.max(0, Math.round((end - start) / 1000));
      replayUpdateEstimate(customSeconds);
    }}
  }}
  [startDate,startTime,endDate,endTime].forEach(function (el) {{ if (el) el.addEventListener('input', updateReplayCustomCombined); }});
  if (startDate && startTime && endDate && endTime) {{
    updateReplayCustomCombined();
  }}
  var calDays = document.getElementById('replayCalendarDays');
  if (calDays) {{
    var today = new Date({custom_calendar_year}, {custom_calendar_month}, {custom_calendar_day});
    var year = today.getFullYear();
    var month = today.getMonth();
    var first = new Date(year, month, 1);
    var startOffset = first.getDay();
    var daysInMonth = new Date(year, month + 1, 0).getDate();
    for (var i = 0; i < 42; i++) {{
      var dayNum = i - startOffset + 1;
      var span = document.createElement('span');
      span.className = 'replay-day' + (dayNum < 1 || dayNum > daysInMonth ? ' dim' : '');
      span.textContent = dayNum < 1 || dayNum > daysInMonth ? '' : String(dayNum);
      if (dayNum === today.getDate()) span.className += ' selected-start selected-end';
      calDays.appendChild(span);
    }}
  }}
  function setReplayCustomFromPeriod(row) {{
    if (!row) return;
    if (selectedStart) selectedStart.value = row.getAttribute('data-start-utc') || '';
    if (selectedEnd) selectedEnd.value = row.getAttribute('data-end-utc') || '';
    var start = row.getAttribute('data-custom-start') || '';
    var end = row.getAttribute('data-custom-end') || '';
    if (start && start.indexOf('T') > 0) {{
      var parts = start.split('T');
      if (startDate) startDate.value = parts[0] || '';
      if (startTime) startTime.value = (parts[1] || '').slice(0,5);
    }}
    if (end && end.indexOf('T') > 0) {{
      var eparts = end.split('T');
      if (endDate) endDate.value = eparts[0] || '';
      if (endTime) endTime.value = (eparts[1] || '').slice(0,5);
    }}
    updateReplayCustomCombined();
    var dur = Number(row.getAttribute('data-duration-seconds') || 0);
    replayUpdateEstimate(isFinite(dur) ? dur : 0);
  }}
  var replayPeriodViewport = document.getElementById('replayPeriodViewport');
  var replayPeriodScrollbar = document.getElementById('replayPeriodScrollbar');
  var replayPeriodThumb = document.getElementById('replayPeriodThumb');
  function syncReplayPeriodThumb() {{
    if (!replayPeriodViewport || !replayPeriodScrollbar || !replayPeriodThumb) return;
    var trackHeight = replayPeriodScrollbar.clientHeight || 1;
    var contentHeight = replayPeriodViewport.scrollHeight || 1;
    var viewHeight = replayPeriodViewport.clientHeight || 1;
    if (contentHeight <= viewHeight + 1) {{
      replayPeriodScrollbar.classList.remove('active');
      replayPeriodThumb.style.height = Math.max(36, trackHeight - 4) + 'px';
      replayPeriodThumb.style.top = '2px';
      return;
    }}
    replayPeriodScrollbar.classList.add('active');
    var scrollable = Math.max(1, contentHeight - viewHeight);
    var thumbHeight = Math.max(36, Math.min(trackHeight - 4, Math.round((viewHeight / contentHeight) * trackHeight)));
    var maxTop = Math.max(0, trackHeight - thumbHeight - 4);
    var top = 2 + Math.round((replayPeriodViewport.scrollTop / scrollable) * maxTop);
    replayPeriodThumb.style.height = thumbHeight + 'px';
    replayPeriodThumb.style.top = top + 'px';
  }}
  if (replayPeriodViewport) replayPeriodViewport.addEventListener('scroll', syncReplayPeriodThumb);
  window.addEventListener('resize', syncReplayPeriodThumb);
  syncReplayPeriodThumb();
  var replayPeriodDragging = false;
  var replayPeriodDragStartY = 0;
  var replayPeriodStartScrollTop = 0;
  if (replayPeriodThumb) {{
    replayPeriodThumb.addEventListener('mousedown', function (ev) {{
      replayPeriodDragging = true;
      replayPeriodDragStartY = ev.clientY;
      replayPeriodStartScrollTop = replayPeriodViewport ? replayPeriodViewport.scrollTop : 0;
      document.body.style.userSelect = 'none';
      ev.preventDefault();
    }});
  }}
  window.addEventListener('mousemove', function (ev) {{
    if (!replayPeriodDragging || !replayPeriodViewport || !replayPeriodScrollbar || !replayPeriodThumb) return;
    var trackHeight = replayPeriodScrollbar.clientHeight || 1;
    var thumbHeight = replayPeriodThumb.clientHeight || 1;
    var maxTop = Math.max(1, trackHeight - thumbHeight - 4);
    var contentScrollable = Math.max(1, replayPeriodViewport.scrollHeight - replayPeriodViewport.clientHeight);
    var delta = ev.clientY - replayPeriodDragStartY;
    replayPeriodViewport.scrollTop = replayPeriodStartScrollTop + (delta / maxTop) * contentScrollable;
  }});
  window.addEventListener('mouseup', function () {{
    replayPeriodDragging = false;
    document.body.style.userSelect = '';
  }});
  if (replayPeriodScrollbar) {{
    replayPeriodScrollbar.addEventListener('click', function (ev) {{
      if (ev.target === replayPeriodThumb || !replayPeriodViewport || !replayPeriodThumb) return;
      var rect = replayPeriodScrollbar.getBoundingClientRect();
      var clickY = ev.clientY - rect.top;
      var thumbCenter = replayPeriodThumb.offsetTop + replayPeriodThumb.clientHeight / 2;
      replayPeriodViewport.scrollTop += clickY > thumbCenter ? replayPeriodViewport.clientHeight * 0.8 : -replayPeriodViewport.clientHeight * 0.8;
    }});
  }}
  var deleteModal = document.getElementById('replayDeleteModal');
  var deletePeriodLabel = document.getElementById('replayDeletePeriodLabel');
  var deleteSizeLabel = document.getElementById('replayDeleteSizeLabel');
  var deleteStart = document.getElementById('replayDeleteStart');
  var deleteEnd = document.getElementById('replayDeleteEnd');
  function replayEscapeHtml(value) {{
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {{
      return {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[ch] || ch;
    }});
  }}
  function replayLocalTextToInput(value) {{
    return String(value || '').replace(' ', 'T');
  }}
  function replayPeriodRowHtml(item, selected) {{
    item = item || {{}};
    var start = String(item.start || '');
    var end = String(item.end || '');
    var displayStart = String(item.display_start || start);
    var displayEnd = String(item.display_end || end);
    var sizeDisplay = String(item.size_display || '');
    var durationDisplay = String(item.duration_display || '');
    var periodName = String(item.name || displayStart);
    var durationSeconds = Number(item.duration_seconds || 0);
    if (!isFinite(durationSeconds)) durationSeconds = 0;
    return '<div class="replay-period-row' + (selected ? ' selected' : '') + '" data-replay-period-row data-start-utc="' + replayEscapeHtml(item.start_utc || '') + '" data-end-utc="' + replayEscapeHtml(item.end_utc || '') + '" data-parent-start-utc="' + replayEscapeHtml(item.parent_start_utc || item.start_utc || '') + '" data-parent-end-utc="' + replayEscapeHtml(item.parent_end_utc || item.end_utc || '') + '" data-chunk-safe="' + (item.daily_chunk_safe ? '1' : '0') + '" data-custom-start="' + replayEscapeHtml(replayLocalTextToInput(start)) + '" data-custom-end="' + replayEscapeHtml(replayLocalTextToInput(end)) + '" data-duration-seconds="' + replayEscapeHtml(String(durationSeconds)) + '" data-period-label="' + replayEscapeHtml(periodName) + '" data-size-display="' + replayEscapeHtml(sizeDisplay) + '">' +
      '<label class="replay-period-merge-check" title="Select recording"><input type="checkbox" class="replay-merge-select" aria-label="Select recording"></label>' +
      '<div class="replay-period-main"><strong>' + replayEscapeHtml(periodName) + '</strong><span>' + replayEscapeHtml(displayStart + ' - ' + displayEnd + ' · ' + durationDisplay) + '</span></div>' +
      '<div class="replay-period-right"><div class="replay-period-meta">' + replayEscapeHtml(sizeDisplay) + '</div><div class="replay-period-actions"><button class="replay-period-rename" type="button" aria-label="Rename replay period" title="Rename">✎</button><button class="replay-period-delete-x" type="button" aria-label="Delete replay period" title="Delete"' + (item.daily_chunk_safe ? '' : ' disabled') + '>×</button></div></div>' +
      '<div class="replay-period-rename-row"><input class="replay-period-rename-input" maxlength="100" value="' + replayEscapeHtml(periodName) + '" aria-label="Recording name"><button class="replay-period-rename-save" type="button">Save</button><button class="replay-period-rename-cancel" type="button">Cancel</button></div>' +
      '</div>';
  }}
  function replayGapSeconds(newer, older) {{
    var newerStartMs = Date.parse(String((newer || {{}}).start_utc || ''));
    var olderEndMs = Date.parse(String((older || {{}}).end_utc || ''));
    if (!isFinite(newerStartMs) || !isFinite(olderEndMs)) return 0;
    return Math.max(0, Math.round((newerStartMs - olderEndMs) / 1000));
  }}
  function replayGapDurationDisplay(totalSeconds) {{
    var seconds = Math.max(0, Math.round(Number(totalSeconds || 0)));
    if (!seconds) return '';
    var parts = [];
    [[86400,'day','days'],[3600,'hour','hours'],[60,'minute','minutes']].forEach(function(unit) {{
      var value = Math.floor(seconds / unit[0]);
      seconds = seconds % unit[0];
      if (value) parts.push(value + ' ' + (value === 1 ? unit[1] : unit[2]));
    }});
    if (seconds || !parts.length) parts.push(seconds + ' ' + (seconds === 1 ? 'second' : 'seconds'));
    return parts.join(' ');
  }}
  function replayGapRowHtml(newer, older) {{
    var gapSeconds = replayGapSeconds(newer, older);
    if (!gapSeconds) return '';
    var label = replayGapDurationDisplay(gapSeconds) + ' gap';
    return '<div class="replay-period-gap-row" data-replay-gap-row data-gap-seconds="' + replayEscapeHtml(String(gapSeconds)) + '" aria-label="' + replayEscapeHtml(label) + '"><span class="replay-period-gap-label">' + replayEscapeHtml(label) + '</span></div>';
  }}
  function replayPeriodListHtml(displayPeriods, selectedIndex) {{
    var html = [];
    displayPeriods.forEach(function(item, idx) {{
      html.push(replayPeriodRowHtml(item, idx === selectedIndex));
      if (idx + 1 < displayPeriods.length) {{
        var gapRow = replayGapRowHtml(item, displayPeriods[idx + 1]);
        if (gapRow) html.push(gapRow);
      }}
    }});
    return html.join('');
  }}
  function bindReplayPeriodRows() {{
    document.querySelectorAll('[data-replay-period-row]').forEach(function (row) {{
      row.addEventListener('click', function (ev) {{
        if (ev.target && ev.target.closest && (ev.target.closest('.replay-period-delete-x') || ev.target.closest('.replay-period-rename') || ev.target.closest('.replay-period-rename-row') || ev.target.closest('.replay-period-merge-check'))) return;
        document.querySelectorAll('[data-replay-period-row]').forEach(function (r) {{ r.classList.remove('selected'); }});
        row.classList.add('selected');
        setReplayCustomFromPeriod(row);
      }});
    }});
    document.querySelectorAll('.replay-period-delete-x').forEach(function (btn) {{
      btn.addEventListener('click', function (ev) {{
        ev.stopPropagation();
        var row = btn.closest('[data-replay-period-row]');
        if (!row || !deleteModal) return;
        if (deleteStart) deleteStart.value = row.getAttribute('data-start-utc') || '';
        if (deleteEnd) deleteEnd.value = row.getAttribute('data-end-utc') || '';
        if (deletePeriodLabel) deletePeriodLabel.textContent = row.getAttribute('data-period-label') || 'Replay period';
        if (deleteSizeLabel) deleteSizeLabel.textContent = (row.getAttribute('data-size-display') || 'Replay data') + ' will be deleted.';
        deleteModal.classList.add('show');
      }});
    }});
    if (typeof updateReplayMergeSelection === 'function') updateReplayMergeSelection();
  }}
  bindReplayPeriodRows();
  document.addEventListener('click', function (ev) {{
    var renameBtn = ev.target && ev.target.closest ? ev.target.closest('.replay-period-rename') : null;
    var saveBtn = ev.target && ev.target.closest ? ev.target.closest('.replay-period-rename-save') : null;
    var cancelBtn = ev.target && ev.target.closest ? ev.target.closest('.replay-period-rename-cancel') : null;
    if (!renameBtn && !saveBtn && !cancelBtn) return;
    ev.stopPropagation();
    var row = (renameBtn || saveBtn || cancelBtn).closest('[data-replay-period-row]');
    if (!row) return;
    if (renameBtn) {{
      document.querySelectorAll('[data-replay-period-row].renaming').forEach(function(r){{if(r!==row)r.classList.remove('renaming');}});
      row.classList.add('renaming');
      var input = row.querySelector('.replay-period-rename-input');
      if (input) {{ input.value = row.getAttribute('data-period-label') || ''; input.focus(); input.select(); }}
      return;
    }}
    if (cancelBtn) {{ row.classList.remove('renaming'); return; }}
    var input = row.querySelector('.replay-period-rename-input');
    var name = input ? input.value : '';
    saveBtn.disabled = true;
    var params = new URLSearchParams(); params.set('token', setupToken); params.set('view', 'daily'); params.set('start', row.getAttribute('data-start-utc') || ''); params.set('end', row.getAttribute('data-end-utc') || ''); params.set('name', name);
    fetch('/replay-rename-period', {{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:params.toString()}}).then(function(r){{return r.json();}}).then(function(d){{if(!d.ok) throw new Error(d.error || 'Rename failed.'); row.setAttribute('data-period-label', d.name || name); var label=row.querySelector('.replay-period-main strong'); if(label)label.textContent=d.name||name; row.classList.remove('renaming'); showAutoApplyToast('Recording renamed.'); replayLastPeriodsSignature=''; if(window.requestReplayRefresh) window.requestReplayRefresh(true);}}).catch(function(e){{showAutoApplyToast(e.message || 'Rename failed.', true);}}).finally(function(){{saveBtn.disabled=false;}});
  }});
  var replayNameSave = document.getElementById('replayRecordingNameSave');
  if (replayNameSave) replayNameSave.addEventListener('click', function () {{
    var input = document.getElementById('replayRecordingName');
    replayNameSave.disabled = true;
    autoApplyNamedValue('TAKGW_REPLAY_RECORDING_NAME', input ? input.value : '', 'Recording name saved.').then(function(){{ if(window.requestReplayRefresh) window.requestReplayRefresh(true); }}).catch(function(e){{showAutoApplyToast(e.message || 'Save failed.', true);}}).finally(function(){{replayNameSave.disabled=false;}});
  }});
  var rebuildIndexButton = document.getElementById('replayRebuildIndex');
  var replayIndexMessage = document.getElementById('replayIndexMessage');
  var replayIndexWasRebuilding = false;
  var mergeSelected = document.getElementById('replayMergeSelected');
  var deleteSelected = document.getElementById('replayDeleteSelected');
  var selectAllButton = document.getElementById('replaySelectAll');
  var mergeSelection = document.getElementById('replayMergeSelection');
  var mergeMessage = document.getElementById('replayMergeMessage');
  function setReplayIndexMessage(text, isError) {{
    if (!replayIndexMessage) return;
    replayIndexMessage.textContent = text || '';
    replayIndexMessage.classList.toggle('show', !!text);
    replayIndexMessage.style.borderColor = isError ? 'rgba(232,93,93,.55)' : 'rgba(90,185,220,.45)';
    replayIndexMessage.style.background = isError ? 'rgba(80,17,17,.20)' : 'rgba(45,130,165,.10)';
    replayIndexMessage.style.color = isError ? '#ffdada' : '#d7f5ff';
  }}
  function applyReplayIndexStatus(indexStatus) {{
    indexStatus = indexStatus || {{}};
    var rebuilding = !!indexStatus.rebuild_in_progress || indexStatus.state === 'rebuilding';
    var total = Number(indexStatus.rebuild_total_chunks || 0);
    var scanned = Number(indexStatus.rebuild_scanned_chunks || 0);
    var percent = Number(indexStatus.rebuild_progress_percent || 0);
    if (rebuildIndexButton) {{
      rebuildIndexButton.disabled = rebuilding;
      rebuildIndexButton.textContent = rebuilding ? 'Rebuilding...' : 'Rebuild Index';
    }}
    if (rebuilding) {{
      var progressText = indexStatus.rebuild_message || 'Rebuilding Replay index...';
      if (total > 0) progressText = 'Rebuilding Replay index: ' + scanned + ' of ' + total + ' chunks (' + percent.toFixed(1) + '%).';
      setReplayIndexMessage(progressText, false);
    }} else if (replayIndexWasRebuilding) {{
      if (indexStatus.state === 'ready' || indexStatus.state === 'ready-with-warnings') {{
        setReplayIndexMessage(indexStatus.rebuild_message || ('Replay index rebuild complete. ' + Number(indexStatus.chunk_count || 0) + ' chunks indexed.'), false);
        replayLastPeriodsSignature = '';
      }} else if (indexStatus.last_error) {{
        setReplayIndexMessage('Replay index rebuild failed: ' + indexStatus.last_error, true);
      }}
    }} else if (indexStatus.state === 'error' && indexStatus.last_error) {{
      setReplayIndexMessage('Replay index error: ' + indexStatus.last_error, true);
    }}
    replayIndexWasRebuilding = rebuilding;
  }}
  function replayIndexUiState(stateValue, ready, running, progress) {{
    var stateName = String(stateValue || 'unknown').trim().toLowerCase();
    if (ready || stateName === 'ready' || stateName === 'ready-with-warnings') return {{label:'READY', cls:'ready'}};
    if (stateName === 'extending' || stateName === 'pruning') return {{label:stateName.toUpperCase(), cls:'working'}};
    if (running || stateName === 'queued' || stateName === 'rebuilding' || stateName === 'updating') {{
      var pct = Number(progress || 0);
      return {{label:'REBUILDING' + (pct > 0 ? ' · ' + pct.toFixed(1) + '%' : ''), cls:'working'}};
    }}
    if (stateName === 'coverage-gap') return {{label:'COVERAGE GAP', cls:'error'}};
    if (stateName === 'error' || stateName === 'failed' || stateName === 'repair-required') return {{label:'ERROR', cls:'error'}};
    if (stateName === 'missing' || stateName === 'not-built' || stateName === 'not_built') return {{label:'NOT BUILT', cls:'missing'}};
    return {{label:(stateName.replace(/_/g, ' ').toUpperCase() || 'UNKNOWN'), cls:'missing'}};
  }}
  function replayFormatCount(value) {{
    var n = Number(value || 0);
    if (!isFinite(n)) n = 0;
    return Math.max(0, Math.round(n)).toLocaleString();
  }}
  function replayFormatStatusTime(value) {{
    if (!value) return '—';
    var d = new Date(value);
    if (!isFinite(d.getTime())) return String(value);
    return d.toLocaleString([], {{year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit'}});
  }}
  function replayApplyIndexStateElement(id, state) {{
    var el = document.getElementById(id);
    if (!el) return;
    el.textContent = state.label;
    el.classList.remove('ready','working','error','missing');
    el.classList.add(state.cls);
  }}
  function applyReplayMaintenanceStatus(status) {{
    status = status || {{}};
    var indexStatus = status.period_index || {{}};
    var maintenance = status.maintenance || {{}};
    var search = maintenance.search_index || {{}};
    var checkpoints = maintenance.state_checkpoints || {{}};
    var periodProgress = Number(indexStatus.rebuild_progress_percent || 0);
    replayApplyIndexStateElement('replayPeriodIndexState', replayIndexUiState(indexStatus.state, !!indexStatus.ready, !!indexStatus.rebuild_in_progress, periodProgress));

    var searchProgress = Math.max(0, Math.min(100, Number(search.progress_percent || 0)));
    var searchState = replayIndexUiState(search.state, !!search.ready, !!search.running, searchProgress);
    replayApplyIndexStateElement('replaySearchIndexState', searchState);
    var searchProgressEl = document.getElementById('replaySearchIndexProgress');
    var searchProgressFill = document.getElementById('replaySearchIndexProgressFill');
    var searchDetail = document.getElementById('replaySearchIndexDetail');
    if (searchProgressEl) searchProgressEl.classList.toggle('show', searchState.cls === 'working');
    if (searchProgressFill) searchProgressFill.style.width = searchProgress.toFixed(1) + '%';
    if (searchDetail) searchDetail.classList.toggle('show', searchState.cls === 'working');
    var chunkText = document.getElementById('replaySearchIndexChunkText');
    var identityText = document.getElementById('replaySearchIndexIdentityText');
    if (chunkText) chunkText.textContent = replayFormatCount(search.chunk_count) + ' / ' + replayFormatCount(search.total_chunk_count || indexStatus.chunk_count) + ' chunks';
    if (identityText) identityText.textContent = replayFormatCount(search.identity_count) + ' identities';
    var aliasCount = document.getElementById('replaySearchAliasCount');
    if (aliasCount) aliasCount.textContent = replayFormatCount(search.alias_count);
    var lastSuccessful = document.getElementById('replaySearchLastSuccessful');
    if (lastSuccessful) lastSuccessful.textContent = replayFormatStatusTime(search.last_successful_at);

    var checkpointProgress = Math.max(0, Math.min(100, Number(checkpoints.progress_percent || 0)));
    var checkpointState = replayIndexUiState(checkpoints.state, !!checkpoints.ready, !!checkpoints.running, checkpointProgress);
    replayApplyIndexStateElement('replayStateCheckpointState', checkpointState);
    var checkpointProgressEl = document.getElementById('replayStateCheckpointProgress');
    var checkpointProgressFill = document.getElementById('replayStateCheckpointProgressFill');
    var checkpointDetail = document.getElementById('replayStateCheckpointDetail');
    var checkpointRebuilding = String(checkpoints.state || '').toLowerCase() === 'rebuilding' || String(checkpoints.state || '').toLowerCase() === 'queued';
    if (checkpointProgressEl) checkpointProgressEl.classList.toggle('show', checkpointRebuilding);
    if (checkpointProgressFill) checkpointProgressFill.style.width = checkpointProgress.toFixed(1) + '%';
    if (checkpointDetail) checkpointDetail.classList.toggle('show', checkpointState.cls === 'working' || checkpointRebuilding);
    var checkpointCount = document.getElementById('replayStateCheckpointCountText');
    if (checkpointCount) checkpointCount.textContent = replayFormatCount(checkpoints.checkpoint_count) + ' checkpoints';
    var checkpointMessage = document.getElementById('replayStateCheckpointMessage');
    if (checkpointMessage) checkpointMessage.textContent = checkpoints.message || '';
  }}

  function setReplayMergeMessage(text, isError) {{
    if (!mergeMessage) return;
    mergeMessage.textContent = text || '';
    mergeMessage.classList.toggle('show', !!text);
    mergeMessage.style.borderColor = isError ? 'rgba(232,93,93,.55)' : 'rgba(57,255,136,.40)';
    mergeMessage.style.background = isError ? 'rgba(80,17,17,.20)' : 'rgba(57,255,136,.08)';
    mergeMessage.style.color = isError ? '#ffdada' : '#caffda';
  }}
  function replayReadJsonResponse(response, actionLabel) {{
    return response.text().then(function(text) {{
      var data = null;
      try {{ data = JSON.parse(text); }}
      catch (err) {{
        throw new Error((actionLabel || 'Replay request') + ' returned HTTP ' + response.status + ' instead of JSON.');
      }}
      if (!response.ok) throw new Error((data && (data.error || data.message)) || ((actionLabel || 'Replay request') + ' failed with HTTP ' + response.status + '.'));
      return data;
    }});
  }}
  function replayMergeRows() {{
    return Array.prototype.slice.call(document.querySelectorAll('[data-replay-period-row]')).filter(function(r){{var c=r.querySelector('.replay-merge-select'); return c && c.checked;}});
  }}
  function replaySelectableRows() {{
    return Array.prototype.slice.call(document.querySelectorAll('[data-replay-period-row]')).filter(function(r){{return !!r.querySelector('.replay-merge-select');}});
  }}
  function updateReplayMergeSelection() {{
    var rows = replayMergeRows();
    var allRows = replaySelectableRows();
    if (mergeSelection) mergeSelection.textContent = rows.length ? (rows.length + (rows.length === 1 ? ' day selected' : ' days selected')) : 'Select days for delete; select two complete recordings to merge.';
    var groups = {{}};
    allRows.forEach(function(row) {{
      var key = (row.getAttribute('data-parent-start-utc') || '') + '|' + (row.getAttribute('data-parent-end-utc') || '');
      if (!groups[key]) groups[key] = {{total:0, checked:0}};
      groups[key].total++;
      if (rows.indexOf(row) !== -1) groups[key].checked++;
    }});
    var chosenGroups = Object.keys(groups).filter(function(key) {{ return groups[key].checked > 0; }});
    var completeMerge = chosenGroups.length === 2 && chosenGroups.every(function(key) {{ return groups[key].checked === groups[key].total; }});
    if (mergeSelected) mergeSelected.disabled = !completeMerge;
    if (deleteSelected) deleteSelected.disabled = rows.length === 0;
    if (selectAllButton) selectAllButton.textContent = allRows.length > 0 && rows.length === allRows.length ? 'Clear All' : 'Select All';
    if (rows.length <= 2) setReplayMergeMessage('', false);
  }}
  document.addEventListener('change', function(ev) {{ if (ev.target && ev.target.classList && ev.target.classList.contains('replay-merge-select')) updateReplayMergeSelection(); }});
  if (selectAllButton) selectAllButton.addEventListener('click', function () {{
    var allRows = replaySelectableRows();
    var selectedRows = replayMergeRows();
    var select = !(allRows.length > 0 && selectedRows.length === allRows.length);
    allRows.forEach(function(row) {{ var c=row.querySelector('.replay-merge-select'); if(c)c.checked=select; }});
    updateReplayMergeSelection();
  }});
  if (deleteSelected) deleteSelected.addEventListener('click', function () {{
    var rows = replayMergeRows();
    if (!rows.length) return;
    var noun = rows.length === 1 ? 'entry' : 'entries';
    if (!window.confirm('Delete ' + rows.length + ' selected Replay ' + noun + '? This permanently removes their recorded chunks and cannot be undone.')) return;
    deleteSelected.disabled = true;
    var ranges = rows.map(function(row) {{ return {{start:row.getAttribute('data-start-utc')||'', end:row.getAttribute('data-end-utc')||''}}; }});
    var p = new URLSearchParams(); p.set('token', setupToken); p.set('view', 'daily'); p.set('ranges', JSON.stringify(ranges));
    fetch('/replay-delete-periods', {{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:p.toString()}})
      .then(function(r){{return replayReadJsonResponse(r, 'Replay delete');}})
      .then(function(d){{if(!d.ok) throw new Error(d.error||'Delete failed.'); setReplayMergeMessage((d.entries_removed||rows.length) + ' Replay ' + noun + ' deleted.', false); showAutoApplyToast('Selected Replay entries deleted.'); replayLastPeriodsSignature=''; if(window.requestReplayRefresh) window.requestReplayRefresh(true);}})
      .catch(function(e){{setReplayMergeMessage(e.message||'Delete failed.',true);}})
      .finally(function(){{updateReplayMergeSelection();}});
  }});
  updateReplayMergeSelection();
  if (mergeSelected) mergeSelected.addEventListener('click', function () {{
    var rows = replayMergeRows();
    var parents = {{}};
    rows.forEach(function(row) {{
      var k = (row.getAttribute('data-parent-start-utc') || '') + '|' + (row.getAttribute('data-parent-end-utc') || '');
      if (!parents[k]) parents[k] = {{start:row.getAttribute('data-parent-start-utc')||'', end:row.getAttribute('data-parent-end-utc')||'', label:row.getAttribute('data-period-label')||''}};
    }});
    var groups = Object.keys(parents).map(function(k){{return parents[k];}}).sort(function(a,b){{return Date.parse(a.start)-Date.parse(b.start);}});
    if (groups.length !== 2 || mergeSelected.disabled) {{ setReplayMergeMessage('Select every day belonging to exactly two adjacent recordings.', true); return; }}
    var name = window.prompt('Merged recording name', groups[0].label);
    if (name === null) return;
    mergeSelected.disabled = true;
    setReplayMergeMessage('', false);
    var p = new URLSearchParams(); p.set('token',setupToken); p.set('first_start',groups[0].start); p.set('first_end',groups[0].end); p.set('second_start',groups[1].start); p.set('second_end',groups[1].end); p.set('name',name);
    fetch('/replay-merge-periods',{{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:p.toString()}}).then(function(r){{return r.json();}}).then(function(d){{if(!d.ok) throw new Error(d.error||'Merge failed.'); setReplayMergeMessage('Recordings merged successfully.', false); showAutoApplyToast('Recordings merged.'); replayLastPeriodsSignature=''; if(window.requestReplayRefresh) window.requestReplayRefresh(true);}}).catch(function(e){{setReplayMergeMessage(e.message||'Merge failed.',true);}}).finally(function(){{updateReplayMergeSelection();}});
  }});
  if (rebuildIndexButton) rebuildIndexButton.addEventListener('click', function () {{
    if (rebuildIndexButton.disabled) {{ setReplayIndexMessage('Rebuild already in progress.', false); return; }}
    if (!window.confirm('Rebuild the Replay period index from the existing recording chunks? Recording can continue while the rebuild runs.')) return;
    rebuildIndexButton.disabled = true;
    rebuildIndexButton.textContent = 'Rebuilding...';
    setReplayIndexMessage('Starting Replay index rebuild...', false);
    var p = new URLSearchParams(); p.set('token', setupToken);
    fetch('/replay-rebuild-index', {{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:p.toString()}})
      .then(function(r){{return r.json();}})
      .then(function(d){{
        if (!d.ok) throw new Error(d.error || d.message || 'Replay index rebuild could not start.');
        if (d.already_in_progress) {{
          setReplayIndexMessage('Rebuild already in progress.', false);
        }} else {{
          setReplayIndexMessage(d.message || 'Replay index rebuild started.', false);
        }}
        replayIndexWasRebuilding = true;
        if (window.requestReplayRefresh) window.requestReplayRefresh(true);
      }})
      .catch(function(e){{
        rebuildIndexButton.disabled = false;
        rebuildIndexButton.textContent = 'Rebuild Index';
        setReplayIndexMessage(e.message || 'Replay index rebuild could not start.', true);
      }});
  }});
  var initialPeriod = document.querySelector('[data-replay-period-row].selected') || document.querySelector('[data-replay-period-row]');
  if (initialPeriod) setReplayCustomFromPeriod(initialPeriod);
  var deleteCancel = document.getElementById('replayDeleteCancel');
  if (deleteCancel) deleteCancel.addEventListener('click', function () {{
    if (deleteModal) deleteModal.classList.remove('show');
    if (deleteStart) deleteStart.value = '';
    if (deleteEnd) deleteEnd.value = '';
  }});
  if (deleteModal) deleteModal.addEventListener('click', function (ev) {{
    if (ev.target === deleteModal) {{
      deleteModal.classList.remove('show');
      if (deleteStart) deleteStart.value = '';
      if (deleteEnd) deleteEnd.value = '';
    }}
  }});
  document.querySelectorAll('[data-replay-source]').forEach(function (btn) {{
    btn.addEventListener('click', function () {{
      var name = btn.getAttribute('data-replay-source');
      var input = name ? document.querySelector('input[name="' + name + '"]') : null;
      if (!input) return;
      var previousValue = input.value;
      var active = !btn.classList.contains('active');
      btn.classList.toggle('active', active);
      btn.classList.toggle('inactive', !active);
      input.value = active ? 'true' : 'false';
      btn.disabled = true;
      autoApplyNamedValue(name, input.value, 'Replay source toggle auto-applied.').then(function () {{ if (window.requestReplayRefresh) window.requestReplayRefresh(true); }}).catch(function (err) {{
        input.value = previousValue;
        var restoreActive = previousValue === 'true';
        btn.classList.toggle('active', restoreActive);
        btn.classList.toggle('inactive', !restoreActive);
        showAutoApplyToast(err.message || 'Replay source auto-apply failed.', true);
      }}).finally(function () {{ btn.disabled = false; }});
    }});
  }});
  var replayProgressPlaying = document.getElementById('replayProgressPlaying');
  var replayProgressPercentText = document.getElementById('replayProgressPercentText');
  var replayProgressSpeedText = document.getElementById('replayProgressSpeedText');
  var replayProgressFill = document.getElementById('replayProgressFill');
  var replayProgressTrack = document.getElementById('replayProgressTrack');
  var replayProgressState = document.getElementById('replayProgressState');
  var replayLoadText = document.getElementById('replayLoadText');
  var replayLoadFill = document.getElementById('replayLoadFill');
  var replayCardStatusMessage = document.getElementById('replayCardStatusMessage');
  var replaySeekPercent = document.getElementById('replaySeekPercent');
  var replaySeekSubmit = document.getElementById('replaySeekSubmit');
  var replayBackButton = document.getElementById('replayBackButton');
  var replayPlayPauseButton = document.getElementById('replayPlayPauseButton');
  function applyReplayProgress(status) {{
    if (!status) return;
    var rawState = status.playback_state || {{}};
    var active = !!status.playback_active || !!rawState.active;
    // Ignore retained completion/stop fields when no session is active.  They
    // are historical diagnostics, not the current control-panel state.
    var st = active ? rawState : {{}};
    var percent = Number(st.progress_percent || 0);
    if (!isFinite(percent)) percent = 0;
    percent = Math.max(0, Math.min(100, percent));
    var percentDisplay = st.progress_percent_display || (Math.round(percent) + '%');
    var currentDisplay = st.current_display || '00:00:00';
    var selectedRowForIdle = replayPeriodList ? (replayPeriodList.querySelector('[data-replay-period-row].selected') || replayPeriodList.querySelector('[data-replay-period-row]')) : null;
    var selectedSecondsForIdle = selectedRowForIdle ? Number(selectedRowForIdle.getAttribute('data-duration-seconds') || 0) : 0;
    var totalDisplay = st.total_display || replayFormatHms(selectedSecondsForIdle);
    var speedDisplay = st.speed || (replaySpeedHidden ? replaySpeedHidden.value : '2x');
    if (replayProgressPlaying) replayProgressPlaying.textContent = 'Playing: ' + currentDisplay + ' of ' + totalDisplay;
    if (replayProgressPercentText) replayProgressPercentText.textContent = 'Progress: ' + percentDisplay;
    if (replayProgressSpeedText) replayProgressSpeedText.textContent = 'Speed: ' + speedDisplay;
    var progressEstimateText = document.getElementById('replayProgressEstimateText');
    if (progressEstimateText) {{
      var speedNum = replayClampSpeed(Number(String(speedDisplay || '2x').replace(/x$/i, '')));
      var totalSeconds = Number(st.total_seconds || 0);
      progressEstimateText.textContent = 'Estimated playback: ' + replayFormatHms(totalSeconds / speedNum);
    }}
    if (replayProgressFill) replayProgressFill.style.width = percent + '%';
    var loadPercent = Math.max(0, Math.min(100, Number(st.buffer_percent != null ? st.buffer_percent : (st.load_percent || 0))));
    if (replayLoadFill) replayLoadFill.style.width = loadPercent + '%';
    if (replayLoadText) replayLoadText.textContent = 'Buffered ahead: ' + (st.buffer_ahead_display || '00:00:00') + ' · ' + Number(st.buffer_events || 0) + ' events ready';
    var preparing = active && (st.phase === 'preparing' || st.phase === 'clearing' || st.phase === 'buffering' || st.phase === 'seek_pending' || st.phase === 'error');
    var playingNow = active && !st.paused && st.phase === 'playing';
    var label = st.paused ? 'Paused' : (active ? (preparing ? (st.phase_display || 'Preparing playback...') : 'Playing') : 'Stopped');
    if (replayBackButton) replayBackButton.disabled = !active || preparing;
    if (replayPlayPauseButton) {{
      var mode = playingNow ? 'pause' : 'play';
      var action = playingNow ? '/replay-pause' : '/replay-resume';
      var buttonLabel = playingNow ? 'Pause' : 'Play';
      replayPlayPauseButton.setAttribute('data-mode', mode);
      replayPlayPauseButton.setAttribute('data-replay-action', action);
      replayPlayPauseButton.setAttribute('title', buttonLabel);
      replayPlayPauseButton.setAttribute('aria-label', buttonLabel);
      replayPlayPauseButton.disabled = !active || preparing;
    }}
    if (replayProgressState) {{
      replayProgressState.textContent = label;
      replayProgressState.classList.toggle('off', !active);
    }}
    if (replayCardStatusMessage) {{
      var notice = status.ui_notice || {{}};
      replayCardStatusMessage.textContent = notice.message || label;
      replayCardStatusMessage.classList.toggle('error', notice.level === 'error' || st.phase === 'error');
      replayCardStatusMessage.classList.toggle('success', notice.level === 'success' || st.phase === 'completed');
    }}
  }}
  var replayHeaderRecordingBadge = document.getElementById('replayHeaderRecordingBadge');
  var replayHeaderPlaybackBadge = document.getElementById('replayHeaderPlaybackBadge');
  var replayStorageMeter = document.getElementById('replayStorageMeter');
  var replayStorageFill = document.getElementById('replayStorageFill');
  var replayStorageText = document.getElementById('replayStorageText');
  var replayPeriodList = document.getElementById('replayPeriodList');
  var replayCustomRangeText = document.getElementById('replayCustomRangeText');
  function replaySetBadge(el, label, active) {{
    if (!el) return;
    var dot = el.querySelector('.replay-dot');
    el.textContent = label;
    if (dot) el.insertBefore(dot, el.firstChild);
    el.classList.toggle('off', !active);
  }}
  var replayLastPeriodsSignature = '';
  function applyReplayPeriods(status) {{
    if (!replayPeriodList || !status) return;
    var periods = Array.isArray(status.periods) ? status.periods : [];
    var periodsSignature = JSON.stringify(periods.map(function (item) {{ return [item.start_utc || '', item.end_utc || '', item.size_bytes || 0, item.chunk_count || 0, item.name || '']; }}));
    if (periodsSignature === replayLastPeriodsSignature) return;
    replayLastPeriodsSignature = periodsSignature;
    var displayPeriods = periods.slice().reverse();
    var previousSelected = selectedStart ? selectedStart.value : '';
    var replayUiState = {{ mergeStarts: [], renamingStart: '', renameDraft: '', renameSelectionStart: null, renameSelectionEnd: null, renameHadFocus: false, scrollTop: replayPeriodViewport ? replayPeriodViewport.scrollTop : 0 }};
    replayPeriodList.querySelectorAll('[data-replay-period-row]').forEach(function (row) {{
      var rowStart = row.getAttribute('data-start-utc') || '';
      var checkbox = row.querySelector('.replay-merge-select');
      if (checkbox && checkbox.checked && rowStart) replayUiState.mergeStarts.push(rowStart);
      if (row.classList.contains('renaming') && rowStart) {{
        replayUiState.renamingStart = rowStart;
        var renameInput = row.querySelector('.replay-period-rename-input');
        if (renameInput) {{
          replayUiState.renameDraft = renameInput.value;
          replayUiState.renameSelectionStart = renameInput.selectionStart;
          replayUiState.renameSelectionEnd = renameInput.selectionEnd;
          replayUiState.renameHadFocus = document.activeElement === renameInput;
        }}
      }}
    }});
    if (!displayPeriods.length) {{
      replayPeriodList.innerHTML = '<div class="replay-period-row" data-duration-seconds="0"><span></span><div class="replay-period-main"><strong>No replay data available yet</strong><span>Continuous recorded periods will appear here.</span></div><div class="replay-period-meta">0 B</div></div>';
      if (replayCustomRangeText) replayCustomRangeText.textContent = 'none';
      if (selectedStart) selectedStart.value = '';
      if (selectedEnd) selectedEnd.value = '';
      replayUpdateEstimate(0);
      syncReplayPeriodThumb();
      return;
    }}
    var selectedIndex = 0;
    if (previousSelected) {{
      displayPeriods.forEach(function (item, idx) {{ if (String(item.start_utc || '') === previousSelected) selectedIndex = idx; }});
    }}
    replayPeriodList.innerHTML = replayPeriodListHtml(displayPeriods, selectedIndex);
    bindReplayPeriodRows();
    replayPeriodList.querySelectorAll('[data-replay-period-row]').forEach(function (row) {{
      var rowStart = row.getAttribute('data-start-utc') || '';
      var checkbox = row.querySelector('.replay-merge-select');
      if (checkbox && replayUiState.mergeStarts.indexOf(rowStart) !== -1) checkbox.checked = true;
      if (rowStart && rowStart === replayUiState.renamingStart) {{
        row.classList.add('renaming');
        var renameInput = row.querySelector('.replay-period-rename-input');
        if (renameInput) {{
          renameInput.value = replayUiState.renameDraft;
          if (replayUiState.renameHadFocus) {{
            renameInput.focus();
            if (typeof renameInput.setSelectionRange === 'function' && replayUiState.renameSelectionStart != null && replayUiState.renameSelectionEnd != null) {{
              renameInput.setSelectionRange(replayUiState.renameSelectionStart, replayUiState.renameSelectionEnd);
            }}
          }}
        }}
      }}
    }});
    if (replayPeriodViewport) replayPeriodViewport.scrollTop = replayUiState.scrollTop;
    if (typeof updateReplayMergeSelection === 'function') updateReplayMergeSelection();
    var selectedRow = replayPeriodList.querySelector('[data-replay-period-row].selected') || replayPeriodList.querySelector('[data-replay-period-row]');
    if (selectedRow) setReplayCustomFromPeriod(selectedRow);
    if (replayCustomRangeText) replayCustomRangeText.textContent = String((periods[0] && (periods[0].display_start || periods[0].start) || '') + ' - ' + (periods[periods.length - 1] && (periods[periods.length - 1].display_end || periods[periods.length - 1].end) || ''));
    syncReplayPeriodThumb();
  }}
  function applyReplayDynamicStatus(status) {{
    if (!status) return;
    var recordingActive = !!status.recording_enabled;
    var playbackActive = !!status.playback_active || !!(status.playback_state && status.playback_state.active);
    replaySetBadge(replayHeaderRecordingBadge, 'Recording ' + (recordingActive ? 'On' : 'Off'), recordingActive);
    // Keep the visible recording toggle synchronized with controller/plugin
    // changes instead of updating only the header badge.
    var recordingToggle = document.getElementById('replay_toggle_TAKGW_REPLAY_RECORDING_ENABLE');
    var recordingToggleValue = document.getElementById('replay_toggle_TAKGW_REPLAY_RECORDING_ENABLE_value');
    if (recordingToggle && recordingToggle.checked !== recordingActive) recordingToggle.checked = recordingActive;
    if (recordingToggleValue) recordingToggleValue.value = recordingActive ? 'true' : 'false';
    replaySetBadge(replayHeaderPlaybackBadge, playbackActive ? 'Playback Running' : 'Playback Off', playbackActive);
    var pct = status.used_percent;
    if (pct == null || !isFinite(Number(pct))) pct = status.max_bytes ? 0 : 100;
    pct = Math.max(0, Math.min(100, Number(pct) || 0));
    if (replayStorageFill) replayStorageFill.style.width = pct + '%';
    if (replayStorageMeter) replayStorageMeter.classList.toggle('unlimited', !status.max_bytes);
    if (replayStorageText) {{
      var used = status.used_display || '0 B';
      var maxv = status.max_display || 'No limit';
      var oldest = status.oldest_chunk || 'none';
      var newest = status.newest_chunk || 'none';
      replayStorageText.textContent = status.max_bytes ? (used + ' / ' + maxv + '. Oldest chunk: ' + oldest + '. Newest chunk: ' + newest + '.') : (used + '. No max disk limit. Oldest chunk: ' + oldest + '. Newest chunk: ' + newest + '.');
    }}
    applyReplayPeriods(status);
    applyReplayProgress(status);
    applyReplayIndexStatus(status.period_index || {{}});
    applyReplayMaintenanceStatus(status);
  }}
  var replayStatusTimer = null;
  var replayStatusBusy = false;
  var replayLastStatus = null;
  var replayStatusGeneration = 0;
  var replayAppliedGeneration = 0;
  function replayCardIsOpen() {{
    var card = document.querySelector('.replay-card');
    return !!(card && card.open);
  }}
  function replayNextRefreshDelay(status) {{
    var st = status || replayLastStatus || {{}};
    if (!!st.playback_active || !!(st.playback_state && st.playback_state.active)) return 1000;
    if (st.period_index && (st.period_index.rebuild_in_progress || st.period_index.state === 'rebuilding')) return 1000;
    var maintenance = st.maintenance || {{}};
    var search = maintenance.search_index || {{}};
    var checkpoints = maintenance.state_checkpoints || {{}};
    if (search.running || search.state === 'queued' || search.state === 'rebuilding' || checkpoints.running || checkpoints.state === 'queued' || checkpoints.state === 'rebuilding') return 1000;
    if (!!st.recording_enabled) return 5000;
    return 15000;
  }}
  function scheduleReplayRefresh(delay) {{
    if (replayStatusTimer) window.clearTimeout(replayStatusTimer);
    replayStatusTimer = null;
    if (document.hidden || !replayCardIsOpen()) return;
    replayStatusTimer = window.setTimeout(function () {{ requestReplayRefresh(false); }}, delay == null ? replayNextRefreshDelay() : delay);
  }}
  function requestReplayRefresh(immediate) {{
    if (document.hidden || !replayCardIsOpen()) return;
    if (replayStatusBusy) return;
    replayStatusBusy = true;
    var generation = ++replayStatusGeneration;
    var statusUrl = '/replay-status-json?token=' + encodeURIComponent(setupToken) + '&_=' + Date.now();
    fetch(statusUrl, {{cache:'no-store', headers:{{'Cache-Control':'no-cache', 'Pragma':'no-cache'}}}})
      .then(function (r) {{ return r.ok ? r.json() : null; }})
      .then(function (data) {{
        if (data && generation >= replayAppliedGeneration) {{
          replayAppliedGeneration = generation;
          replayLastStatus = data;
          applyReplayDynamicStatus(data);
        }}
      }})
      .catch(function () {{}})
      .finally(function () {{ replayStatusBusy = false; scheduleReplayRefresh(replayNextRefreshDelay(replayLastStatus)); }});
  }}
  window.requestReplayRefresh = requestReplayRefresh;
  document.addEventListener('visibilitychange', function () {{
    if (document.hidden) {{ if (replayStatusTimer) window.clearTimeout(replayStatusTimer); replayStatusTimer = null; }}
    else scheduleReplayRefresh(100);
  }});
  var replayCard = document.querySelector('.replay-card');
  if (replayCard) replayCard.addEventListener('toggle', function () {{ scheduleReplayRefresh(replayCard.open ? 100 : null); }});
  if (replayCardIsOpen()) scheduleReplayRefresh(250);

  function replayRestoreScroll(x, y) {{
    var restore = function () {{ window.scrollTo(x, y); }};
    restore();
    window.requestAnimationFrame(restore);
    window.setTimeout(restore, 0);
    window.setTimeout(restore, 120);
    window.setTimeout(restore, 500);
  }}

  function replayActionParams(button) {{
    var params = new URLSearchParams();
    var form = button ? button.closest('form') : null;
    var card = button ? button.closest('.replay-card') : null;
    if (form) {{
      var tokenInput = form.querySelector('input[name="token"]');
      if (tokenInput) params.append('token', tokenInput.value || '');
    }}
    if (card) {{
      Array.from(card.querySelectorAll('input[name], select[name], textarea[name]')).forEach(function (control) {{
        if (!control || control.disabled || !control.name) return;
        var type = String(control.type || '').toLowerCase();
        if (type === 'file' || type === 'button' || type === 'submit' || type === 'reset') return;
        if ((type === 'checkbox' || type === 'radio') && !control.checked) return;
        if (control.tagName === 'SELECT' && control.multiple) {{
          Array.from(control.options || []).forEach(function (option) {{
            if (option.selected) params.append(control.name, option.value);
          }});
          return;
        }}
        params.append(control.name, control.value == null ? '' : String(control.value));
      }});
    }}
    if (button && button.name) params.append(button.name, button.value || '');
    return params;
  }}

  function runReplayAction(button, ev) {{
    if (!button || button.disabled) return;
    if (ev) {{ ev.preventDefault(); ev.stopPropagation(); }}
    var action = button.getAttribute('data-replay-action') || '';
    if (!action) return;
    var confirmText = button.getAttribute('data-replay-confirm') || '';
    if (confirmText && !window.confirm(confirmText)) return;
    var scrollX = window.scrollX || window.pageXOffset || 0;
    var scrollY = window.scrollY || window.pageYOffset || 0;
    var params = replayActionParams(button);
    button.disabled = true;
    replayRestoreScroll(scrollX, scrollY);
    fetch(action, {{
      method: 'POST',
      credentials: 'same-origin',
      cache: 'no-store',
      redirect: 'manual',
      headers: {{
        'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8',
        'X-TAK-Gateway-Ajax': '1'
      }},
      body: params.toString()
    }}).then(function (response) {{
      if (response.type !== 'opaqueredirect' && response.status && response.status >= 400) {{
        throw new Error('Replay action failed with HTTP ' + response.status + '.');
      }}
      var customPopup = document.getElementById('replayCustomPopup');
      if (action === '/replay-start' && button.value === 'custom' && customPopup) customPopup.classList.remove('open');
      var deleteModal = document.getElementById('replayDeleteModal');
      if (action === '/replay-delete-period' && deleteModal) deleteModal.classList.remove('show');
      window.setTimeout(function () {{ requestReplayRefresh(true); }}, 80);
      window.setTimeout(function () {{ requestReplayRefresh(true); }}, 900);
    }}).catch(function (error) {{
      if (replayCardStatusMessage) {{
        replayCardStatusMessage.textContent = error && error.message ? error.message : 'Replay action failed.';
        replayCardStatusMessage.classList.add('error');
        replayCardStatusMessage.classList.remove('success');
      }}
    }}).finally(function () {{
      button.disabled = false;
      replayRestoreScroll(scrollX, scrollY);
    }});
  }}

  Array.from(document.querySelectorAll('[data-replay-action]')).forEach(function (button) {{
    button.addEventListener('click', function (ev) {{ runReplayAction(button, ev); }});
  }});

  if (replayProgressTrack && replaySeekPercent && replaySeekSubmit) {{
    replayProgressTrack.addEventListener('click', function (ev) {{
      var rect = replayProgressTrack.getBoundingClientRect();
      if (!rect.width) return;
      var pct = ((ev.clientX - rect.left) / rect.width) * 100;
      pct = Math.max(0, Math.min(100, pct));
      replaySeekPercent.value = pct.toFixed(3);
      replaySeekSubmit.click();
    }});
  }}
}});

function aisFilterStorageValue(box) {{
  var checks = Array.from(box.querySelectorAll('input[type="checkbox"][name="EXTSRC_AIS_VESSELS_FILTER"]'));
  var selected = checks.filter(function (c) {{ return c.checked; }}).map(function (c) {{ return c.value; }});
  if (selected.length === checks.length) return 'all';
  if (selected.length === 0) return 'none';
  return selected.join(',');
}}
function autoApplyAisFilterBox(box) {{
  if (!box) return;
  if (!window.autoApplyNamedValue) return;
  window.autoApplyNamedValue('EXTSRC_AIS_VESSELS_FILTER', aisFilterStorageValue(box), 'AIS vessel filter auto-applied.').catch(function (err) {{
    if (window.showAutoApplyToast) window.showAutoApplyToast(err.message || 'AIS filter auto-apply failed.', true);
  }});
}}

function updateAisFilterBox(box) {{
  var checks = Array.from(box.querySelectorAll('input[type="checkbox"][name="EXTSRC_AIS_VESSELS_FILTER"]'));
  var selected = checks.filter(function (c) {{ return c.checked; }}).length;
  var summary = box.querySelector('[data-ais-filter-summary]');
  if (summary) {{
    if (selected === checks.length) summary.textContent = 'All vessel types selected';
    else if (selected === 0) summary.textContent = 'No vessel types selected';
    else summary.textContent = selected + ' of ' + checks.length + ' vessel types selected';
  }}
  box.querySelectorAll('.ais-category-card').forEach(function (card) {{
    var groupChecks = Array.from(card.querySelectorAll('input[type="checkbox"][name="EXTSRC_AIS_VESSELS_FILTER"]'));
    var groupSelected = groupChecks.filter(function (c) {{ return c.checked; }}).length;
    var count = card.querySelector('[data-ais-group-count]');
    if (count) count.textContent = groupSelected + ' of ' + groupChecks.length;
  }});
}}
document.querySelectorAll('[data-ais-filter-box]').forEach(function (box) {{
  box.querySelectorAll('input[type="checkbox"][name="EXTSRC_AIS_VESSELS_FILTER"]').forEach(function (chk) {{
    chk.addEventListener('change', function () {{ updateAisFilterBox(box); autoApplyAisFilterBox(box); }});
  }});
  var allBtn = box.querySelector('.ais-select-all');
  var noneBtn = box.querySelector('.ais-select-none');
  if (allBtn) allBtn.addEventListener('click', function () {{
    box.querySelectorAll('input[type="checkbox"][name="EXTSRC_AIS_VESSELS_FILTER"]').forEach(function (chk) {{ chk.checked = true; }});
    updateAisFilterBox(box);
    autoApplyAisFilterBox(box);
  }});
  if (noneBtn) noneBtn.addEventListener('click', function () {{
    box.querySelectorAll('input[type="checkbox"][name="EXTSRC_AIS_VESSELS_FILTER"]').forEach(function (chk) {{ chk.checked = false; }});
    updateAisFilterBox(box);
    autoApplyAisFilterBox(box);
  }});
  updateAisFilterBox(box);
}});

</script>
</body></html>"""



def run_process(cmd, input_text: str | None = None, timeout: int = 120, env=None):
    try:
        proc = subprocess.run(
            cmd,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
            env=env,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as ex:
        return 124, ex.stdout or "", ex.stderr or "Command timed out."
    except FileNotFoundError as ex:
        return 127, "", str(ex)


def ots_default_ca_dir(user: str) -> str:
    user = (user or "").strip()
    return f"/home/{user}/ots/ca" if user else "/home/<ots_linux_user>/ots/ca"

def sh_quote(v: str) -> str:
    return "'" + str(v).replace("'", "'\\''") + "'"


def generate_cert_commands(fields) -> str:
    tak_host = fields.get("TAK_SSH_HOST", "").strip() or "<tak_server_ssh_host>"
    tak_user = fields.get("TAK_SSH_USER", "").strip() or "<tak_server_ssh_user>"
    ca_dir = fields.get("TAK_CA_DIR", "").strip() or ots_default_ca_dir(tak_user if not tak_user.startswith("<") else "")
    ca_cert = fields.get("CA_CERT_PATH", f"{ca_dir.rstrip('/')}/ca.pem").strip() or f"{ca_dir.rstrip('/')}/ca.pem"
    ca_key = fields.get("CA_KEY_PATH", f"{ca_dir.rstrip('/')}/ca-do-not-share.key").strip() or f"{ca_dir.rstrip('/')}/ca-do-not-share.key"
    client = fields.get("CLIENT_NAME", "takgateway").strip() or "takgateway"
    gw_host = fields.get("GATEWAY_SSH_HOST", "").strip()
    gw_user = fields.get("GATEWAY_SSH_USER", "").strip() or "<gateway_ssh_user>"
    profile = fields.get("CERT_PROFILE", f"tak-server-{tak_host}").strip() or f"tak-server-{tak_host}"
    dest = f"/etc/tak-gateway/certs/{profile}"
    remote_script = f'''# Run on TAK server {tak_host} as {tak_user}.
set -euo pipefail
CLIENT_NAME={sh_quote(client)}
CA_DIR={sh_quote(ca_dir)}
CA_CERT={sh_quote(ca_cert)}
CA_KEY={sh_quote(ca_key)}
CERTDIR="$CA_DIR/certs/$CLIENT_NAME"

if [ ! -f "$CA_CERT" ]; then
  echo "CA certificate not found: $CA_CERT" >&2
  echo "Find it with: find $CA_DIR -type f -iname '*ca*.pem' -o -iname '*ca*.crt'" >&2
  exit 1
fi
if [ ! -f "$CA_KEY" ]; then
  echo "CA private key not found: $CA_KEY" >&2
  echo "Do not copy this key off the TAK server." >&2
  exit 1
fi

mkdir -p "$CERTDIR"
[ -f "$CERTDIR/$CLIENT_NAME.pem" ] && cp -a "$CERTDIR/$CLIENT_NAME.pem" "$CERTDIR/$CLIENT_NAME.pem.backup.$(date +%Y%m%d-%H%M%S)" || true
[ -f "$CERTDIR/$CLIENT_NAME.key" ] && cp -a "$CERTDIR/$CLIENT_NAME.key" "$CERTDIR/$CLIENT_NAME.key.backup.$(date +%Y%m%d-%H%M%S)" || true
[ -f "$CERTDIR/$CLIENT_NAME.csr" ] && cp -a "$CERTDIR/$CLIENT_NAME.csr" "$CERTDIR/$CLIENT_NAME.csr.backup.$(date +%Y%m%d-%H%M%S)" || true

openssl genrsa -out "$CERTDIR/$CLIENT_NAME.key" 2048
chmod 600 "$CERTDIR/$CLIENT_NAME.key"
openssl req -new -key "$CERTDIR/$CLIENT_NAME.key" -out "$CERTDIR/$CLIENT_NAME.csr" -subj "/CN=$CLIENT_NAME"
cat > /tmp/${{CLIENT_NAME}}-client.ext <<'EOF'
extendedKeyUsage=clientAuth
keyUsage=digitalSignature,keyEncipherment
EOF
openssl x509 -req \
  -in "$CERTDIR/$CLIENT_NAME.csr" \
  -CA "$CA_CERT" \
  -CAkey "$CA_KEY" \
  -CAcreateserial \
  -out "$CERTDIR/$CLIENT_NAME.pem" \
  -days 3650 \
  -sha256 \
  -extfile /tmp/${{CLIENT_NAME}}-client.ext

openssl x509 -in "$CERTDIR/$CLIENT_NAME.pem" -noout -subject -issuer -dates -ext extendedKeyUsage
printf '\nCert/key match check. These two hashes should be identical:\n'
openssl x509 -in "$CERTDIR/$CLIENT_NAME.pem" -noout -pubkey | openssl pkey -pubin -outform DER | openssl sha256
openssl pkey -in "$CERTDIR/$CLIENT_NAME.key" -pubout -outform DER | openssl sha256

printf '\nCreated:\n  %s\n  %s\n  %s\n' "$CERTDIR/$CLIENT_NAME.pem" "$CERTDIR/$CLIENT_NAME.key" "$CA_CERT"
printf '\nDo not copy CA private key off this TAK server: %s\n' "$CA_KEY"
'''
    copy_block = ""
    if gw_host:
        copy_block = f'''
# Copy generated client cert/key and CA cert from TAK server to the TAK Gateway.
# Run on TAK server {tak_host} after the generation script succeeds.
CLIENT_NAME={sh_quote(client)}
CA_DIR={sh_quote(ca_dir)}
CERTDIR="$CA_DIR/certs/$CLIENT_NAME"
scp "$CERTDIR/$CLIENT_NAME.pem" {sh_quote(gw_user + '@' + gw_host)}:/tmp/$CLIENT_NAME.pem
scp "$CERTDIR/$CLIENT_NAME.key" {sh_quote(gw_user + '@' + gw_host)}:/tmp/$CLIENT_NAME.key
scp {sh_quote(ca_cert)} {sh_quote(gw_user + '@' + gw_host)}:/tmp/ots-ca.pem
'''
    else:
        copy_block = f'''
# Copy step placeholder.
# From the TAK server, copy these three files to /tmp on the TAK Gateway:
#   {ca_dir.rstrip('/')}/certs/{client}/{client}.pem
#   {ca_dir.rstrip('/')}/certs/{client}/{client}.key
#   {ca_cert}
# Example:
#   scp "{ca_dir.rstrip('/')}/certs/{client}/{client}.pem" <gateway_user>@<gateway-ip>:/tmp/{client}.pem
#   scp "{ca_dir.rstrip('/')}/certs/{client}/{client}.key" <gateway_user>@<gateway-ip>:/tmp/{client}.key
#   scp {sh_quote(ca_cert)} <gateway_user>@<gateway-ip>:/tmp/ots-ca.pem
'''
    gateway_block = f'''
# Run on the TAK Gateway after the files are copied to /tmp.
CLIENT_NAME={sh_quote(client)}
DEST={sh_quote(dest)}
sudo mkdir -p "$DEST"
sudo install -m 600 -o root -g root "/tmp/$CLIENT_NAME.pem" "$DEST/$CLIENT_NAME.pem"
sudo install -m 600 -o root -g root "/tmp/$CLIENT_NAME.key" "$DEST/$CLIENT_NAME.key"
sudo install -m 600 -o root -g root "/tmp/ots-ca.pem" "$DEST/ots-ca.pem"
sudo chmod 700 "$DEST"
sudo find "$DEST" -type f -exec chmod 600 {{}} \\;
sudo find "$DEST" -type d -exec chmod 700 {{}} \\;

# Use these paths in TAK Gateway setup:
# TAK Server Host: {tak_host}
# TAK Server Port: 8089
# Protocol: TLS
# CA Cert:      {dest}/ots-ca.pem
# Client Cert: {dest}/{client}.pem
# Client Key:  {dest}/{client}.key

sudo find "$DEST" -type f -printf "%p\\n"
'''
    return f'''TAK Gateway Certificate Assistant
=================================

This assistant generates commands only. Review before running.
The CA private key remains on the TAK server and must not be copied to the Gateway.

1) Generate a new client cert/key pair on the TAK server
-------------------------------------------------------
ssh {tak_user}@{tak_host}

{remote_script}

2) Copy only client cert/key and CA cert to the Gateway
------------------------------------------------------
{copy_block}

3) Install copied certs on the TAK Gateway
-----------------------------------------
{gateway_block}
'''


def generate_remote_ots_script(fields) -> str:
    ots_user = fields.get("OTS_SSH_USER", "").strip()
    ca_dir = fields.get("OTS_CA_DIR", "").strip() or ots_default_ca_dir(ots_user)
    client = fields.get("CLIENT_NAME", "").strip() or "takgateway"
    ca_cert = fields.get("CA_CERT_PATH", "").strip() or f"{ca_dir}/ca.pem"
    ca_key = fields.get("CA_KEY_PATH", "").strip() or f"{ca_dir}/ca-do-not-share.key"
    ca_key_passphrase = fields.get("CA_KEY_PASSPHRASE", "") or ""
    ca_key_passphrase_b64 = base64.b64encode(ca_key_passphrase.encode("utf-8")).decode("ascii") if ca_key_passphrase else ""
    action = fields.get("EXISTING_CERT_ACTION", "use_existing") or "use_existing"
    return f"""set -euo pipefail
CA_DIR={sh_quote(ca_dir)}
CLIENT_NAME={sh_quote(client)}
CA_CERT={sh_quote(ca_cert)}
CA_KEY={sh_quote(ca_key)}
EXISTING_ACTION={sh_quote(action)}
CA_KEY_PASSPHRASE_B64={sh_quote(ca_key_passphrase_b64)}
CERTDIR="$CA_DIR/certs/$CLIENT_NAME"
CERT="$CERTDIR/$CLIENT_NAME.pem"
KEY="$CERTDIR/$CLIENT_NAME.key"
CSR="$CERTDIR/$CLIENT_NAME.csr"

PASSFILE=""
cleanup() {{
  if [ -n "${{PASSFILE:-}}" ] && [ -f "$PASSFILE" ]; then
    rm -f "$PASSFILE"
  fi
}}
trap cleanup EXIT

PASSIN_ARGS=()
if [ -n "$CA_KEY_PASSPHRASE_B64" ]; then
  PASSFILE="$(mktemp)"
  printf '%s' "$CA_KEY_PASSPHRASE_B64" | base64 -d > "$PASSFILE"
  chmod 600 "$PASSFILE"
  PASSIN_ARGS=(-passin "file:$PASSFILE")
fi

printf 'OTS CA directory: %s\n' "$CA_DIR"
printf 'Client cert name: %s\n' "$CLIENT_NAME"
printf 'Existing cert action: %s\n' "$EXISTING_ACTION"

if [ ! -d "$CA_DIR" ]; then
  echo "OTS CA directory not found: $CA_DIR" >&2
  exit 2
fi
if [ ! -f "$CA_CERT" ]; then
  echo "CA certificate not found: $CA_CERT" >&2
  find "$CA_DIR" -maxdepth 3 -type f \\( -name 'ca.pem' -o -name 'ca.crt' -o -name '*ca*.pem' -o -name '*ca*.crt' \\) -print >&2 || true
  exit 3
fi

cert_key_match=false
if [ -f "$CERT" ] && [ -f "$KEY" ]; then
  cert_hash="$(openssl x509 -in "$CERT" -noout -pubkey | openssl pkey -pubin -outform DER | openssl sha256 | awk '{{print $2}}')" || cert_hash=""
  key_hash="$(openssl pkey -in "$KEY" -pubout -outform DER | openssl sha256 | awk '{{print $2}}')" || key_hash=""
  if [ -n "$cert_hash" ] && [ "$cert_hash" = "$key_hash" ]; then
    cert_key_match=true
  fi
fi

if [ "$cert_key_match" = true ] && [ "$EXISTING_ACTION" = "use_existing" ]; then
  printf 'Existing matching OTS client cert/key found. Reusing existing files.\n'
  openssl x509 -in "$CERT" -noout -subject -issuer -dates -ext extendedKeyUsage || true
  printf '\nCreated files for copy:\n%s\n%s\n%s\n' "$CERT" "$KEY" "$CA_CERT"
  exit 0
fi

if [ "$cert_key_match" = true ] && [ "$EXISTING_ACTION" = "cancel" ]; then
  echo "Existing matching cert/key found; cancel selected." >&2
  exit 22
fi

if [ -f "$CERT" ] && [ ! -f "$KEY" ] && [ "$EXISTING_ACTION" != "generate_new" ]; then
  echo "Existing certificate found, but private key is missing. Choose Generate New to create a matching cert/key pair." >&2
  exit 23
fi

if [ -f "$CERT" ] && [ -f "$KEY" ] && [ "$cert_key_match" != true ] && [ "$EXISTING_ACTION" != "generate_new" ]; then
  echo "Existing certificate and private key do not match. Choose Generate New to create a matching pair." >&2
  exit 24
fi

if [ "$EXISTING_ACTION" = "cancel" ]; then
  echo "No reusable existing cert/key selected; cancel selected." >&2
  exit 25
fi

if [ ! -f "$CA_KEY" ]; then
  echo "CA private key not found: $CA_KEY" >&2
  find "$CA_DIR" -maxdepth 3 -type f \\( -name '*do-not-share*.key' -o -name 'ca.key' -o -name '*ca*.key' \\) -print >&2 || true
  exit 4
fi

mkdir -p "$CERTDIR"
[ -f "$CERT" ] && cp -a "$CERT" "$CERT.backup.$(date +%Y%m%d-%H%M%S)" || true
[ -f "$KEY" ] && cp -a "$KEY" "$KEY.backup.$(date +%Y%m%d-%H%M%S)" || true
[ -f "$CSR" ] && cp -a "$CSR" "$CSR.backup.$(date +%Y%m%d-%H%M%S)" || true

openssl genrsa -out "$KEY" 2048
chmod 600 "$KEY"
openssl req -new -key "$KEY" -out "$CSR" -subj "/CN=$CLIENT_NAME"
cat > "/tmp/${{CLIENT_NAME}}-client.ext" <<'EOF'
extendedKeyUsage=clientAuth
keyUsage=digitalSignature,keyEncipherment
EOF
openssl x509 -req \
  -in "$CSR" \
  -CA "$CA_CERT" \
  -CAkey "$CA_KEY" \
  "${{PASSIN_ARGS[@]}}" \
  -CAcreateserial \
  -out "$CERT" \
  -days 3650 \
  -sha256 \
  -extfile "/tmp/${{CLIENT_NAME}}-client.ext"

openssl x509 -in "$CERT" -noout -subject -issuer -dates -ext extendedKeyUsage
printf '\nCert/key match check. These two hashes should be identical:\n'
openssl x509 -in "$CERT" -noout -pubkey | openssl pkey -pubin -outform DER | openssl sha256
openssl pkey -in "$KEY" -pubout -outform DER | openssl sha256
printf '\nCreated files for copy:\n%s\n%s\n%s\n' "$CERT" "$KEY" "$CA_CERT"
printf '\nCA private key remains on this OTS server and is not copied: %s\n' "$CA_KEY"
"""


def ots_cert_form_html(token: str, host: str = "", message: str = "", output: str = "") -> str:
    core = parse_env(CORE_ENV)
    tak_host = host or core.get("TAK_SERVER_HOST", "")
    tak_port = core.get("TAK_SERVER_PORT", "8089")
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Configure for OTS</title><style>{CSS}</style>
<script>
function updateOtsPaths() {{
  const user = document.querySelector('[name="OTS_SSH_USER"]')?.value.trim() || '<ots_linux_user>';
  const host = document.querySelector('[name="OTS_SSH_HOST"]')?.value.trim() || document.querySelector('[name="TAK_SERVER_HOST_HINT"]')?.value.trim() || '<ots_host>';
  const client = document.querySelector('[name="CLIENT_NAME"]')?.value.trim() || 'takgateway';
  const caDir = '/home/' + user + '/ots/ca';
  for (const [name, val] of Object.entries({{OTS_CA_DIR: caDir, CA_CERT_PATH: caDir + '/ca.pem', CA_KEY_PATH: caDir + '/ca-do-not-share.key', CERT_PROFILE: 'tak-server-' + host}})) {{
    const el = document.querySelector('[name="' + name + '"]');
    if (el && (!el.value || el.dataset.autofill === 'true')) {{ el.value = val; el.dataset.autofill = 'true'; }}
  }}
}}
window.addEventListener('DOMContentLoaded', () => {{
  for (const n of ['OTS_SSH_USER','OTS_SSH_HOST','CLIENT_NAME']) {{ const el=document.querySelector('[name="'+n+'"]'); if (el) el.addEventListener('input', updateOtsPaths); }}
  updateOtsPaths();
}});
</script></head><body><div class="wrap">
<h1>Configure for OTS</h1>
<p class="help">This assistant is for OpenTAKServer-style certificate layouts. It uses SSH from this Gateway to the OTS server, checks for an existing matching client cert/key pair, can reuse it, or can generate a new one. It copies only the client cert/key and <code>ca.pem</code> to this Gateway and updates TAK Gateway TLS paths.</p>
{f'<div class="card"><strong class="ok">{e(message)}</strong></div>' if message else ''}
<div class="card"><form method="post" action="/ots-cert-run">
<input type="hidden" name="token" value="{e(token)}">
<input type="hidden" name="TAK_SERVER_HOST_HINT" value="{e(tak_host)}">
<div class="grid">
<div><label class="inline-check"><input type="checkbox" name="USE_TAK_HOST_FOR_OTS" value="true" checked> Use TAK Server Host for OTS SSH Host</label><p class="help">When checked, the assistant uses the TAK Server Host from the main setup page unless you enter a different SSH host.</p></div>
<div><label>OTS Server SSH Host</label><input name="OTS_SSH_HOST" value="" placeholder="{e(tak_host) or 'OTS server SSH host'}"><p class="help">IP or hostname of the OpenTAKServer Linux server.</p></div>
<div><label>OTS SSH Port</label><input name="OTS_SSH_PORT" value="22"><p class="help">SSH port on the OTS server.</p></div>
<div><label>OTS Linux User</label><input name="OTS_SSH_USER" value="" placeholder="OTS Linux user"><p class="help">Linux user that owns the OTS install.</p></div>
<div><label>OTS Login User</label><input name="CLIENT_NAME" value="" placeholder="takgateway"><p class="help">Login for TAK Gateway to operate through OTS.</p></div>
<div><label>Existing OTS Cert Action</label><select name="EXISTING_CERT_ACTION"><option value="use_existing" selected>Use Existing if Valid</option><option value="generate_new">Generate New</option><option value="cancel">Cancel if Existing</option></select><p class="help">If a previous Configure for OTS run created a valid cert/key, the default is to reuse it.</p></div>
<div><label>Gateway Existing Cert Action</label><select name="GATEWAY_EXISTING_ACTION"><option value="use_existing" selected>Use Existing if Valid</option><option value="replace">Replace from OTS</option></select><p class="help">If matching certs already exist on this Gateway, reuse them unless you choose replace.</p></div>
<div><label>TAK CoT TLS Port</label><input name="TAK_SERVER_PORT" value="{e(tak_port)}"></div>
<div><label>OTS SSH Password</label><input type="password" name="OTS_SSH_PASSWORD" value="" autocomplete="off"><p class="help">Optional. Used only for this run and not saved. Leave blank if SSH keys are already configured.</p></div>
<div><label>Use sudo on OTS</label><select name="OTS_USE_SUDO"><option value="false">False</option><option value="true" selected>True</option></select><p class="help">Use sudo if the OTS CA files require elevated access.</p></div>
<div><label>OTS sudo password</label><input type="password" name="OTS_SUDO_PASSWORD" value="" autocomplete="off"><p class="help">Optional. Leave blank to reuse the SSH password.</p></div>
<div><label>OTS CA Key Passphrase</label><input type="password" name="CA_KEY_PASSPHRASE" value="" autocomplete="off"><p class="help">Password/passphrase for <code>ca-do-not-share.key</code>, if it is encrypted. Used only if generating a new cert.</p></div>
</div>
<details class="advanced"><summary>Advanced / Custom OTS Paths</summary>
<div class="grid">
<div><label>OTS CA Directory</label><input name="OTS_CA_DIR" value="" placeholder="/home/&lt;ots_linux_user&gt;/ots/ca" data-autofill="true"><p class="help">Usually <code>/home/&lt;user&gt;/ots/ca</code>.</p></div>
<div><label>CA Certificate Path</label><input name="CA_CERT_PATH" value="" placeholder="/home/&lt;user&gt;/ots/ca/ca.pem" data-autofill="true"><p class="help">Public CA certificate copied to the Gateway.</p></div>
<div><label>CA Private Key Path</label><input name="CA_KEY_PATH" value="" placeholder="/home/&lt;user&gt;/ots/ca/ca-do-not-share.key" data-autofill="true"><p class="help">Used only on OTS to sign the client cert. Never copied.</p></div>
<div><label>Gateway Cert Profile Folder</label><input name="CERT_PROFILE" value="" placeholder="tak-server-&lt;ots_host&gt;" data-autofill="true"><p class="help">Folder under <code>/etc/tak-gateway/certs/</code>.</p></div>
</div>
</details>
<p class="help"><span class="warn">Password note:</span> SSH, sudo, and CA key passphrases are used only for this setup run and are not written to disk. Password-based SSH automation requires <code>sshpass</code>; if unavailable, this page returns manual fallback commands.</p>
<button class="cert-button" type="submit">Run Configure for OTS</button>
<a class="button-link" href="/setup?token={e(token)}">Back to Setup</a>
</form></div>
{f'<div class="card"><h2>Output / fallback commands</h2><textarea class="output-text" readonly>{e(output)}</textarea></div>' if output else ''}
</div>
<script>
document.addEventListener('DOMContentLoaded', function () {{
  document.querySelectorAll('.header-controls').forEach(function (el) {{
    el.addEventListener('click', function (ev) {{ ev.stopPropagation(); }});
  }});
  document.querySelectorAll('.toggle-input').forEach(function (cb) {{
    var card = cb.closest('.collapsible-card');
    if (card) card.classList.toggle('enabled', cb.checked);
    cb.addEventListener('change', function () {{
      var c = cb.closest('.collapsible-card');
      if (c) c.classList.toggle('enabled', cb.checked);
    }});
  }});
}});
</script>
</body></html>"""


def manual_ots_fallback(fields, error_text: str = "") -> str:
    ots_host = fields.get("OTS_SSH_HOST", "").strip() or "<ots_host>"
    ots_user = fields.get("OTS_SSH_USER", "").strip() or "<ots_linux_user>"
    client = fields.get("CLIENT_NAME", "takgateway").strip() or "takgateway"
    profile = fields.get("CERT_PROFILE", f"tak-server-{ots_host}").strip() or f"tak-server-{ots_host}"
    dest = f"/etc/tak-gateway/certs/{profile}"
    manual_fields = dict(fields)
    manual_fields["OTS_SSH_PASSWORD"] = ""
    manual_fields["OTS_SUDO_PASSWORD"] = ""
    manual_fields["CA_KEY_PASSPHRASE"] = ""
    script = generate_remote_ots_script(manual_fields)
    ca_dir = fields.get("OTS_CA_DIR", ots_default_ca_dir(ots_user)).strip() or ots_default_ca_dir(ots_user)
    ca_cert = fields.get("CA_CERT_PATH", f"{ca_dir}/ca.pem").strip() or f"{ca_dir}/ca.pem"
    return f"""Configure for OTS could not run automatically.
{error_text}

Manual fallback
===============

1) SSH to the OTS server and run this script. If your CA private key is encrypted, enter the CA key passphrase in the OTS CA Key Passphrase field and retry automatic mode first; the manual script generated here will not include any password values:
ssh {ots_user}@{ots_host}

{script}

2) From the OTS server, copy the generated cert files to this Gateway:
scp {sh_quote(ca_dir + '/certs/' + client + '/' + client + '.pem')} <gateway_user>@<gateway-ip>:/tmp/{client}.pem
scp {sh_quote(ca_dir + '/certs/' + client + '/' + client + '.key')} <gateway_user>@<gateway-ip>:/tmp/{client}.key
scp {sh_quote(ca_cert)} <gateway_user>@<gateway-ip>:/tmp/ots-ca.pem

3) On the Gateway, install the copied files:
sudo mkdir -p {sh_quote(dest)}
sudo install -m 600 -o root -g root /tmp/{client}.pem {sh_quote(dest + '/' + client + '.pem')}
sudo install -m 600 -o root -g root /tmp/{client}.key {sh_quote(dest + '/' + client + '.key')}
sudo install -m 600 -o root -g root /tmp/ots-ca.pem {sh_quote(dest + '/ots-ca.pem')}
sudo chmod 700 {sh_quote(dest)}

4) Use these paths in TAK Gateway setup:
TAK Server Host: {ots_host}
TAK Server Port: {fields.get('TAK_SERVER_PORT','8089') or '8089'}
Protocol: TLS
CA Cert:      {dest}/ots-ca.pem
Client Cert: {dest}/{client}.pem
Client Key:  {dest}/{client}.key
"""


def redact_secrets(text: str, fields) -> str:
    out = text or ""
    for key in ("OTS_SSH_PASSWORD", "OTS_SUDO_PASSWORD", "CA_KEY_PASSPHRASE"):
        val = fields.get(key, "") if isinstance(fields, dict) else ""
        if val:
            out = out.replace(val, "[REDACTED]")
    return out


def ssh_command_base(ssh_target: str, password: str | None, ssh_port: str = "22"):
    env = None
    port_arg = str(ssh_port or "22")
    if password:
        if not shutil.which("sshpass"):
            raise RuntimeError("sshpass is not installed. Install it with: sudo apt install -y sshpass, or leave the password blank and use SSH keys.")
        env = dict(os.environ)
        env["SSHPASS"] = password
        return ["sshpass", "-e", "ssh", "-p", port_arg, "-o", "StrictHostKeyChecking=accept-new", ssh_target], env
    return ["ssh", "-p", port_arg, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", ssh_target], env


def run_remote_script(ssh_target: str, script: str, password: str | None, use_sudo: bool, sudo_password: str | None, ssh_port: str = "22"):
    base, env = ssh_command_base(ssh_target, password, ssh_port)
    if use_sudo:
        # Do not prepend the sudo password to the script stdin. If sudo does not need
        # a password, that line becomes a shell command. Instead pass the sudo
        # password through a short-lived remote environment variable and keep stdin
        # reserved for the actual script.
        sudo_pass = sudo_password or password or ""
        sudo_b64 = base64.b64encode(sudo_pass.encode("utf-8")).decode("ascii") if sudo_pass else ""
        remote_cmd = (
            "SUDO_PASS_B64=" + shlex.quote(sudo_b64) + " bash -lc " + shlex.quote(
                "if sudo -n true 2>/dev/null; then "
                "sudo -n bash -s; "
                "else "
                "if [ -z \"$SUDO_PASS_B64\" ]; then echo 'sudo password required on OTS' >&2; exit 91; fi; "
                "printf '%s' \"$SUDO_PASS_B64\" | base64 -d | sudo -S -p '' -v && sudo -n bash -s; "
                "fi"
            )
        )
        cmd = base + [remote_cmd]
    else:
        cmd = base + ["bash", "-s"]
    return run_process(cmd, input_text=script, timeout=180, env=env)

def read_remote_text_file(ssh_target: str, remote_path: str, password: str | None, use_sudo: bool, sudo_password: str | None, ssh_port: str = "22"):
    base, env = ssh_command_base(ssh_target, password, ssh_port)
    quoted_path = shlex.quote(remote_path)
    if use_sudo:
        # Pass the whole remote command as one shell string. Passing ssh args as
        # ["sudo", "-S", "-p", "", "cat", path] can lose the empty -p prompt
        # over ssh, causing sudo to treat the file path as the command.
        # Password is supplied only on stdin for this setup run and is not saved.
        input_text = (sudo_password or password or "") + "\n"
        remote_cmd = f"sudo -S -p '' cat -- {quoted_path}"
        cmd = base + [remote_cmd]
    else:
        input_text = None
        remote_cmd = f"cat -- {quoted_path}"
        cmd = base + [remote_cmd]
    return run_process(cmd, input_text=input_text, timeout=90, env=env)



def local_cert_key_match(cert_path: Path, key_path: Path) -> bool:
    if not cert_path.exists() or not key_path.exists():
        return False
    rc1, out1, _ = run_process(["bash", "-lc", f"openssl x509 -in {shlex.quote(str(cert_path))} -noout -pubkey | openssl pkey -pubin -outform DER | openssl sha256 | awk '{{print $2}}'"], timeout=30)
    rc2, out2, _ = run_process(["bash", "-lc", f"openssl pkey -in {shlex.quote(str(key_path))} -pubout -outform DER | openssl sha256 | awk '{{print $2}}'"], timeout=30)
    return rc1 == 0 and rc2 == 0 and out1.strip() and out1.strip() == out2.strip()

def configure_for_ots(fields):
    core_prev = parse_env(CORE_ENV)
    ots_host = fields.get("OTS_SSH_HOST", "").strip()
    if fields.get("USE_TAK_HOST_FOR_OTS", "").lower() in ("true", "1", "yes", "on") and not ots_host:
        ots_host = core_prev.get("TAK_SERVER_HOST", "").strip()
    ots_port = fields.get("OTS_SSH_PORT", "22").strip() or "22"
    ots_user = fields.get("OTS_SSH_USER", "").strip()
    client = fields.get("CLIENT_NAME", "").strip() or "takgateway"
    if not ots_host:
        return False, manual_ots_fallback(fields, "Missing OTS Server SSH Host.")
    if not ots_user:
        return False, manual_ots_fallback(fields, "Missing OTS Linux User.")
    profile = fields.get("CERT_PROFILE", "").strip() or f"tak-server-{ots_host}"
    port = fields.get("TAK_SERVER_PORT", core_prev.get("TAK_SERVER_PORT", "8089")).strip() or "8089"
    ca_dir = fields.get("OTS_CA_DIR", "").strip() or ots_default_ca_dir(ots_user)
    ca_cert = fields.get("CA_CERT_PATH", "").strip() or f"{ca_dir}/ca.pem"
    ssh_password = fields.get("OTS_SSH_PASSWORD", "") or ""
    use_sudo = fields.get("OTS_USE_SUDO", "true").lower() in ("true", "1", "yes", "on")
    sudo_password = fields.get("OTS_SUDO_PASSWORD", "") or ssh_password
    gateway_existing_action = fields.get("GATEWAY_EXISTING_ACTION", "use_existing") or "use_existing"
    if ssh_password and not shutil.which("sshpass"):
        return False, manual_ots_fallback(fields, "Password-based SSH was requested, but sshpass is not installed on the Gateway. Run: sudo apt install -y sshpass, then retry. Passwordless SSH also works.")

    dest = CERT_DIR / profile
    local_cert = dest / f"{client}.pem"
    local_key = dest / f"{client}.key"
    local_ca = dest / "ots-ca.pem"
    if gateway_existing_action == "use_existing" and local_ca.exists() and local_cert_key_match(local_cert, local_key):
        write_env(CORE_ENV, {
            "GATEWAY_NAME": core_prev.get("GATEWAY_NAME", "TAK Gateway"),
            "STORE_EUD_RUNTIME_HISTORY": core_prev.get("STORE_EUD_RUNTIME_HISTORY", "false"),
            "TAK_CA_CERT": str(local_ca),
            "TAK_CLIENT_CERT": str(local_cert),
            "TAK_CLIENT_KEY": str(local_key),
            "TAK_SERVER_HOST": ots_host,
            "TAK_SERVER_PORT": port,
            "TAK_SERVER_PROTOCOL": "tls",
        }, "TAK Gateway core configuration")
        return True, f"Existing matching Gateway cert/key found and reused.\n\nUsing:\n{local_ca}\n{local_cert}\n{local_key}\n\nUpdated:\n{CORE_ENV}\n"

    remote_script = generate_remote_ots_script({**fields, "OTS_SSH_USER": ots_user, "OTS_CA_DIR": ca_dir, "CA_CERT_PATH": ca_cert})
    ssh_target = f"{ots_user}@{ots_host}"
    try:
        rc, out, err = run_remote_script(ssh_target, remote_script, ssh_password, use_sudo, sudo_password, ots_port)
    except Exception as ex:
        return False, manual_ots_fallback(fields, f"Automatic SSH/cert generation failed before connection.\n{ex}")
    if rc != 0:
        return False, manual_ots_fallback(fields, f"Automatic SSH/cert generation/reuse failed. Return code {rc}.\nSTDOUT:\n{redact_secrets(out, fields)}\nSTDERR:\n{redact_secrets(err, fields)}")

    remote_files = [
        (f"{ca_dir}/certs/{client}/{client}.pem", f"{client}.pem"),
        (f"{ca_dir}/certs/{client}/{client}.key", f"{client}.key"),
        (ca_cert, "ots-ca.pem"),
    ]
    ensure_dirs()
    dest.mkdir(parents=True, exist_ok=True)
    copy_logs = []
    for remote, local_name in remote_files:
        rc2, out2, err2 = read_remote_text_file(ssh_target, remote, ssh_password, use_sudo, sudo_password, ots_port)
        copy_logs.append(f"read {remote}: rc={rc2}\n{err2}")
        if rc2 != 0 or not out2:
            return False, manual_ots_fallback(fields, "Automatic remote file copy failed.\n" + redact_secrets("\n".join(copy_logs), fields))
        target = dest / local_name
        if target.exists():
            try:
                target.rename(dest / f"{local_name}.backup")
            except Exception:
                pass
        target.write_text(out2)
        os.chmod(target, 0o600)
    os.chmod(dest, 0o700)

    write_env(CORE_ENV, {
        "GATEWAY_NAME": core_prev.get("GATEWAY_NAME", "TAK Gateway"),
        "STORE_EUD_RUNTIME_HISTORY": core_prev.get("STORE_EUD_RUNTIME_HISTORY", "false"),
        "TAK_CA_CERT": str(dest / "ots-ca.pem"),
        "TAK_CLIENT_CERT": str(dest / f"{client}.pem"),
        "TAK_CLIENT_KEY": str(dest / f"{client}.key"),
        "TAK_SERVER_HOST": ots_host,
        "TAK_SERVER_PORT": port,
        "TAK_SERVER_PROTOCOL": "tls",
    }, "TAK Gateway core configuration")
    result = f"""Configure for OTS completed successfully.

Remote generation/reuse output:
{out}

Installed on this Gateway:
{dest}/ots-ca.pem
{dest}/{client}.pem
{dest}/{client}.key

Updated:
{CORE_ENV}

Next steps:
sudo tak-gateway validate
sudo tak-gateway test
"""
    return True, result

def cert_result_html(token: str, commands: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>TAK Gateway Certificate Assistant</title><style>{CSS}</style></head><body><div class="wrap">
<h1>Certificate Assistant</h1>
<div class="card"><p class="help">Copy and run these commands in the indicated places. Review paths before running. Never copy the CA private key to the Gateway.</p>
<textarea readonly>{e(commands)}</textarea>
<p><a class="badge" href="/setup?token={e(token)}">Back to setup</a></p></div>
</div>
<script>
document.addEventListener('DOMContentLoaded', function () {{
  document.querySelectorAll('.header-controls').forEach(function (el) {{
    el.addEventListener('click', function (ev) {{ ev.stopPropagation(); }});
  }});
  document.querySelectorAll('.toggle-input').forEach(function (cb) {{
    var card = cb.closest('.collapsible-card');
    if (card) card.classList.toggle('enabled', cb.checked);
    cb.addEventListener('change', function () {{
      var c = cb.closest('.collapsible-card');
      if (c) c.classList.toggle('enabled', cb.checked);
    }});
  }});
}});
</script>
</body></html>"""




def web_auth_complete() -> bool:
    try:
        return bool(auth_status().get("setup_complete"))
    except Exception:
        return False


def pam_backend_available() -> bool:
    try:
        import pam  # type: ignore
        return True
    except Exception:
        pass
    try:
        import PAM  # type: ignore
        return True
    except Exception:
        return False


def pam_authenticate_with_uppercase_pam(username: str, password: str) -> tuple[bool, str]:
    try:
        import PAM  # type: ignore
    except Exception as exc:
        return False, f"Linux PAM module is not available: {exc}"

    def conv(auth, query_list, user_data=None):
        responses = []
        for query, qtype in query_list:
            if qtype in (PAM.PAM_PROMPT_ECHO_OFF, PAM.PAM_PROMPT_ECHO_ON):
                responses.append((password or "", 0))
            elif qtype in (PAM.PAM_ERROR_MSG, PAM.PAM_TEXT_INFO):
                responses.append(("", 0))
            else:
                responses.append(("", 0))
        return responses

    try:
        auth = PAM.pam()
        auth.start("login")
        auth.set_item(PAM.PAM_USER, username)
        auth.set_item(PAM.PAM_CONV, conv)
        auth.authenticate()
        auth.acct_mgmt()
        return True, ""
    except Exception:
        return False, "Invalid Linux username or password."


def pam_authenticate(username: str, password: str) -> tuple[bool, str]:
    username = (username or "").strip()
    if not username or username == "root":
        return False, "Root login is not allowed for the Web GUI."
    if not auth_user_in_group(username):
        return False, f"User is not in {AUTH_GROUP}."

    try:
        import pam  # type: ignore
        p = pam.pam()
        ok = bool(p.authenticate(username, password or ""))
        return (True, "") if ok else (False, "Invalid Linux username or password.")
    except ModuleNotFoundError:
        return pam_authenticate_with_uppercase_pam(username, password)
    except ImportError:
        return pam_authenticate_with_uppercase_pam(username, password)
    except Exception as exc:
        return False, f"PAM authentication error: {exc}"


def login_page(message: str = "") -> str:
    msg = f'<div class="setup-note login-note"><strong>{e(message)}</strong></div>' if message else ''
    extra_css = f"""
body.login-page {{
  min-height:100vh;
  margin:0;
  background-color:#04080b;
  background-image:linear-gradient(180deg, rgba(0,0,0,.40), rgba(0,0,0,.56)), url('{LOGIN_BACKGROUND_URL}');
  background-position:center center;
  background-size:cover;
  background-repeat:no-repeat;
}}
body.login-page::before {{
  content:""; position:fixed; inset:0; pointer-events:none; opacity:.18;
  background:radial-gradient(circle at 50% 50%, rgba(179,29,42,.045), transparent 30%),
             linear-gradient(rgba(255,255,255,.018) 1px, transparent 1px),
             linear-gradient(90deg, rgba(255,255,255,.018) 1px, transparent 1px);
  background-size:auto, 42px 42px, 42px 42px;
}}
body.login-page .wrap {{ max-width:none; margin:0; padding:40px 20px; min-height:100vh; display:flex; align-items:center; justify-content:center; position:relative; }}
body.login-page .topbar, body.login-page .brandbar, body.login-page .doc-actions, body.login-page .titleblock {{ display:none !important; }}
.login-logo-corner {{ position:absolute; top:18px; left:18px; z-index:2; background:rgba(4,10,13,0.20); border:1px solid rgba(255,255,255,0.04); border-radius:18px; padding:8px; backdrop-filter:blur(4px); }}
.login-logo-corner img {{ height:96px; width:auto; display:block; filter: drop-shadow(0 6px 12px rgba(0,0,0,.35)); }}
.login-shell {{ width:min(430px, 92vw); position:relative; z-index:1; }}
.login-hero {{ text-align:center; margin-bottom:14px; min-height:78px; display:flex; flex-direction:column; justify-content:center; }}
.login-hero h1 {{ margin:0; font-size:clamp(27px, 3.1vw, 36px); line-height:1.04; font-weight:700; letter-spacing:.12em; text-transform:uppercase; color:#f0f4f6; text-shadow:0 2px 16px rgba(0,0,0,.42); font-family:"Segoe UI Semibold", "Segoe UI", Geneva, Verdana, sans-serif; }}
.login-subline {{ width:74px; height:2px; margin:12px auto 0; background:linear-gradient(90deg, transparent, #b31d2a, transparent); opacity:.9; }}
.login-card {{ border-radius:16px; background:rgba(7,11,14,0.50); backdrop-filter:blur(10px); border:1px solid rgba(255,255,255,0.095); box-shadow:0 14px 34px rgba(0,0,0,.46), inset 0 1px 0 rgba(255,255,255,.028); padding:18px 18px 16px; }}
.login-intro {{ margin:0 0 16px 0; color:#d2dbe0; font-size:13px; line-height:1.45; }}
.login-form {{ display:grid; gap:14px; }}
.login-form .login-group {{ display:grid; gap:7px; }}
.login-form label {{ font-size:12.5px; font-weight:650; color:#dce4e8; letter-spacing:.015em; }}
.login-form .field {{ position:relative; }}
.login-form input {{ width:100%; height:48px; border-radius:10px; border:1px solid rgba(255,255,255,0.09); background:rgba(2,6,8,0.68); color:#f5fbff; padding:0 14px; font-size:15px; outline:none; box-sizing:border-box; }}
.login-form input::placeholder {{ color:#788790; }}
.login-form input:focus {{ border-color:rgba(117, 161, 179, 0.55); box-shadow:0 0 0 3px rgba(117,161,179,0.10); }}
.login-submit {{ width:100%; height:48px; border:1px solid rgba(255,255,255,.06); border-radius:10px; color:#eef7fb; font-size:14px; font-weight:800; letter-spacing:.09em; text-transform:uppercase; background:linear-gradient(180deg, #173847, #0d2430); box-shadow:inset 0 1px 0 rgba(255,255,255,.06), 0 6px 14px rgba(0,0,0,.18); cursor:pointer; }}
.login-footer-note {{ margin-top:14px; padding-top:12px; border-top:1px solid rgba(255,255,255,0.07); text-align:center; color:#8e9aa2; font-size:12px; line-height:1.5; }}
.login-footer-note strong {{ display:block; color:#d9e3e7; font-weight:650; margin-bottom:6px; }}
.login-footer-note code {{ display:block; margin-top:2px; }}
.login-note {{ margin:0 0 12px; }}
@media (max-width:640px) {{
  .login-logo-corner {{ top:12px; left:12px; padding:7px; border-radius:14px; }}
  .login-logo-corner img {{ height:76px; }}
  .login-card {{ padding:16px 15px 14px; border-radius:14px; }}
}}
"""
    return (
        '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>TAK Gateway Login</title><link rel="preload" href="' + LOGIN_BACKGROUND_URL + '" as="image" type="image/png"><style>' + CSS + extra_css + '</style></head>'
        '<body class="login-page"><div class="wrap">'
        '<div class="login-logo-corner"><img src="' + WEBGUI_LOGO_DATA_URI + '" alt="TAK Gateway logo"></div>'
        '<main class="login-shell"><header class="login-hero"><h1>TAK Gateway</h1><div class="login-subline"></div></header>' + msg +
        '<section class="login-card"><p class="login-intro">Log in with an authorized Linux account.</p>'
        '<form class="login-form" method="post" action="/login">'
        '<div class="login-group"><label>Linux Username</label><div class="field"><input name="username" autocomplete="username" placeholder="Enter Linux username"></div></div>'
        '<div class="login-group"><label>Linux Password</label><div class="field"><input name="password" type="password" autocomplete="current-password" placeholder="Enter Linux password"></div></div>'
        '<button class="login-submit" type="submit">Log In</button></form>'
        '<div class="login-footer-note"><strong>Reset Web GUI certificate setup:</strong><code>sudo tak-gateway-auth reset-webgui-auth</code></div>'
        '</section></main></div></body></html>'
    )



def replay_worker_running() -> bool:
    global REPLAY_WORKER_THREAD
    return bool(REPLAY_WORKER_THREAD is not None and REPLAY_WORKER_THREAD.is_alive())


def launch_replay_worker(start: dt.datetime, end: dt.datetime, speed: str) -> Dict[str, Any]:
    """Launch bounded progressive Direct Feed playback without blocking HTTP."""
    global REPLAY_WORKER_THREAD
    with REPLAY_WORKER_LOCK:
        if replay_worker_running():
            return {"ok": False, "message": "Replay playback is already preparing or running."}
        def runner() -> None:
            global REPLAY_WORKER_THREAD
            current_start = start
            timeline_start = None
            resume_paused = False
            clear_live = True
            try:
                while True:
                    result = start_replay_window(
                        current_start,
                        end,
                        speed,
                        timeline_start=timeline_start,
                        resume_paused=resume_paused,
                        clear_live=clear_live,
                    )
                    if not result.get("seek_restart"):
                        break
                    # Back/seek restarts a bounded stream at the destination while
                    # preserving timeline zero, speed, filters, and play/pause state.
                    state = replay_status_summary().get("playback_state") or {}
                    target_text = str(state.get("seek_restart_start") or "")
                    timeline_text = str(state.get("seek_timeline_start") or state.get("timeline_start") or "")
                    if not target_text:
                        break
                    current_start = dt.datetime.fromisoformat(target_text.replace("Z", "+00:00"))
                    timeline_start = dt.datetime.fromisoformat(timeline_text.replace("Z", "+00:00")) if timeline_text else current_start
                    resume_paused = bool(state.get("seek_resume_paused"))
                    clear_live = False
            except Exception as exc:
                try:
                    from tak_gateway_replay import set_playback_state, progress_state_fields
                    timeline = timeline_start or start
                    set_playback_state(False, phase="error", phase_display="Playback failed", error=str(exc), **progress_state_fields(timeline, end, timeline, speed, 0, resume_paused))
                except Exception:
                    pass
            finally:
                with REPLAY_WORKER_LOCK:
                    REPLAY_WORKER_THREAD = None
        REPLAY_WORKER_THREAD = threading.Thread(target=runner, name="takgw-replay-worker", daemon=True)
        REPLAY_WORKER_THREAD.start()
        return {"ok": True, "message": "Preparing playback..."}


class TakGatewayThreadingHTTPServer(ThreadingHTTPServer):
    # Browser HTTP/2 bursts can fan out to many local nginx upstream requests.
    # The stdlib default listen backlog is only five, which serializes otherwise
    # parallel tile work before the bounded download/render pools can help.
    request_queue_size = 128
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    server_version = "tak-gateway-setup/20.0-i215"

    def safe_write(self, raw: bytes) -> bool:
        """Write a response body without logging expected browser disconnects."""
        try:
            self.wfile.write(raw)
            return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return False

    def send_html(self, body: str, status: int = 200) -> None:
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.safe_write(raw)

    def send_json(self, payload: dict, status: int = 200) -> None:
        raw = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.safe_write(raw)

    def send_bytes(self, raw: bytes, content_type: str, filename: str = "", status: int = 200, cache_seconds: int = 0) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        if cache_seconds:
            self.send_header("Cache-Control", f"public, max-age={cache_seconds}")
        else:
            self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.safe_write(raw)

    def send_gateway_backup_download(self, path: Path) -> None:
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                if not self.safe_write(block):
                    break

    def gateway_backup_admin_ok(self, token: str | None = None) -> bool:
        """Never accept the bootstrap PIN or a direct HTTP request for secrets."""
        csrf = self.credential_csrf_token() if web_auth_complete() else ""
        return bool(
            self.trusted_nginx_client() and self.authorized("") and csrf
            and (token is None or bool(token) and secrets.compare_digest(token, csrf))
        )

    def gateway_backup_restart_runtime(self, active_names: list[str]) -> None:
        # Keep the portal response intact before restarting the process itself.
        try:
            subprocess.run(["/usr/local/bin/tak-gateway-auth", "configure-nginx"], check=False, timeout=30)
            for name in active_names:
                subprocess.run(["systemctl", "start", name], check=False, timeout=30)
            subprocess.run(["systemctl", "try-restart", "nginx.service"], check=False, timeout=30)
        finally:
            time.sleep(0.4)
            subprocess.run(["systemctl", "restart", "tak-gateway-setup-web.service"], check=False, timeout=30)

    def handle_gateway_backup_post(self, path: str, fields: dict, files: dict) -> None:
        if not self.gateway_backup_admin_ok(str(fields.get("token") or "")):
            self.send_html("<h1>Forbidden</h1><p>Secure administrator login and session CSRF token required.</p>", 403)
            return
        if not GATEWAY_BACKUP_LOCK.acquire(blocking=False):
            self.send_html("<h1>Backup busy</h1><p>Another backup or restore is running.</p>", 409)
            return
        try:
            password = str(fields.get("backup_password") or "")
            if path == "/gateway-backup-create":
                if password != fields.get("backup_password_confirm"):
                    raise BackupError("Backup password confirmation does not match.")
                selected = fields.get("include_replay_history") == "yes"
                stopped = []
                try:
                    if selected:
                        # Replay archive + index are a consistent unit. Pause
                        # live writers only if the operator requests history.
                        for name in GATEWAY_BACKUP_WORKER_SERVICES:
                            if subprocess.run(["systemctl", "is-active", "--quiet", name], check=False).returncode:
                                continue
                            if subprocess.run(["systemctl", "stop", name], check=False).returncode:
                                raise BackupError("Unable to pause " + name + " for Replay backup.")
                            stopped.append(name)
                    archive, _ = gateway_backup_create(password, include_replay=selected, version=package_version() + "-" + package_iteration())
                finally:
                    for name in stopped:
                        subprocess.run(["systemctl", "start", name], check=False)
                self.send_gateway_backup_download(archive)
                return
            if path == "/gateway-backup-restore":
                if fields.get("confirm_restore") != "RESTORE":
                    raise BackupError("Type RESTORE to confirm replacement of Gateway configuration.")
                incoming = files.get("backup_file")
                if not incoming or not incoming.filename.endswith(".takgwb"):
                    raise BackupError("Choose a .takgwb Gateway encrypted backup file.")
                GATEWAY_BACKUP_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.chmod(GATEWAY_BACKUP_DIR, 0o700)
                fd, tmpname = tempfile.mkstemp(prefix=".incoming-", suffix=".takgwb", dir=GATEWAY_BACKUP_DIR)
                try:
                    with os.fdopen(fd, "wb") as out:
                        out.write(incoming.content)
                    os.chmod(tmpname, 0o600)
                    incoming_file = Path(tmpname)
                    preview = gateway_backup_verify(incoming_file, password)  # stop nothing before authentication
                    gateway_backup_ensure_compatible(preview, package_version() + "-" + package_iteration())
                    active = [name for name in GATEWAY_BACKUP_WORKER_SERVICES
                              if subprocess.run(["systemctl", "is-active", "--quiet", name], check=False).returncode == 0]
                    stopped = []
                    try:
                        for name in active:
                            if subprocess.run(["systemctl", "stop", name], check=False).returncode:
                                raise BackupError("Could not stop " + name + "; no restore applied.")
                            stopped.append(name)
                        result = gateway_backup_restore_files(incoming_file, password, apply=True)
                    except Exception:
                        for name in stopped:
                            subprocess.run(["systemctl", "start", name], check=False)
                        raise
                    # Existing sessions are invalid after restoring another CA/registry.
                    AUTH_SESSIONS.clear()
                    self.send_html("<h1>TAK Gateway restored</h1><p>Restored " + e(str(result["restored_files"]))
                                   + " files from " + e(str(preview.get("source_version")))
                                   + ". Gateway services and the secure portal are restarting."
                                   + " Sign in again after the restart.</p>", 200)
                    threading.Thread(target=self.gateway_backup_restart_runtime, args=(active,), daemon=True).start()
                    return
                finally:
                    Path(tmpname).unlink(missing_ok=True)
            self.send_html("<h1>Not found</h1>", 404)
        except (BackupError, ValueError, OSError) as exc:
            self.send_html("<h1>Backup or restore failed</h1><p>" + e(str(exc)) + "</p>", 400)
        finally:
            GATEWAY_BACKUP_LOCK.release()

    def send_tile(self, raw: bytes, cache_seconds: int, meta: Optional[Dict[str, Any]] = None, content_type: str = "image/png") -> None:
        meta = dict(meta or {})
        etag = '"' + hashlib.sha256(raw).hexdigest()[:32] + '"'
        if self.headers.get("If-None-Match", "").strip() == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", f"public, max-age={int(cache_seconds)}, stale-while-revalidate={int(cache_seconds)}")
            self.send_header("X-TAKGW-Tile-Cache", str(meta.get("cache") or "VALIDATED"))
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", f"public, max-age={int(cache_seconds)}, stale-while-revalidate={int(cache_seconds)}")
        self.send_header("ETag", etag)
        self.send_header("X-TAKGW-Tile-Cache", str(meta.get("cache") or "UNKNOWN"))
        self.send_header("X-TAKGW-Tile-Render-Ms", str(int(meta.get("render_ms") or 0)))
        self.send_header("X-TAKGW-Tile-Upstream-Ms", str(int(meta.get("upstream_ms") or 0)))
        self.send_header("X-TAKGW-Tile-Generation", str(meta.get("generation") or ""))
        self.send_header("X-TAKGW-Tile-Type", str(meta.get("tile_type") or ""))
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if getattr(self, "command", "GET") != "HEAD":
            self.safe_write(raw)

    def send_redirect(self, location: str, status: int = 303) -> None:
        """Send a safe redirect response for setup-web auth/session flows.

        v104 restores this helper for secure Web GUI mode. Without it,
        nginx could return 502 when setup-web attempted to redirect a
        client-certificate-authenticated browser to /login or /setup.
        """
        target = str(location or "/")
        if not target.startswith("/"):
            target = "/"
        if status not in (301, 302, 303, 307, 308):
            status = 303
        self.send_response(status)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def request_base_url(self) -> str:
        if self.headers.get("X-TAKGW-Secure-Proxy", "") == "1" and self.headers.get("X-Forwarded-Proto", "").lower() == "https":
            host = str(self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").strip().rstrip("/")
            port = str(self.headers.get("X-Forwarded-Port") or "").strip()
            if host:
                # X-Forwarded-Host normally includes :9443. If a proxy passes
                # only the hostname, restore the non-default HTTPS port so XML
                # tile URLs remain directly reachable by browsers and ATAK.
                try:
                    parsed = urlparse("https://" + host)
                    has_port = parsed.port is not None
                except Exception:
                    has_port = ":" in host.rsplit("]", 1)[-1]
                if port and port != "443" and not has_port:
                    host = host + ":" + port
                return "https://" + host
        return public_base_url(self.headers.get("Host", ""))

    def direct_plain_http_request(self) -> bool:
        """Return True for a non-loopback client that reached port 8090 directly.

        Never trust proxy-identification headers on a non-loopback connection:
        they are attacker-controlled on the open basemap/data HTTP listener.
        """
        if not (web_auth_complete() and SETUP_FRONTEND == "nginx"):
            return False
        try:
            remote_ip = str(self.client_address[0] or "")
        except Exception:
            remote_ip = ""
        return remote_ip not in ("127.0.0.1", "::1")

    @staticmethod
    def public_basemap_path(path: str) -> bool:
        return (
            path.startswith("/basemaps/xml/")
            or path in ("/basemaps/catalog", "/basemaps/catalog.json")
            or path.startswith("/basemaps/package/")
            or path.startswith("/tiles/")
        )

    def reject_nonpublic_direct_http(self, path: str) -> bool:
        """Allow only basemaps and explicit LAN-only Gateway Data GETs on 8090."""
        if self.direct_plain_http_request():
            if self.public_basemap_path(path):
                return False
            if (
                self.command == "GET"
                and path in GATEWAY_DATA_READ_PATHS
                and gateway_data_lan_read_enabled()
                and not auth_security_policy()["gateway_data"]
                and gateway_data_trusted_address(self.client_address[0])
            ):
                return False
            self.send_html("<h1>Not found</h1>", 404)
            return True
        return False

    def send_doc(self, filename: str) -> None:
        safe = Path(filename).name
        allowed = {
            "TAKGATE-GETTING-STARTED-v1.1.0.pdf",
            "TAKGATE-LINUX-COMMAND-REFERENCE-v1.1.0.pdf",
        }
        if safe not in allowed:
            self.send_html("<h1>Not found</h1>", 404)
            return
        path = docs_dir() / safe
        if not path.exists():
            self.send_html("<h1>Document not installed</h1>", 404)
            return
        raw = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f'inline; filename="{safe}"')
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.safe_write(raw)

    def session_user(self) -> str:
        """Return the authenticated secure Web GUI Linux user, if any.

        Secure Web GUI mode uses an in-memory session after a successful
        Linux/PAM login. v103 restores this helper so nginx-proxied requests
        do not crash with 502 while checking authorization.
        """
        sid = ""
        try:
            jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            sid_obj = jar.get("takgw_session")
            sid = sid_obj.value if sid_obj else ""
        except Exception:
            sid = ""
        if not sid:
            return ""
        try:
            record = AUTH_SESSIONS.get(sid) or {}
            expires_epoch = float(record.get("expires_epoch") or 0.0)
            if not record or expires_epoch <= time.time():
                AUTH_SESSIONS.pop(sid, None)
                return ""
            user = str(record.get("user") or "").strip()
            if user and auth_user_in_group(user) and user != "root":
                return user
            AUTH_SESSIONS.pop(sid, None)
        except Exception:
            AUTH_SESSIONS.pop(sid, None)
            return ""
        return ""

    def credential_csrf_token(self) -> str:
        """Return an unpredictable token bound to this valid Web Portal session.

        The bootstrap setup PIN is not a CSRF token and can change whenever the
        setup service restarts. Only authenticated Linux admins may receive this
        token; a missing/expired session always produces an empty value.
        """
        if not self.session_user():
            return ""
        try:
            jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            item = jar.get("takgw_session")
            sid = item.value if item else ""
            record = AUTH_SESSIONS.get(sid) if sid else None
            return str(record.get("credential_csrf") or "") if record else ""
        except Exception:
            return ""

    def _verified_client_identity(self) -> tuple[str, str]:
        """Return (CN, SHA1 fingerprint) ONLY after frontend TLS verification.

        Do not trust forwarded cert headers from an untrusted direct connection.
        """
        try:
            peer_ip = str(self.client_address[0])
        except Exception:
            peer_ip = ""
        from_proxy = peer_ip in ("127.0.0.1", "::1") and self.headers.get("X-TAKGW-Secure-Proxy", "") == "1"
        if from_proxy:
            if self.headers.get("X-SSL-Client-Verify", "").upper() != "SUCCESS":
                return "", ""
            dn = self.headers.get("X-SSL-Client-S-DN", "")
            m = re.search(r"(?:^|[,/])CN=([^,/]+)", dn)
            cn = m.group(1).strip() if m else ""
            return cn, str(self.headers.get("X-SSL-Client-Fingerprint") or "").strip()
        try:
            peer = self.connection.getpeercert()
            der = self.connection.getpeercert(binary_form=True)
        except Exception:
            return "", ""
        if not peer or not der:
            return "", ""
        cn = ""
        for rdn in peer.get("subject", ()) or ():
            for key, value in rdn:
                if str(key).lower() == "commonname":
                    cn = str(value or "").strip()
                    break
            if cn:
                break
        return cn, hashlib.sha1(der).hexdigest().upper()

    def secure_client_cert_ok(self) -> bool:
        cn, fingerprint = self._verified_client_identity()
        if not cn or not fingerprint:
            return False
        norm_fp = re.sub(r"[^0-9A-Fa-f]", "", fingerprint).upper()
        for item in auth_list_client_certs():
            if item.get("revoked"):
                continue
            stored = (str(item.get("fingerprint_sha1") or ""), str(item.get("fingerprint_sha256") or ""))
            known = {re.sub(r"[^0-9A-Fa-f]", "", x).upper() for x in stored if x}
            # Web-portal client certificates issued in i208 stored SHA-256, but
            # nginx forwards SHA-1. Derive SHA-1 from the retained public CRT.
            crt_path = str(item.get("certificate") or "")
            if crt_path and Path(crt_path).is_file():
                from tak_gateway_auth import cert_fingerprint
                existing_sha1 = re.sub(r"[^0-9A-Fa-f]", "", cert_fingerprint(Path(crt_path), "sha1")).upper()
                if existing_sha1:
                    known.add(existing_sha1)
            if norm_fp in known:
                return True
        return False

    def authorized(self, token: str) -> bool:
        if web_auth_complete():
            return bool(self.session_user() and (not auth_security_policy()["web_portal"] or self.secure_client_cert_ok()))
        real = get_token()
        return bool(real and token and token == real)

    def replay_api_cors_origin(self) -> str:
        origin = str(self.headers.get("Origin") or "").strip()
        if not origin:
            return ""
        env = replay_merged_env()
        raw = str(env.get("TAKGW_REPLAY_API_CORS_ORIGINS") or "").strip()
        if not raw:
            return ""
        allowed = [x.strip().rstrip("/") for x in raw.split(",") if x.strip()]
        if "*" in allowed:
            return origin
        return origin if origin.rstrip("/") in allowed else ""

    def send_replay_api_json(self, payload: dict, status: int = 200) -> bool:
        raw = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            origin = self.replay_api_cors_origin()
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Credentials", "true")
                self.send_header("Vary", "Origin")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.safe_write(raw)
            return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return False

    def send_replay_api_chunk(self, raw: bytes, meta: dict) -> None:
        chunk = (meta or {}).get("chunk") or {}
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-TAKGW-Chunk-ID", str(chunk.get("id") or ""))
        self.send_header("X-TAKGW-Chunk-Start", str(chunk.get("start_utc") or ""))
        self.send_header("X-TAKGW-Chunk-End", str(chunk.get("end_utc") or ""))
        self.send_header("X-TAKGW-Sources", ",".join(chunk.get("sources") or []))
        self.send_header("Access-Control-Expose-Headers", "X-TAKGW-Chunk-ID, X-TAKGW-Chunk-Start, X-TAKGW-Chunk-End, X-TAKGW-Sources")
        origin = self.replay_api_cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Credentials", "true")
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.safe_write(raw)

    def send_replay_api_options(self) -> None:
        self.send_response(204)
        origin = self.replay_api_cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Credentials", "true")
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Accept, Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def replay_api_client_cert_ok(self) -> bool:
        common_name, fingerprint = self._verified_client_identity()
        if not fingerprint:
            return False
        return bool(auth_replay_client_authorized(fingerprint=fingerprint, common_name=common_name) or auth_tak_map_client_authorized(fingerprint=fingerprint, common_name=common_name) or auth_controller_client_authorized(fingerprint=fingerprint, common_name=common_name) or auth_tak_rig_client_authorized(fingerprint=fingerprint, common_name=common_name))

    def gateway_data_api_client_cert_ok(self) -> bool:
        common_name, fingerprint = self._verified_client_identity()
        if not fingerprint:
            return False
        return bool(auth_replay_client_authorized(fingerprint=fingerprint, common_name=common_name) or auth_tak_map_client_authorized(fingerprint=fingerprint, common_name=common_name) or auth_controller_client_authorized(fingerprint=fingerprint, common_name=common_name) or auth_tak_rig_client_authorized(fingerprint=fingerprint, common_name=common_name))

    def gateway_data_api_access_mode(self, path: str) -> str:
        """Authorize read-only Gateway Data via mTLS or a trusted LAN.

        The proxy-provided X-Real-IP is trusted ONLY for a loopback-origin
        nginx request with an explicit route marker. Direct HTTP uses the
        socket peer address and never trusts forwarded identity headers.
        """
        if path not in GATEWAY_DATA_READ_PATHS or self.command != "GET":
            return ""
        if self.gateway_data_api_client_cert_ok():
            return "client-certificate"
        if auth_security_policy()["gateway_data"] or not gateway_data_lan_read_enabled():
            return ""
        try:
            peer = str(self.client_address[0] or "")
        except Exception:
            return ""
        if peer in ("127.0.0.1", "::1"):
            if (
                self.headers.get("X-TAKGW-Secure-Proxy") == "1"
                and self.headers.get("X-TAKGW-Gateway-Data-Read") == "1"
                and gateway_data_trusted_address(self.headers.get("X-Real-IP", ""))
            ):
                return "lan-https"
            return ""
        if self.direct_plain_http_request() and gateway_data_trusted_address(peer):
            return "lan-http"
        return ""

    def gateway_data_snapshot_payload(self, since_revision: int = 0, access_mode: str = "client-certificate") -> dict:
        try:
            data = json.loads(EXTERNAL_SNAPSHOT_FILE.read_text(errors="replace")) if EXTERNAL_SNAPSHOT_FILE.exists() else {}
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        current = int(data.get("revision") or 0)
        floor = int(data.get("history_floor_revision") or 0)
        objects_map = data.get("objects") if isinstance(data.get("objects"), dict) else {}
        deleted = data.get("deleted") if isinstance(data.get("deleted"), list) else []
        full = since_revision <= 0 or since_revision > current or since_revision < floor
        active_revisions = {
            str(uid): int((obj or {}).get("revision") or 0)
            for uid, obj in objects_map.items()
        }
        if full:
            objects = list(objects_map.values())
            # A full snapshot is authoritative, but older TAK Map clients merge
            # the returned objects into their current source layer. Include all
            # retained tombstones whose UID is not currently active so malformed
            # or superseded objects cannot survive a full refresh. Never return
            # a historical tombstone for a UID that has since been re-created.
            deleted_uids = [
                str(row.get("uid") or "")
                for row in deleted
                if str(row.get("uid") or "")
                and str(row.get("uid") or "") not in active_revisions
            ]
        else:
            objects = [obj for obj in objects_map.values() if int((obj or {}).get("revision") or 0) > since_revision]
            deleted_uids = []
            for row in deleted:
                uid = str(row.get("uid") or "")
                deletion_revision = int(row.get("revision") or 0)
                if not uid or deletion_revision <= since_revision:
                    continue
                if active_revisions.get(uid, -1) >= deletion_revision:
                    continue
                deleted_uids.append(uid)
        # Keep tombstones deterministic and compact when an object has been
        # replaced more than once within retained history.
        deleted_uids = sorted(set(deleted_uids))
        objects.sort(key=lambda x: (str(((x or {}).get("properties") or {}).get("source") or ""), str((x or {}).get("id") or "")))
        return {
            "ok": True,
            "api_version": "gateway-data-v1",
            "gateway_version": package_version(),
            "gateway_iteration": package_iteration(),
            "revision": current,
            "generated_at": str(data.get("generated_at") or ""),
            "full": full,
            "sources": data.get("sources") if isinstance(data.get("sources"), dict) else {},
            "source_registry": data.get("source_registry") if isinstance(data.get("source_registry"), dict) else {"dynamic_source_discovery": True, "dynamic_source_prefix": "source_extension:"},
            "objects": objects,
            "deleted_uids": deleted_uids,
            "auth": "client-certificate" if access_mode == "client-certificate" else "none",
            "access_mode": access_mode,
            "scope": "gateway-data-read",
        }

    def handle_gateway_data_api(self, parsed) -> None:
        path = parsed.path
        access_mode = self.gateway_data_api_access_mode(path)
        if not access_mode:
            self.send_replay_api_json({"ok": False, "error": "Gateway Data API read access denied.", "scope": "gateway-data-read"}, 403)
            return
        auth_mode = "client-certificate" if access_mode == "client-certificate" else "none"
        try:
            if path == "/api/external-sources/v1/health":
                self.send_replay_api_json({"ok": True, "service": "tak-gateway-data-api", "api_version": "gateway-data-v1", "gateway_version": package_version(), "gateway_iteration": package_iteration(), "auth": auth_mode, "access_mode": access_mode, "scope": "gateway-data-read"})
                return
            if path == "/api/external-sources/v1/capabilities":
                snapshot = read_json_file(EXTERNAL_SNAPSHOT_FILE, {})
                source_rows = snapshot.get("sources") if isinstance(snapshot, dict) and isinstance(snapshot.get("sources"), dict) else {}
                dynamic_sources = sorted(key for key, row in source_rows.items() if isinstance(row, dict) and row.get("dynamic"))
                self.send_replay_api_json({"ok": True, "api_version": "gateway-data-v1", "features": {"snapshot": True, "incremental_revisions": True, "manual_snapshot_refresh": True, "upstream_refresh": False, "geojson": True, "accurate_cot_geometry": True, "full_snapshot_tombstones": True, "logical_source_counts": True, "nhc_forecast_hour_metadata": True, "dynamic_source_discovery": True, "source_extension_registry": True, "zero_object_source_rows": True}, "sources": ["usgs_earthquakes", "nws_alerts", "nifc_fire_perimeters", "nasa_firms", "nhc_tropical", "ais_vessels"], "dynamic_sources": dynamic_sources, "dynamic_source_prefix": "source_extension:", "auth": auth_mode, "access_mode": access_mode, "scope": "gateway-data-read"})
                return
            if path == "/api/external-sources/v1/snapshot":
                qs = parse_qs(parsed.query)
                try:
                    since = max(0, int((qs.get("since_revision") or ["0"])[0] or 0))
                except Exception:
                    since = 0
                self.send_replay_api_json(self.gateway_data_snapshot_payload(since, access_mode))
                return
            self.send_replay_api_json({"ok": False, "error": "Gateway Data API endpoint not found."}, 404)
        except Exception as exc:
            self.send_replay_api_json({"ok": False, "error": str(exc)}, 500)

    def trusted_nginx_client(self) -> bool:
        """Only trust remote identity headers supplied on the local nginx hop."""
        return (str(self.client_address[0]) in ("127.0.0.1", "::1")
                and self.headers.get("X-TAKGW-Secure-Proxy") == "1"
                and self.headers.get("X-Forwarded-Proto", "").lower() == "https")

    def replay_api_access_mode(self) -> str:
        if self.replay_api_client_cert_ok():
            return "client-certificate"
        if auth_security_policy()["replay_api"]:
            return ""
        if (self.command == "GET" and self.trusted_nginx_client()
                and gateway_data_trusted_address(self.headers.get("X-Real-IP", ""))):
            return "trusted-network"
        return ""

    def handle_replay_api(self, parsed) -> None:
        path = parsed.path
        access_mode = self.replay_api_access_mode()
        if not access_mode:
            self.send_replay_api_json({"ok": False, "error": "Replay API read access denied.", "scope": "replay-read"}, 403)
            return
        qs = parse_qs(parsed.query)
        try:
            if path == "/api/replay/v1/health":
                self.send_replay_api_json({
                    "ok": True,
                    "service": "tak-gateway-replay-api",
                    "api_version": "replay-v1",
                    "auth": "client-certificate" if access_mode == "client-certificate" else "none",
                    "access_mode": access_mode,
                    "scope": "replay-read",
                    "gateway_version": package_version(),
                    "gateway_iteration": package_iteration(),
                    "period_index": replay_period_index_status(),
                })
                return
            if path == "/api/replay/v1/capabilities":
                self.send_replay_api_json({
                    "ok": True,
                    "api_version": "replay-v1",
                    "features": {
                        "periods": True,
                        "manifest": True,
                        "chunks": True,
                        "events": True,
                        "source_filters": True,
                        "client_side_rendering": True,
                        "ots_write_back": False,
                        "period_index": True,
                        "search": True,
                        "state_at_time": True,
                        "state_checkpoint_interval_seconds": 900,
                        "search_fields": ["flight","icao","registration","owner_operator","aircraft_type","aircraft_model","eud_callsign","eud_uid","vessel_name","ais_callsign"],
                    },
                    "sources": sorted(REPLAY_SOURCE_KEYS.keys()),
                    "auth": "client-certificate" if access_mode == "client-certificate" else "none",
                    "access_mode": access_mode,
                    "scope": "replay-read",
                })
                return
            if path == "/api/replay/v1/periods":
                self.send_replay_api_json(replay_api_periods())
                return
            if path == "/api/replay/v1/manifest":
                period_id = (qs.get("period_id") or [""])[0]
                payload = replay_api_manifest(period_id)
                self.send_replay_api_json(payload, 200 if payload.get("ok") else 404)
                return
            if path == "/api/replay/v1/chunk":
                chunk_id = (qs.get("chunk_id") or [""])[0]
                raw, meta = replay_api_chunk_bytes(chunk_id)
                if raw is None:
                    self.send_replay_api_json(meta, 404)
                    return
                self.send_replay_api_chunk(raw, meta)
                return
            if path == "/api/replay/v1/search":
                period_id = (qs.get("period_id") or [""])[0]
                query = (qs.get("q") or [""])[0]
                try:
                    limit = int((qs.get("limit") or ["50"])[0])
                except Exception:
                    limit = 50
                payload = replay_api_search(period_id, query, limit=limit)
                status_code = 200 if payload.get("ok") else (503 if payload.get("rebuilding") else 400)
                self.send_replay_api_json(payload, status_code)
                return
            if path == "/api/replay/v1/state":
                period_id = (qs.get("period_id") or [""])[0]
                at = (qs.get("at") or [""])[0]
                payload = replay_api_state(period_id, at)
                status_code = 200 if payload.get("ok") else (503 if payload.get("rebuilding") else 400)
                self.send_replay_api_json(payload, status_code)
                return
            if path == "/api/replay/v1/events":
                start = replay_parse_time_input((qs.get("start") or [""])[0])
                end = replay_parse_time_input((qs.get("end") or [""])[0])
                if not start or not end:
                    self.send_replay_api_json({"ok": False, "error": "start and end UTC query parameters are required."}, 400)
                    return
                sources_raw = (qs.get("sources") or [""])[0]
                sources = [x.strip() for x in sources_raw.split(",") if x.strip()]
                try:
                    limit = int((qs.get("limit") or ["5000"])[0])
                except Exception:
                    limit = 5000
                payload = replay_api_events(start, end, sources=sources, limit=limit)
                self.send_replay_api_json(payload, 200 if payload.get("ok") else 400)
                return
            self.send_replay_api_json({"ok": False, "error": "Replay API endpoint not found."}, 404)
        except Exception as exc:
            self.send_replay_api_json({"ok": False, "error": str(exc)}, 500)

    def controller_api_client_cert_ok(self) -> bool:
        common_name, fingerprint = self._verified_client_identity()
        if not fingerprint:
            return False
        return bool(auth_controller_client_authorized(fingerprint=fingerprint, common_name=common_name))

    def controller_api_access_mode(self) -> str:
        if self.controller_api_client_cert_ok():
            return "client-certificate"
        if (not auth_security_policy()["controller_api"] and self.trusted_nginx_client()
                and self.session_user()):
            return "webgui-session"
        return ""

    def read_controller_json(self) -> dict:
        try: length = int(self.headers.get("Content-Length", "0") or 0)
        except Exception: length = 0
        if length < 0 or length > 65536: raise ValueError("Request body is too large.")
        if not length: return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict): raise ValueError("JSON object required.")
        return data

    def controller_status_payload(self) -> dict:
        return {"ok": True, "api_version": "controller-v1", "recording": recording_session_status(), "replay": replay_status_summary(), "worker_running": replay_worker_running(), "gateway_version": package_version()}

    def handle_controller_api_get(self, parsed) -> None:
        if not self.controller_api_access_mode():
            self.send_replay_api_json({"ok": False, "error": "Controller API requires an authorized certificate or a permitted Web GUI administrator session.", "scope": "replay-control"}, 403); return
        path = parsed.path
        try:
            if path == "/api/controller/v1/health":
                self.send_replay_api_json({"ok": True, "service": "tak-gateway-controller-api", "api_version": "controller-v1", "auth": "client-certificate", "scope": "replay-control", "gateway_version": package_version()}); return
            if path == "/api/controller/v1/status": self.send_replay_api_json(self.controller_status_payload()); return
            if path == "/api/controller/v1/recordings": self.send_replay_api_json(replay_controller_recordings()); return
            self.send_replay_api_json({"ok": False, "error": "Controller API endpoint not found."}, 404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as exc:
            self.send_replay_api_json({"ok": False, "error": str(exc)}, 500)

    def handle_controller_api_post(self, parsed) -> None:
        if not self.controller_api_access_mode():
            self.send_replay_api_json({"ok": False, "error": "Controller API requires an authorized certificate or a permitted Web GUI administrator session.", "scope": "replay-control"}, 403); return
        try:
            data = self.read_controller_json(); path = parsed.path
            if path == "/api/controller/v1/recording/start":
                # Direct Feed checks replay.env dynamically for every incoming
                # event, so starting recording must not restart the service or
                # disconnect ATAK clients.
                session = set_recording_enabled(True, data.get("name", "")); invalidate_controller_recordings_cache()
                self.send_replay_api_json({"ok": True, "message": "Recording started.", "recording": session, "status": self.controller_status_payload()}); return
            if path == "/api/controller/v1/recording/stop":
                # Same no-restart behavior when stopping recording.
                session = set_recording_enabled(False); invalidate_controller_recordings_cache()
                self.send_replay_api_json({"ok": True, "message": "Recording stopped.", "recording": session, "status": self.controller_status_payload()}); return
            if path == "/api/controller/v1/replay/start":
                start = replay_parse_time_input(data.get("start", "")); end = replay_parse_time_input(data.get("end", ""))
                period_id = str(data.get("period_id") or "").strip()
                if period_id and (start is None or end is None):
                    for item in replay_api_periods().get("periods", []):
                        if str(item.get("id") or item.get("period_id") or "") == period_id:
                            start = replay_parse_time_input(item.get("start_utc", "")); end = replay_parse_time_input(item.get("end_utc", "")); break
                if start is None or end is None or end <= start: raise ValueError("Provide a valid period_id or start/end replay window.")
                speed = replay_speed_value(str(data.get("speed") or "2x")); res = launch_replay_worker(start, end, speed)
                self.send_replay_api_json({**res, "status": self.controller_status_payload()}, 202 if res.get("ok") else 409); return
            if path == "/api/controller/v1/replay/pause": res = replay_pause_playback()
            elif path == "/api/controller/v1/replay/resume": res = replay_resume_playback()
            elif path == "/api/controller/v1/replay/back": res = replay_back_playback(max(1, min(3600, int(data.get("seconds", 30) or 30))))
            elif path == "/api/controller/v1/replay/stop": res = stop_playback(clear_replay=True)
            else: self.send_replay_api_json({"ok": False, "error": "Controller API endpoint not found."}, 404); return
            self.send_replay_api_json({**res, "status": self.controller_status_payload()}, 200 if res.get("ok") else 409)
        except ValueError as exc: self.send_replay_api_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc: self.send_replay_api_json({"ok": False, "error": str(exc)}, 500)

    def source_extension_authorized(self, parsed) -> bool:
        qs = parse_qs(parsed.query)
        token = (qs.get("token") or [""])[0]
        return self.authorized(token)

    def read_source_extension_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except Exception:
            length = 0
        if length < 0 or length > 36 * 1024 * 1024:
            raise ValueError("Source Extension request body is too large.")
        if not length:
            return {}
        data = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON object required.")
        return data

    def source_extension_actor(self) -> str:
        return self.session_user() or "setup-token-administrator"

    def handle_source_extension_api_get(self, parsed) -> None:
        if not self.source_extension_authorized(parsed):
            self.send_json({"ok": False, "error": "Authorized Web GUI session or setup token required."}, 403)
            return
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if path == "/api/source-extensions/v1/list":
                drafts = source_extension_list_drafts()
                self.send_json({"ok": True, "api_version": 1, "extensions": source_extension_list_definitions(), "drafts": drafts})
                return
            if path == "/api/source-extensions/v1/draft":
                source_id = (qs.get("id") or [""])[0]
                self.send_json({"ok": True, "draft": source_extension_get_draft(source_id)})
                return
            if path == "/api/source-extensions/v1/edit-session":
                source_id = (qs.get("id") or [""])[0]
                self.send_json({"ok": True, "edit_session": source_extension_get_edit_session(source_id)})
                return
            if path == "/api/source-extensions/v1/icons":
                self.send_json(source_extension_icon_registry())
                return
            if path == "/api/source-extensions/v1/definition":
                source_id = (qs.get("id") or [""])[0]
                self.send_json({"ok": True, "definition": source_extension_get_definition(source_id)})
                return
            if path == "/api/source-extensions/v1/status":
                source_id = (qs.get("id") or [""])[0]
                self.send_json({"ok": True, "status": source_extension_get_status(source_id)})
                return
            if path == "/api/source-extensions/v1/export":
                source_id = (qs.get("id") or [""])[0]
                raw, filename = source_extension_package_bytes(source_id)
                self.send_bytes(raw, "application/zip", filename=filename)
                return
            self.send_json({"ok": False, "error": "Source Extension API endpoint not found."}, 404)
        except FileNotFoundError as exc:
            self.send_json({"ok": False, "error": str(exc)}, 404)
        except ValueError as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_json({"ok": False, "error": str(exc)}, 500)

    def handle_source_extension_api_post(self, parsed) -> None:
        if not self.source_extension_authorized(parsed):
            self.send_json({"ok": False, "error": "Authorized Web GUI session or setup token required."}, 403)
            return
        path = parsed.path
        try:
            data = self.read_source_extension_json()
            actor = self.source_extension_actor()
            if path == "/api/source-extensions/v1/fetch-sample":
                result = source_extension_fetch_payload(data.get("definition") or {}, data.get("secrets") or {})
                payload = result.pop("payload")
                self.send_json({"ok": True, "payload": payload, "meta": result})
                return
            if path == "/api/source-extensions/v1/analyze":
                self.send_json({"ok": True, "analysis": source_extension_analyze_payload(data.get("payload"))})
                return
            if path == "/api/source-extensions/v1/dry-run":
                result = source_extension_dry_run(data.get("definition") or {}, data.get("secrets") or {}, data.get("payload"))
                self.send_json(result, 200 if result.get("ok") else 422)
                return
            if path == "/api/source-extensions/v1/draft/save":
                result = source_extension_save_draft(data.get("definition") or {}, data.get("secrets") or {}, actor, data.get("completed_step"))
                self.send_json({"ok": True, **result})
                return
            if path == "/api/source-extensions/v1/draft/delete":
                source_extension_delete_draft(str(data.get("id") or ""), actor)
                self.send_json({"ok": True})
                return
            if path == "/api/source-extensions/v1/edit-session/save":
                result = source_extension_save_edit_session(
                    data.get("definition") or {}, data.get("secrets") or {}, actor,
                    data.get("builder_state") if isinstance(data.get("builder_state"), dict) else {},
                    data.get("completed_steps") if isinstance(data.get("completed_steps"), list) else None,
                )
                self.send_json({"ok": True, **result})
                return
            if path == "/api/source-extensions/v1/edit-session/delete":
                source_extension_delete_edit_session(str(data.get("id") or ""), actor)
                self.send_json({"ok": True})
                return
            if path == "/api/source-extensions/v1/export":
                raw, filename = source_extension_package_definition_bytes(data.get("definition") or {})
                self.send_bytes(raw, "application/zip", filename=filename)
                return
            if path == "/api/source-extensions/v1/save":
                definition = source_extension_save_definition(data.get("definition") or {}, data.get("secrets") or {}, actor)
                self.send_json({"ok": True, "definition": definition})
                return
            if path == "/api/source-extensions/v1/enable":
                definition = source_extension_set_enabled(str(data.get("id") or ""), bool(data.get("enabled")), actor)
                self.send_json({"ok": True, "definition": definition})
                return
            if path == "/api/source-extensions/v1/run":
                result = source_extension_request_manual_run(str(data.get("id") or ""), actor)
                self.send_json(result, 202 if result.get("ok") else 409)
                return
            if path == "/api/source-extensions/v1/delete":
                source_extension_delete(str(data.get("id") or ""), actor)
                self.send_json({"ok": True})
                return
            if path == "/api/source-extensions/v1/import":
                encoded = str(data.get("data_base64") or "")
                if not encoded:
                    raise ValueError("No .tkgsource package data was provided.")
                try:
                    raw = base64.b64decode(encoded, validate=True)
                except Exception as exc:
                    raise ValueError("Imported package is not valid base64 data.") from exc
                result = source_extension_import_package(raw, actor)
                self.send_json(result)
                return
            self.send_json({"ok": False, "error": "Source Extension API endpoint not found."}, 404)
        except FileNotFoundError as exc:
            self.send_json({"ok": False, "error": str(exc)}, 404)
        except ValueError as exc:
            self.send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            self.send_json({"ok": False, "error": str(exc)}, 500)

    def do_OPTIONS(self):
        parsed = urlparse(self.path)
        if self.reject_nonpublic_direct_http(parsed.path):
            return
        if parsed.path.startswith("/api/replay/v1/") or parsed.path.startswith("/api/controller/v1/") or parsed.path.startswith("/api/external-sources/v1/") or parsed.path.startswith("/api/source-extensions/v1/"):
            self.send_replay_api_options()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if self.reject_nonpublic_direct_http(path):
            return

        if path.startswith("/api/source-extensions/v1/"):
            self.handle_source_extension_api_get(parsed)
            return
        if path in ("/source-extension-builder.js", "/source-extension-builder.css"):
            if not self.source_extension_authorized(parsed):
                self.send_html("<h1>Forbidden</h1>", 403)
                return
            asset = Path(__file__).resolve().with_name(path.rsplit("/", 1)[-1])
            if not asset.is_file():
                self.send_html("<h1>Asset not found</h1>", 404)
                return
            content_type = "application/javascript; charset=utf-8" if asset.suffix == ".js" else "text/css; charset=utf-8"
            self.send_bytes(asset.read_bytes(), content_type, cache_seconds=0)
            return

        if path in ("/", "/setup"):
            location = "/setup/" + (("?" + parsed.query) if parsed.query else "")
            self.send_redirect(location, status=302)
            return

        if path == LOGIN_BACKGROUND_URL:
            if not LOGIN_BACKGROUND_PATH.exists():
                self.send_html("<h1>Login background not found</h1>", 404)
                return
            self.send_bytes(LOGIN_BACKGROUND_PATH.read_bytes(), "image/png", cache_seconds=604800)
            return

        if path == "/gateway-backup-download":
            if not self.gateway_backup_admin_ok():
                self.send_html("<h1>Forbidden</h1><p>Secure administrator login required.</p>", 403)
                return
            wanted = (parse_qs(parsed.query).get("name") or [""])[0]
            if wanted != Path(wanted).name or not wanted.endswith(".takgwb"):
                self.send_html("<h1>Invalid backup file</h1>", 400)
                return
            local = GATEWAY_BACKUP_DIR / wanted
            if not local.is_file() or local.is_symlink():
                self.send_html("<h1>Backup not found</h1>", 404)
                return
            self.send_gateway_backup_download(local)
            return

        if path.startswith("/api/replay/v1/"):
            self.handle_replay_api(parsed)
            return
        if path.startswith("/api/external-sources/v1/"):
            self.handle_gateway_data_api(parsed)
            return
        if path.startswith("/api/controller/v1/"):
            self.handle_controller_api_get(parsed)
            return

        if web_auth_complete() and not (path.startswith("/tiles/") or path.startswith("/basemaps/")):
            if auth_security_policy()["web_portal"] and not self.secure_client_cert_ok():
                self.send_html("<h1>Client certificate required</h1><p>Install a trusted TAK Gateway Web GUI client certificate, then connect over the secure Web GUI URL.</p>", 403)
                return
            if path == "/login":
                self.send_html(login_page())
                return
            if path == "/logout":
                sid = ""
                try:
                    jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
                    sid_obj = jar.get("takgw_session")
                    sid = sid_obj.value if sid_obj else ""
                except Exception:
                    pass
                if sid:
                    AUTH_SESSIONS.pop(sid, None)
                self.send_response(303)
                self.send_header("Location", "/login")
                self.send_header("Set-Cookie", "takgw_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict; Secure")
                self.end_headers()
                return

        # Public tile/XML/package endpoints are intentionally tokenless so ATAK can fetch them.
        if path.startswith("/tiles/"):
            try:
                parts = path.strip("/").split("/")
                # /tiles/esri-imagery-radar/{z}/{x}/{y}.png
                if len(parts) == 5 and parts[0] == "tiles":
                    mode = parts[1]
                    z = int(parts[2]); x = int(parts[3]); y = int(parts[4].split(".")[0])
                    if mode in ("smoke-esri-img", "smoke-esri-street"):
                        raw = esri_base_tile("street" if mode == "smoke-esri-street" else "imagery", z, x, y)
                        self.send_tile(raw, ESRI_CACHE_TTL_SECONDS, consume_tile_meta())
                        return
                    if mode == "smoke-airquality":
                        raw = blank_png()
                        self.send_tile(raw, DYNAMIC_OVERLAY_TTL_SECONDS, {"cache":"BLANK","generation":"legacy","tile_type":"overlay"})
                        return
                    overlay_map = {
                        "overlay-noaa": "noaa",
                        "overlay-rainviewer": "rainviewer",
                        "overlay-imerg": "imerg",
                        "overlay-goes18": "goes18",
                        "overlay-goes19": "goes19",
                    }
                    overlay_source = overlay_map.get(mode)
                    if overlay_source:
                        raw = overlay_tile(overlay_source, z, x, y)
                        self.send_tile(raw, DYNAMIC_OVERLAY_TTL_SECONDS, consume_tile_meta())
                        return
                    mode_map = {
                        "esri-imagery-radar": ("imagery", "noaa"),
                        "esri-street-radar": ("street", "noaa"),
                        "esri-imagery-rainviewer": ("imagery", "rainviewer"),
                        "esri-street-rainviewer": ("street", "rainviewer"),
                        "esri-imagery-imerg": ("imagery", "imerg"),
                        "esri-street-imerg": ("street", "imerg"),
                        "esri-imagery-goes18": ("imagery", "goes18"),
                        "esri-street-goes18": ("street", "goes18"),
                        "esri-imagery-goes19": ("imagery", "goes19"),
                        "esri-street-goes19": ("street", "goes19"),
                    }
                    route = mode_map.get(mode)
                    if not route:
                        self.send_html("<h1>Not found</h1>", 404); return
                    raw = composite_tile(route[0], route[1], z, x, y)
                    self.send_tile(raw, DYNAMIC_OVERLAY_TTL_SECONDS, consume_tile_meta())
                    return
            except Exception as exc:
                self.send_html(f"<h1>Tile error</h1><p>{e(str(exc))}</p>", 500)
                return
            self.send_html("<h1>Not found</h1>", 404)
            return

        if path in ("/basemaps/catalog", "/basemaps/catalog.json"):
            base = self.request_base_url().rstrip("/")
            rows = []
            seen = set()
            # Include the group-hidden composite children, not only the compact
            # setup-card rows. TAK Map consumes these individual XML definitions.
            for bid, item in DEFAULT_BASEMAPS.items():
                bid = str(bid or "").strip()
                if not bid or bid in seen:
                    continue
                seen.add(bid)
                row = {
                    "id": bid,
                    "name": str((item or {}).get("name") or bid),
                    "group": "TAK Gateway Composite" if bid.startswith("tg-") else "TAK Gateway Basemap",
                    "xml_url": base + "/basemaps/xml/" + bid + ".xml",
                }
                source = str((item or {}).get("source") or "")
                kind = str((item or {}).get("kind") or "")
                if source in ("noaa", "rainviewer", "imerg", "goes18", "goes19") and kind in ("imagery", "street"):
                    base_template = (
                        "https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
                        if kind == "imagery" else
                        "https://services.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}"
                    )
                    row["client_composition"] = {
                        "enabled": True,
                        "base_url": base_template,
                        "overlay_url": base + "/tiles/overlay-" + source + "/{z}/{x}/{y}.png",
                        "overlay_opacity": SATELLITE_OPACITY if source.startswith("goes") else RADAR_OPACITY,
                        "overlay_source": source,
                        "base_kind": kind,
                        "tile_size": 256,
                        "max_native_zoom": 22,
                        "freshness_seconds": DYNAMIC_OVERLAY_TTL_SECONDS,
                    }
                rows.append(row)
            # User-added XML basemaps are also discoverable, while duplicate
            # built-ins and setup-only group rows stay out of the public catalog.
            for item in all_basemap_rows():
                if item.get("group"):
                    continue
                bid = str(item.get("id") or "").strip()
                if not bid or bid in seen:
                    continue
                seen.add(bid)
                rows.append({
                    "id": bid,
                    "name": str(item.get("name") or bid),
                    "group": "Custom XML" if bid.startswith("custom-") else "TAK Gateway Basemap",
                    "xml_url": base + "/basemaps/xml/" + bid + ".xml",
                })
            self.send_json({
                "ok": True,
                "version": package_version(),
                "iteration": package_iteration(),
                "basemaps": rows,
                "public_https": True,
                "client_certificate_required": False,
                "performance": {
                    "tak_map_client_composition": True,
                    "direct_base_provider": True,
                    "gateway_transparent_overlays": True,
                    "dynamic_overlay_freshness_seconds": DYNAMIC_OVERLAY_TTL_SECONDS,
                    "base_cache_seconds": ESRI_CACHE_TTL_SECONDS,
                    "http2": True,
                    "download_workers": UPSTREAM_DOWNLOAD_WORKERS,
                    "render_workers": RENDER_WORKERS,
                    "prefetch_workers": PREFETCH_WORKERS,
                    "prefetch_queue_limit": PREFETCH_QUEUE_LIMIT,
                    "backend_request_queue": TakGatewayThreadingHTTPServer.request_queue_size,
                    "single_flight": True,
                    "etag_304": True,
                },
            })
            return

        if path.startswith("/basemaps/xml/"):
            try:
                bid = Path(unquote(path.rsplit("/", 1)[-1])).stem
                # Default filenames may include .xml; custom IDs do not include extension.
                if bid not in DEFAULT_BASEMAPS:
                    bid = unquote(path.rsplit("/", 1)[-1]).replace(".xml", "")
                name, xml = xml_for_id(bid, self.request_base_url())
                self.send_bytes(xml.encode("utf-8"), "application/xml; charset=utf-8", filename=f"{name}.xml")
                return
            except Exception as exc:
                self.send_html(f"<h1>Basemap XML not found</h1><p>{e(str(exc))}</p>", 404)
                return

        if path.startswith("/basemaps/package/"):
            safe = Path(unquote(path.rsplit("/", 1)[-1])).name
            package = PACKAGE_DIR / safe
            if not package.exists():
                self.send_html("<h1>Package not found</h1>", 404)
                return
            self.send_bytes(package.read_bytes(), "application/zip", filename=safe)
            return

        if path not in (
            "/setup/", "/ots-cert", "/replay-status-json",
            "/priority-chain-status-json", "/priority-chain-history-json",
            "/priority-chain-history-download",
        ) and not path.startswith("/docs/"):
            self.send_html("<h1>Not found</h1>", 404)
            return
        qs = parse_qs(parsed.query)
        token = (qs.get("token") or [""])[0]
        if not self.authorized(token):
            if web_auth_complete():
                self.send_redirect("/login")
            else:
                self.send_html("<h1>TAK Gateway Setup</h1><p>Missing or invalid setup token.</p><p>Run <code>sudo tak-gateway setup-web start</code> and use the printed URL.</p>", 403)
            return
        if path == "/replay-status-json":
            self.send_json(replay_status_for_ui())
            return
        if path == "/priority-chain-status-json":
            self.send_json(priority_chain_status())
            return
        if path == "/priority-chain-history-json":
            date_text = (qs.get("date") or [""])[0]
            try:
                text = read_priority_history(date_text)
                self.send_json({"ok": True, "date": date_text, "text": text, "dates": priority_history_dates()})
            except ValueError as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return
        if path == "/priority-chain-history-download":
            date_text = (qs.get("date") or [""])[0]
            try:
                text = read_priority_history(date_text)
                self.send_bytes(
                    text.encode("utf-8"),
                    "text/plain; charset=utf-8",
                    filename=f"priority-chain-resolution-{date_text}.txt",
                )
            except ValueError as exc:
                self.send_html(f"<h1>Invalid history date</h1><p>{e(str(exc))}</p>", 400)
            except Exception as exc:
                self.send_html(f"<h1>History download failed</h1><p>{e(str(exc))}</p>", 500)
            return
        if path.startswith("/docs/"):
            self.send_doc(path.rsplit("/", 1)[-1])
            return
        if path == "/ots-cert":
            host = (qs.get("host") or [""])[0]
            self.send_html(ots_cert_form_html(token, host=host))
            return
        self.send_html(form_html(
            token, base_url=self.request_base_url(),
            credential_csrf_token=self.credential_csrf_token() if web_auth_complete() else "",
        ))

    def do_POST(self):
        parsed = urlparse(self.path)
        if self.reject_nonpublic_direct_http(parsed.path):
            return
        if parsed.path.startswith("/api/source-extensions/v1/"):
            self.handle_source_extension_api_post(parsed)
            return
        if parsed.path.startswith("/api/controller/v1/"):
            self.handle_controller_api_post(parsed)
            return
        parsed = urlparse(self.path)
        if parsed.path not in ("/login", "/setup", "/setup/", "/cert-assistant", "/ots-cert-run", "/ots-test", "/basemaps-add-file", "/basemaps-add-url", "/basemaps-delete", "/basemaps-push", "/replay-start", "/replay-stop", "/replay-pause", "/replay-resume", "/replay-back", "/replay-seek", "/replay-clear", "/replay-delete-period", "/replay-delete-periods", "/replay-rename-period", "/replay-merge-periods", "/replay-rebuild-index", "/setup-ui-state", "/toggle-apply", "/auth-create-client-cert", "/auth-ack-recovery", "/replay-enrollment-configure", "/tak-map-enrollment-configure", "/security-policy-save", "/tak-rig-cert-create", "/security-cert-revoke", "/gateway-backup-create", "/gateway-backup-restore"):
            self.send_html("<h1>Not found</h1>", 404)
            return
        if parsed.path == "/gateway-backup-restore":
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                content_length = 0
            if not (1 <= content_length <= GATEWAY_WEB_RESTORE_MAX_UPLOAD):
                self.send_html("<h1>Archive too large</h1><p>Web restore limit is 64 MB. Use the Gateway backup restore CLI for larger archives.</p>", 413)
                return
        # Reject unauthenticated backup posts before parsing potentially large bodies.
        if parsed.path in ("/gateway-backup-create", "/gateway-backup-restore") and not self.gateway_backup_admin_ok():
            self.send_html("<h1>Forbidden</h1><p>Secure administrator session required.</p>", 403)
            return
        fields, files = parse_post_form(self)
        if parsed.path in ("/gateway-backup-create", "/gateway-backup-restore"):
            self.handle_gateway_backup_post(parsed.path, fields, files)
            return
        if parsed.path == "/login":
            if not web_auth_complete():
                self.send_redirect("/setup/")
                return
            if auth_security_policy()["web_portal"] and not self.secure_client_cert_ok():
                self.send_html("<h1>Client certificate required</h1><p>Install a trusted TAK Gateway Web GUI client certificate, then connect over the secure Web GUI URL.</p>", 403)
                return
            # X-Real-IP is trusted only on the local nginx hop, not on direct HTTP.
            login_ip = (self.headers.get("X-Real-IP", "") if self.trusted_nginx_client()
                        else str(self.client_address[0])) or "unknown"
            if login_attempt_limited(login_ip):
                self.send_html(login_page("Too many login attempts. Try again later."), 429)
                return
            ok, msg = pam_authenticate(fields.get("username", ""), fields.get("password", ""))
            record_login_result(login_ip, ok)
            if not ok:
                self.send_html(login_page(msg), 403)
                return
            sid = secrets.token_urlsafe(32)
            created_epoch = time.time()
            AUTH_SESSIONS[sid] = {
                "user": fields.get("username", "").strip(),
                "credential_csrf": secrets.token_urlsafe(32),
                "created": dt.datetime.now(dt.timezone.utc).isoformat(),
                "created_epoch": created_epoch,
                "expires_epoch": created_epoch + WEB_SESSION_TIMEOUT_SECONDS,
            }
            self.send_response(303)
            self.send_header("Location", "/setup/")
            self.send_header("Set-Cookie", f"takgw_session={sid}; Path=/; Max-Age={WEB_SESSION_TIMEOUT_SECONDS}; HttpOnly; SameSite=Strict; Secure")
            self.end_headers()
            return
        token = fields.get("token", "")
        if not self.authorized(token):
            if web_auth_complete():
                self.send_redirect("/login")
            else:
                self.send_html("<h1>Forbidden</h1><p>Invalid token.</p>", 403)
            return
        if parsed.path in ("/tak-rig-cert-create", "/security-cert-revoke"):
            # These credential-management routes cannot use the pre-setup token
            # bypass. Require a fully configured, authenticated admin session,
            # a genuine HTTPS proxy connection, and a matching form token.
            session_csrf = self.credential_csrf_token() if web_auth_complete() else ""
            submitted_csrf = fields.get("token", "")
            if (not session_csrf or not self.trusted_nginx_client()
                    or not submitted_csrf
                    or not secrets.compare_digest(submitted_csrf, session_csrf)):
                self.send_html(
                    "<h1>Forbidden</h1><p>Administrator session or security form token "
                    "is invalid. Return to /setup/, sign in, and refresh before retrying.</p>", 403,
                )
                return
            if parsed.path == "/security-cert-revoke":
                try:
                    kind = fields.get("cert_kind", "")
                    name = fields.get("cert_name", "")
                    auth_revoke_managed_client_cert(kind, name)
                    write_setup_notice(f"Revoked {kind} certificate: {name}.", "success", "configure-security")
                except Exception as exc:
                    write_setup_notice(f"Certificate not revoked: {exc}", "error", "configure-security")
                self.send_redirect("/setup/")
                return
            try:
                name = fields.get("rig_device_name", "").strip()
                password = fields.get("rig_p12_password", "")
                gateway_url = fields.get("rig_gateway_url", "").strip()
                info = auth_create_tak_rig_client_cert(name, password, gateway_url)
                from tak_gateway_auth import CA_CERT
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                    bundle.write(info["p12"], arcname=Path(info["p12"]).name)
                    bundle.write(CA_CERT, arcname="tak-gateway-ca.crt")
                    bundle.write(info["connection_json"], arcname="connection.json")
                # A newly issued credential is downloaded once. Do not cache it
                # or expose a public GET route to retrieve a private key later.
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="tak-rig-{name}-enrollment.zip"')
                self.send_header("Cache-Control", "no-store")
                self.send_header("Pragma", "no-cache")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(buf.getvalue())))
                self.end_headers()
                self.safe_write(buf.getvalue())
            except Exception as exc:
                write_setup_notice(f"TAK Rig certificate generation failed: {exc}", "error", "configure-security")
                self.send_redirect("/setup/")
            return
        if parsed.path == "/security-policy-save":
            try:
                choices = {}
                for key in auth_security_policy():
                    value = fields.get("cert_" + key, "")
                    if value not in ("required", "optional"):
                        raise ValueError("Choose a certificate requirement for every connection.")
                    choices[key] = value == "required"
                if choices["web_portal"] and not self.secure_client_cert_ok():
                    raise ValueError("To require a browser certificate, first access this portal with an authorized browser certificate.")
                auth_save_security_policy(choices)
                write_setup_notice("Security settings saved. Certificate requirements updated.", "success", "webgui-auth")
            except Exception as exc:
                write_setup_notice(f"Security settings not changed: {exc}", "error", "webgui-auth")
            self.send_redirect("/setup/")
            return
        if parsed.path == "/setup-ui-state":
            try:
                card_id = fields.get("card_id", "").strip()
                raw_state = fields.get("collapsed", fields.get("state", "")).strip().lower()
                collapsed = raw_state in ("1", "true", "yes", "collapsed")
                save_ui_card_state(card_id, collapsed)
                self.send_json({"ok": True, "card_id": card_id, "state": "collapsed" if collapsed else "expanded"})
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 400)
            return

        if parsed.path == "/toggle-apply":
            try:
                ok, msg = auto_apply_config_value(fields.get("name", ""), fields.get("value", ""))
                if not ok:
                    self.send_json({"ok": False, "error": msg}, 400)
                else:
                    self.send_json({"ok": True, "message": msg})
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return

        if parsed.path == "/auth-create-client-cert":
            try:
                name = fields.get("client_cert_name", "admin-laptop").strip() or "admin-laptop"
                password = fields.get("client_cert_p12_password", "")
                info = auth_create_client_cert(name, p12_password=password)
                p12_path = Path(info.get("p12", ""))
                if not p12_path.exists():
                    raise ValueError("Client certificate was created, but the .p12 export was not found.")
                self.send_bytes(p12_path.read_bytes(), "application/x-pkcs12", filename=p12_path.name)
            except Exception as exc:
                write_setup_notice(f"Client certificate creation failed: {exc}", "error", "webgui-auth")
                self.send_redirect("/setup/")
            return
        if parsed.path == "/auth-ack-recovery":
            try:
                auth_acknowledge_recovery()
                try:
                    auth_configure_nginx()
                    msg = "Web GUI auth recovery acknowledged. Secure HTTPS frontend configured. Restart setup-web, then open https://<server-ip>:9443/setup."
                except Exception as cfg_exc:
                    msg = f"Recovery acknowledged, but secure HTTPS frontend is not ready: {cfg_exc}"
                write_setup_notice(msg, "success", "webgui-auth")
                self.send_redirect("/setup/")
            except Exception as exc:
                write_setup_notice(f"Auth recovery acknowledgment failed: {exc}", "error", "webgui-auth")
                self.send_redirect("/setup/")
            return
        if parsed.path in ("/tak-map-enrollment-configure", "/replay-enrollment-configure"):
            try:
                host = fields.get("enroll_host", "").strip()
                user = fields.get("enroll_user", "").strip()
                if not host or not user:
                    raise ValueError("TAK Map host and SSH username are required.")
                label = fields.get("enroll_label", "").strip()
                label_error = tak_map_enrollment_label_error(label)
                if label_error:
                    raise ValueError(label_error)
                auth_method = fields.get("enroll_auth", "password")
                cmd = [sys.executable, "/opt/tak-gateway/app/tak_map_enrollment.py", "--host", host, "--port", fields.get("enroll_port", "22"), "--user", user, "--auth", auth_method, "--sudo-mode", fields.get("enroll_sudo_mode", "passwordless"), "--gateway-url", fields.get("enroll_gateway_url", "").strip(), "--label", label]
                key_choice = fields.get("enroll_key_choice", "").strip()
                key_file = fields.get("enroll_key_file_custom", "").strip() if key_choice == "__custom__" else key_choice
                if auth_method == "key":
                    if not key_file:
                        raise ValueError("Select a detected SSH private key or enter a custom private-key path.")
                    key_path = Path(key_file)
                    if not key_path.is_file() or key_path.is_symlink():
                        raise ValueError("Selected SSH private key does not exist or is not a regular file on TAK Gateway.")
                    if key_path.stat().st_mode & 0o077:
                        raise ValueError("Selected SSH private key permissions are too open. Remove group/world permissions before enrollment.")
                    cmd.extend(["--key-file", str(key_path)])
                env = os.environ.copy()
                env["TAK_MAP_ENROLL_SSH_PASSWORD"] = fields.get("enroll_ssh_password", "")
                env["TAK_MAP_ENROLL_SUDO_PASSWORD"] = fields.get("enroll_sudo_password", "")
                proc = subprocess.run(cmd, text=True, capture_output=True, timeout=180, env=env)
                output = (proc.stdout or proc.stderr or "").strip()
                if proc.returncode != 0:
                    clean_error = output or "TAK Map enrollment failed."
                    try:
                        parsed_error = json.loads(clean_error)
                        if isinstance(parsed_error, dict) and parsed_error.get("error"):
                            clean_error = str(parsed_error.get("error"))
                            try:
                                nested = json.loads(clean_error)
                                if isinstance(nested, dict) and nested.get("error"):
                                    clean_error = str(nested.get("error"))
                            except Exception:
                                pass
                    except Exception:
                        pass
                    raise RuntimeError(clean_error)
                reload_required = False
                try:
                    enrollment_payload = json.loads(output) if output else {}
                    reload_required = bool(enrollment_payload.get("nginx_reload_required")) if isinstance(enrollment_payload, dict) else False
                except Exception:
                    reload_required = False
                gateway_url = fields.get("enroll_gateway_url", "").strip()
                if reload_required:
                    write_setup_notice("TAK Map Enrollment completed. Protected APIs validated; direct HTTPS basemap activation and validation are scheduled after this response.", "success", "replay")
                else:
                    write_setup_notice("TAK Map Enrollment completed. Protected APIs and direct HTTPS basemap access validated.", "success", "replay")
                self.send_redirect("/setup/")
                try:
                    self.wfile.flush()
                except Exception:
                    pass
                if reload_required:
                    schedule_delayed_nginx_reload(2.0, gateway_url)
            except Exception as exc:
                write_setup_notice(f"TAK Map Enrollment failed: {exc}", "error", "replay")
                self.send_redirect("/setup/")
            return
        if parsed.path == "/cert-assistant":
            self.send_html(cert_result_html(token, generate_cert_commands(fields)))
            return
        if parsed.path == "/ots-cert-run":
            success, output = configure_for_ots(fields)
            if success:
                try:
                    core_now = parse_env(CORE_ENV)
                    status = test_ots_connection(core_now)
                    save_ots_status(status)
                except Exception:
                    pass
            msg = "Configure for OTS completed." if success else "Configure for OTS needs manual fallback."
            self.send_html(ots_cert_form_html(token, host=fields.get("OTS_SSH_HOST", ""), message=msg, output=output))
            return
        if parsed.path == "/ots-test":
            core_for_test = core_from_fields(fields)
            status = test_ots_connection(core_for_test)
            save_ots_status(status)
            msg = "TAK Server / OTS connection test complete." if status.get("ok") else "TAK Server / OTS connection test failed."
            write_setup_notice(msg, "success" if status.get("ok") else "error", "ots")
            self.send_redirect("/setup/")
            return

        if parsed.path == "/basemaps-add-file":
            try:
                upload = files.get("custom_basemap_file")
                if not upload or not getattr(upload, "content", b""):
                    raise ValueError("Choose an XML file to add.")
                name = fields.get("custom_basemap_file_name", "").strip() or Path(upload.filename).stem or "Custom Basemap"
                add_custom_xml(name, upload.content.decode("utf-8", errors="replace"), source="file")
                record_basemap_status("ready", f"Basemap XML file added: {name}")
            except Exception as exc:
                record_basemap_status("failed", f"Could not add XML file: {exc}", error=str(exc))
            self.send_redirect("/setup/")
            return

        if parsed.path == "/basemaps-add-url":
            try:
                name = fields.get("custom_basemap_url_name", "").strip() or "Custom URL Basemap"
                url = fields.get("custom_basemap_url", "").strip()
                add_custom_xml_url(name, url)
                record_basemap_status("ready", f"Basemap XML URL added: {name}")
            except Exception as exc:
                record_basemap_status("failed", f"Could not add XML URL: {exc}", error=str(exc))
            self.send_redirect("/setup/")
            return

        if parsed.path == "/basemaps-delete":
            bid = fields.get("delete_basemap_id", "").strip()
            ok = delete_custom_entry(bid)
            msg = "Basemap entry deleted." if ok else "Basemap entry was not found."
            record_basemap_status("ready", msg)
            self.send_redirect("/setup/")
            return

        if parsed.path == "/basemaps-push":
            try:
                selected = [x.strip() for x in fields.get("basemap_select", "").split(",") if x.strip()]
                pkg = build_package(selected, self.headers.get("Host", ""))
                push_package_to_direct_feed(pkg)
                self.send_redirect("/setup/")
            except Exception as exc:
                record_basemap_status("push-failed", "Could not push basemap data package.", error=str(exc))
                self.send_redirect("/setup/")
            return

        if parsed.path == "/replay-rename-period":
            try:
                start = replay_parse_time_input(fields.get("start", "")); end = replay_parse_time_input(fields.get("end", ""))
                if start is None or end is None or end <= start: raise ValueError("Choose a valid replay period.")
                res = (rename_replay_daily_period(start, end, fields.get("name", "")) if fields.get("view") == "daily" else rename_replay_period(start, end, fields.get("name", "")))
                self.send_json(res)
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, status=400)
            return
        if parsed.path == "/replay-delete-periods":
            try:
                raw = json.loads(fields.get("ranges", "[]"))
                if not isinstance(raw, list) or not raw:
                    raise ValueError("Select at least one replay period to delete.")
                ranges = []
                for item in raw:
                    if not isinstance(item, dict):
                        raise ValueError("Invalid Replay delete selection.")
                    start = replay_parse_time_input(str(item.get("start") or ""))
                    end = replay_parse_time_input(str(item.get("end") or ""))
                    if start is None or end is None or end <= start:
                        raise ValueError("Choose valid Replay entries to delete.")
                    ranges.append((start, end))
                res = delete_replay_daily_periods(ranges) if fields.get("view") == "daily" else replay_delete_periods(ranges)
                self.send_json(res)
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, status=400)
            return
        if parsed.path == "/replay-merge-periods":
            try:
                vals = [replay_parse_time_input(fields.get(k, "")) for k in ("first_start","first_end","second_start","second_end")]
                if any(v is None for v in vals): raise ValueError("Choose two valid replay periods.")
                res = merge_replay_periods(vals[0], vals[1], vals[2], vals[3], fields.get("name", ""), 7200)
                self.send_json(res)
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, status=400)
            return
        if parsed.path == "/replay-rebuild-index":
            try:
                res = start_replay_period_index_rebuild(requested_by="web-ui")
                self.send_json(res)
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, status=500)
            return

        if parsed.path in ("/replay-start", "/replay-stop", "/replay-pause", "/replay-resume", "/replay-back", "/replay-seek", "/replay-clear", "/replay-delete-period"):
            try:
                replay_save_env_from_fields(fields)
                if parsed.path == "/replay-stop":
                    res = stop_playback(clear_replay=True)
                    write_replay_ui_notice(f"Replay playback stopped. Replay markers cleared: {res.get('cleared_replay_markers', 0)}.", "success")
                    self.send_redirect("/setup/")
                    return
                if parsed.path == "/replay-pause":
                    res = replay_pause_playback()
                    msg = "Replay playback paused." if res.get("ok") else res.get("message", "Replay playback is not running.")
                    write_replay_ui_notice(msg, "success" if res.get("ok") else "error")
                    self.send_redirect("/setup/")
                    return
                if parsed.path == "/replay-resume":
                    res = replay_resume_playback()
                    msg = "Replay playback resumed." if res.get("ok") else res.get("message", "Replay playback is not running.")
                    write_replay_ui_notice(msg, "success" if res.get("ok") else "error")
                    self.send_redirect("/setup/")
                    return
                if parsed.path == "/replay-back":
                    res = replay_back_playback(30)
                    # The playback state itself carries the transient message so polling
                    # automatically returns to Playing/Paused when repositioning finishes.
                    write_replay_ui_notice("" if res.get("ok") else res.get("message", "Replay playback is not running."), "info" if res.get("ok") else "error")
                    self.send_redirect("/setup/")
                    return
                if parsed.path == "/replay-seek":
                    res = replay_seek_playback(percent=fields.get("TAKGW_REPLAY_SEEK_PERCENT", ""))
                    write_replay_ui_notice("" if res.get("ok") else res.get("message", "Replay playback is not running."), "info" if res.get("ok") else "error")
                    self.send_redirect("/setup/")
                    return
                if parsed.path == "/replay-clear":
                    res = replay_clear_storage()
                    write_replay_ui_notice(f"Replay storage cleared. Chunks removed: {res.get('chunks_removed', 0)}.", "success")
                    self.send_redirect("/setup/")
                    return
                if parsed.path == "/replay-delete-period":
                    start = replay_parse_time_input(fields.get("TAKGW_REPLAY_DELETE_START", ""))
                    end = replay_parse_time_input(fields.get("TAKGW_REPLAY_DELETE_END", ""))
                    if start is None or end is None or end <= start:
                        raise ValueError("Choose a valid replay period to delete.")
                    res = (delete_replay_daily_periods([(start, end)]) if fields.get("TAKGW_REPLAY_DELETE_VIEW") == "daily" else replay_delete_period(start, end))
                    write_replay_ui_notice(f"Replay period deleted. Chunks removed: {res.get('chunks_removed', 0)}.", "success")
                    self.send_redirect("/setup/")
                    return
                rng = fields.get("replay_range", "selected").strip().lower() or "selected"
                if rng == "custom":
                    start = replay_parse_time_input(fields.get("TAKGW_REPLAY_CUSTOM_START", ""))
                    end = replay_parse_time_input(fields.get("TAKGW_REPLAY_CUSTOM_END", ""))
                    if start is None or end is None or end <= start:
                        raise ValueError("Choose a valid custom replay start and end time.")
                else:
                    rng = "selected period"
                    start = replay_parse_time_input(fields.get("TAKGW_REPLAY_SELECTED_START", ""))
                    end = replay_parse_time_input(fields.get("TAKGW_REPLAY_SELECTED_END", ""))
                    if start is None or end is None or end <= start:
                        raise ValueError("Select a valid recorded period row, or use Custom Start/End.")
                speed = replay_speed_value(fields.get("TAKGW_REPLAY_PLAYBACK_SPEED", "2x"))
                res = launch_replay_worker(start, end, speed)
                msg = res.get("message", "Preparing playback...") if res.get("ok") else res.get("message", "Replay playback could not start.")
                write_replay_ui_notice(msg, "success" if res.get("ok") else "error")
                self.send_redirect("/setup/")
            except Exception as exc:
                write_replay_ui_notice(f"Replay action failed: {exc}", "error")
                self.send_redirect("/setup/")
            return

        def val(name, default=""):
            return fields.get(name, default)

        try:
            priority_chain_config_from_fields(fields)
        except Exception as exc:
            write_setup_notice(f"Priority Chain was not saved: {exc}", "error", "priority-chain")
            self.send_redirect("/setup/")
            return

        core_prev = parse_env(CORE_ENV)
        direct_prev = parse_env(DIRECT_ENV)

        # Manual TAK Server/OTS fields and certificate uploads are intentionally
        # hidden from the main setup page. Preserve existing core config during
        # normal setup saves; Configure for OTS is responsible for changing it.
        write_env(CORE_ENV, {
            "GATEWAY_NAME": core_prev.get("GATEWAY_NAME", "TAK Gateway"),
            "STORE_EUD_RUNTIME_HISTORY": core_prev.get("STORE_EUD_RUNTIME_HISTORY", "false"),
            "TAK_CA_CERT": core_prev.get("TAK_CA_CERT", "/etc/tak-gateway/certs/ca.pem"),
            "TAK_CLIENT_CERT": core_prev.get("TAK_CLIENT_CERT", "/etc/tak-gateway/certs/client.pem"),
            "TAK_CLIENT_KEY": core_prev.get("TAK_CLIENT_KEY", "/etc/tak-gateway/certs/client.key"),
            "TAK_SERVER_HOST": core_prev.get("TAK_SERVER_HOST", "192.168.1.100"),
            "TAK_SERVER_PORT": core_prev.get("TAK_SERVER_PORT", "8089"),
            "TAK_SERVER_PROTOCOL": core_prev.get("TAK_SERVER_PROTOCOL", "tls"),
        }, "TAK Gateway core configuration")

        write_env(DIRECT_ENV, {
            "DIRECT_FEED_ALLOW_INBOUND_COT": "false",
            "DIRECT_FEED_EUD_PLI_RELAY_ENABLE": direct_prev.get("DIRECT_FEED_EUD_PLI_RELAY_ENABLE", "true"),
            "DIRECT_FEED_EUD_PLI_FAILOVER_ENABLE": direct_prev.get("DIRECT_FEED_EUD_PLI_FAILOVER_ENABLE", "true"),
            "DIRECT_FEED_EUD_PLI_OTS_EVIDENCE_SECONDS": direct_prev.get("DIRECT_FEED_EUD_PLI_OTS_EVIDENCE_SECONDS", "20"),
            "DIRECT_FEED_EUD_PLI_FAILBACK_GRACE_SECONDS": direct_prev.get("DIRECT_FEED_EUD_PLI_FAILBACK_GRACE_SECONDS", "20"),
            "DIRECT_FEED_PRIORITY_PLI_ENABLE": "true",
            "DIRECT_FEED_BIND": val("DIRECT_FEED_BIND", "0.0.0.0"),
            "DIRECT_FEED_ENABLE": val("DIRECT_FEED_ENABLE", "false"),
            "DIRECT_FEED_PORT": val("DIRECT_FEED_PORT", "4242"),
            "DIRECT_FEED_HEARTBEAT_ENABLE": direct_prev.get("DIRECT_FEED_HEARTBEAT_ENABLE", "true"),
            "DIRECT_FEED_HEARTBEAT_SECONDS": direct_prev.get("DIRECT_FEED_HEARTBEAT_SECONDS", "10"),
            "DIRECT_FEED_SHOW_CONNECTED_CLIENTS": "true",
            "DIRECT_FEED_TLS": val("DIRECT_FEED_TLS", "off"),
        }, "Direct EUD Feed configuration")

        adsb_filter_alt_mode = val("ADSB_FILTER_ALTITUDE_MODE", "all").strip().lower()
        if adsb_filter_alt_mode not in ("all", "above", "below"):
            adsb_filter_alt_mode = "all"
        adsb_filter_alt_unit = val("ADSB_FILTER_ALTITUDE_UNIT", "ft").strip().lower()
        if adsb_filter_alt_unit not in ("ft", "m"):
            adsb_filter_alt_unit = "ft"
        try:
            adsb_filter_alt_value = max(0.0, float(val("ADSB_FILTER_ALTITUDE_VALUE", "10000")))
        except Exception:
            adsb_filter_alt_value = 10000.0 if adsb_filter_alt_unit == "ft" else 3048.0
        adsb_filter_alt_ft = adsb_filter_alt_value if adsb_filter_alt_unit == "ft" else adsb_filter_alt_value / 0.3048

        adsb_range_mode_save = val("ADSB_RANGE_MODE", "manual").strip().lower()
        if adsb_range_mode_save not in ("manual", "default"):
            adsb_range_mode_save = "manual"
        adsb_range_raw = val("ADSB_RANGE_MILES", "10").strip()
        try:
            adsb_range_number = float(adsb_range_raw)
        except Exception as exc:
            raise ValueError("ADS-B Range must be a number from 1 through 288 miles.") from exc
        if not (1.0 <= adsb_range_number <= 288.0):
            raise ValueError("ADS-B Range must be from 1 through 288 miles.")
        adsb_range_saved = (f"{adsb_range_number:.3f}").rstrip("0").rstrip(".")

        write_env(ADSB_ENV, {
            "ADSB_ENABLE": val("ADSB_ENABLE", "false"),
            "ADSB_SOURCE_TYPE": val("ADSB_SOURCE_TYPE", "airplanes_live"),
            "ADSB_SOURCE_NAME": val("ADSB_SOURCE_NAME", "Airplanes.live"),
            "ADSB_SOURCE_HOST": val("ADSB_SOURCE_HOST", "127.0.0.1"),
            "ADSB_SOURCE_PORT": val("ADSB_SOURCE_PORT", "8080"),
            "ADSB_SOURCE_PATH": val("ADSB_SOURCE_PATH", "/data/aircraft.json"),
            "ADSB_SOURCE_URL": val("ADSB_SOURCE_URL", "https://api.airplanes.live/v2/point/{lat}/{lon}/{radius_nm}"),
            "ADSB_SOURCE_PARSER": val("ADSB_SOURCE_PARSER", "airplanes_live"),
            "ADSB_FALLBACK_ENABLE": val("ADSB_FALLBACK_ENABLE", "true"),
            "ADSB_FALLBACK_URL": val("ADSB_FALLBACK_URL", "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius_nm}"),
            "ADSB_PRIMARY_RETRY_SECONDS": val("ADSB_PRIMARY_RETRY_SECONDS", "600"),
            "ADSB_SOURCE_REFRESH_SECONDS": val("ADSB_SOURCE_REFRESH_SECONDS", "10"),
            "ADSB_AIRCRAFT_STALE_SECONDS": val("ADSB_AIRCRAFT_STALE_SECONDS", "70"),
            "ADSB_CENTER_REFRESH_SECONDS": val("ADSB_CENTER_REFRESH_SECONDS", "90"),
            "ADSB_SOURCE_TIMEOUT_SECONDS": val("ADSB_SOURCE_TIMEOUT_SECONDS", "10"),
            "ADSB_SOURCE_HEADER_1_NAME": val("ADSB_SOURCE_HEADER_1_NAME", ""),
            "ADSB_SOURCE_HEADER_1_VALUE": val("ADSB_SOURCE_HEADER_1_VALUE", ""),
            "ADSB_DYNAMIC_URL_ENABLE": val("ADSB_DYNAMIC_URL_ENABLE", "true"),
            "ADSB_CENTER_SOURCE": val("ADSB_CENTER_SOURCE", "eud-priority-chain"),
            "ADSB_RANGE_MILES": adsb_range_saved,
            "ADSB_RANGE_MODE": adsb_range_mode_save,
            # Legacy compatibility key: historical releases named this NM even
            # though the Web GUI and runtime treated the user-facing value as miles.
            "ADSB_RANGE_NM": adsb_range_saved,
            "ADSB_MANUAL_CENTER": val("ADSB_MANUAL_CENTER", ""),
            "ADSB_FAILOVER_TRIGGER_COT_CONNECT_FAIL": "true",
            "ADSB_FAILOVER_TRIGGER_TLS_AUTH_FAIL": "true",
            "ADSB_FAILOVER_TRIGGER_SOCKET_FAIL": "true",
            "ADSB_FAILOVER_TRIGGER_REPEATED_SEND_FAIL": "true",
            "ADSB_FAILOVER_TRIGGER_HEALTH_FAIL": "true",
            "ADSB_CUSTOM_LIST_PATH": "ac",
            "ADSB_CUSTOM_ICAO_FIELD": "hex",
            "ADSB_CUSTOM_CALLSIGN_FIELD": "flight",
            "ADSB_CUSTOM_LAT_FIELD": "lat",
            "ADSB_CUSTOM_LON_FIELD": "lon",
            "ADSB_CUSTOM_ALT_FIELD": "alt_baro",
            "ADSB_CUSTOM_SPEED_FIELD": "gs",
            "ADSB_CUSTOM_TRACK_FIELD": "track",
            "ADSB_CUSTOM_SEEN_FIELD": "seen",
            "ADSB_OUTPUT": val("ADSB_OUTPUT", "direct-feed"),
            "ADSB_PROFILE": val("ADSB_PROFILE", "all"),
            "ADSB_FILTER_ALTITUDE_MODE": adsb_filter_alt_mode,
            "ADSB_FILTER_ALTITUDE_FT": f"{adsb_filter_alt_ft:.2f}",
            "ADSB_FILTER_ALTITUDE_UNIT": adsb_filter_alt_unit,
            "ADSB_FILTER_CIVIL": val("ADSB_FILTER_CIVIL", "true"),
            "ADSB_FILTER_GOVERNMENT": val("ADSB_FILTER_GOVERNMENT", "true"),
            "ADSB_FILTER_MILITARY": val("ADSB_FILTER_MILITARY", "true"),
            "ADSB_FILTER_UNKNOWN": val("ADSB_FILTER_UNKNOWN", "true"),
        }, "ADS-B configuration")
        write_adsb_watchlist(val("ADSB_WATCHLIST_TEXT", ""))

        external_prev = parse_env(EXTERNAL_ENV)
        firms_map_key = val("EXTSRC_NASA_FIRMS_MAP_KEY", "").strip() or external_prev.get("EXTSRC_NASA_FIRMS_MAP_KEY", "")
        ais_api_key = val("EXTSRC_AIS_VESSELS_API_KEY", "").strip() or external_prev.get("EXTSRC_AIS_VESSELS_API_KEY", "")
        ais_openwaters_token = val("EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN", "").strip() or external_prev.get("EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN", "")
        ais_mode = val("EXTSRC_AIS_VESSELS_CONNECTION_MODE", external_prev.get("EXTSRC_AIS_VESSELS_CONNECTION_MODE", "timed")).strip().lower()
        if ais_mode not in ("timed", "continuous"):
            ais_mode = "timed"
        write_ais_watchlist(val("EXTSRC_AIS_VESSELS_WATCHLIST_TEXT", ""))

        nhc_lat_default = external_prev.get("EXTSRC_NHC_TEST_CENTER_LAT", "29.859597")
        nhc_lon_default = external_prev.get("EXTSRC_NHC_TEST_CENTER_LON", "-64.576780")
        nhc_latlon_raw = val("EXTSRC_NHC_TEST_CENTER_LATLON", "").strip()
        if nhc_latlon_raw:
            parts = [part for part in nhc_latlon_raw.replace(",", " ").split() if part]
            if len(parts) >= 2:
                nhc_test_center_lat = parts[0]
                nhc_test_center_lon = parts[1]
            else:
                nhc_test_center_lat = nhc_lat_default
                nhc_test_center_lon = nhc_lon_default
        else:
            nhc_test_center_lat = val("EXTSRC_NHC_TEST_CENTER_LAT", nhc_lat_default)
            nhc_test_center_lon = val("EXTSRC_NHC_TEST_CENTER_LON", nhc_lon_default)

        write_env(EXTERNAL_ENV, {
            "EXTERNAL_SOURCES_ENABLE": val("EXTERNAL_SOURCES_ENABLE", "false"),
            "EXTERNAL_SOURCES_OUTPUT": val("EXTERNAL_SOURCES_OUTPUT", "direct-feed"),
            "EXTERNAL_SOURCES_CENTER_SOURCE": val("EXTERNAL_SOURCES_CENTER_SOURCE", "eud-priority-chain"),
            "EXTERNAL_SOURCES_DEFAULT_RANGE_MILES": val("EXTERNAL_SOURCES_DEFAULT_RANGE_MILES", "100"),
            "EXTERNAL_SOURCES_DEFAULT_UPDATE_DAYS": val("EXTERNAL_SOURCES_DEFAULT_UPDATE_DAYS", "0"),
            "EXTERNAL_SOURCES_DEFAULT_UPDATE_HOURS": val("EXTERNAL_SOURCES_DEFAULT_UPDATE_HOURS", "0"),
            "EXTERNAL_SOURCES_DEFAULT_UPDATE_MINUTES": val("EXTERNAL_SOURCES_DEFAULT_UPDATE_MINUTES", "15"),
            "EXTERNAL_SOURCES_DEFAULT_UPDATE_SECONDS": val("EXTERNAL_SOURCES_DEFAULT_UPDATE_SECONDS", "0"),
            "EXTERNAL_SOURCES_DEFAULT_STALE_DAYS": val("EXTERNAL_SOURCES_DEFAULT_STALE_DAYS", "0"),
            "EXTERNAL_SOURCES_DEFAULT_STALE_HOURS": val("EXTERNAL_SOURCES_DEFAULT_STALE_HOURS", "2"),
            "EXTERNAL_SOURCES_DEFAULT_STALE_MINUTES": val("EXTERNAL_SOURCES_DEFAULT_STALE_MINUTES", "0"),

            "EXTSRC_USGS_EARTHQUAKES_ENABLE": val("EXTSRC_USGS_EARTHQUAKES_ENABLE", "false"),
            "EXTSRC_USGS_EARTHQUAKES_RANGE_MILES": val("EXTSRC_USGS_EARTHQUAKES_RANGE_MILES", "250"),
            "EXTSRC_USGS_EARTHQUAKES_UPDATE_DAYS": val("EXTSRC_USGS_EARTHQUAKES_UPDATE_DAYS", "0"),
            "EXTSRC_USGS_EARTHQUAKES_UPDATE_HOURS": val("EXTSRC_USGS_EARTHQUAKES_UPDATE_HOURS", "0"),
            "EXTSRC_USGS_EARTHQUAKES_UPDATE_MINUTES": val("EXTSRC_USGS_EARTHQUAKES_UPDATE_MINUTES", "5"),
            "EXTSRC_USGS_EARTHQUAKES_UPDATE_SECONDS": val("EXTSRC_USGS_EARTHQUAKES_UPDATE_SECONDS", "0"),
            "EXTSRC_USGS_EARTHQUAKES_STALE_DAYS": val("EXTSRC_USGS_EARTHQUAKES_STALE_DAYS", "1"),
            "EXTSRC_USGS_EARTHQUAKES_STALE_HOURS": val("EXTSRC_USGS_EARTHQUAKES_STALE_HOURS", "0"),
            "EXTSRC_USGS_EARTHQUAKES_STALE_MINUTES": val("EXTSRC_USGS_EARTHQUAKES_STALE_MINUTES", "0"),
            "EXTSRC_USGS_EARTHQUAKES_MIN_MAGNITUDE": val("EXTSRC_USGS_EARTHQUAKES_MIN_MAGNITUDE", "2.5"),
            "EXTSRC_USGS_EARTHQUAKES_TIMEFRAME_HOURS": val("EXTSRC_USGS_EARTHQUAKES_TIMEFRAME_HOURS", "24"),
            "EXTSRC_USGS_EARTHQUAKES_MAX_FEATURES": val("EXTSRC_USGS_EARTHQUAKES_MAX_FEATURES", "100"),

            "EXTSRC_NWS_ALERTS_ENABLE": val("EXTSRC_NWS_ALERTS_ENABLE", "false"),
            "EXTSRC_NWS_ALERTS_RANGE_MILES": val("EXTSRC_NWS_ALERTS_RANGE_MILES", "100"),
            "EXTSRC_NWS_ALERTS_UPDATE_DAYS": val("EXTSRC_NWS_ALERTS_UPDATE_DAYS", "0"),
            "EXTSRC_NWS_ALERTS_UPDATE_HOURS": val("EXTSRC_NWS_ALERTS_UPDATE_HOURS", "0"),
            "EXTSRC_NWS_ALERTS_UPDATE_MINUTES": val("EXTSRC_NWS_ALERTS_UPDATE_MINUTES", "5"),
            "EXTSRC_NWS_ALERTS_UPDATE_SECONDS": val("EXTSRC_NWS_ALERTS_UPDATE_SECONDS", "0"),
            "EXTSRC_NWS_ALERTS_STALE_DAYS": val("EXTSRC_NWS_ALERTS_STALE_DAYS", "0"),
            "EXTSRC_NWS_ALERTS_STALE_HOURS": val("EXTSRC_NWS_ALERTS_STALE_HOURS", "2"),
            "EXTSRC_NWS_ALERTS_STALE_MINUTES": val("EXTSRC_NWS_ALERTS_STALE_MINUTES", "0"),
            "EXTSRC_NWS_ALERTS_MIN_SEVERITY": val("EXTSRC_NWS_ALERTS_MIN_SEVERITY", "Advisory"),
            "EXTSRC_NWS_ALERTS_MAX_FEATURES": val("EXTSRC_NWS_ALERTS_MAX_FEATURES", "100"),
            "EXTSRC_NWS_ALERTS_RASTER_CELL_METERS": normalize_nws_raster_cell_size_gui(val("EXTSRC_NWS_ALERTS_RASTER_CELL_METERS", "300")),
            "EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE": normalize_nws_polygon_extent_mode_gui(val("EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE", "clip-range")),

            "EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE": val("EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE", "false"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES": val("EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES", "200"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_CENTER_LATLON": val("EXTSRC_NIFC_FIRE_PERIMETERS_CENTER_LATLON", ""),
            "EXTSRC_NIFC_FIRE_PERIMETERS_INCLUDE_PRESCRIBED": val("EXTSRC_NIFC_FIRE_PERIMETERS_INCLUDE_PRESCRIBED", "false"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_MAX_POLYGON_VERTICES": val("EXTSRC_NIFC_FIRE_PERIMETERS_MAX_POLYGON_VERTICES", "500"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_UPDATE_DAYS": val("EXTSRC_NIFC_FIRE_PERIMETERS_UPDATE_DAYS", "0"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_UPDATE_HOURS": val("EXTSRC_NIFC_FIRE_PERIMETERS_UPDATE_HOURS", "0"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_UPDATE_MINUTES": val("EXTSRC_NIFC_FIRE_PERIMETERS_UPDATE_MINUTES", "15"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_UPDATE_SECONDS": val("EXTSRC_NIFC_FIRE_PERIMETERS_UPDATE_SECONDS", "0"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_STALE_DAYS": val("EXTSRC_NIFC_FIRE_PERIMETERS_STALE_DAYS", "1"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_STALE_HOURS": val("EXTSRC_NIFC_FIRE_PERIMETERS_STALE_HOURS", "0"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_STALE_MINUTES": val("EXTSRC_NIFC_FIRE_PERIMETERS_STALE_MINUTES", "0"),
            "EXTSRC_NIFC_FIRE_PERIMETERS_MAX_FEATURES": val("EXTSRC_NIFC_FIRE_PERIMETERS_MAX_FEATURES", "100"),

            "EXTSRC_NASA_FIRMS_ENABLE": val("EXTSRC_NASA_FIRMS_ENABLE", "false"),
            "EXTSRC_NASA_FIRMS_RANGE_MILES": val("EXTSRC_NASA_FIRMS_RANGE_MILES", "100"),
            "EXTSRC_NASA_FIRMS_UPDATE_DAYS": val("EXTSRC_NASA_FIRMS_UPDATE_DAYS", "0"),
            "EXTSRC_NASA_FIRMS_UPDATE_HOURS": val("EXTSRC_NASA_FIRMS_UPDATE_HOURS", "0"),
            "EXTSRC_NASA_FIRMS_UPDATE_MINUTES": val("EXTSRC_NASA_FIRMS_UPDATE_MINUTES", "15"),
            "EXTSRC_NASA_FIRMS_UPDATE_SECONDS": val("EXTSRC_NASA_FIRMS_UPDATE_SECONDS", "0"),
            "EXTSRC_NASA_FIRMS_STALE_DAYS": val("EXTSRC_NASA_FIRMS_STALE_DAYS", "1"),
            "EXTSRC_NASA_FIRMS_STALE_HOURS": val("EXTSRC_NASA_FIRMS_STALE_HOURS", "0"),
            "EXTSRC_NASA_FIRMS_STALE_MINUTES": val("EXTSRC_NASA_FIRMS_STALE_MINUTES", "0"),
            "EXTSRC_NASA_FIRMS_LOOKBACK_HOURS": val("EXTSRC_NASA_FIRMS_LOOKBACK_HOURS", "24"),
            "EXTSRC_NASA_FIRMS_SENSOR": val("EXTSRC_NASA_FIRMS_SENSOR", "VIIRS_NOAA20_NRT"),
            "EXTSRC_NASA_FIRMS_CONFIDENCE": val("EXTSRC_NASA_FIRMS_CONFIDENCE", "nominal"),
            "EXTSRC_NASA_FIRMS_MAX_FEATURES": val("EXTSRC_NASA_FIRMS_MAX_FEATURES", "500"),
            "EXTSRC_NASA_FIRMS_MAP_KEY": firms_map_key,

            "EXTSRC_AIS_VESSELS_ENABLE": val("EXTSRC_AIS_VESSELS_ENABLE", "false"),
            "EXTSRC_AIS_VESSELS_API_KEY": ais_api_key,
            "EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN": ais_openwaters_token,
            "EXTSRC_AIS_VESSELS_CONNECTION_MODE": ais_mode,
            "EXTSRC_AIS_VESSELS_RANGE_MILES": val("EXTSRC_AIS_VESSELS_RANGE_MILES", "100"),
            "EXTSRC_AIS_VESSELS_MAX_FEATURES": val("EXTSRC_AIS_VESSELS_MAX_FEATURES", "1000"),
            "EXTSRC_AIS_VESSELS_MIN_SPEED_KN": val("EXTSRC_AIS_VESSELS_MIN_SPEED_KN", "0"),
            "EXTSRC_AIS_VESSELS_FILTER": normalize_ais_filter_storage_gui(val("EXTSRC_AIS_VESSELS_FILTER", external_prev.get("EXTSRC_AIS_VESSELS_FILTER", "all"))),
            "EXTSRC_AIS_VESSELS_COLLECTION_WINDOW_SECONDS": val("EXTSRC_AIS_VESSELS_COLLECTION_WINDOW_SECONDS", "45"),
            "EXTSRC_AIS_VESSELS_UPDATE_DAYS": val("EXTSRC_AIS_VESSELS_UPDATE_DAYS", "0"),
            "EXTSRC_AIS_VESSELS_UPDATE_HOURS": val("EXTSRC_AIS_VESSELS_UPDATE_HOURS", "0"),
            "EXTSRC_AIS_VESSELS_UPDATE_MINUTES": val("EXTSRC_AIS_VESSELS_UPDATE_MINUTES", "5"),
            "EXTSRC_AIS_VESSELS_UPDATE_SECONDS": val("EXTSRC_AIS_VESSELS_UPDATE_SECONDS", "0"),
            "EXTSRC_AIS_VESSELS_STALE_DAYS": val("EXTSRC_AIS_VESSELS_STALE_DAYS", "0"),
            "EXTSRC_AIS_VESSELS_STALE_HOURS": val("EXTSRC_AIS_VESSELS_STALE_HOURS", "0"),
            "EXTSRC_AIS_VESSELS_STALE_MINUTES": val("EXTSRC_AIS_VESSELS_STALE_MINUTES", "10"),

            "EXTSRC_NHC_ENABLE": val("EXTSRC_NHC_ENABLE", "false"),
            "EXTSRC_NHC_RANGE_MILES": val("EXTSRC_NHC_RANGE_MILES", "1500"),
            "EXTSRC_NHC_UPDATE_DAYS": val("EXTSRC_NHC_UPDATE_DAYS", "0"),
            "EXTSRC_NHC_UPDATE_HOURS": val("EXTSRC_NHC_UPDATE_HOURS", "0"),
            "EXTSRC_NHC_UPDATE_MINUTES": val("EXTSRC_NHC_UPDATE_MINUTES", "10"),
            "EXTSRC_NHC_UPDATE_SECONDS": val("EXTSRC_NHC_UPDATE_SECONDS", "0"),
            "EXTSRC_NHC_STALE_DAYS": val("EXTSRC_NHC_STALE_DAYS", "0"),
            "EXTSRC_NHC_STALE_HOURS": val("EXTSRC_NHC_STALE_HOURS", "12"),
            "EXTSRC_NHC_STALE_MINUTES": val("EXTSRC_NHC_STALE_MINUTES", "0"),
            "EXTSRC_NHC_MAX_STORMS": val("EXTSRC_NHC_MAX_STORMS", "10"),
            "EXTSRC_NHC_MAX_FEATURES": val("EXTSRC_NHC_MAX_FEATURES", "500"),
            "EXTSRC_NHC_TEST_MODE": val("EXTSRC_NHC_TEST_MODE", "false"),
            "EXTSRC_NHC_TEST_CENTER_MODE": val("EXTSRC_NHC_TEST_CENTER_MODE", "priority_center"),
            "EXTSRC_NHC_TEST_CENTER_LAT": nhc_test_center_lat,
            "EXTSRC_NHC_TEST_CENTER_LON": nhc_test_center_lon,
            "EXTSRC_NHC_BASIN_ATLANTIC": val("EXTSRC_NHC_BASIN_ATLANTIC", "true"),
            "EXTSRC_NHC_BASIN_EASTERN_PACIFIC": val("EXTSRC_NHC_BASIN_EASTERN_PACIFIC", "true"),
            "EXTSRC_NHC_BASIN_CENTRAL_PACIFIC": val("EXTSRC_NHC_BASIN_CENTRAL_PACIFIC", "true"),
            "EXTSRC_NHC_PRODUCT_CENTER": val("EXTSRC_NHC_PRODUCT_CENTER", "true"),
            "EXTSRC_NHC_PRODUCT_TRACK": val("EXTSRC_NHC_PRODUCT_TRACK", "true"),
            "EXTSRC_NHC_PRODUCT_CONE": val("EXTSRC_NHC_PRODUCT_CONE", "true"),
            "EXTSRC_NHC_PRODUCT_WIND_RADII": val("EXTSRC_NHC_PRODUCT_WIND_RADII", "true"),
        }, "External Sources configuration")


        replay_save_env_from_fields(fields)

        write_env(MESH_ENV, {
            "MESHTASTIC_ENABLE": val("MESHTASTIC_ENABLE", "false"),
            "MESHTASTIC_CONNECTION": val("MESHTASTIC_CONNECTION", "serial"),
            "MESHTASTIC_SERIAL_DEVICE": val("MESHTASTIC_SERIAL_DEVICE", "/dev/ttyUSB0"),
            "MESHTASTIC_TCP_HOST": val("MESHTASTIC_TCP_HOST", "192.168.1.200"),
            "MESHTASTIC_TCP_PORT": val("MESHTASTIC_TCP_PORT", "4403"),
            "MESHCHAT_ENABLE": val("MESHCHAT_ENABLE", "false"),
            "MESHCHAT_CHANNEL_NAME": val("MESHCHAT_CHANNEL_NAME", "MeshChat"),
            "MESHCHAT_CHANNEL_INDEX": val("MESHCHAT_CHANNEL_INDEX", "2"),
            "MESHCHAT_IGNORE_LONGFAST": "true",
            "MESHCHAT_TRUSTED_NODES": val("MESHCHAT_TRUSTED_NODES", ""),
        }, "Meshtastic configuration")
        restart_runtime_services()
        write_setup_notice("Configuration saved. Runtime services restarted.", "success", "configuration")
        self.send_redirect("/setup/")

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - - [%s] %s\n" % (self.client_address[0], self.log_date_time_string(), fmt % args))


def main() -> int:
    # Validate the persistent Replay index at startup. Any repair runs in a
    # background thread so the Web GUI and API bind immediately.
    ensure_replay_period_index(background=True, force_validate=True)
    token = write_new_token()
    complete = web_auth_complete()
    # i131 keeps port 8090 reachable for ATAK basemap/package downloads.
    # Handler-level gating exposes only /tiles/, /basemaps/xml/, and
    # /basemaps/package/ to direct non-loopback clients; the Web GUI and
    # Replay API remain available only through the authenticated nginx frontend.
    bind_host = HOST
    httpd = TakGatewayThreadingHTTPServer((bind_host, PORT), Handler)
    scheme = "http"
    if complete and SETUP_FRONTEND != "nginx":
        cert_info = auth_ensure_server_cert()
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(certfile=cert_info["cert"], keyfile=cert_info["key"])
        ctx.load_verify_locations(cafile=str(AUTH_CA_CERT))
        ctx.verify_mode = ssl.CERT_OPTIONAL
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        scheme = "https"
        print("TAK Gateway secure Web GUI direct mode active: Linux user required; client certificate requirements configurable")
    if complete and SETUP_FRONTEND == "nginx":
        print(f"TAK Gateway basemap asset listener active on http://{bind_host}:{PORT}/; secure Web GUI frontend: https://<server-ip>:{AUTH_SECURE_FRONTEND_PORT}/setup")
    else:
        print(f"TAK Gateway setup web UI listening on {scheme}://{bind_host}:{PORT}/setup?token={token}")
    httpd.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
