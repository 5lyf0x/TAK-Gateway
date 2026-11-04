#!/usr/bin/env python3
from __future__ import annotations

import gzip
import json
import tempfile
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
    r._replay_search_metrics_cache.clear()
    r._chunk_index_cache.clear()
    r._controller_periods_cache['signature'] = None
    r._controller_periods_cache['payload'] = None


def event(uid: str, when: str, stale: str = '2026-08-20T00:00:00Z') -> dict:
    return {
        'recorded_at': when,
        'source': 'adsb',
        'uid': uid,
        'cot_type': 'a-f-A',
        'cot': (
            f'<event version="2.0" uid="{uid}" type="a-f-A" time="{when}" start="{when}" stale="{stale}">'
            '<point lat="34" lon="-118" hae="0" ce="10" le="10"/>'
            f'<detail><contact callsign="{uid}"/></detail></event>'
        ),
    }


def chunk(base: Path, day: str, hhmm: str, rows: list[dict]) -> Path:
    p = base / day / f'{hhmm}.jsonl.gz'
    p.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(p, 'wt', encoding='utf-8') as stream:
        for row in rows:
            stream.write(json.dumps(row) + '\n')
    return p


def count_checkpoints(base: Path) -> int:
    key = r._replay_period_index_base_key(base)
    with r._replay_period_index_lock:
        c = r._replay_period_index_connect()
        try:
            return int(c.execute(
                'SELECT COUNT(*) FROM replay_state_checkpoints WHERE base_path=?', (key,)
            ).fetchone()[0] or 0)
        finally:
            c.close()


def make_recording(t: Path):
    base = t / 'replay'
    base.mkdir()
    configure(t)
    r.write_json(r.REPLAY_RECORDING_SESSIONS, [{
        'id': 'continuous-i199', 'name': 'Continuous',
        'start_utc': '2026-08-01T00:00:00Z', 'end_utc': '', 'active': True,
    }])
    chunk(base, '2026-08-01', '0000', [event('A', '2026-08-01T00:01:00Z')])
    chunk(base, '2026-08-01', '0015', [event('A', '2026-08-01T00:16:00Z')])
    chunk(base, '2026-08-01', '0030', [event('B', '2026-08-01T00:31:00Z')])
    chunk(base, '2026-08-01', '0045', [event('C', '2026-08-01T00:46:00Z')])
    assert r.rebuild_replay_period_index(base)['ok']
    period = r.replay_api_periods(base, scan=False)['periods'][0]
    assert r.rebuild_replay_state_checkpoints(base)['ok']
    assert count_checkpoints(base) >= 3
    return base, period


def test_transient_missing_period_bounds_never_prunes_checkpoint_table():
    with tempfile.TemporaryDirectory(prefix='takgw-i199-empty-ranges-') as td:
        t = Path(td)
        base, _period = make_recording(t)
        before = count_checkpoints(base)
        original = r.replay_periods
        r.replay_periods = lambda *args, **kwargs: []
        try:
            out = r._replay_state_prune_checkpoints(base)
        finally:
            r.replay_periods = original
        assert out['skipped'] is True and out['reason'] == 'active_period_bounds_unavailable', out
        assert count_checkpoints(base) == before, 'ambiguous/empty bounds must never delete checkpoints'


def test_prune_guard_refuses_to_zero_active_period_checkpoint_set():
    with tempfile.TemporaryDirectory(prefix='takgw-i199-zero-guard-') as td:
        t = Path(td)
        base, period = make_recording(t)
        before = count_checkpoints(base)
        fake = dict(period)
        fake['start_utc'] = '2026-08-02T00:00:00Z'
        fake['end_utc'] = '2026-08-02T01:00:00Z'
        fake['id'] = period['id']
        fake['stable_id'] = period['id']
        original = r.replay_periods
        r.replay_periods = lambda *args, **kwargs: [fake]
        try:
            out = r._replay_state_prune_checkpoints(base)
        finally:
            r.replay_periods = original
        assert out['guarded'] is True, out
        assert count_checkpoints(base) == before, 'guarded prune must rollback all deletes'


def test_obsolete_period_id_is_reassociated_by_unique_retained_time_range():
    with tempfile.TemporaryDirectory(prefix='takgw-i199-reassociate-') as td:
        t = Path(td)
        base, period = make_recording(t)
        key = r._replay_period_index_base_key(base)
        with r._replay_period_index_lock:
            c = r._replay_period_index_connect()
            try:
                c.execute(
                    "UPDATE replay_state_checkpoints SET period_id='rp-obsolete-i199' WHERE base_path=?",
                    (key,),
                )
                c.commit()
            finally:
                c.close()
        out = r._replay_state_prune_checkpoints(base)
        assert out['ok'] is True, out
        with r._replay_period_index_lock:
            c = r._replay_period_index_connect()
            try:
                rows = c.execute(
                    'SELECT DISTINCT period_id FROM replay_state_checkpoints WHERE base_path=?', (key,)
                ).fetchall()
            finally:
                c.close()
        assert {str(x['period_id']) for x in rows} == {period['id']}, rows


def test_legacy_empty_period_id_with_old_anchor_is_adopted_by_retained_timestamp():
    with tempfile.TemporaryDirectory(prefix='takgw-i199-legacy-anchor-') as td:
        t = Path(td)
        base, period = make_recording(t)
        key = r._replay_period_index_base_key(base)
        with r._replay_period_index_lock:
            c = r._replay_period_index_connect()
            try:
                c.execute(
                    "UPDATE replay_state_checkpoints SET period_id='', period_anchor_utc='2026-07-31T12:00:00Z' WHERE base_path=?",
                    (key,),
                )
                c.commit()
            finally:
                c.close()
        out = r._replay_state_prune_checkpoints(base)
        assert out['ok'] is True, out
        assert count_checkpoints(base) >= 3, out
        with r._replay_period_index_lock:
            c = r._replay_period_index_connect()
            try:
                ids = {str(x['period_id']) for x in c.execute(
                    'SELECT DISTINCT period_id FROM replay_state_checkpoints WHERE base_path=?', (key,)
                ).fetchall()}
            finally:
                c.close()
        assert ids == {period['id']}, ids


def test_ready_metadata_with_zero_rows_is_coverage_gap_and_jump_does_not_rebuild():
    with tempfile.TemporaryDirectory(prefix='takgw-i199-false-ready-') as td:
        t = Path(td)
        base, period = make_recording(t)
        key = r._replay_period_index_base_key(base)
        with r._replay_period_index_lock:
            c = r._replay_period_index_connect()
            try:
                c.execute('DELETE FROM replay_state_checkpoints WHERE base_path=?', (key,))
                r._replay_period_index_set_meta(
                    c, key,
                    state_checkpoints_state='ready',
                    state_checkpoints_progress_percent='100.0',
                    state_checkpoints_message='Replay state checkpoints ready. Pruned 1249 expired checkpoints.',
                )
                c.commit()
            finally:
                c.close()
        status = r.replay_maintenance_status(base)['state_checkpoints']
        assert status['state'] == 'coverage-gap', status
        assert status['ready'] is False and status['checkpoint_count'] == 0, status
        assert status['coverage']['period_count'] == 1, status
        out = r.replay_api_state(period['id'], '2026-08-01T00:46:00Z', base=base)
        assert out['ok'] is False and out['rebuilding'] is False, out
        assert out['reason'] == 'state_checkpoints_coverage_gap', out
        assert not r._replay_state_checkpoint_threads, 'Jump must not start checkpoint rebuild'


def test_failed_shadow_rebuild_preserves_live_checkpoint_generation():
    with tempfile.TemporaryDirectory(prefix='takgw-i199-shadow-fail-') as td:
        t = Path(td)
        base, _period = make_recording(t)
        before = count_checkpoints(base)
        original = r._replay_state_prepare_checkpoint
        calls = {'n': 0}

        def fail_after_first(*args, **kwargs):
            calls['n'] += 1
            if calls['n'] >= 2:
                raise RuntimeError('synthetic i199 rebuild failure')
            return original(*args, **kwargs)

        r._replay_state_prepare_checkpoint = fail_after_first
        try:
            try:
                r.rebuild_replay_state_checkpoints(base)
            except RuntimeError as exc:
                assert 'synthetic i199' in str(exc)
            else:
                raise AssertionError('synthetic rebuild failure did not propagate')
        finally:
            r._replay_state_prepare_checkpoint = original
        assert count_checkpoints(base) == before, 'failed shadow rebuild must preserve live generation'
        key = r._replay_period_index_base_key(base)
        with r._replay_period_index_lock:
            c = r._replay_period_index_connect()
            try:
                staged = int(c.execute(
                    'SELECT COUNT(*) FROM replay_state_checkpoints_staging WHERE base_path=?', (key,)
                ).fetchone()[0] or 0)
            finally:
                c.close()
        assert staged == 0, 'failed shadow generation should be cleaned up'


def test_successful_shadow_rebuild_publishes_complete_coverage_atomically():
    with tempfile.TemporaryDirectory(prefix='takgw-i199-shadow-ok-') as td:
        t = Path(td)
        base, period = make_recording(t)
        key = r._replay_period_index_base_key(base)
        with r._replay_period_index_lock:
            c = r._replay_period_index_connect()
            try:
                c.execute('DELETE FROM replay_state_checkpoints WHERE base_path=?', (key,))
                c.commit()
            finally:
                c.close()
        assert count_checkpoints(base) == 0
        out = r.rebuild_replay_state_checkpoints(base)
        assert out['ok'] is True and out['atomic_publish'] is True, out
        assert out['checkpoint_count'] >= 3, out
        status = r.replay_maintenance_status(base)['state_checkpoints']
        assert status['state'] == 'ready' and status['ready'] is True, status
        jump = r.replay_api_state(period['id'], '2026-08-01T00:46:00Z', base=base)
        assert jump['ok'] is True, jump


def test_full_14_day_loop_retention_keeps_ready_checkpoint_coverage_and_jump_works():
    import datetime as dt
    with tempfile.TemporaryDirectory(prefix='takgw-i199-14day-') as td:
        t = Path(td)
        base = t / 'replay'
        base.mkdir()
        configure(t)
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [{
            'id': 'continuous-14-day-i199', 'name': 'Continuous 14 Day',
            'start_utc': '2026-08-01T00:00:00Z', 'end_utc': '', 'active': True,
        }])
        physical = chunk(base, '2026-08-01', '0000', [event('A', '2026-08-01T00:01:00Z', stale='2026-09-01T00:00:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        period = r.replay_api_periods(base, scan=False)['periods'][0]
        pid = period['id']
        key = r._replay_period_index_base_key(base)
        origin = dt.datetime(2026, 8, 1, 0, 0, tzinfo=dt.timezone.utc)
        end = origin + dt.timedelta(days=14)

        # Expand the indexed logical window to an exact 14-day recording while
        # keeping one tiny physical fixture. Then seed the real SQLite checkpoint
        # table at the production 15-minute cadence: 1,345 snapshots inclusive.
        rel = r._replay_period_index_relative_path(physical, base)
        with r._replay_period_index_lock:
            c = r._replay_period_index_connect()
            try:
                c.execute('BEGIN IMMEDIATE')
                c.execute(
                    'UPDATE replay_chunks SET start_utc=?,end_utc=? WHERE base_path=? AND relative_path=?',
                    (r.api_iso(origin), r.api_iso(end), key, rel),
                )
                c.execute('DELETE FROM replay_state_checkpoints WHERE base_path=?', (key,))
                state = {}
                cp = origin
                while cp <= end:
                    r._replay_state_store_prebuilt_checkpoint(
                        c, key, r._replay_state_prepare_checkpoint(pid, origin, cp, state)
                    )
                    cp += dt.timedelta(seconds=r.REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS)
                c.commit()
            finally:
                c.close()
        r._replay_period_index_validation.clear()
        r._replay_period_identity_reconcile(base, r.replay_periods(base))
        r._replay_maintenance_set_state(base, 'state_checkpoint', 'ready', message='14-day fixture ready', progress_percent=100.0)
        before = count_checkpoints(base)
        assert before == 1345, before
        status = r.replay_maintenance_status(base)['state_checkpoints']
        assert status['ready'] is True and status['state'] == 'ready', status

        # Advance the rolling start boundary by exactly one production interval.
        new_start = origin + dt.timedelta(minutes=15)
        with r._replay_period_index_lock:
            c = r._replay_period_index_connect()
            try:
                c.execute(
                    'UPDATE replay_chunks SET start_utc=? WHERE base_path=? AND relative_path=?',
                    (r.api_iso(new_start), key, rel),
                )
                c.commit()
            finally:
                c.close()
        r._replay_period_index_validation.clear()
        out = r._replay_state_prune_checkpoints(base)
        assert out['ok'] is True, out
        after = count_checkpoints(base)
        assert after == 1344, (before, after, out)
        status2 = r.replay_maintenance_status(base)['state_checkpoints']
        assert status2['ready'] is True and status2['state'] == 'ready', status2
        assert status2['coverage']['largest_gap_seconds'] <= r.REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS, status2

        called = []
        original_start = r._start_replay_state_checkpoint_rebuild
        def forbidden(*args, **kwargs):
            called.append(True)
            raise AssertionError('14-day Jump attempted a full checkpoint rebuild')
        r._start_replay_state_checkpoint_rebuild = forbidden
        try:
            jump = r.replay_api_state(pid, '2026-08-13T12:01:00Z', base=base)
        finally:
            r._start_replay_state_checkpoint_rebuild = original_start
        assert jump['ok'] is True, jump
        assert jump['checkpoint_age_seconds'] <= r.REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS, jump
        assert not called
        assert count_checkpoints(base) == after


def test_i199_ui_marks_coverage_gap_as_error_not_ready():
    setup = (ROOT / 'app' / 'tak_gateway_setup_web.py').read_text(encoding='utf-8')
    assert "stateName === 'coverage-gap'" in setup
    assert "label:'COVERAGE GAP', cls:'error'" in setup


if __name__ == '__main__':
    test_transient_missing_period_bounds_never_prunes_checkpoint_table()
    test_prune_guard_refuses_to_zero_active_period_checkpoint_set()
    test_obsolete_period_id_is_reassociated_by_unique_retained_time_range()
    test_legacy_empty_period_id_with_old_anchor_is_adopted_by_retained_timestamp()
    test_ready_metadata_with_zero_rows_is_coverage_gap_and_jump_does_not_rebuild()
    test_failed_shadow_rebuild_preserves_live_checkpoint_generation()
    test_successful_shadow_rebuild_publishes_complete_coverage_atomically()
    test_full_14_day_loop_retention_keeps_ready_checkpoint_coverage_and_jump_works()
    test_i199_ui_marks_coverage_gap_as_error_not_ready()
    print('TAK Gateway i199 Replay checkpoint safety tests passed')
