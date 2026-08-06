#!/usr/bin/env python3
"""TAK Gateway fallback manager status helper.

The ADS-B/input gateway performs active failover while publishing. This service
keeps a lightweight status heartbeat for setup/status screens.
"""
from __future__ import annotations

import time
from tak_gateway_runtime_common import FAILOVER_STATUS, ensure_runtime_dirs, read_json, atomic_write_json, now_iso

def main():
    ensure_runtime_dirs()
    while True:
        data = read_json(FAILOVER_STATUS, {})
        data.setdefault("output", "unknown")
        data["manager_updated"] = now_iso()
        data["manager_state"] = "running"
        atomic_write_json(FAILOVER_STATUS, data)
        time.sleep(30)

if __name__ == "__main__":
    main()
