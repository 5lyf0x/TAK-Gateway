#!/usr/bin/env bash
set -euo pipefail
VENV_PY="/opt/tak-gateway/meshtastic-venv/bin/python"
if [[ -x "$VENV_PY" ]]; then
  exec "$VENV_PY" /opt/tak-gateway/app/tak_gateway_meshtastic_geochat.py
fi
exec /usr/bin/env python3 /opt/tak-gateway/app/tak_gateway_meshtastic_geochat.py
