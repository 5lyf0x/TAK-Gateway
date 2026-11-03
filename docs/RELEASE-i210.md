# TAK Gateway v1.1.0-i210 — Release notes

**Status:** Validated i210 package, pending GitHub source/release publication. This document does not mean the i210 ZIP is already attached to a GitHub Release.

- **Package:** `tak-gateway-v1.1.0-i210.zip`
- **Inner source folder:** `tak-gateway-public-setup-v210`
- **SHA-256:** `c530677164319e7fe429b6317392a75642a871250631aa393c357fe924ba4a2b`
- **Source files:** 136

## Changes since i192

- Direct-feed EUD PLI relay, OpenTAKServer-aware failover, and runtime visibility.
- Airplanes.live / ADSB.lol aircraft provider failover, filtering, and custom ADS-B range.
- Replay recording watchdog, wall-clock retention, period index maintenance, search, playback-gap rows, batch deletion, and management controls.
- Configurable client-certificate requirements for the Web Portal, Gateway Data, Replay, and Controller API.
- Trusted-network certificate-free read-only Gateway Data and optional read-only Replay.
- TAK Rig per-device PKCS#12 bundle issuance, issued-certificate inventory, and individual revocation.
- i210 fix for certificate Revoke and TAK Rig enrollment actions returning 403 after authenticated admin login by using session-bound CSRF authorization.

## Validation

- 270 tests passed, 5 non-failing Shapely deprecation warnings.
- Archive CRC/integrity, 136/136 manifest, freshly extracted file SHA parity, Python/Bash syntax, and executable installer permissions: PASS.
- Previous i209 validated package remains a rollback baseline.
- Live Gateway deployment has not been independently verified.

## Linux installation

Download the exact i210 ZIP into `~/Downloads`:

```bash
cd ~/Downloads
unzip -o tak-gateway-v1.1.0-i210.zip -d tak-gateway-v1.1.0-i210
cd tak-gateway-v1.1.0-i210/tak-gateway-public-setup-v210
sudo ./install.sh
```

## Publication checklist

1. Verify SHA-256 of the i210 ZIP.
2. Mirror the full validated source to GitHub `main` while preserving the independently updated feature-overview `README.md`.
3. Create a new `1.1.0-i210` GitHub Release with the original ZIP asset; do not overwrite the historic `1.1.0-i192` release.
4. Verify GitHub source `VERSION`, `ITERATION`, and the published ZIP asset digest.
