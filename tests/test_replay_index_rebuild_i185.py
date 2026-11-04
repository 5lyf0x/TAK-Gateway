#!/usr/bin/env python3
from __future__ import annotations

import fcntl
import gzip
import json
import multiprocessing as mp
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_gateway_replay as replay


def write_chunk(base: Path, day: str, hhmm: str, uid: str) -> Path:
    path = base / day / f"{hhmm}.jsonl.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        stream.write(json.dumps({
            "recorded_at": f"{day}T{hhmm[:2]}:{hhmm[2:]}:01Z",
            "source": "adsb",
            "uid": uid,
            "cot": "<event/>",
        }) + "\n")
    return path


def reset_index(root: Path) -> tuple[Path, Path]:
    db = root / "replay-period-index.sqlite3"
    lock = root / "replay-period-index.rebuild.lock"
    replay.REPLAY_PERIOD_INDEX_DB = db
    replay.REPLAY_PERIOD_INDEX_LOCK_FILE = lock
    replay._replay_period_index_schema_ready = False
    replay._replay_period_index_validation.clear()
    replay._replay_period_index_threads.clear()
    replay._replay_search_index_threads.clear()
    replay._replay_state_checkpoint_threads.clear()
    replay._chunk_index_cache.clear()
    return db, lock


def wait_for_rebuild(base: Path, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        last = replay.replay_period_index_status(base)
        if not last.get("rebuild_in_progress"):
            return last
        time.sleep(0.03)
    raise AssertionError(f"Replay index rebuild did not finish: {last}")




def wait_for_maintenance(base: Path, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        last = replay.replay_maintenance_status(base)
        search_running = bool((last.get("search_index") or {}).get("running"))
        state_running = bool((last.get("state_checkpoints") or {}).get("running"))
        if not search_running and not state_running:
            return last
        time.sleep(0.03)
    raise AssertionError(f"Replay supplemental maintenance did not finish: {last}")

def test_incomplete_index_is_repaired_atomically_and_second_request_is_not_queued() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i185-replay-repair-") as td:
        root = Path(td)
        base = root / "replay"
        db, _lock = reset_index(root)
        for idx, hhmm in enumerate(("1200", "1215", "1230", "1245", "1300", "1315", "1330", "1345")):
            write_chunk(base, "2026-07-21", hhmm, f"UID-{idx}")

        initial = replay.rebuild_replay_period_index(base, requested_by="test-initial")
        assert initial["ok"] and initial["chunks_indexed"] == 8, initial

        conn = sqlite3.connect(str(db))
        try:
            conn.execute(
                "DELETE FROM replay_chunks WHERE relative_path < ?",
                ("2026-07-21/1300.jsonl.gz",),
            )
            conn.execute(
                "INSERT OR REPLACE INTO replay_index_meta(base_path,key,value) VALUES(?,?,?)",
                (str(base.resolve()), "state", "ready"),
            )
            conn.commit()
            assert conn.execute("SELECT COUNT(*) FROM replay_chunks").fetchone()[0] == 4
        finally:
            conn.close()

        state = replay._replay_period_index_validate_now(base)
        assert state["valid"] is False
        assert state["missing_count"] == 4, state

        scan_started = threading.Event()
        release_scan = threading.Event()
        original_scan = replay._scan_replay_chunk_for_index

        def slow_scan(path: Path, scan_base: Path):
            scan_started.set()
            assert release_scan.wait(5.0), "test did not release rebuild scanner"
            return original_scan(path, scan_base)

        replay._scan_replay_chunk_for_index = slow_scan
        try:
            started = replay.start_replay_period_index_rebuild(base, requested_by="test-web")
            assert started["ok"] and started["started"] is True, started
            assert scan_started.wait(3.0)

            duplicate = replay.start_replay_period_index_rebuild(base, requested_by="test-duplicate")
            assert duplicate["ok"] is True
            assert duplicate["started"] is False
            assert duplicate["already_in_progress"] is True
            assert duplicate["message"] == "Rebuild already in progress."

            # The old index remains untouched while the replacement is staged.
            conn = sqlite3.connect(str(db))
            try:
                assert conn.execute("SELECT COUNT(*) FROM replay_chunks").fetchone()[0] == 4
            finally:
                conn.close()

            # Recording can create and incrementally index a new chunk while the
            # staged rebuild is still scanning the historical archive.
            live = write_chunk(base, "2026-07-21", "1400", "UID-LIVE")
            replay.replay_period_index_record_event(
                live, base, "2026-07-21T14:00:01Z", "adsb"
            )

            release_scan.set()
            finished = wait_for_rebuild(base)
            wait_for_maintenance(base)
        finally:
            release_scan.set()
            replay._scan_replay_chunk_for_index = original_scan

        assert finished["state"] == "ready", finished
        assert finished["chunk_count"] == 9, finished
        physical, indexed = replay._replay_period_index_path_sets(base)
        assert physical == indexed
        assert len(indexed) == 9


def _hold_external_flock(lock_path: str, ready: mp.Event, release: mp.Event) -> None:
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        stream.seek(0)
        stream.truncate()
        stream.write(json.dumps({"pid": 99999, "requested_by": "other-process"}) + "\n")
        stream.flush()
        ready.set()
        release.wait(10.0)
        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def test_cross_process_lock_rejects_duplicate_without_queueing() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i185-replay-lock-") as td:
        root = Path(td)
        base = root / "replay"
        _db, lock = reset_index(root)
        base.mkdir(parents=True, exist_ok=True)
        ctx = mp.get_context("spawn")
        ready = ctx.Event()
        release = ctx.Event()
        proc = ctx.Process(target=_hold_external_flock, args=(str(lock), ready, release))
        proc.start()
        try:
            assert ready.wait(5.0)
            result = replay.start_replay_period_index_rebuild(base, requested_by="web-ui")
            assert result["ok"] is True
            assert result["started"] is False
            assert result["already_in_progress"] is True
            assert result["message"] == "Rebuild already in progress."
        finally:
            release.set()
            proc.join(5.0)
            if proc.is_alive():
                proc.terminate()
                proc.join(2.0)
        assert proc.exitcode == 0
