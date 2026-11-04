#!/usr/bin/env python3
import datetime as dt
import gzip
import json
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import tak_gateway_replay as r


def event(uid, callsign, when, flight=''):
    extra = f'<takgateway_adsb hex="A1B2C3" flight="{flight or callsign}" registration="N123AB" aircraft_type="B738" aircraft_desc="Boeing 737-800" operator="United Airlines" owner_operator="United Airlines"/>'
    return {
        'recorded_at': when,
        'source': 'adsb',
        'uid': uid,
        'cot_type': 'a-f-A',
        'cot': f'<event version="2.0" uid="{uid}" type="a-f-A" time="{when}" start="{when}" stale="2026-08-10T16:30:00Z"><point lat="34" lon="-118" hae="0" ce="10" le="10"/><detail><contact callsign="{callsign}"/>{extra}</detail></event>',
    }


def write_chunk(base: Path, hhmm: str, rows):
    path = base / '2026-08-10' / f'{hhmm}.jsonl.gz'
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        for row in rows:
            f.write(json.dumps(row, separators=(',', ':')) + '\n')
    return path


def configure_temp(r, t: Path):
    r.REPLAY_PERIOD_INDEX_DB = t / 'replay-period-index.sqlite3'
    r.REPLAY_PERIOD_INDEX_LOCK_FILE = t / 'replay-period-index.rebuild.lock'
    r.REPLAY_PERIOD_METADATA = t / 'replay-period-metadata.json'
    r.REPLAY_RECORDING_SESSIONS = t / 'replay-recording-sessions.json'
    r.REPLAY_ENV = t / 'replay.env'
    r._replay_period_index_schema_ready = False
    r._replay_period_index_validation.clear()
    r._replay_period_index_threads.clear()
    r._controller_periods_cache['signature'] = None
    r._controller_periods_cache['payload'] = None


def test_stable_period_identity_survives_growth_and_legacy_ids():
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        base = t / 'replay'
        base.mkdir()
        configure_temp(r, t)

        write_chunk(base, '1200', [event('TAKGATE-ADSB-V31-A1B2C3', 'UAL123', '2026-08-10T12:01:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        first = r.replay_api_periods(base, scan=False)['periods']
        assert len(first) == 1, first
        original = first[0]
        stable_id = original['id']
        old_legacy_id = original['legacy_id']
        assert stable_id.startswith('rp-') and stable_id == original['stable_id']

        # Grow the selected logical recording after TAK Map already retained its ID.
        write_chunk(base, '1215', [event('TAKGATE-ADSB-V31-A1B2C3', 'UAL987', '2026-08-10T12:16:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        grown = r.replay_api_periods(base, scan=False)['periods']
        assert len(grown) == 1, grown
        assert grown[0]['id'] == stable_id
        assert grown[0]['legacy_id'] != old_legacy_id

        # Search with both the original stable i194 ID and the stale i193 ID.
        stable_search = r.replay_api_search(stable_id, 'UAL987', base=base)
        legacy_search = r.replay_api_search(old_legacy_id, 'UAL987', base=base)
        assert stable_search['ok'] and stable_search['result_count'] == 1, stable_search
        assert legacy_search['ok'] and legacy_search['result_count'] == 1, legacy_search
        assert stable_search['period_id'] == stable_id
        assert legacy_search['period_id'] == stable_id
        assert legacy_search['requested_period_id'] == old_legacy_id

        # A repaired/contracted end boundary also keeps the same stable identity.
        (base / '2026-08-10' / '1215.jsonl.gz').unlink()
        assert r.rebuild_replay_period_index(base)['ok']
        contracted = r.replay_api_periods(base, scan=False)['periods']
        assert contracted[0]['id'] == stable_id
        resolved = r._replay_period_resolve(grown[0]['legacy_id'], base)
        assert resolved and resolved['stable_id'] == stable_id

        # Unknown/malformed IDs fail closed.
        assert r._replay_period_resolve('not-a-period', base) is None
        assert not r.replay_api_search('not-a-period', 'UAL123', base=base)['ok']


def test_period_resolution_does_not_leak_to_nearby_recording_and_survives_merge():
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        base = t / 'replay'
        base.mkdir()
        configure_temp(r, t)

        write_chunk(base, '1200', [event('TAKGATE-ADSB-V31-A1B2C3', 'UAL123', '2026-08-10T12:01:00Z')])
        write_chunk(base, '1300', [event('TAKGATE-ADSB-V31-D4E5F6', 'SWA2245', '2026-08-10T13:01:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        periods = r.replay_api_periods(base, scan=False)['periods']
        assert len(periods) == 2, periods
        first, second = periods
        second_stable = second['id']
        second_legacy = second['legacy_id']

        # A nearby but different legacy start cannot resolve to either period.
        bogus = r.replay_api_period_id('2026-08-10T12:59:00Z', '2026-08-10T13:10:00Z')
        assert r._replay_period_resolve(bogus, base) is None

        # Explicit user merge may legitimately absorb a previously selected period.
        merge = {
            'start_utc': first['start_utc'],
            'end_utc': second['end_utc'],
            'name': 'Merged investigation',
            'gap_seconds': 2700,
        }
        r.write_json(r.REPLAY_PERIOD_METADATA, {'renames': [], 'merges': [merge]})
        merged = r.replay_api_periods(base, scan=False)['periods']
        assert len(merged) == 1, merged
        resolved_stable = r._replay_period_resolve(second_stable, base)
        resolved_legacy = r._replay_period_resolve(second_legacy, base)
        assert resolved_stable and resolved_legacy
        assert r.api_iso(resolved_stable['start_utc']) == r.api_iso(merged[0]['start_utc'])
        assert r.api_iso(resolved_legacy['start_utc']) == r.api_iso(merged[0]['start_utc'])
        out = r.replay_api_search(second_stable, 'SWA2245', base=base)
        assert out['ok'] and out['result_count'] == 1, out


def run_all():
    test_stable_period_identity_survives_growth_and_legacy_ids()
    test_period_resolution_does_not_leak_to_nearby_recording_and_survives_merge()


if __name__ == '__main__':
    run_all()
    print('TAK Gateway i194 stable Replay period identity tests passed')
