# TAK Gateway v1.1.0-i215 — Native encrypted Backup & Restore

## New in this release

- Add a **Backup & Restore** section in the secure Gateway Web Portal; Gateway-only and independent of TAK Map and NDM.
- Export `/etc/tak-gateway` and persistent `/var/lib/tak-gateway` Gateway-owned settings including source credentials, tokens, certificate CA/private keys, issued/revoked device records, custom sources and basemap definitions. No individual saved Gateway secrets should require re-entry after restoring to a compatible installed Gateway.
- Exclude generated NWS coverage/shapes, tiles, transient provider data, current status, caches and prior backups. Historical Replay recording chunks and indexes are optional, excluded by default.
- Encrypt archives using AES-256-GCM; validate archive authentication and every file SHA-256 before any restore writes; retain protected rollback snapshots for overwritten files.
- Admin-only HTTPS Web Portal controls with CSRF, strong encryption password and explicit restore confirmation. Larger archives can be restored using the CLI.
- Add `sudo tak-gateway backup create|verify|restore` CLI commands and dependency preflight for `python3-cryptography`.
- Refuse to claim a complete backup if certificate/private-key dependencies reside outside managed Gateway directories or if symlinked paths are encountered.

## Upgrade and migration behavior

- Install over an existing compatible Gateway while preserving live configuration, secrets, certificates, issued/revoked registry, Replay history, persistent source data and earlier validated rollback packages.
- No Gateway/Tak Map/NDM coordinated backup is required.
- A restore needs the separately retained archive password and a compatible installed Gateway, plus a Linux administrator account. Refresh endpoint certificates if network identity changes.
- **Important:** No live Gateway-to-fresh-server migration has yet been validated; verify a backup and test restoration on a spare installation before relying on it for a disk replacement.

See `docs/BACKUP-RESTORE.md` for scope, procedures, and limitations.
