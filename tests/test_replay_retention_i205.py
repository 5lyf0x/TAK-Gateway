#!/usr/bin/env python3
from __future__ import annotations

import gzip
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
        f'TAKGW_REPLAY_RECORDING_NAME="Retention test"\n'
        f'TAKGW_REPLAY_DIR="{base}"\n'
        'TAKGW_REPLAY_RETENTION="14D"\n'
        'TAKGW_REPLAY_MAX_DISK="0"\n'
        'TAKGW_REPLAY_MIN_FREE="0"\n'
    )
    r.replay_period_index_clear(base)
    return base


def write_empty_chunk(base: Path, when: r.dt.datetime) -> Path:
    path = r.chunk_path(base, when)
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wb"):
        pass
    return path


def test_14d_retention_is_wall_clock_not_accumulated_recorded_duration() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i205-retention-") as td:
        t = Path(td)
        base = configure(t)
        now = r.dt.datetime.fromisoformat("2026-09-03T14:07:00+00:00")
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [{
            "id": "session-i205-retention",
            "name": "Retention test",
            "start_utc": "2026-08-04T00:00:00+00:00",
            "end_utc": "",
            "active": True,
        }])

        # Sparse history spread across 30 wall-clock days. Under the legacy
        # accumulated-duration policy all of this could survive because only a
        # handful of 15-minute chunks existed.
        for days_ago in range(30, -1, -1):
            write_empty_chunk(base, now - r.dt.timedelta(days=days_ago))
        assert r.rebuild_replay_period_index(base)["ok"]
        assert len(r.replay_windows(base)) == 31

        out = r.cleanup_wall_clock_retention(base, 14 * 86400, now=now)
        keep_from = r.retention_keep_from(now, 14 * 86400)
        assert out["keep_from_utc"] == keep_from.isoformat(), out
        assert out["removed"] > 0, out

        windows = r.replay_windows(base)
        assert windows, windows
        starts = [r.ensure_utc(r.dt.datetime.fromisoformat(str(x["start_utc"]))) for x in windows]
        assert min(starts) >= keep_from, (min(starts), keep_from)
        assert max(starts) <= now, max(starts)
        # The filesystem and persistent index must agree after pruning.
        disk = {str(p) for p in r.all_chunk_files(base, force=True)}
        indexed = {str(x["path"]) for x in windows}
        assert disk == indexed, (disk - indexed, indexed - disk)


def test_retention_boundary_rounds_up_so_history_never_exceeds_configured_age() -> None:
    now = r.dt.datetime.fromisoformat("2026-09-03T14:07:33+00:00")
    keep = r.retention_keep_from(now, 14 * 86400)
    assert keep == r.dt.datetime.fromisoformat("2026-08-20T14:15:00+00:00")
    assert (now - keep).total_seconds() < 14 * 86400


def test_genuine_gap_splits_same_session_but_quiet_chunks_do_not() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i205-gap-") as td:
        t = Path(td)
        base = configure(t)
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [{
            "id": "session-i205-gap",
            "name": "Continuous until outage",
            "start_utc": "2026-09-03T12:00:00+00:00",
            "end_utc": "",
            "active": True,
        }])
        # 12:00 and 12:15 are explicit quiet intervals. 12:30 is genuinely
        # absent (watchdog/server outage). Recording resumes at 12:45.
        for stamp in ("2026-09-03T12:00:00+00:00", "2026-09-03T12:15:00+00:00", "2026-09-03T12:45:00+00:00", "2026-09-03T13:00:00+00:00"):
            write_empty_chunk(base, r.dt.datetime.fromisoformat(stamp))
        assert r.rebuild_replay_period_index(base)["ok"]
        periods = r.replay_periods(base)
        assert len(periods) == 2, periods
        assert [p["chunk_count"] for p in periods] == [2, 2], periods
        api = r.replay_api_periods(base)
        ids = [p["id"] for p in api["periods"]]
        assert len(ids) == 2 and len(set(ids)) == 2, ids


if __name__ == "__main__":
    test_14d_retention_is_wall_clock_not_accumulated_recorded_duration()
    test_retention_boundary_rounds_up_so_history_never_exceeds_configured_age()
    test_genuine_gap_splits_same_session_but_quiet_chunks_do_not()
    print("TAK Gateway i205 Replay retention tests passed")
