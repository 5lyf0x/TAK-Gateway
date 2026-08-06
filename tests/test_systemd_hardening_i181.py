#!/usr/bin/env python3
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
REQUIRED=("NoNewPrivileges=true","PrivateTmp=true","ProtectSystem=full","ProtectKernelTunables=true","ProtectKernelModules=true","ProtectControlGroups=true","LockPersonality=true","RestrictRealtime=true","RestrictSUIDSGID=true","ReadWritePaths=")

def test_all_services_have_baseline_hardening():
    for path in sorted((ROOT/'systemd').glob('*.service')):
        text=path.read_text()
        for item in REQUIRED:
            assert item in text, f"{path.name} missing {item}"

def test_meshtastic_uses_pinned_runtime_launcher():
    unit=(ROOT/'systemd/tak-gateway-meshtastic-geochat.service').read_text()
    installer=(ROOT/'install.sh').read_text()
    assert 'tak_gateway_meshtastic_launcher.sh' in unit
    assert 'meshtastic==${MESHTASTIC_PYTHON_VERSION}' in installer
    assert 'MESHTASTIC_PYTHON_VERSION="2.7.11"' in installer
