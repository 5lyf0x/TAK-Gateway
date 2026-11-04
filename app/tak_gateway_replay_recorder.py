#!/usr/bin/env python3
"""TAK Gateway Replay continuity watchdog (i204+).

While Replay recording is enabled, maintain the current 15-minute recorder
interval even when every enabled source is quiet. This service never backfills
past intervals, so an actual service/server outage remains a real coverage gap.
"""
from __future__ import annotations

import time

from tak_gateway_replay import ensure_recording_continuity_tick

POLL_SECONDS = 10


def log(message: str) -> None:
    print(message, flush=True)


def main() -> None:
    previous_state = ""
    previous_session = ""
    while True:
        result = ensure_recording_continuity_tick()
        state = str(result.get("state") or "unknown")
        session = str(result.get("session_id") or "")
        if result.get("chunk_created"):
            log(
                f"Replay continuity: created {result.get('interval_start_utc')} interval "
                f"for session {session or 'unknown'}"
            )
        if state == "error":
            log(f"Replay continuity ERROR: {result.get('error') or result.get('message')}")
        elif state != previous_state or session != previous_session:
            log(
                f"Replay continuity state={state} recording={bool(result.get('recording_enabled'))} "
                f"session={session or 'none'}"
            )
        previous_state = state
        previous_session = session
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
