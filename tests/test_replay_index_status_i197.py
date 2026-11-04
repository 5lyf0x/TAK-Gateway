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


def event(uid: str, when: str) -> dict:
    stale = '2026-08-12T00:00:00Z'
    return {
        'recorded_at': when,
        'source': 'adsb',
        'uid': uid,
        'cot_type': 'a-f-A',
        'cot': (
            f'<event version="2.0" uid="{uid}" type="a-f-A" time="{when}" start="{when}" stale="{stale}">'
            '<point lat="34" lon="-118" hae="0" ce="10" le="10"/>'
            f'<detail><contact callsign="UAL123"/><takgateway_adsb hex="A1B2C3" flight="UAL123" '
            'registration="N123AB" aircraft_type="B738" aircraft_desc="Boeing 737-800" '
            'operator="United Airlines" owner_operator="United Airlines"/></detail></event>'
        ),
    }


def test_replay_index_status_metrics_and_ui_contract() -> None:
    with tempfile.TemporaryDirectory(prefix='takgw-i197-index-status-') as td:
        t = Path(td)
        base = t / 'replay'
        base.mkdir()
        configure(t)
        path = base / '2026-08-11' / '0700.jsonl.gz'
        path.parent.mkdir(parents=True)
        with gzip.open(path, 'wt', encoding='utf-8') as stream:
            stream.write(json.dumps(event('adsb-A1B2C3', '2026-08-11T07:01:00Z')) + '\n')
        assert r.rebuild_replay_period_index(base)['ok']
        assert r.rebuild_replay_search_index(base)['ok']
        assert r.rebuild_replay_state_checkpoints(base)['ok']
        status = r.replay_maintenance_status(base)
        search = status['search_index']
        checkpoints = status['state_checkpoints']
        assert status['period_index_ready'] is True
        assert search['state'] == 'ready' and search['ready'] is True
        assert search['chunk_count'] == 1 and search['total_chunk_count'] == 1
        assert search['identity_count'] >= 1
        assert search['alias_count'] >= 3
        assert search['last_successful_at']
        assert checkpoints['state'] == 'ready' and checkpoints['ready'] is True
        assert checkpoints['checkpoint_count'] >= 1
        assert checkpoints['last_successful_at']

    setup = (ROOT / 'app' / 'tak_gateway_setup_web.py').read_text(encoding='utf-8')
    for marker in (
        'Replay Index Status', 'id="replayPeriodIndexState"', 'id="replaySearchIndexState"',
        'id="replayStateCheckpointState"', 'id="replaySearchAliasCount"',
        'id="replaySearchLastSuccessful"', 'function applyReplayMaintenanceStatus(status)',
        'applyReplayMaintenanceStatus(status);',
    ):
        assert marker in setup, marker
    assert setup.index('id="replayIndexStatusPanel"') < setup.index('class="replay-speed-box"')


if __name__ == '__main__':
    test_replay_index_status_metrics_and_ui_contract()
    print('TAK Gateway i197 Replay index status tests passed')
