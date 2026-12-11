# TAK Gateway — encrypted Backup & Restore

Included in **TAK Gateway v1.1.0-i215**. TAK Gateway remains **independent**: TAK Map, NDM and their databases are not touched.

## Goal

Migrate all Gateway-owned settings and saved credentials onto a clean Gateway installation without entering individual source tokens, API keys, certificate passwords or source settings again. **The administrator must retain the backup encryption password** and install a compatible Gateway release before restoring. Linux/PAM users, operating-system groups, packages, and network interfaces are properties of the destination OS, not Gateway backups.

## Contents

**Included automatically:**

- Entire `/etc/tak-gateway` tree: core, Direct Feed, ADS-B/AIS, NWS/NIFC/NHC/FIRMS/external-source and Replay *settings*, certificate profiles, CA/private keys, source-extension definitions, per-extension secret vault, and issued `.p12` exports.
- Persistent Gateway-owned `/var/lib/tak-gateway` state: security policy, issued/revoked certificate registry, custom basemap definitions/packages, saved source mappings, source-extension settings/secrets/drafts, UI configuration, retained identity and other non-cache metadata.
- New Gateway configuration files in these directories by default (negative-list cache exclusion avoids hardcoded settings allowlists).
- Replay recording archive and historical index **only when explicitly selected**. The application pauses its Gateway workers for consistency when this option is selected.

**Excluded:** NWS zone geometry/coverage caches, generated tiles, current provider snapshots/status, ephemeral locks, short-lived UI tokens, transient download/preview files, support bundles, prior backups, and ordinary live Replay history unless selected. These can be regenerated, are not settings, or would cause unbounded backup recursion.

**Outside scope:** files of other applications, Linux login/PAM credentials, OS user/group database, Gateway program binaries/venv, automatically generated nginx site configuration and system-wide services, and user-owned SSH private keys outside Gateway-managed paths. Restore works on a *compatible, already installed* TAK Gateway deployment.

**Fail-safe for external private files:** if a Gateway `.env` refers to a private-key or certificate file outside `/etc/tak-gateway` or `/var/lib/tak-gateway`, export refuses to report a complete backup. Import that dependency into `/etc/tak-gateway/certs` and update the reference first. If Replay is configured outside `/var/lib/tak-gateway`, include-history backup refuses until the recording location is moved or separately migrated.

## Backup format and security

- `.takgwb` is a private, portable **AES-256-GCM** encrypted stream containing a gzipped TAR of configured files plus `manifest.json`.
- **PBKDF2-HMAC-SHA256** (600,000 iterations, random salt), unique 96-bit AES-GCM nonce, authenticated header and authentication tag. **No unencrypted backup export** is offered.
- The encrypted archive includes exact source version, timestamps, inclusion flags and per-file SHA-256 digests. Backup creation decrypts and verifies the finished archive before reporting success.
- Temporary plaintext archives are confined to root-owned, mode `0700` temporary directories and removed on completion or error. Saved encrypted archives are `0600`; passwords are not stored in configuration or command arguments.
- Web controls require an authenticated Linux/PAM administrator on the trusted nginx HTTPS portal plus a per-session CSRF token. Neither the temporary setup PIN nor HTTP port 8090 can initiate backups or restores.
- Restore rejects path traversal, symlink overwrite, malformed archives, inconsistent checksums, unsupported Gateway versions and newer backup iterations.
- Before applying, the archive is authenticated **in full**. Restoration copies previous overwritten files to a protected pre-restore snapshot for rollback on failure; services are stopped and restarted.

## Web Portal

`https://GATEWAY:9443/setup/` → **Backup & Restore**:

1. Enter and confirm a strong encryption password (minimum 12 characters).
2. Optionally select **Include historical Replay recordings** (the live Gateway workers are paused during this export).
3. Select **Create & Download Encrypted Backup**; the server also keeps the encrypted archive under `/var/lib/tak-gateway/backups`.
4. For restore, choose an encrypted `.takgwb`, enter its password, type **RESTORE**, and confirm. The portal shows a result and restarts the Gateway services. The current Web Portal session ends and must be reauthenticated.
5. Web upload is limited to **64 MiB** to avoid unbounded in-memory multipart parsing. Larger archives must be restored through the Gateway CLI.

Save backups to a **different physical drive** or offline encrypted storage. Do not rely on a backup located solely on the drive you intend to replace.

## CLI

```bash
sudo tak-gateway backup create
sudo tak-gateway backup create --include-replay-history
sudo tak-gateway backup verify /path/to/backup.takgwb
sudo tak-gateway backup restore /path/to/backup.takgwb
sudo tak-gateway backup restore /path/to/backup.takgwb --apply
```

Passwords are entered interactively without being recorded in shell history. Restore requires a deliberate `RESTORE` typed confirmation and operates only on Gateway services.

## Migration sequence

1. Install the same or newer compatible TAK Gateway application release on the new server.
2. Ensure the new server has an authorized Linux administrator capable of opening the secure portal. This is an OS requirement.
3. Copy the `.takgwb` file onto the new server, or upload it from the browser if within the web limit.
4. Verify the encrypted archive, restore it and let Gateway restart its services/secure nginx frontend.
5. Confirm certificate registry, revoked devices, saved source keys, OTS/Direct Feed/Replay settings and custom sources. No individual Gateway API tokens or certificate identities must be manually re-entered.
6. Refresh cert SAN/URL settings if the *server's IP or hostname* changes. Those values are external network identity, not portable secrets. If a certificate must be reissued to match the new address, its CA identity can remain unchanged.

## Known constraints and validation

- An *online* settings-only backup verifies file stat stability as each file is read; fully transactional cross-service snapshots are not yet implemented. Avoid editing settings or issuing/revoking certificates during the export.
- Replay history inclusion pauses active Gateway workers for data consistency; very large recordings can take time and extra temporary disk space.
- Restoring to a clean matching installation avoids stale unrelated state. The restore overlays backed-up files and retains pre-existing files not present in the backup; it is not a destructive clean-slate reset.
- Restored Linux user passwords and `/etc/passwd` are intentionally **not** supported.
- Code has been validated with synthetic file fixtures, AES-GCM tamper/wrong-password checks, CSRF checks, full Gateway regression tests, and static responsive browser tests. **Live Gateway backup/restore on the actual server still requires field validation** before relying on it for the storage migration.
