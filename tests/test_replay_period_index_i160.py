#!/usr/bin/env python3
from __future__ import annotations

import gzip
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_gateway_replay as replay


def write_chunk(base: Path, day: str, hhmm: str, records: list[dict]) -> Path:
    path = base / day / f"{hhmm}.jsonl.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        for row in records:
            stream.write(json.dumps(row, sort_keys=True) + "\n")
    return path


def reset_index(db: Path) -> None:
    replay.REPLAY_PERIOD_INDEX_DB = db
    replay.REPLAY_PERIOD_INDEX_LOCK_FILE = db.with_suffix(".rebuild.lock")
    replay._replay_period_index_schema_ready = False
    replay._replay_period_index_validation.clear()
    replay._replay_period_index_threads.clear()
    replay._chunk_index_cache.clear()


def test_persistent_index_and_fast_periods() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i160-replay-") as td:
        root = Path(td)
        base = root / "replay"
        db = root / "replay-index.sqlite3"
        reset_index(db)
        first = write_chunk(base, "2026-07-21", "1200", [
            {"recorded_at": "2026-07-21T12:00:02Z", "source": "adsb", "uid": "A", "cot": "<event/>"},
            {"recorded_at": "2026-07-21T12:01:02Z", "source": "nhc", "uid": "B", "cot": "<event/>"},
        ])
        second = write_chunk(base, "2026-07-21", "1215", [
            {"recorded_at": "2026-07-21T12:16:02Z", "source": "nws", "uid": "C", "cot": "<event/>"},
        ])
        result = replay.rebuild_replay_period_index(base)
        assert result["ok"] is True, result
        assert result["chunks_indexed"] == 2, result
        status = replay.replay_period_index_status(base)
        assert status["ready"] is True and status["chunk_count"] == 2, status

        # The request path must not read gzip files or enumerate/stat the archive.
        original_gzip_open = replay.gzip.open
        original_all_chunks = replay.all_chunk_files
        try:
            replay.gzip.open = lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("gzip scan in /periods"))
            replay.all_chunk_files = lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("filesystem scan in /periods"))
            started = time.perf_counter()
            payload = replay.replay_api_periods(base)
            elapsed = time.perf_counter() - started
        finally:
            replay.gzip.open = original_gzip_open
            replay.all_chunk_files = original_all_chunks
        assert payload["ok"] is True, payload
        assert payload["period_count"] == 1, payload
        period = payload["periods"][0]
        assert period["chunk_count"] == 2, period
        assert period["event_count"] == 3, period
        assert period["sources"] == ["adsb", "nhc", "nws"], period
        assert elapsed < 0.25, elapsed

        # Incremental append updates the existing row without a rebuild.
        with gzip.open(first, "at", encoding="utf-8") as stream:
            stream.write(json.dumps({
                "recorded_at": "2026-07-21T12:02:02Z", "source": "ais", "uid": "D", "cot": "<event/>"
            }) + "\n")
        replay.replay_period_index_record_event(first, base, "2026-07-21T12:02:02Z", "ais")
        payload = replay.replay_api_periods(base)
        period = payload["periods"][0]
        assert period["event_count"] == 4, period
        assert period["sources"] == ["adsb", "ais", "nhc", "nws"], period

        # Explicit deletion immediately removes the row and period totals.
        second.unlink()
        replay.replay_period_index_remove_paths([second], base)
        payload = replay.replay_api_periods(base)
        assert payload["periods"][0]["chunk_count"] == 1, payload
        assert "nws" not in payload["periods"][0]["sources"], payload


def test_startup_validation_discovers_unindexed_and_stale_chunks() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i160-repair-") as td:
        root = Path(td)
        base = root / "replay"
        db = root / "replay-index.sqlite3"
        reset_index(db)
        old = write_chunk(base, "2026-07-21", "1200", [
            {"recorded_at": "2026-07-21T12:00:00Z", "source": "adsb", "uid": "A", "cot": "<event/>"}
        ])
        assert replay.rebuild_replay_period_index(base)["ok"]
        new = write_chunk(base, "2026-07-21", "1215", [
            {"recorded_at": "2026-07-21T12:15:00Z", "source": "nhc", "uid": "B", "cot": "<event/>"}
        ])
        old.unlink()
        state = replay.ensure_replay_period_index(base, background=False, force_validate=True)
        assert state["valid"] is True and state["index_count"] == 1, state
        payload = replay.replay_api_periods(base)
        assert payload["periods"][0]["sources"] == ["nhc"], payload
        assert payload["periods"][0]["chunk_count"] == 1, payload
        assert new.exists()


if __name__ == "__main__":
    test_persistent_index_and_fast_periods()
    test_startup_validation_discovers_unindexed_and_stale_chunks()
    print("Replay period index i160 tests passed")
