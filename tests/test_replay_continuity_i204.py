#!/usr/bin/env python3
from __future__ import annotations

import gzip
import json
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import tak_gateway_replay as r


def configure(t: Path) -> Path:
    base = t / "replay"
    base.mkdir()
    r.STATE_DIR = t
    r.REPLAY_ENV = t / "replay.env"
    r.REPLAY_STATUS = t / "replay-status.json"
    r.REPLAY_RECORDER_HEALTH = t / "replay-recorder-health.json"
    r.REPLAY_CONTROL = t / "replay-control.json"
    r.REPLAY_RECORDING_SESSIONS = t / "replay-recording-sessions.json"
    r.REPLAY_PERIOD_METADATA = t / "replay-period-metadata.json"
    r.REPLAY_PERIOD_INDEX_DB = t / "replay-period-index.sqlite3"
    r.REPLAY_PERIOD_INDEX_LOCK_FILE = t / "replay-period-index.rebuild.lock"
    r._replay_period_index_schema_ready = False
    r._replay_period_index_validation.clear()
    r._replay_period_index_threads.clear()
    r._replay_search_index_threads.clear()
    r._replay_state_checkpoint_threads.clear()
    r._chunk_index_cache.clear()
    r._controller_periods_cache["signature"] = None
    r._controller_periods_cache["payload"] = None
    r.REPLAY_ENV.write_text(
        f'TAKGW_REPLAY_RECORDING_ENABLE="true"\n'
        f'TAKGW_REPLAY_RECORDING_NAME="Continuous test"\n'
        f'TAKGW_REPLAY_DIR="{base}"\n'
        'TAKGW_REPLAY_RETENTION="14D"\n'
        'TAKGW_REPLAY_MAX_DISK="0"\n'
        'TAKGW_REPLAY_MIN_FREE="0"\n'
    )
    r.replay_period_index_clear(base)
    return base



def wait_checkpoint_threads() -> None:
    for thread in list(r._replay_state_checkpoint_threads.values()):
        if thread:
            thread.join(timeout=5.0)


def write_empty_chunk(base: Path, stamp: str) -> Path:
    when = r.dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    path = r.chunk_path(base, when)
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wb"):
        pass
    return path


def test_watchdog_creates_every_current_quiet_interval_without_fake_events() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i204-continuity-") as td:
        t = Path(td)
        base = configure(t)
        # Use a recently completed UTC day: fixed September 2026 fixtures
        # otherwise expire under the production 14-day Replay retention rule.
        anchor = (r.dt.datetime.now(r.dt.timezone.utc) - r.dt.timedelta(days=1)).replace(
            hour=12, minute=0, second=0, microsecond=0
        )
        session = {
            "id": "session-continuous-i204",
            "name": "Continuous test",
            "start_utc": anchor.isoformat(),
            "end_utc": "",
            "active": True,
        }
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [session])

        for minute_offset in (1, 16, 31, 46):
            out = r.ensure_recording_continuity_tick(anchor + r.dt.timedelta(minutes=minute_offset), base)
            assert out["state"] == "recording", out
            assert out["chunk_exists"] is True, out
        wait_checkpoint_threads()

        paths = r.all_chunk_files(base, force=True)
        assert [p.name for p in paths] == ["1200.jsonl.gz", "1215.jsonl.gz", "1230.jsonl.gz", "1245.jsonl.gz"]
        for path in paths:
            with gzip.open(path, "rt", encoding="utf-8") as stream:
                assert stream.read() == "", f"continuity chunk fabricated an event: {path}"

        windows = r.replay_windows(base)
        assert len(windows) == 4, windows
        assert all(int(x.get("event_count") or 0) == 0 for x in windows), windows
        periods = r.replay_periods(base)
        assert len(periods) == 1, periods
        assert periods[0]["session_id"] == "session-continuous-i204", periods[0]
        assert periods[0]["chunk_count"] == 4, periods[0]
        assert periods[0]["has_gaps"] is False, periods[0]
        assert list(r.iter_records(
            anchor,
            anchor + r.dt.timedelta(hours=1),
            base,
        )) == []


def test_same_active_session_splits_when_a_genuine_physical_interval_is_missing() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i204-session-") as td:
        t = Path(td)
        base = configure(t)
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [{
            "id": "session-one-entry-i204",
            "name": "Never stopped",
            "start_utc": "2026-09-03T12:00:00+00:00",
            "end_utc": "",
            "active": True,
        }])
        write_empty_chunk(base, "2026-09-03T12:00:00+00:00")
        write_empty_chunk(base, "2026-09-03T12:45:00+00:00")
        assert r.rebuild_replay_period_index(base)["ok"]

        periods = r.replay_periods(base)
        assert len(periods) == 2, periods
        assert [p["session_id"] for p in periods] == ["session-one-entry-i204", "session-one-entry-i204"]
        assert all(p["has_gaps"] is False for p in periods), periods
        api = r.replay_api_periods(base)
        ids = [p["id"] for p in api["periods"]]
        assert len(ids) == 2 and len(set(ids)) == 2, ids


def test_real_stop_start_creates_two_periods_even_when_chunks_are_adjacent() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i204-stop-start-") as td:
        t = Path(td)
        base = configure(t)
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [
            {
                "id": "session-before-stop",
                "name": "First",
                "start_utc": "2026-09-03T12:00:00+00:00",
                "end_utc": "2026-09-03T12:30:00+00:00",
                "active": False,
            },
            {
                "id": "session-after-start",
                "name": "Second",
                "start_utc": "2026-09-03T12:30:00+00:00",
                "end_utc": "",
                "active": True,
            },
        ])
        for stamp in ("2026-09-03T12:00:00+00:00", "2026-09-03T12:15:00+00:00", "2026-09-03T12:30:00+00:00", "2026-09-03T12:45:00+00:00"):
            write_empty_chunk(base, stamp)
        assert r.rebuild_replay_period_index(base)["ok"]
        periods = r.replay_periods(base)
        assert len(periods) == 2, periods
        assert [p["session_id"] for p in periods] == ["session-before-stop", "session-after-start"]


def test_watchdog_does_not_backfill_a_missed_historical_interval_on_restart() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i204-no-backfill-") as td:
        t = Path(td)
        base = configure(t)
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [{
            "id": "session-outage-i204", "name": "Outage test",
            "start_utc": "2026-09-03T12:00:00+00:00", "end_utc": "", "active": True,
        }])
        write_empty_chunk(base, "2026-09-03T12:00:00+00:00")
        assert r.rebuild_replay_period_index(base)["ok"]
        # Simulate the watchdog/server being absent for the 12:15 and 12:30
        # boundaries, then coming back during 12:45. Only the current interval is
        # created; genuine outage history must not be fabricated.
        out = r.ensure_recording_continuity_tick(r.dt.datetime.fromisoformat("2026-09-03T12:46:00+00:00"), base)
        assert out["chunk_created"] is True
        wait_checkpoint_threads()
        names = [p.name for p in r.all_chunk_files(base, force=True)]
        assert names == ["1200.jsonl.gz", "1245.jsonl.gz"], names


def test_i204_service_and_installer_contract() -> None:
    unit = (ROOT / "systemd" / "tak-replay-recorder.service").read_text()
    installer = (ROOT / "install.sh").read_text()
    cli = (ROOT / "app" / "tak_gateway_cli.py").read_text()
    assert "tak_gateway_replay_recorder.py" in unit
    assert "Restart=always" in unit
    assert "RestartSec=2" in unit
    assert "systemctl enable --now tak-replay-recorder.service" in installer
    assert "systemctl restart tak-replay-recorder.service" in installer
    assert '"tak-replay-recorder.service"' in cli


if __name__ == "__main__":
    test_watchdog_creates_every_current_quiet_interval_without_fake_events()
    test_same_active_session_splits_when_a_genuine_physical_interval_is_missing()
    test_real_stop_start_creates_two_periods_even_when_chunks_are_adjacent()
    test_watchdog_does_not_backfill_a_missed_historical_interval_on_restart()
    test_i204_service_and_installer_contract()
    print("TAK Gateway i204 Replay continuity tests passed")
