#!/usr/bin/env bash
set -euo pipefail

PKG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run with sudo: sudo bash install.sh" >&2
  exit 1
fi

echo "Installing TAK Gateway public setup and runtime layer..."

# Native portable backups require authenticated AES-256-GCM encryption.
# Install this before touching the existing Gateway services or credentials.
if ! /usr/bin/env python3 -c 'from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes' >/dev/null 2>&1; then
  echo "Installing TAK Gateway Backup & Restore dependency: python3-cryptography"
  if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null 2>&1 && \
      DEBIAN_FRONTEND=noninteractive apt-get install -y python3-cryptography >/dev/null 2>&1 || true
  fi
  if ! /usr/bin/env python3 -c 'from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes' >/dev/null 2>&1; then
    echo "ERROR: Cannot install required python3-cryptography; existing Gateway deployment unchanged." >&2
    exit 1
  fi
fi

ensure_tak_gateway_tmpfiles_rule() {
  local tmpfiles="/etc/tmpfiles.d/tak-gateway.conf"
  mkdir -p "$(dirname "${tmpfiles}")"
  python3 - "${tmpfiles}" <<'PYTMPFILES'
from pathlib import Path
import os
import sys

path = Path(sys.argv[1])
required = "d /run/tak-gateway 0750 root root -"
mode = 0o644
lines = []
if path.exists():
    mode = path.stat().st_mode & 0o777
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()

updated = []
replaced = False
for line in lines:
    parts = line.split()
    if len(parts) >= 2 and parts[0] == "d" and parts[1] == "/run/tak-gateway":
        if not replaced:
            updated.append(required)
            replaced = True
        continue
    updated.append(line)
if not replaced:
    if updated and updated[-1] != "":
        updated.append("")
    updated.append(required)

path.write_text("\n".join(updated).rstrip() + "\n", encoding="utf-8")
os.chmod(path, mode)
PYTMPFILES
}

ensure_tak_gateway_runtime_dirs() {
  install -d -o root -g root -m 0750 /run/tak-gateway
  install -d -o root -g root -m 0750 /run/tak-gateway/source-extensions
}

REPLAY_RECORDING_WAS_ACTIVE="false"
if [[ -f /etc/tak-gateway/replay.env ]] && grep -Eq '^TAKGW_REPLAY_RECORDING_ENABLE=["'"'"']?true["'"'"']?$' /etc/tak-gateway/replay.env; then
  REPLAY_RECORDING_WAS_ACTIVE="true"
fi

REPLAY_STORAGE_DIR="/var/lib/tak-gateway/replay"
REPLAY_STORAGE_FILE_COUNT_BEFORE="0"
REPLAY_STORAGE_SIZE_BEFORE="0 B"
if [[ -d "${REPLAY_STORAGE_DIR}" ]]; then
  REPLAY_STORAGE_FILE_COUNT_BEFORE="$(find "${REPLAY_STORAGE_DIR}" -type f 2>/dev/null | wc -l | tr -d ' ')"
  REPLAY_STORAGE_SIZE_BEFORE="$(du -sh "${REPLAY_STORAGE_DIR}" 2>/dev/null | awk '{print $1}')"
  echo "Replay storage detected: ${REPLAY_STORAGE_DIR} (${REPLAY_STORAGE_FILE_COUNT_BEFORE} files, ${REPLAY_STORAGE_SIZE_BEFORE})."
fi

# Optional helper for password-based SSH in the Web GUI OTS Certificate Assistant.
# If installation fails, the assistant still works with SSH keys and manual fallback commands.
if ! command -v sshpass >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    echo "Installing optional dependency: sshpass"
    apt-get update >/dev/null 2>&1 && apt-get install -y sshpass >/dev/null 2>&1 || \
      echo "WARNING: Could not install sshpass. Password-based OTS cert automation will require: sudo apt install -y sshpass" >&2
  fi
fi

# Required secure frontend for Web GUI client-certificate authentication.
# TAK Gateway uses nginx on HTTPS port 9443 so it does not conflict with systems
# that already run SSH or another service on 443. v102 also refreshes the
# Web GUI server HTTPS certificate SAN list when the current LAN IP is missing.

if ! command -v nginx >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    echo "Installing required dependency: nginx"
    DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null 2>&1 && \
      DEBIAN_FRONTEND=noninteractive apt-get install -y nginx >/dev/null 2>&1 || \
      echo "WARNING: Could not install nginx. Secure Web GUI frontend will be unavailable until installed: sudo apt install -y nginx" >&2
  else
    echo "WARNING: apt-get not found. Secure Web GUI frontend requires nginx; install it manually if unavailable." >&2
  fi
fi

# Required geometry helper for NWS Weather Alert merge/dissolve and NIFC Fire Perimeter validation/simplification.
# If apt is unavailable or the package cannot be installed, the runtime falls
# back to v37-style separate polygons instead of failing.
if ! python3 - <<'PYSHAPELY' >/dev/null 2>&1
import shapely
PYSHAPELY
then
  if command -v apt-get >/dev/null 2>&1; then
    echo "Installing required dependency: python3-shapely"
    DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null 2>&1 && \
      DEBIAN_FRONTEND=noninteractive apt-get install -y python3-shapely >/dev/null 2>&1 || \
      echo "WARNING: Could not install python3-shapely. NWS polygon merge and NIFC geometry simplification will be limited until installed: sudo apt install -y python3-shapely" >&2
  else
    echo "WARNING: apt-get not found. NWS polygon merge and NIFC geometry simplification require python3-shapely; falling back to limited behavior if unavailable." >&2
  fi
fi

# Required numeric array engine for the i185 continuous-contour configurable-cell selectable-extent shared Gaussian NWS raster display
# fabric.  If installation fails, the runtime preserves the validated vector
# fallback rather than publishing an incomplete fabric.
if ! python3 - <<'PYNUMPY' >/dev/null 2>&1
import numpy
PYNUMPY
then
  if command -v apt-get >/dev/null 2>&1; then
    echo "Installing required dependency: python3-numpy"
    DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null 2>&1 && \
      DEBIAN_FRONTEND=noninteractive apt-get install -y python3-numpy >/dev/null 2>&1 || \
      echo "WARNING: Could not install python3-numpy. NWS shared Gaussian raster smoothing will use validated vector fallback until installed: sudo apt install -y python3-numpy" >&2
  else
    echo "WARNING: apt-get not found. NWS shared Gaussian raster smoothing requires python3-numpy; validated vector fallback will remain active if unavailable." >&2
  fi
fi

# NWS CoverageCleaner requires GEOS >= 3.14.  Debian/Raspberry Pi OS may ship
# an older system GEOS, so TAK Gateway builds a pinned private copy without
# replacing system libraries. The installer runs a real overlap-cleaning and
# coverage-simplification self-test before accepting the runtime.
GEOS_VENDOR_VERSION="3.14.1"
GEOS_VENDOR_PREFIX="/opt/tak-gateway/vendor/geos-${GEOS_VENDOR_VERSION}"
GEOS_VENDOR_URLS=(
  "https://download.osgeo.org/geos/geos-${GEOS_VENDOR_VERSION}.tar.bz2"
  "https://github.com/libgeos/geos/releases/download/${GEOS_VENDOR_VERSION}/geos-${GEOS_VENDOR_VERSION}.tar.bz2"
)
GEOS_VENDOR_SHA256="3c20919cda9a505db07b5216baa980bacdaa0702da715b43f176fb07eff7e716"
GEOS_VENDOR_CACHE="/var/cache/tak-gateway/geos-${GEOS_VENDOR_VERSION}.tar.bz2"

geos_vendor_self_test() {
  TAKGW_GEOS314_PREFIX="$1" PYTHONPATH="${PKG_DIR}/app" \
    python3 "${PKG_DIR}/app/tak_gateway_geos314.py" --self-test >/dev/null 2>&1
}

install_private_geos() {
  if geos_vendor_self_test "${GEOS_VENDOR_PREFIX}"; then
    echo "Private GEOS ${GEOS_VENDOR_VERSION} CoverageCleaner already installed and verified."
    return 0
  fi
  if ! command -v apt-get >/dev/null 2>&1; then
    echo "ERROR: apt-get is required to build the private GEOS ${GEOS_VENDOR_VERSION} runtime." >&2
    return 1
  fi
  echo "Installing private GEOS ${GEOS_VENDOR_VERSION} CoverageCleaner runtime..."
  DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null 2>&1
  DEBIAN_FRONTEND=noninteractive apt-get install -y \
    build-essential cmake bzip2 curl ca-certificates >/dev/null 2>&1

  mkdir -p /var/cache/tak-gateway /var/log/tak-gateway /opt/tak-gateway/vendor
  if [[ ! -f "${GEOS_VENDOR_CACHE}" ]] || \
     [[ "$(sha256sum "${GEOS_VENDOR_CACHE}" 2>/dev/null | awk '{print $1}')" != "${GEOS_VENDOR_SHA256}" ]]; then
    rm -f "${GEOS_VENDOR_CACHE}"
    local downloaded="false" source_url
    for source_url in "${GEOS_VENDOR_URLS[@]}"; do
      if curl --fail --location --retry 3 --retry-delay 2 \
          --output "${GEOS_VENDOR_CACHE}" "${source_url}"; then
        downloaded="true"
        break
      fi
      rm -f "${GEOS_VENDOR_CACHE}"
    done
    if [[ "${downloaded}" != "true" ]]; then
      echo "ERROR: Could not download GEOS ${GEOS_VENDOR_VERSION} source from an official release mirror." >&2
      return 1
    fi
  fi
  echo "${GEOS_VENDOR_SHA256}  ${GEOS_VENDOR_CACHE}" | sha256sum --check --status || {
    echo "ERROR: GEOS ${GEOS_VENDOR_VERSION} source checksum verification failed." >&2
    return 1
  }

  local build_root staging jobs
  build_root="$(mktemp -d /tmp/tak-gateway-geos-${GEOS_VENDOR_VERSION}.XXXXXX)"
  staging="/opt/tak-gateway/vendor/.geos-${GEOS_VENDOR_VERSION}-staging"
  jobs="${TAKGW_GEOS_BUILD_JOBS:-2}"
  trap 'rm -rf "${build_root:-}" "${staging:-}"' RETURN
  tar -xjf "${GEOS_VENDOR_CACHE}" -C "${build_root}"
  rm -rf "${staging}"
  cmake -S "${build_root}/geos-${GEOS_VENDOR_VERSION}" \
        -B "${build_root}/build" \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX="${staging}" \
        -DCMAKE_INSTALL_LIBDIR=lib \
        -DCMAKE_INSTALL_RPATH='$ORIGIN' \
        -DBUILD_SHARED_LIBS=ON \
        -DBUILD_TESTING=OFF \
        -DGEOS_BUILD_DEVELOPER=OFF \
        > /var/log/tak-gateway/geos-${GEOS_VENDOR_VERSION}-build.log 2>&1
  cmake --build "${build_root}/build" --parallel "${jobs}" \
        >> /var/log/tak-gateway/geos-${GEOS_VENDOR_VERSION}-build.log 2>&1
  cmake --install "${build_root}/build" \
        >> /var/log/tak-gateway/geos-${GEOS_VENDOR_VERSION}-build.log 2>&1

  if ! geos_vendor_self_test "${staging}"; then
    echo "ERROR: Private GEOS ${GEOS_VENDOR_VERSION} CoverageCleaner self-test failed." >&2
    echo "See /var/log/tak-gateway/geos-${GEOS_VENDOR_VERSION}-build.log" >&2
    return 1
  fi
  rm -rf "${GEOS_VENDOR_PREFIX}"
  mv "${staging}" "${GEOS_VENDOR_PREFIX}"
  if ! geos_vendor_self_test "${GEOS_VENDOR_PREFIX}"; then
    echo "ERROR: Private GEOS runtime failed verification after installation." >&2
    return 1
  fi
  rm -rf "${build_root}"
  trap - RETURN
  echo "Private GEOS ${GEOS_VENDOR_VERSION} CoverageCleaner verified."
}

install_private_geos

# Required for persistent pooled upstream HTTP connections used by dynamic basemap workers.
if ! python3 - <<'PYURLLIB3' >/dev/null 2>&1
import urllib3
PYURLLIB3
then
  if command -v apt-get >/dev/null 2>&1; then
    echo "Installing required dependency: python3-urllib3"
    DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null 2>&1 && \
      DEBIAN_FRONTEND=noninteractive apt-get install -y python3-urllib3 >/dev/null 2>&1 || \
      echo "WARNING: Could not install python3-urllib3. Basemap downloads will use non-pooled urllib fallback." >&2
  fi
fi

# Required for TAK Basemaps Esri + NOAA radar composite tile rendering.
if ! python3 - <<'PYPIL' >/dev/null 2>&1
from PIL import Image
PYPIL
then
  if command -v apt-get >/dev/null 2>&1; then
    echo "Installing required dependency: python3-pil"
    DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null 2>&1 && \
      DEBIAN_FRONTEND=noninteractive apt-get install -y python3-pil >/dev/null 2>&1 || \
      echo "WARNING: Could not install python3-pil. TAK Basemaps radar composites will fall back to base tiles until installed: sudo apt install -y python3-pil" >&2
  else
    echo "WARNING: apt-get not found. TAK Basemaps radar composites require python3-pil; falling back to base tiles if unavailable." >&2
  fi
fi

# Required for Web GUI Linux user authentication through PAM.
if python3 - <<'PYPAM' >/dev/null 2>&1
import pam
PYPAM
then
  echo "python3-pam already available; skipping package installation."
else
  if command -v apt-get >/dev/null 2>&1; then
    echo "Installing required dependency: python3-pam"
    DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null 2>&1 && \
      DEBIAN_FRONTEND=noninteractive apt-get install -y python3-pam libpam0g >/dev/null 2>&1 || \
      echo "WARNING: Could not install python3-pam/libpam0g. Secure Web GUI Linux login will be unavailable until installed: sudo apt install -y python3-pam libpam0g" >&2
  else
    echo "WARNING: apt-get not found. Secure Web GUI Linux login requires python3-pam; install it manually if unavailable." >&2
  fi
fi

# Required for the functional Meshtastic serial/TCP MeshChat bridge.
MESHTASTIC_PYTHON_VERSION="2.7.11"
MESHTASTIC_VENV="/opt/tak-gateway/meshtastic-venv"
if ! python3 -m venv --help >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    echo "Installing required dependency: python3-venv"
    DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null 2>&1
    DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv python3-pip >/dev/null 2>&1
  else
    echo "ERROR: python3-venv is required for the Meshtastic bridge." >&2
    exit 1
  fi
fi
if [[ ! -x "${MESHTASTIC_VENV}/bin/python" ]]; then
  rm -rf "${MESHTASTIC_VENV}"
  python3 -m venv --system-site-packages "${MESHTASTIC_VENV}"
fi
echo "Installing Meshtastic Python runtime ${MESHTASTIC_PYTHON_VERSION}..."
"${MESHTASTIC_VENV}/bin/python" -m pip install --disable-pip-version-check --upgrade   "meshtastic==${MESHTASTIC_PYTHON_VERSION}" >/dev/null
"${MESHTASTIC_VENV}/bin/python" - <<'PYMESHTASTIC'
import meshtastic
import meshtastic.serial_interface
import meshtastic.tcp_interface
from pubsub import pub
print("Meshtastic Python runtime verified.")
PYMESHTASTIC

mkdir -p /opt/tak-gateway/app /opt/tak-gateway/docs /etc/tak-gateway/examples /etc/tak-gateway/certs /etc/tak-gateway/webgui-auth /etc/tak-gateway/webgui-auth/ca /etc/tak-gateway/webgui-auth/clients /etc/tak-gateway/webgui-auth/replay-clients /etc/tak-gateway/webgui-auth/tak-map-clients /etc/tak-gateway/webgui-auth/exports /var/lib/tak-gateway /var/log/tak-gateway
chmod 700 /etc/tak-gateway/certs /etc/tak-gateway/webgui-auth /etc/tak-gateway/webgui-auth/ca /etc/tak-gateway/webgui-auth/clients /etc/tak-gateway/webgui-auth/replay-clients /etc/tak-gateway/webgui-auth/tak-map-clients /etc/tak-gateway/webgui-auth/exports
chmod 750 /var/lib/tak-gateway

# Declarative Source Extension definitions, secrets, runtime state, drafts, and
# last-known-good data are persistent and intentionally remain outside the
# package application tree during clean installs and upgrades.
install -d -o root -g root -m 0750   /etc/tak-gateway/source-extensions   /etc/tak-gateway/source-extensions/definitions   /var/lib/tak-gateway/source-extensions   /var/lib/tak-gateway/source-extensions/status   /var/lib/tak-gateway/source-extensions/last-known-good   /var/lib/tak-gateway/source-extensions/samples   /var/lib/tak-gateway/source-extensions/locks   /var/lib/tak-gateway/source-extensions/schedule   /var/lib/tak-gateway/source-extensions/dry-runs   /var/lib/tak-gateway/source-extensions/drafts   /var/lib/tak-gateway/source-extensions/edit-sessions
install -d -o root -g root -m 0700   /etc/tak-gateway/source-extensions/secrets   /var/lib/tak-gateway/source-extensions/draft-secrets   /var/lib/tak-gateway/source-extensions/edit-session-secrets
ensure_tak_gateway_tmpfiles_rule
ensure_tak_gateway_runtime_dirs
if command -v systemd-tmpfiles >/dev/null 2>&1; then
  systemd-tmpfiles --create /etc/tmpfiles.d/tak-gateway.conf >/dev/null 2>&1 || true
fi

# Web GUI secure-auth admin group. Users are intentionally not added automatically.
# Grant access manually with: sudo usermod -aG tak-gateway-admins <username>
if ! getent group tak-gateway-admins >/dev/null 2>&1; then
  groupadd --system tak-gateway-admins || true
fi

# Stop workers that execute modules replaced by this package. Persistent data
# stays in /etc and /var/lib and is not removed or rewritten here.
systemctl stop tak-external-sources.service >/dev/null 2>&1 || true
systemctl stop tak-source-extensions.service >/dev/null 2>&1 || true

find /opt/tak-gateway/app -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
find /opt/tak-gateway/app -type f -name "*.pyc" -delete 2>/dev/null || true
rm -f /opt/tak-gateway/app/tak_gateway_chat_commands.py
rm -f /opt/tak-gateway/docs/CHAT-COMMANDS.md /opt/tak-gateway/docs/TAKGATE-CHAT-COMMANDS-v1.1.0.pdf
cp -a "${PKG_DIR}/app/." /opt/tak-gateway/app/
chmod 0755 /opt/tak-gateway/app/tak_gateway_meshtastic_launcher.sh
install -m 0644 "${PKG_DIR}/VERSION" /opt/tak-gateway/VERSION
install -m 0644 "${PKG_DIR}/ITERATION" /opt/tak-gateway/ITERATION

# i185 preserves the 600 m / 2x / 300 m shared Gaussian NWS raster and selectable polygon extent,
# and keeps only cache v12 so incompatible extent-mode geometry cannot be reused.
NWS_COVERAGE_CACHE="/var/lib/tak-gateway/nws-coverage-last-good.json"
if [[ -f "${NWS_COVERAGE_CACHE}" ]]; then
  cache_version="$(python3 - "${NWS_COVERAGE_CACHE}" <<'PYCACHEVERSION' 2>/dev/null || true
import json
import sys
try:
    print(str(json.load(open(sys.argv[1], "r", encoding="utf-8")).get("version") or ""))
except Exception:
    pass
PYCACHEVERSION
)"
  if [[ "${cache_version}" != "nws-coverage-v12" ]]; then
    rm -f "${NWS_COVERAGE_CACHE}"
    echo "Removed incompatible NWS coverage cache."
  fi
fi
rm -f \
  /var/lib/tak-gateway/nws-coverage-last-good-i166.json \
  /var/lib/tak-gateway/nws-coverage-last-good-i165.json
rm -f /var/lib/tak-gateway/external-sources-status.json

# Sanitize the preserved Gateway Data snapshot while the publisher is stopped.
# Invalid objects become durable tombstones before TAK Map can request its first
# post-upgrade full snapshot. The API includes those tombstones on full reads.
echo "Sanitizing preserved Gateway Data geometry and writing deletion tombstones..."
if ! PYTHONPATH=/opt/tak-gateway/app python3 - <<'PYGATEWAYDATA'
from tak_external_sources import (
    EXTERNAL_ENV,
    NWS_V39_UID_PREFIX,
    NWS_V40_UID_PREFIX,
    NWS_V41_UID_PREFIX,
    NWS_V42_UID_PREFIX,
    NWS_V43_UID_PREFIX,
    NWS_V44_UID_PREFIX,
    _gateway_data_retire_uid_prefixes,
    _gateway_data_sanitize_state,
    _gateway_data_state,
    gateway_data_flush,
    parse_env,
)
state = _gateway_data_state()
removed = _gateway_data_sanitize_state(state)
retired = _gateway_data_retire_uid_prefixes(
    state,
    (NWS_V39_UID_PREFIX, NWS_V40_UID_PREFIX, NWS_V41_UID_PREFIX, NWS_V42_UID_PREFIX, NWS_V43_UID_PREFIX, NWS_V44_UID_PREFIX),
    source_id="nws_alerts",
    reason="i176-retire-pre-v45-nws-generation",
)
gateway_data_flush(parse_env(EXTERNAL_ENV), force=True)
print(
    "Gateway Data snapshot ready; "
    f"invalid objects removed: {removed}; pre-V45 NWS objects retired: {retired}."
)
PYGATEWAYDATA
then
  echo "WARNING: Gateway Data snapshot sanitation will retry when the external-source service starts."
fi

echo "Preserving persistent Replay period index..."
PYTHONPATH=/opt/tak-gateway/app python3 - <<'PYREPLAYINDEX' || true
from pathlib import Path
from tak_gateway_replay import REPLAY_PERIOD_INDEX_DB, replay_dir, replay_period_index_clear

base = replay_dir()
base.mkdir(parents=True, exist_ok=True)
index_exists = REPLAY_PERIOD_INDEX_DB.exists()
try:
    has_recordings = next(base.rglob("*.jsonl.gz"), None) is not None
except Exception:
    has_recordings = True

if index_exists:
    print(f"Replay index preserved: {REPLAY_PERIOD_INDEX_DB}")
elif not has_recordings:
    replay_period_index_clear(base)
    print("Replay index initialized empty for a clean installation.")
else:
    print("Replay recordings were preserved but the index is missing; background startup validation will repair it.")
PYREPLAYINDEX
find /opt/tak-gateway/app -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
find /opt/tak-gateway/app -type f -name "*.pyc" -delete 2>/dev/null || true
cp -a "${PKG_DIR}/docs/." /opt/tak-gateway/docs/
cp -a "${PKG_DIR}/examples/." /etc/tak-gateway/examples/
install -m 0755 "${PKG_DIR}/bin/tak-gateway" /usr/local/bin/tak-gateway
install -m 0755 "${PKG_DIR}/bin/tak-gateway-auth" /usr/local/bin/tak-gateway-auth
for unit in "${PKG_DIR}"/systemd/*.service; do
  install -m 0644 "$unit" "/etc/systemd/system/$(basename "$unit")"
done

systemctl daemon-reload
systemctl enable tak-gateway-setup-web.service >/dev/null 2>&1 || true

# If secure Web GUI auth prerequisites are already complete from a previous
# install, configure the nginx HTTPS frontend now. The frontend listens on
# 9443 and proxies to the local setup-web backend.
if command -v tak-gateway-auth >/dev/null 2>&1; then
  if tak-gateway-auth status --json 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("auth_prerequisites_complete") else 1)' >/dev/null 2>&1; then
    tak-gateway-auth configure-nginx >/dev/null 2>&1 || \
      echo "WARNING: Secure Web GUI auth prerequisites are complete, but nginx frontend configuration failed. Run: sudo tak-gateway-auth configure-nginx" >&2
  fi
fi
# Runtime services are safe to start even when their feature is disabled; disabled features sleep and report status.
systemctl enable --now tak-direct-feed.service >/dev/null 2>&1 || true
systemctl enable --now tak-input-gateway.service >/dev/null 2>&1 || true
systemctl enable --now tak-replay-recorder.service >/dev/null 2>&1 || true
systemctl enable --now tak-fallback-manager.service >/dev/null 2>&1 || true
systemctl enable --now tak-gateway-meshtastic-geochat.service >/dev/null 2>&1 || true
systemctl enable --now tak-external-sources.service >/dev/null 2>&1 || true
systemctl enable --now tak-source-extensions.service >/dev/null 2>&1 || true

# Replay storage and /etc/tak-gateway/replay.env are intentionally preserved.
# If recording was active before an upgrade, keep that setting true and restart
# Direct Feed so the replay recorder loads the updated code cleanly.
if [[ "${REPLAY_RECORDING_WAS_ACTIVE}" == "true" && -f /etc/tak-gateway/replay.env ]]; then
  if grep -Eq '^TAKGW_REPLAY_RECORDING_ENABLE=' /etc/tak-gateway/replay.env; then
    sed -i 's/^TAKGW_REPLAY_RECORDING_ENABLE=.*/TAKGW_REPLAY_RECORDING_ENABLE="true"/' /etc/tak-gateway/replay.env
  else
    printf '\nTAKGW_REPLAY_RECORDING_ENABLE="true"\n' >> /etc/tak-gateway/replay.env
  fi
fi

# Ensure package upgrades reload the just-copied runtime code.
systemctl restart tak-direct-feed.service >/dev/null 2>&1 || true
systemctl restart tak-input-gateway.service >/dev/null 2>&1 || true
systemctl restart tak-replay-recorder.service >/dev/null 2>&1 || true
systemctl restart tak-fallback-manager.service >/dev/null 2>&1 || true
systemctl restart tak-gateway-meshtastic-geochat.service >/dev/null 2>&1 || true
systemctl restart tak-external-sources.service >/dev/null 2>&1 || true
ensure_tak_gateway_runtime_dirs
systemctl restart tak-source-extensions.service >/dev/null 2>&1 || true
if systemctl is-active --quiet nginx 2>/dev/null; then
  systemctl restart nginx >/dev/null 2>&1 || true
fi
systemctl enable --now tak-gateway-setup-web.service >/dev/null 2>&1 || true
systemctl restart tak-gateway-setup-web.service >/dev/null 2>&1 || true

# Do not report success until the local backend has had a chance to bind.
WEB_READY="false"
for _ in $(seq 1 30); do
  if python3 - <<'PYWEBREADY' >/dev/null 2>&1
import socket
s = socket.create_connection(("127.0.0.1", 8090), timeout=1.0)
s.close()
PYWEBREADY
  then
    WEB_READY="true"
    break
  fi
  sleep 1
done
if [[ "${WEB_READY}" != "true" ]]; then
  echo "WARNING: TAK Gateway Web backend did not become ready on 127.0.0.1:8090 within 30 seconds." >&2
  echo "Check: sudo systemctl status tak-gateway-setup-web --no-pager" >&2
fi

SOURCE_EXTENSIONS_READY="false"
for _ in $(seq 1 30); do
  if systemctl is-active --quiet tak-source-extensions.service 2>/dev/null; then
    SOURCE_EXTENSIONS_READY="true"
    break
  fi
  sleep 1
done
if [[ "${SOURCE_EXTENSIONS_READY}" != "true" ]]; then
  echo "WARNING: Source Extension runtime did not become active within 30 seconds." >&2
  echo "Check: sudo systemctl status tak-source-extensions --no-pager" >&2
fi

REPLAY_RECORDER_READY="false"
for _ in $(seq 1 30); do
  if systemctl is-active --quiet tak-replay-recorder.service 2>/dev/null; then
    REPLAY_RECORDER_READY="true"
    break
  fi
  sleep 1
done
if [[ "${REPLAY_RECORDER_READY}" != "true" ]]; then
  echo "WARNING: Replay continuity watchdog did not become active within 30 seconds." >&2
  echo "Check: sudo systemctl status tak-replay-recorder --no-pager" >&2
fi

REPLAY_STORAGE_FILE_COUNT_AFTER="0"
REPLAY_STORAGE_SIZE_AFTER="0 B"
if [[ -d "${REPLAY_STORAGE_DIR}" ]]; then
  REPLAY_STORAGE_FILE_COUNT_AFTER="$(find "${REPLAY_STORAGE_DIR}" -type f 2>/dev/null | wc -l | tr -d ' ')"
  REPLAY_STORAGE_SIZE_AFTER="$(du -sh "${REPLAY_STORAGE_DIR}" 2>/dev/null | awk '{print $1}')"
  cat <<REPLAYPRESERVE

Replay storage preserved during upgrade.
  Path: ${REPLAY_STORAGE_DIR}
  Before: ${REPLAY_STORAGE_FILE_COUNT_BEFORE} files, ${REPLAY_STORAGE_SIZE_BEFORE}
  After:  ${REPLAY_STORAGE_FILE_COUNT_AFTER} files, ${REPLAY_STORAGE_SIZE_AFTER}
Existing /etc/tak-gateway/replay.env settings were preserved.
Configured Replay retention/storage policy may still prune old chunks after services restart.

REPLAYPRESERVE
fi

if [[ "${REPLAY_RECORDING_WAS_ACTIVE}" == "true" ]]; then
  cat <<'REPLAYMSG'
Replay recording was active before upgrade. Recording remains enabled.
A short recording gap may occur while TAK Gateway services restart; Replay API periods can stitch short gaps as one logical recording.

REPLAYMSG
fi

cat <<'MSG'

Install complete.

Setup:

   sudo tak-gateway setup-web start

Web GUI authentication setup (Linux login required; browser certificate optional):
   sudo usermod -aG tak-gateway-admins <linux-user>
   sudo tak-gateway-auth create-client-cert admin-laptop
   sudo tak-gateway-auth configure-nginx
   sudo tak-gateway-auth regenerate-server-cert --ip <server-ip>

If Chrome reports ERR_CERT_COMMON_NAME_INVALID, regenerate only the Web GUI server HTTPS certificate:
   sudo tak-gateway-auth regenerate-server-cert --ip <server-ip>

TAK Map server enrollment:
   Open the secure Setup Web GUI and run Configure Security (advanced TAK Map Enrollment remains available).

Before auth setup is complete, use the printed HTTP setup URL.
After auth setup is complete, use: https://<server-ip>:9443/setup
The setup web GUI includes Getting Started and Command Reference menu.

Runtime services installed:
   tak-direct-feed.service
   tak-input-gateway.service
   tak-replay-recorder.service
   tak-gateway-meshtastic-geochat.service
   tak-fallback-manager.service
   tak-external-sources.service
   tak-source-extensions.service

Validation and test:
   sudo tak-gateway validate
   sudo tak-gateway test
   sudo tak-gateway status

MSG
