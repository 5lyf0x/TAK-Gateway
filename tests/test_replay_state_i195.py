#!/usr/bin/env python3
import datetime as dt
import gzip, json, tempfile
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import tak_gateway_replay as r


def configure(t):
    r.REPLAY_PERIOD_INDEX_DB=t/'replay-period-index.sqlite3'
    r.REPLAY_PERIOD_INDEX_LOCK_FILE=t/'replay-period-index.rebuild.lock'
    r.REPLAY_PERIOD_METADATA=t/'replay-period-metadata.json'
    r.REPLAY_RECORDING_SESSIONS=t/'replay-recording-sessions.json'
    r.REPLAY_ENV=t/'replay.env'
    r._replay_period_index_schema_ready=False
    r._replay_period_index_validation.clear(); r._replay_period_index_threads.clear(); r._replay_state_checkpoint_threads.clear()


def event(uid,when,lat,stale,source='adsb',typ='a-f-A'):
    return {'recorded_at':when,'source':source,'uid':uid,'cot_type':typ,'cot':f'<event version="2.0" uid="{uid}" type="{typ}" time="{when}" start="{when}" stale="{stale}"><point lat="{lat}" lon="-118" hae="0" ce="10" le="10"/><detail><contact callsign="{uid}"/></detail></event>'}


def chunk(base,day,hhmm,rows):
    p=base/day/f'{hhmm}.jsonl.gz'; p.parent.mkdir(parents=True,exist_ok=True)
    with gzip.open(p,'wt',encoding='utf-8') as f:
        for row in rows:f.write(json.dumps(row,separators=(',',':'))+'\n')


def test_checkpoint_state_lookup_is_bounded_and_honors_stale():
    with tempfile.TemporaryDirectory() as td:
        t=Path(td); base=t/'replay'; base.mkdir(); configure(t)
        # 45-minute recording with aircraft A updated each interval, B expiring at 12:20,
        # and C appearing after 12:30.
        chunk(base,'2026-08-10','1200',[
            event('A','2026-08-10T12:01:00Z',34.0,'2026-08-10T12:40:00Z'),
            event('B','2026-08-10T12:02:00Z',35.0,'2026-08-10T12:20:00Z')])
        chunk(base,'2026-08-10','1215',[event('A','2026-08-10T12:16:00Z',34.1,'2026-08-10T12:45:00Z')])
        chunk(base,'2026-08-10','1230',[
            event('A','2026-08-10T12:31:00Z',34.2,'2026-08-10T13:00:00Z'),
            event('C','2026-08-10T12:32:00Z',36.0,'2026-08-10T13:00:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        periods=r.replay_api_periods(base,scan=False)['periods']; assert len(periods)==1,periods
        pid=periods[0]['id']
        out=r.replay_api_state(pid,'2026-08-10T12:33:00Z',base=base)
        assert out['ok'],out
        assert out['checkpoint_age_seconds'] <= r.REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS, out
        ids={x['uid'] for x in out['events']}
        assert ids=={'A','C'},out
        assert out['delta_events_scanned'] <= 3,out
        assert out['read_only'] is True

        # State lookup must not replay from the beginning. The checkpoint used for
        # 12:33 should be at 12:30 and the gzip delta scan should start there.
        original=r.iter_records; calls=[]
        def tracked(start,end,base_arg=None):
            calls.append((start,end))
            yield from original(start,end,base_arg)
        r.iter_records=tracked
        try:
            out2=r.replay_api_state(pid,'2026-08-10T12:34:00Z',base=base)
        finally:r.iter_records=original
        assert out2['ok'] and calls
        assert min(x[0] for x in calls) >= dt.datetime(2026,8,10,12,30,tzinfo=dt.timezone.utc),calls


def test_unknown_period_and_out_of_range_fail_closed():
    with tempfile.TemporaryDirectory() as td:
        t=Path(td); base=t/'replay'; base.mkdir(); configure(t)
        chunk(base,'2026-08-10','1200',[event('A','2026-08-10T12:01:00Z',34,'2026-08-10T12:20:00Z')])
        assert r.rebuild_replay_period_index(base)['ok']
        pid=r.replay_api_periods(base,scan=False)['periods'][0]['id']
        assert not r.replay_api_state('bad','2026-08-10T12:01:00Z',base=base)['ok']
        assert not r.replay_api_state(pid,'2026-08-09T12:01:00Z',base=base)['ok']

if __name__=='__main__':
    test_checkpoint_state_lookup_is_bounded_and_honors_stale(); test_unknown_period_and_out_of_range_fail_closed(); print('TAK Gateway i195 Replay state-at-time checkpoint tests passed')
