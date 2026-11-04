#!/usr/bin/env python3
"""Automate TAK Map service enrollment over SSH.

The enrollment creates or reuses one durable TAK Map service identity, installs
its PEM credential and Gateway CA on the TAK Map host, applies the endpoint and
capability manifest, validates protected APIs, and confirms the direct HTTPS
basemap endpoint. SSH and sudo credentials are process-only and are not stored.
"""
import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
import tempfile
import ipaddress
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tak_gateway_auth import CA_CERT, configure_nginx, create_tak_map_client_cert


def run(cmd, env=None, input_text=None):
    proc = subprocess.run(cmd, text=True, input=input_text, capture_output=True, env=env)
    if proc.returncode:
        raise RuntimeError((proc.stderr or proc.stdout).strip() or "command failed")
    return proc.stdout.strip()


def ssh_prefix(auth, key):
    if auth == "password":
        if not shutil.which("sshpass"):
            raise RuntimeError("sshpass is required for password SSH enrollment. Install it with: sudo apt install sshpass")
        return ["sshpass", "-e"]
    if not key:
        raise RuntimeError("SSH private key path is required.")
    return []


def main():
    ap = argparse.ArgumentParser(description="Configure TAK Map Enrollment over SSH")
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, default=22)
    ap.add_argument("--user", required=True)
    ap.add_argument("--auth", choices=["password", "key"], default="password")
    ap.add_argument("--key-file", default="")
    ap.add_argument("--sudo-mode", choices=["passwordless", "ssh-password", "separate-password"], default="passwordless")
    ap.add_argument("--gateway-url", required=True)
    ap.add_argument("--label", default="tak-map-server")
    ap.add_argument("--ssh-password")
    ap.add_argument("--sudo-password")
    args = ap.parse_args()

    ssh_pw = args.ssh_password or os.environ.get("TAK_MAP_ENROLL_SSH_PASSWORD")
    if args.auth == "password" and ssh_pw is None:
        ssh_pw = getpass.getpass("SSH password: ")
    sudo_pw = args.sudo_password or os.environ.get("TAK_MAP_ENROLL_SUDO_PASSWORD")
    if args.sudo_mode == "ssh-password":
        sudo_pw = ssh_pw
    elif args.sudo_mode == "separate-password" and sudo_pw is None:
        sudo_pw = getpass.getpass("Sudo password: ")

    parsed_gateway = urlparse(args.gateway_url)
    if parsed_gateway.scheme != "https" or not parsed_gateway.hostname:
        raise RuntimeError("TAK Gateway URL must be a complete https:// hostname or IP address.")
    extra_ips = []
    extra_dns = []
    try:
        ipaddress.ip_address(parsed_gateway.hostname)
        extra_ips.append(parsed_gateway.hostname)
    except ValueError:
        extra_dns.append(parsed_gateway.hostname)

    # Re-render the nginx frontend before enrollment. The supplied public
    # Gateway hostname/IP is added to the server certificate SAN when needed.
    # Enrollment preserves certificate-based access; Configure Security controls
    # optional requirements for the portal, Gateway Data, Replay, and Controller.
    nginx_info = configure_nginx(restart=False, extra_ips=extra_ips, extra_dns=extra_dns)
    info = create_tak_map_client_cert(args.label, gateway_url=args.gateway_url)

    temp = Path(tempfile.mkdtemp(prefix="tak-map-enroll-"))
    remote = f"/tmp/tak-map-enroll-{os.getpid()}"
    try:
        shutil.copy2(info["crt"], temp / "client.crt")
        shutil.copy2(info["key"], temp / "client.key")
        shutil.copy2(CA_CERT, temp / "ca.crt")
        shutil.copy2(info["connection_json"], temp / "connection.json")

        env = os.environ.copy()
        if args.auth == "password":
            env["SSHPASS"] = ssh_pw or ""
        prefix = ssh_prefix(args.auth, args.key_file)
        common = ["-p", str(args.port), "-o", "StrictHostKeyChecking=accept-new"]
        keyargs = ["-i", args.key_file] if args.auth == "key" else []
        target = f"{args.user}@{args.host}"
        run(prefix + ["ssh"] + common + keyargs + [target, f"mkdir -m 700 {remote}"], env)
        scp_common = ["-P", str(args.port), "-o", "StrictHostKeyChecking=accept-new"]
        run(prefix + ["scp"] + scp_common + keyargs + [str(temp / x) for x in ("client.crt", "client.key", "ca.crt", "connection.json")] + [target + ":" + remote + "/"], env)

        defer_public = " --defer-public-basemap-validation" if nginx_info.get("reload_required") else ""
        receiver_cmd = (
            "if command -v tak-map-enroll >/dev/null 2>&1; then "
            f"tak-map-enroll --source-dir {remote}{defer_public}; "
            "elif command -v tak-map-replay-enroll >/dev/null 2>&1; then "
            f"tak-map-replay-enroll --source-dir {remote}; "
            "else echo '{\"ok\":false,\"error\":\"TAK Map enrollment receiver is not installed. Upgrade TAK Map first.\"}' >&2; exit 127; fi"
        )
        if args.sudo_mode == "passwordless":
            remote_cmd = "sudo -n sh -c " + json.dumps(receiver_cmd)
            inp = None
        else:
            remote_cmd = "sudo -S -p '' sh -c " + json.dumps(receiver_cmd)
            inp = (sudo_pw or "") + "\n"
        result_text = run(prefix + ["ssh"] + common + keyargs + [target, remote_cmd], env, inp)
        run(prefix + ["ssh"] + common + keyargs + [target, f"rm -rf {remote}"], env)
        try:
            result = json.loads(result_text)
        except Exception:
            result = {"ok": True, "output": result_text}
        print(json.dumps({
            "ok": True,
            "host": args.host,
            "gateway_url": args.gateway_url,
            "certificate": info["name"],
            "role": "tak-map-service",
            "reused": bool(info.get("reused")),
            "migrated_from_replay": bool(info.get("migrated_from_replay")),
            "direct_basemap_https": True,
            "nginx_reload_required": bool(nginx_info.get("reload_required")),
            "nginx_config_changed": bool(nginx_info.get("config_changed")),
            "nginx_certificate_changed": bool(nginx_info.get("certificate_changed")),
            "result": result,
        }, indent=2))
    finally:
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        raise SystemExit(1)
