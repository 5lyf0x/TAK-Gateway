#!/usr/bin/env python3
"""Portable, authenticated TAK Gateway application configuration backups.

Only Gateway-owned /etc and persistent /var/lib state are copied. Incomplete
runtime caches and long Replay history are excluded unless explicitly selected.
The encrypted archive is not dependent on a TPM or the original machine.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import io
import json
import os
import secrets
import shutil
import stat
import struct
import tarfile
import tempfile
from pathlib import Path
from typing import Callable

MAGIC = b"TAKGW-SAFE-BACKUP-1\n"
SCHEMA = "tak-gateway.backup.v1"
MAX_HEADER = 4096
KDF_ROUNDS = 600_000
CHUNK_SIZE = 1024 * 1024
MAX_MEMBER_FILES = 100_000
DEFAULT_ETC = Path("/etc/tak-gateway")
DEFAULT_STATE = Path("/var/lib/tak-gateway")
DEFAULT_STORE = DEFAULT_STATE / "backups"

# This is an explicit NEGATIVE list: newly added persistent Gateway settings,
# token registries and custom source definitions are included automatically.
EXCLUDED_STATE_DIRS = frozenset({
    "backups", "support-bundles", "tile-cache", "nws-zone-cache", "nhc-tropical",
})
EXCLUDED_STATE_FILES = frozenset({
    "setup-web.token", "external-sources-status.json", "external-sources-snapshot-v1.json",
    "adsb-status.json", "direct-feed-status.json", "meshtastic-status.json",
    "failover-status.json", "status.json", "ots-connection-status.json",
    "eud-positions.json", "replay-ui-notice.json", "setup-web-notice.json",
    "nws-raster-rebuild-request.json", "nifc-last-known-good.json",
    "ais-vessel-cache.json", "ais-vessel-live-state.json", "ais-connection-state.json",
})
EXCLUDED_REPLAY_PREFIXES = (
    "replay", "replay-",  # persistent history is opt-in; replay.env is /etc
)


class BackupError(RuntimeError):
    pass


def require_crypto():
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise BackupError("Missing python3-cryptography (AES-256-GCM required).") from exc
    return Cipher, algorithms, modes


def _skip_state(rel: Path, include_replay: bool) -> bool:
    parts = rel.parts
    if not parts:
        return False
    name = parts[-1]
    if parts[0] in EXCLUDED_STATE_DIRS:
        return True
    if parts[0] in ("replay",) and not include_replay:
        return True
    if name in EXCLUDED_STATE_FILES or name.endswith(".lock") or name.startswith("nws-coverage-last-good"):
        return True
    if not include_replay and len(parts) == 1 and name.startswith(EXCLUDED_REPLAY_PREFIXES):
        return True
    if name.endswith((".tmp", ".partial", ".part")):
        return True
    if "__pycache__" in parts or name.endswith((".pyc", ".pyo")):
        return True
    # Source-extension preview output can be regenerated; definitions, secrets,
    # templates, saved drafts and custom metadata are retained by default.
    if parts[:2] in (("source-extensions", "samples"), ("source-extensions", "dry-runs")):
        return True
    return False


def _configured_replay_directory(etc: Path, state: Path) -> Path:
    cfg = etc / "replay.env"
    if cfg.is_file():
        for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lstrip().startswith("TAKGW_REPLAY_DIR="):
                value = line.split("=", 1)[1].strip().strip('"').strip("'")
                if value.startswith("/"):
                    return Path(value)
    return state / "replay"


def ensure_compatible(manifest: dict, installed_version: str) -> None:
    """Reject newer/other Gateway settings on an incompatible installation."""
    import re
    pattern = r"^v?(\d+)\.(\d+)\.(\d+)-i(\d+)$"
    incoming = re.fullmatch(pattern, str(manifest.get("source_version", "")))
    installed = re.fullmatch(pattern, str(installed_version or ""))
    if not incoming or not installed:
        raise BackupError("Unknown backup or installed Gateway version; verify both versions before restore.")
    if tuple(map(int, incoming.groups()[:3])) != tuple(map(int, installed.groups()[:3])):
        raise BackupError("Backup and installed TAK Gateway versions are incompatible.")
    if int(incoming.group(4)) > int(installed.group(4)):
        raise BackupError("Install the same or a newer TAK Gateway iteration before restoring this backup.")


def collect(etc: Path = DEFAULT_ETC, state: Path = DEFAULT_STATE, include_replay: bool = False):
    replay_directory = _configured_replay_directory(etc, state)
    if include_replay and replay_directory.is_dir() and not replay_directory.is_relative_to(state):
        raise BackupError("Configured Replay recordings are outside managed Gateway state: "
                          + str(replay_directory) + ". Move them into /var/lib/tak-gateway or back them up separately.")
    replay_rel = replay_directory.relative_to(state) if replay_directory.is_relative_to(state) else None
    result = []
    for prefix, root in (("etc/tak-gateway", etc), ("var/lib/tak-gateway", state)):
        if not root.is_dir():
            continue
        for entry in sorted(root.rglob("*")):
            rel = entry.relative_to(root)
            if prefix.startswith("var/"):
                if not include_replay and replay_rel and (rel == replay_rel or replay_rel in rel.parents):
                    continue
                if _skip_state(rel, include_replay):
                    continue
            # Reject linked directories as well as linked files. Silently
            # skipping a linked cert directory would produce an incomplete
            # archive that appears valid until the next server restore.
            if entry.is_symlink():
                raise BackupError(f"External/symlinked dependency must be migrated separately: {entry}")
            if entry.is_dir():
                continue
            if not entry.is_file() or not stat.S_ISREG(entry.lstat().st_mode):
                raise BackupError(f"Unsupported file type: {entry}")
            result.append((prefix + "/" + rel.as_posix(), entry))
    if not any(p.startswith("etc/tak-gateway/") for p, _ in result):
        raise BackupError("No TAK Gateway configuration found under /etc/tak-gateway.")
    # Secrets may sometimes be configured to point outside Gateway-owned
    # directories. Never claim a complete portable backup while silently
    # missing one of those files. An operator should import that key into
    # /etc/tak-gateway/certs before creating the archive.
    import re
    external = set()
    for logical, env_path in result:
        if not logical.startswith("etc/tak-gateway/") or not env_path.name.endswith(".env"):
            continue
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            match = re.match(r"\s*([A-Za-z_][A-Za-z_0-9]*)\s*=\s*(.*)", line)
            if not match:
                continue
            key, value = match.groups()
            if not re.search(r"(?:_KEY|_CERT|_CA|_CERTIFICATE|_P12|_PKCS12|_SECRET_FILE)$", key, re.I):
                continue
            value = value.strip().strip('"').strip("'")
            if not value.startswith("/"):
                continue
            candidate = Path(value)
            if candidate.is_file() and not any(candidate.resolve().is_relative_to(root.resolve()) for root in (etc, state)):
                external.add(str(candidate))
    if external:
        raise BackupError("Gateway credential files outside managed directories cannot be safely migrated automatically: "
                          + ", ".join(sorted(external)) + ". Import them into /etc/tak-gateway/certs first.")
    return result


def _derived_key(passphrase: str, salt: bytes, rounds: int) -> bytes:
    if not isinstance(passphrase, str) or len(passphrase) < 12:
        raise BackupError("Backup password must be at least 12 characters.")
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, rounds, dklen=32)


def _manifest(choices, include_replay: bool, version: str = "unknown") -> dict:
    return {
        "schema": SCHEMA,
        "source_version": version,
        "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "include_replay_history": bool(include_replay),
        "files": [],
        "excluded_regenerable": sorted(EXCLUDED_STATE_DIRS | EXCLUDED_STATE_FILES),
        "scope": "tak-gateway-only",
    }


def _archive_plain(choices, destination: Path, manifest: dict) -> None:
    with tarfile.open(destination, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        for name, path in choices:
            before = path.stat()
            with path.open("rb") as f:
                digest = hashlib.sha256()
                for block in iter(lambda: f.read(CHUNK_SIZE), b""):
                    digest.update(block)
                f.seek(0)
                info = tarfile.TarInfo("payload/" + name)
                info.size = before.st_size
                info.mode = stat.S_IMODE(before.st_mode)
                info.mtime = int(before.st_mtime)
                info.uid = 0  # service-owned settings are restored as root
                info.gid = 0
                tar.addfile(info, f)
            after = path.stat()
            if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                raise BackupError("Configuration changed during backup: " + str(path))
            manifest["files"].append({"path": name, "sha256": digest.hexdigest(), "size": before.st_size, "mode": info.mode})
        payload = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(payload)
        info.mode = 0o600
        tar.addfile(info, io.BytesIO(payload))


def _encrypt(plaintext: Path, target: Path, password: str) -> None:
    Cipher, algorithms, modes = require_crypto()
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    key = _derived_key(password, salt, KDF_ROUNDS)
    header = json.dumps({
        "format": SCHEMA, "cipher": "AES-256-GCM", "kdf": "PBKDF2-HMAC-SHA256",
        "rounds": KDF_ROUNDS, "salt": base64.b64encode(salt).decode(),
        "nonce": base64.b64encode(nonce).decode(),
    }, sort_keys=True, separators=(",", ":")).encode()
    prefix = MAGIC + struct.pack(">I", len(header)) + header
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(prefix)
    fd = os.open(target, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out, plaintext.open("rb") as src:
            out.write(prefix)
            for block in iter(lambda: src.read(CHUNK_SIZE), b""):
                out.write(encryptor.update(block))
            out.write(encryptor.finalize())
            out.write(encryptor.tag)
            out.flush()
            os.fsync(out.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise


def _decrypt(source: Path, out_path: Path, password: str) -> None:
    Cipher, algorithms, modes = require_crypto()
    with source.open("rb") as src:
        magic = src.read(len(MAGIC))
        if magic != MAGIC:
            raise BackupError("Not a TAK Gateway encrypted backup archive.")
        raw_len = src.read(4)
        if len(raw_len) != 4:
            raise BackupError("Truncated backup header.")
        length = struct.unpack(">I", raw_len)[0]
        if not (1 <= length <= MAX_HEADER):
            raise BackupError("Invalid backup header size.")
        hbytes = src.read(length)
        if len(hbytes) != length:
            raise BackupError("Truncated backup header.")
        header = json.loads(hbytes)
        if header.get("format") != SCHEMA or header.get("cipher") != "AES-256-GCM" or header.get("kdf") != "PBKDF2-HMAC-SHA256":
            raise BackupError("Unsupported backup encryption format.")
        rounds = header.get("rounds")
        if not isinstance(rounds, int) or not (100_000 <= rounds <= 2_000_000):
            raise BackupError("Invalid backup KDF parameters.")
        salt = base64.b64decode(header["salt"], validate=True)
        nonce = base64.b64decode(header["nonce"], validate=True)
        if len(salt) != 16 or len(nonce) != 12:
            raise BackupError("Invalid backup encryption parameters.")
        start = src.tell()
        size = source.stat().st_size
        remaining = size - start - 16
        if remaining <= 0:
            raise BackupError("Truncated backup payload.")
        src.seek(size - 16)
        tag = src.read(16)
        src.seek(start)
        key = _derived_key(password, salt, rounds)
        decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        decryptor.authenticate_additional_data(magic + raw_len + hbytes)
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as out:
                while remaining:
                    block = src.read(min(CHUNK_SIZE, remaining))
                    if not block:
                        raise BackupError("Truncated backup payload.")
                    out.write(decryptor.update(block))
                    remaining -= len(block)
                try:
                    out.write(decryptor.finalize())
                except Exception as exc:
                    raise BackupError("Backup password incorrect or archive modified.") from exc
                out.flush()
                os.fsync(out.fileno())
        except Exception:
            out_path.unlink(missing_ok=True)
            raise


def _read_manifest(plain: Path) -> dict:
    with tarfile.open(plain, "r:gz") as tar:
        members = tar.getmembers()
        if not (2 <= len(members) <= MAX_MEMBER_FILES + 1):
            raise BackupError("Unexpected archive member count.")
        if sum(m.name == "manifest.json" for m in members) != 1:
            raise BackupError("Missing or duplicate manifest.")
        f = tar.extractfile("manifest.json")
        if f is None:
            raise BackupError("Unreadable manifest.")
        manifest = json.loads(f.read(20 * 1024 * 1024))
        if manifest.get("schema") != SCHEMA or manifest.get("scope") != "tak-gateway-only":
            raise BackupError("Incompatible backup manifest.")
        expected = manifest.get("files")
        if not isinstance(expected, list) or len(expected) != len(members) - 1:
            raise BackupError("Archive manifest/file count mismatch.")
        entries = {}
        for record in expected:
            name = record.get("path", "")
            if not isinstance(name, str) or not name or name.startswith("/") or ".." in Path(name).parts:
                raise BackupError("Invalid archive file path.")
            if not (name.startswith("etc/tak-gateway/") or name.startswith("var/lib/tak-gateway/")):
                raise BackupError("Unexpected archive file outside Gateway directories.")
            if name in entries:
                raise BackupError("Duplicate archive file.")
            entries[name] = record
        inflated_bytes = sum(m.size for m in members)
        if inflated_bytes > 500 * 1024 * 1024 * 1024:
            raise BackupError("Backup exceeds the supported 500 GiB uncompressed size limit.")
        seen_archive_paths = set()
        for member in members:
            if member.name == "manifest.json":
                continue
            if not member.isfile() or not member.name.startswith("payload/"):
                raise BackupError("Unsupported archive entry type.")
            name = member.name[len("payload/"):]
            if name in seen_archive_paths:
                raise BackupError("Duplicate archive entry: " + name)
            seen_archive_paths.add(name)
            record = entries.get(name)
            if record is None or member.size != record.get("size"):
                raise BackupError("Archive member does not match manifest: " + name)
            file = tar.extractfile(member)
            if file is None:
                raise BackupError("Unreadable backup member: " + name)
            digest = hashlib.sha256()
            for chunk in iter(lambda: file.read(CHUNK_SIZE), b""):
                digest.update(chunk)
            if not hmac.compare_digest(digest.hexdigest(), str(record.get("sha256", ""))):
                raise BackupError("Backup checksum mismatch: " + name)
        if seen_archive_paths != set(entries):
            raise BackupError("Missing files declared in backup manifest.")
        return manifest


def _with_decrypted(path: Path, password: str, callback: Callable[[Path, dict], object]):
    with tempfile.TemporaryDirectory(prefix="tak-gateway-verify-") as tmp:
        os.chmod(tmp, 0o700)
        plain = Path(tmp) / "payload.tar.gz"
        _decrypt(path, plain, password)
        manifest = _read_manifest(plain)
        return callback(plain, manifest)


def create(password: str, *, output: Path | None = None, etc: Path = DEFAULT_ETC, state: Path = DEFAULT_STATE,
           include_replay: bool = False, version: str = "unknown") -> tuple[Path, dict]:
    choices = collect(etc, state, include_replay)
    target_dir = output.parent if output else state / "backups"
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target_dir.is_symlink():
        raise BackupError("Backup destination must not be a symbolic link.")
    # Peak creation may temporarily hold the plaintext compressed TAR plus
    # encrypted output. Fail early rather than filling the Gateway filesystem.
    estimated_plain = sum(path.stat().st_size for _, path in choices)
    disk_free = shutil.disk_usage(target_dir).free
    safety = 128 * 1024 * 1024
    if disk_free < estimated_plain * 2 + safety:
        raise BackupError("Insufficient free storage for an encrypted backup: "
                          f"{disk_free // (1024*1024)} MiB available, "
                          f"at least {(estimated_plain*2+safety) // (1024*1024)} MiB estimated required.")
    if output is None:
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        output = target_dir / f"tak-gateway-{stamp}-{secrets.token_hex(3)}.takgwb"
    elif output.suffix != ".takgwb":
        raise BackupError("Backup filename must end in .takgwb.")
    with tempfile.TemporaryDirectory(prefix=".takgw-tmp-", dir=target_dir) as tmp:
        os.chmod(tmp, 0o700)
        plain = Path(tmp) / "payload.tar.gz"
        manifest = _manifest(choices, include_replay, version)
        _archive_plain(choices, plain, manifest)
        _encrypt(plain, output, password)
    try:
        verified = verify(output, password)
        if verified != manifest:
            raise BackupError("Backup round-trip verification failed.")
    except Exception:
        output.unlink(missing_ok=True)
        raise
    return output, manifest


def verify(path: Path, password: str) -> dict:
    return _with_decrypted(path, password, lambda _plain, manifest: manifest)


def _ensure_private_parents(destination: Path, root: Path) -> None:
    if not root.exists():
        root.mkdir(mode=0o700, parents=True)
    cursor = root
    for piece in destination.parent.relative_to(root).parts:
        cursor = cursor / piece
        if cursor.is_symlink():
            raise BackupError("Refusing to restore through a symbolic link: " + str(cursor))
        if not cursor.exists():
            cursor.mkdir(mode=0o700)
            os.chmod(cursor, 0o700)


def restore_files(path: Path, password: str, *, etc: Path = DEFAULT_ETC, state: Path = DEFAULT_STATE,
                  apply: bool = False) -> dict:
    """Validated restore; caller must stop Gateway services before apply.

    The current config is snapshotted before applying. On an unexpected copy
    failure we roll overwritten files back, leaving the encrypted archive safe.
    """
    def work(plain: Path, manifest: dict):
        if not apply:
            return manifest
        if not etc.parent.is_dir() or not state.parent.is_dir():
            raise BackupError("Install TAK Gateway before restoring its backup.")
        # Never restore to a symlinked application root.
        for root in (etc, state):
            if root.is_symlink():
                raise BackupError("Refusing to restore through a symbolic link: " + str(root))
        restore_id = secrets.token_hex(6)
        rollback = state / "backups" / ("pre-restore-" + restore_id)
        rollback.mkdir(parents=True, mode=0o700, exist_ok=False)
        os.chmod(rollback, 0o700)
        changed = []
        try:
            with tarfile.open(plain, "r:gz") as tar:
                for record in manifest["files"]:
                    name = record["path"]
                    parts = Path(name).parts
                    dest = etc.joinpath(*parts[2:]) if parts[:2] == ("etc", "tak-gateway") else state.joinpath(*parts[3:])
                    root = etc if parts[0] == "etc" else state
                    # Reject preexisting symlinks at every intermediate path.
                    cursor = root
                    for part in dest.relative_to(root).parts:
                        cursor = cursor / part
                        if cursor.is_symlink():
                            raise BackupError("Refusing to overwrite symlink: " + str(cursor))
                    data = tar.extractfile("payload/" + name)
                    if data is None:
                        raise BackupError("Archive file disappeared: " + name)
                    existed = dest.exists()
                    snapshot = rollback / name
                    if existed:
                        snapshot.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(dest, snapshot)
                    changed.append((dest, snapshot if existed else None))
                    _ensure_private_parents(dest, root)
                    fd, tmpname = tempfile.mkstemp(prefix=".restore-", dir=dest.parent)
                    try:
                        with os.fdopen(fd, "wb") as out:
                            shutil.copyfileobj(data, out, CHUNK_SIZE)
                            out.flush()
                            os.fsync(out.fileno())
                        os.chmod(tmpname, int(record["mode"]) & 0o777)
                        os.replace(tmpname, dest)
                    finally:
                        Path(tmpname).unlink(missing_ok=True)
            return dict(manifest, rollback_snapshot=str(rollback), restored_files=len(changed))
        except Exception:
            for dest, snapshot in reversed(changed):
                if snapshot and snapshot.exists():
                    shutil.copy2(snapshot, dest)
                else:
                    dest.unlink(missing_ok=True)
            raise
    return _with_decrypted(path, password, work)
