#!/usr/bin/env python3
from __future__ import annotations

import gzip
import json
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import tak_gateway_replay as r


def configure(t: Path) -> None:
    r.REPLAY_PERIOD_INDEX_DB = t / 'replay-period-index.sqlite3'
    r.REPLAY_PERIOD_INDEX_LOCK_FILE = t / 'replay-period-index.rebuild.lock'
    r.REPLAY_PERIOD_METADATA = t / 'replay-period-metadata.json'
    r.REPLAY_RECORDING_SESSIONS = t / 'replay-recording-sessions.json'
    r.REPLAY_ENV = t / 'replay.env'
    r._replay_period_index_schema_ready = False
    r._replay_period_index_validation.clear()
    r._replay_period_index_threads.clear()
    r._replay_search_index_threads.clear()
    r._replay_state_checkpoint_threads.clear()
    r._chunk_index_cache.clear()
    r._controller_periods_cache['signature'] = None
    r._controller_periods_cache['payload'] = None


def event(uid: str, when: str, stale: str = '2026-08-11T00:00:00Z') -> dict:
    return {
        'recorded_at': when,
        'source': 'adsb',
        'uid': uid,
        'cot_type': 'a-f-A',
        'cot': (
            f'<event version="2.0" uid="{uid}" type="a-f-A" time="{when}" '
            f'start="{when}" stale="{stale}"><point lat="34" lon="-118" hae="0" ce="10" le="10"/>'
            f'<detail><contact callsign="UAL123"/><takgateway_adsb hex="A1B2C3" flight="UAL123" '
            f'registration="N123AB" aircraft_type="B738" aircraft_desc="Boeing 737-800" '
            f'operator="United Airlines" owner_operator="United Airlines"/></detail></event>'
        ),
    }


def write_chunk(base: Path, day: str, hhmm: str, rows: list[dict]) -> Path:
    path = base / day / f'{hhmm}.jsonl.gz'
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, 'wt', encoding='utf-8') as stream:
        for row in rows:
            stream.write(json.dumps(row, separators=(',', ':')) + '\n')
    return path


def wait_thread_map(mapping: dict, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        threads = list(mapping.values())
        if not any(t and t.is_alive() for t in threads):
            return
        time.sleep(0.02)
    raise AssertionError('Replay maintenance thread did not finish')


def test_periods_remain_fast_while_checkpoint_compression_is_slow_and_state_returns_503_style_not_ready() -> None:
    with tempfile.TemporaryDirectory(prefix='takgw-i196-maint-') as td:
        t = Path(td); base = t / 'replay'; base.mkdir(); configure(t)
        write_chunk(base, '2026-08-10', '1200', [event('A', '2026-08-10T12:01:00Z')])
        write_chunk(base, '2026-08-10', '1215', [event('A', '2026-08-10T12:16:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        periods = r.replay_api_periods(base, scan=False)['periods']
        assert len(periods) == 1
        pid = periods[0]['id']

        # Force a supplemental state-index rebuild while deliberately stalling
        # checkpoint serialization/compression. This work must not hold the
        # lightweight period-index lock or block /periods.
        base_key = r._replay_period_index_base_key(base)
        with r._replay_period_index_lock:
            conn = r._replay_period_index_connect()
            try:
                conn.execute('DELETE FROM replay_state_checkpoints WHERE base_path=?', (base_key,))
                r._replay_period_index_set_meta(
                    conn, base_key,
                    state_checkpoints_state='queued',
                    state_checkpoints_message='test slow checkpoint maintenance',
                )
                conn.commit()
            finally:
                conn.close()

        entered = threading.Event(); release = threading.Event()
        original_prepare = r._replay_state_prepare_checkpoint

        def slow_prepare(period_id, anchor, checkpoint, state):
            entered.set()
            assert release.wait(5.0), 'test did not release slow checkpoint compression'
            return original_prepare(period_id, anchor, checkpoint, state)

        r._replay_state_prepare_checkpoint = slow_prepare
        try:
            started = r._start_replay_state_checkpoint_rebuild(base)
            assert started['started'] is True, started
            assert entered.wait(3.0), 'checkpoint rebuild did not reach compression stage'

            before = time.monotonic()
            listing = r.replay_api_periods(base, scan=False)
            elapsed = time.monotonic() - before
            assert listing['ok'] and listing['period_count'] == 1, listing
            assert elapsed < 1.0, f'/periods blocked for {elapsed:.3f}s behind checkpoint work'
            maint = listing['maintenance']
            assert maint['period_index_ready'] is True
            assert maint['state_checkpoints']['state'] in ('queued', 'rebuilding')

            # /state must fail quickly and explicitly while the supplemental
            # index is preparing. It must not queue a second checkpoint owner.
            current_thread = r._replay_state_checkpoint_threads.get(base_key)
            before = time.monotonic()
            state = r.replay_api_state(pid, '2026-08-10T12:16:00Z', base=base)
            elapsed = time.monotonic() - before
            assert state['ok'] is False and state['rebuilding'] is True, state
            assert state['reason'] == 'state_checkpoints_rebuilding', state
            assert 'preparing' in state['error'].lower(), state
            assert elapsed < 1.0, f'/state did not fail fast ({elapsed:.3f}s)'
            assert r._replay_state_checkpoint_threads.get(base_key) is current_thread
        finally:
            release.set()
            r._replay_state_prepare_checkpoint = original_prepare
            wait_thread_map(r._replay_state_checkpoint_threads)

        ready = r.replay_maintenance_status(base)
        assert ready['state_checkpoints']['state'] == 'ready', ready
        out = r.replay_api_state(pid, '2026-08-10T12:16:00Z', base=base)
        assert out['ok'] is True, out


def test_persistent_period_identity_survives_rebuild_start_boundary_shift() -> None:
    with tempfile.TemporaryDirectory(prefix='takgw-i196-id-') as td:
        t = Path(td); base = t / 'replay'; base.mkdir(); configure(t)
        # Give the logical recording durable session lineage independent of its
        # current first chunk boundary.
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [{
            'id': 'session-i196-stable', 'name': 'Long investigation',
            'start_utc': '2026-08-10T11:50:00Z', 'end_utc': '2026-08-10T13:00:00Z',
            'active': False,
        }])
        path = write_chunk(base, '2026-08-10', '1200', [event('A', '2026-08-10T12:01:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        original = r.replay_api_periods(base, scan=False)['periods'][0]
        original_id = original['id']
        original_legacy = original['legacy_id']

        # Reconciliation can legitimately refine the first chunk boundary. Keep
        # the same durable recording session, but replace the first 12:00 chunk
        # with a 12:05 chunk -- well outside the old +/-2 second tolerance.
        path.unlink()
        write_chunk(base, '2026-08-10', '1205', [event('A', '2026-08-10T12:06:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        current = r.replay_api_periods(base, scan=False)['periods'][0]
        assert current['start_utc'] != original['start_utc']
        assert current['id'] == original_id, (original, current)
        assert original_id in current['aliases']
        assert original_legacy in current['aliases']

        resolved = r._replay_period_resolve(original_id, base)
        assert resolved and resolved['stable_id'] == original_id, resolved
        resolved_legacy = r._replay_period_resolve(original_legacy, base)
        assert resolved_legacy and resolved_legacy['stable_id'] == original_id, resolved_legacy


def test_automatic_period_repair_releases_rebuild_lease_before_supplemental_maintenance() -> None:
    with tempfile.TemporaryDirectory(prefix='takgw-i196-decouple-') as td:
        t = Path(td); base = t / 'replay'; base.mkdir(); configure(t)
        write_chunk(base, '2026-08-10', '1200', [event('A', '2026-08-10T12:01:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']

        # Make the lightweight index incomplete so automatic repair is required.
        base_key = r._replay_period_index_base_key(base)
        with r._replay_period_index_lock:
            conn = r._replay_period_index_connect()
            try:
                conn.execute('DELETE FROM replay_chunks WHERE base_path=?', (base_key,))
                conn.commit()
            finally:
                conn.close()
        r._replay_period_index_validation.clear()

        maintenance_entered = threading.Event(); release = threading.Event()
        orig_search = r.rebuild_replay_search_index
        orig_state = r.rebuild_replay_state_checkpoints

        def slow_search(base_arg=None):
            maintenance_entered.set()
            assert release.wait(5.0)
            return orig_search(base_arg)

        def slow_state(base_arg=None):
            maintenance_entered.set()
            assert release.wait(5.0)
            return orig_state(base_arg)

        r.rebuild_replay_search_index = slow_search
        r.rebuild_replay_state_checkpoints = slow_state
        try:
            started = r.start_replay_period_index_rebuild(base, requested_by='test-i196')
            assert started['started'] is True, started
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                idx = r.replay_period_index_status(base)
                if idx.get('ready') and not idx.get('rebuild_in_progress') and maintenance_entered.is_set():
                    break
                time.sleep(0.02)
            else:
                raise AssertionError(f'period index did not become independently ready: {r.replay_period_index_status(base)}')

            before = time.monotonic()
            listing = r.replay_api_periods(base, scan=False)
            elapsed = time.monotonic() - before
            assert listing['ok'] and listing['index']['ready'] is True, listing
            assert elapsed < 1.0, elapsed
            assert listing['maintenance']['state_checkpoints']['running'] or listing['maintenance']['search_index']['running']
        finally:
            release.set()
            r.rebuild_replay_search_index = orig_search
            r.rebuild_replay_state_checkpoints = orig_state
            wait_thread_map(r._replay_search_index_threads)
            wait_thread_map(r._replay_state_checkpoint_threads)


if __name__ == '__main__':
    test_periods_remain_fast_while_checkpoint_compression_is_slow_and_state_returns_503_style_not_ready()
    test_persistent_period_identity_survives_rebuild_start_boundary_shift()
    test_automatic_period_repair_releases_rebuild_lease_before_supplemental_maintenance()
    print('TAK Gateway i196 Replay maintenance/identity tests passed')
