"""Portable encrypted backup regression tests: real encryption, integrity and restore."""
import io
import json
import os
import tarfile
from pathlib import Path

import pytest

from tak_gateway_backup import BackupError, create, restore_files, verify

PASSWORD = "long-and-unique-passphrase-for-tests"


def fixture(tmp_path):
    etc = tmp_path / "etc" / "tak-gateway"
    state = tmp_path / "var" / "lib" / "tak-gateway"
    etc.mkdir(parents=True)
    state.mkdir(parents=True)
    (etc / "external-sources.env").write_text('AIS_API_KEY="secret-ais-api-token"\n')
    (etc / "webgui-auth" / "ca").mkdir(parents=True)
    (etc / "webgui-auth" / "ca" / "webgui-client-ca.key").write_text("PRIVATE-CA-KEY")
    (etc / "source-extensions" / "secrets").mkdir(parents=True)
    (etc / "source-extensions" / "secrets" / "my-source").write_text("confidential")
    (state / "webgui-auth-state.json").write_text('{"revoked":["old-device"]}')
    (state / "source-extensions" / "drafts").mkdir(parents=True)
    (state / "source-extensions" / "drafts" / "custom.json").write_text('{"my_definition":true}')
    (state / "replay").mkdir()
    (state / "replay" / "2026-11-09.jsonl.gz").write_bytes(b"fake replay bytes")
    (state / "tile-cache").mkdir()
    (state / "tile-cache" / "nws-tiles.png").write_bytes(b"LOTS OF GENERATED DATA")
    (state / "nws-coverage-last-good.json").write_text("generated alert geometry")
    return etc, state


def test_default_backup_complete_settings_and_excludes_regenerable(tmp_path):
    etc, state = fixture(tmp_path)
    archive, manifest = create(PASSWORD, etc=etc, state=state, version="1.1.0-i215")
    assert archive.read_bytes().startswith(b"TAKGW-SAFE-BACKUP-1\n")
    raw = archive.read_bytes()
    assert b"secret-ais-api-token" not in raw
    assert b"PRIVATE-CA-KEY" not in raw
    validated = verify(archive, PASSWORD)
    assert validated == manifest
    paths = {m["path"] for m in validated["files"]}
    assert "etc/tak-gateway/external-sources.env" in paths
    assert "etc/tak-gateway/webgui-auth/ca/webgui-client-ca.key" in paths
    assert "etc/tak-gateway/source-extensions/secrets/my-source" in paths
    assert "var/lib/tak-gateway/webgui-auth-state.json" in paths
    assert "var/lib/tak-gateway/source-extensions/drafts/custom.json" in paths
    assert not any("nws-coverage" in path or "tile-cache" in path or "/replay/" in path for path in paths)
    assert all(not x.name.startswith(".takgw-tmp-") for x in state.joinpath("backups").iterdir())


def test_selective_replay_history(tmp_path):
    etc, state = fixture(tmp_path)
    archive, _ = create(PASSWORD, etc=etc, state=state, include_replay=True)
    paths = {m["path"] for m in verify(archive, PASSWORD)["files"]}
    assert "var/lib/tak-gateway/replay/2026-11-09.jsonl.gz" in paths
    assert not any("nws-coverage" in p for p in paths)


def test_restore_preserves_identity_and_private_keys(tmp_path):
    etc, state = fixture(tmp_path)
    archive, _ = create(PASSWORD, etc=etc, state=state)
    dest_etc = tmp_path / "dest" / "etc" / "tak-gateway"
    dest_state = tmp_path / "dest" / "var" / "lib" / "tak-gateway"
    dest_etc.parent.mkdir(parents=True)
    dest_state.parent.mkdir(parents=True)
    dest_etc.mkdir()
    dest_state.mkdir()
    (dest_etc / "external-sources.env").write_text("WRONG-CREDENTIAL")
    result = restore_files(archive, PASSWORD, etc=dest_etc, state=dest_state, apply=True)
    assert result["restored_files"] > 4
    assert "secret-ais-api-token" in (dest_etc / "external-sources.env").read_text()
    assert (dest_etc / "webgui-auth" / "ca" / "webgui-client-ca.key").read_text() == "PRIVATE-CA-KEY"
    assert "old-device" in (dest_state / "webgui-auth-state.json").read_text()
    assert (dest_state / "source-extensions" / "drafts" / "custom.json").exists()
    assert not (dest_state / "tile-cache").exists()
    assert not (dest_state / "replay").exists()
    assert Path(result["rollback_snapshot"]).joinpath("etc/tak-gateway/external-sources.env").read_text() == "WRONG-CREDENTIAL"


def test_wrong_password_and_tamper(tmp_path):
    etc, state = fixture(tmp_path)
    archive, _ = create(PASSWORD, etc=etc, state=state)
    with pytest.raises(BackupError):
        verify(archive, "wrong-long-password")
    raw = bytearray(archive.read_bytes())
    raw[len(raw) // 2] ^= 0x10
    corrupted = archive.parent / "corrupted.takgwb"
    corrupted.write_bytes(raw)
    with pytest.raises(BackupError):
        verify(corrupted, PASSWORD)


def test_rejects_symlinked_gateway_private_key(tmp_path):
    etc, state = fixture(tmp_path)
    outside = tmp_path / "outside.key"
    outside.write_text("other-secret")
    (etc / "certs").mkdir()
    (etc / "certs" / "client.key").symlink_to(outside)
    with pytest.raises(BackupError, match="symlinked"):
        create(PASSWORD, etc=etc, state=state)


def test_rejects_symlinked_gateway_directory(tmp_path):
    etc, state = fixture(tmp_path)
    outside = tmp_path / "external-certificates"
    outside.mkdir()
    (outside / "ca.key").write_text("MUST-NOT-OMIT")
    (etc / "certs").symlink_to(outside, target_is_directory=True)
    with pytest.raises(BackupError, match="symlinked"):
        create(PASSWORD, etc=etc, state=state)


def test_manifest_preview_does_not_restore(tmp_path):
    etc, state = fixture(tmp_path)
    archive, manifest = create(PASSWORD, etc=etc, state=state)
    (etc / "external-sources.env").write_text("CHANGED")
    assert restore_files(archive, PASSWORD, etc=etc, state=state, apply=False) == manifest
    assert (etc / "external-sources.env").read_text() == "CHANGED"


def test_external_certificate_dependency_is_not_silently_omitted(tmp_path):
    etc, state = fixture(tmp_path)
    external = tmp_path / "outside-certificate.key"
    external.write_text("EXTERNAL-PRIVATE-CERT-KEY")
    with (etc / "tak-gateway.env").open("w") as output:
        output.write(f'TAK_CLIENT_KEY="{external}"\n')
    with pytest.raises(BackupError, match="outside managed directories"):
        create(PASSWORD, etc=etc, state=state)


def test_archive_restore_refuses_directory_symlink(tmp_path):
    etc, state = fixture(tmp_path)
    archive, _ = create(PASSWORD, etc=etc, state=state)
    destination_etc = tmp_path / "dest" / "etc" / "tak-gateway"
    destination_state = tmp_path / "dest" / "var" / "lib" / "tak-gateway"
    destination_etc.parent.mkdir(parents=True)
    destination_state.parent.mkdir(parents=True)
    destination_etc.mkdir()
    destination_state.mkdir()
    redirected = tmp_path / "external-dir"
    redirected.mkdir()
    (destination_etc / "webgui-auth").symlink_to(redirected, target_is_directory=True)
    with pytest.raises(BackupError, match="symlink"):
        restore_files(archive, PASSWORD, etc=destination_etc, state=destination_state, apply=True)
    assert list(redirected.iterdir()) == []


def test_restore_privacy_of_new_directories(tmp_path):
    etc, state = fixture(tmp_path)
    archive, _ = create(PASSWORD, etc=etc, state=state)
    dest_etc = tmp_path / "dest" / "etc" / "tak-gateway"
    dest_state = tmp_path / "dest" / "var" / "lib" / "tak-gateway"
    dest_etc.parent.mkdir(parents=True)
    dest_state.parent.mkdir(parents=True)
    dest_etc.mkdir()
    dest_state.mkdir()
    restore_files(archive, PASSWORD, etc=dest_etc, state=dest_state, apply=True)
    assert (dest_etc / "webgui-auth" / "ca").stat().st_mode & 0o777 == 0o700
    assert (dest_etc / "source-extensions" / "secrets").stat().st_mode & 0o777 == 0o700


def test_version_compatibility_rejects_newer_iteration():
    from tak_gateway_backup import ensure_compatible
    manifest = {"source_version": "v1.1.0-i214"}
    assert ensure_compatible(manifest, "v1.1.0-i215") is None
    with pytest.raises(BackupError, match="same or a newer"):
        ensure_compatible(manifest, "v1.1.0-i213")
    with pytest.raises(BackupError, match="incompatible"):
        ensure_compatible(manifest, "v1.2.0-i215")


def test_external_replay_directory_requires_separate_migration_if_requested(tmp_path):
    etc, state = fixture(tmp_path)
    external = tmp_path / "external-replay"
    external.mkdir()
    (external / "history.jsonl.gz").write_bytes(b"HISTORY")
    (etc / "replay.env").write_text(f'TAKGW_REPLAY_DIR="{external}"\n')
    # Settings-only backups should not fail because the operator excluded history.
    create(PASSWORD, etc=etc, state=state)
    with pytest.raises(BackupError, match="outside managed Gateway state"):
        create(PASSWORD, etc=etc, state=state, include_replay=True)
