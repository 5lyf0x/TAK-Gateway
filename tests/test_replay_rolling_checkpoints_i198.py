#!/usr/bin/env python3
from __future__ import annotations
import gzip, json, tempfile, time
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import tak_gateway_replay as r

def configure(t: Path) -> None:
    r.REPLAY_PERIOD_INDEX_DB=t/'replay-period-index.sqlite3'
    r.REPLAY_PERIOD_INDEX_LOCK_FILE=t/'replay-period-index.rebuild.lock'
    r.REPLAY_PERIOD_METADATA=t/'replay-period-metadata.json'
    r.REPLAY_RECORDING_SESSIONS=t/'replay-recording-sessions.json'
    r.REPLAY_ENV=t/'replay.env'
    r._replay_period_index_schema_ready=False
    r._replay_period_index_validation.clear()
    r._replay_period_index_threads.clear()
    r._replay_search_index_threads.clear()
    r._replay_state_checkpoint_threads.clear()
    r._replay_search_metrics_cache.clear()
    r._chunk_index_cache.clear()
    r._controller_periods_cache['signature']=None
    r._controller_periods_cache['payload']=None

def event(uid, when, stale='2026-08-20T00:00:00Z'):
    return {
        'recorded_at':when,'source':'adsb','uid':uid,'cot_type':'a-f-A',
        'cot':f'<event version="2.0" uid="{uid}" type="a-f-A" time="{when}" start="{when}" stale="{stale}"><point lat="34" lon="-118" hae="0" ce="10" le="10"/><detail><contact callsign="{uid}"/></detail></event>'
    }

def chunk(base, day, hhmm, rows):
    p=base/day/f'{hhmm}.jsonl.gz'; p.parent.mkdir(parents=True,exist_ok=True)
    with gzip.open(p,'wt',encoding='utf-8') as s:
        for row in rows:s.write(json.dumps(row)+'\n')
    return p

def checkpoint_rows(base):
    key=r._replay_period_index_base_key(base)
    with r._replay_period_index_lock:
        c=r._replay_period_index_connect()
        try:
            return c.execute('SELECT period_id,period_anchor_utc,checkpoint_utc FROM replay_state_checkpoints WHERE base_path=? ORDER BY checkpoint_utc',(key,)).fetchall()
        finally:c.close()

def test_rolling_retention_preserves_retained_checkpoints_and_jump_does_not_rebuild():
    with tempfile.TemporaryDirectory(prefix='takgw-i198-roll-') as td:
        t=Path(td); base=t/'replay'; base.mkdir(); configure(t)
        r.write_json(r.REPLAY_RECORDING_SESSIONS,[{
            'id':'continuous-14-day','name':'Continuous',
            'start_utc':'2026-08-01T00:00:00Z','end_utc':'','active':True,
        }])
        p0=chunk(base,'2026-08-01','0000',[event('A','2026-08-01T00:01:00Z')])
        chunk(base,'2026-08-01','0015',[event('A','2026-08-01T00:16:00Z')])
        chunk(base,'2026-08-01','0030',[event('B','2026-08-01T00:31:00Z')])
        chunk(base,'2026-08-01','0045',[event('C','2026-08-01T00:46:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        period=r.replay_api_periods(base,scan=False)['periods'][0]
        pid=period['id']
        assert r.rebuild_replay_state_checkpoints(base)['ok']
        before=checkpoint_rows(base)
        assert len(before)>=3 and all(str(x['period_id'])==pid for x in before), before

        # Simulate rolling retention deleting only the oldest chunk.
        p0.unlink()
        r.replay_period_index_remove_paths([p0],base)
        period2=r.replay_api_periods(base,scan=False)['periods'][0]
        assert period2['id']==pid, (period,period2)
        after=checkpoint_rows(base)
        assert after, 'retention must never zero the surviving checkpoint set'
        assert len(after)<len(before), (len(before),len(after))
        assert min(str(x['checkpoint_utc']) for x in after) >= period2['start_utc']
        assert all(str(x['period_id'])==pid for x in after)

        # Jump deep inside retained data. It must read retained checkpoints and
        # must not launch a full checkpoint rebuild.
        called=[]
        original=r._start_replay_state_checkpoint_rebuild
        def forbidden(*args,**kwargs):
            called.append(True)
            raise AssertionError('Jump attempted a full checkpoint rebuild')
        r._start_replay_state_checkpoint_rebuild=forbidden
        try:
            out=r.replay_api_state(pid,'2026-08-01T00:46:00Z',base=base)
        finally:
            r._start_replay_state_checkpoint_rebuild=original
        assert out['ok'] is True, out
        assert not called
        assert checkpoint_rows(base), 'Jump must not clear checkpoints'

def test_rebuild_progress_resets_and_status_distinguishes_incremental_states():
    with tempfile.TemporaryDirectory(prefix='takgw-i198-state-') as td:
        t=Path(td); base=t/'replay'; base.mkdir(); configure(t)
        chunk(base,'2026-08-01','0000',[event('A','2026-08-01T00:01:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        r._replay_maintenance_set_state(base,'state_checkpoint','ready',message='done',progress_percent=100)
        r._replay_maintenance_set_state(base,'state_checkpoint','rebuilding',message='again')
        st=r.replay_maintenance_status(base)['state_checkpoints']
        assert st['progress_percent']==0.0, st
        r._replay_maintenance_set_state(base,'state_checkpoint','extending',message='tail')
        st=r.replay_maintenance_status(base)['state_checkpoints']
        assert st['state']=='extending', st
        r._replay_maintenance_set_state(base,'state_checkpoint','pruning',message='retention')
        st=r.replay_maintenance_status(base)['state_checkpoints']
        assert st['state']=='pruning', st

def test_replay_index_status_ui_distinguishes_incremental_checkpoint_maintenance():
    setup=(ROOT/'app'/'tak_gateway_setup_web.py').read_text(encoding='utf-8')
    assert "stateName === 'extending' || stateName === 'pruning'" in setup
    assert "checkpointRebuilding" in setup

if __name__=='__main__':
    test_rolling_retention_preserves_retained_checkpoints_and_jump_does_not_rebuild()
    test_rebuild_progress_resets_and_status_distinguishes_incremental_states()
    test_replay_index_status_ui_distinguishes_incremental_checkpoint_maintenance()
    print('TAK Gateway i198 rolling checkpoint tests passed')
