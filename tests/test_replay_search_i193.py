#!/usr/bin/env python3
import gzip, json, tempfile
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import tak_gateway_replay as r


def event(uid, source, callsign, when, extra=''):
    return {
        'recorded_at': when,
        'source': source,
        'uid': uid,
        'cot_type': 'a-f-A' if source=='adsb' else 'a-f-G' if source=='eud_pli' else 'a-n-S-X-M',
        'cot': f'<event version="2.0" uid="{uid}" type="a-f-A" time="{when}" start="{when}" stale="2026-08-10T12:20:00Z"><point lat="34" lon="-118" hae="0" ce="10" le="10"/><detail><contact callsign="{callsign}"/>{extra}</detail></event>'
    }


def write_chunk(base, rows):
    p=base/'2026-08-10'/'1200.jsonl.gz'; p.parent.mkdir(parents=True,exist_ok=True)
    with gzip.open(p,'wt',encoding='utf-8') as f:
        for row in rows: f.write(json.dumps(row,separators=(',',':'))+'\n')
    return p


def main():
    with tempfile.TemporaryDirectory() as td:
        t=Path(td); base=t/'replay'; base.mkdir()
        r.REPLAY_PERIOD_INDEX_DB=t/'replay-period-index.sqlite3'
        r.REPLAY_PERIOD_INDEX_LOCK_FILE=t/'replay-period-index.rebuild.lock'
        r._replay_period_index_schema_ready=False
        r._replay_period_index_validation.clear()
        rows=[
            event('TAKGATE-ADSB-V31-A1B2C3','adsb','UAL123','2026-08-10T12:01:00Z','<takgateway_adsb hex="A1B2C3" flight="UAL123" registration="N123AB" aircraft_type="B738" aircraft_desc="Boeing 737-800" operator="United Airlines" owner_operator="United Airlines"/>'),
            event('TAKGATE-ADSB-V31-A1B2C3','adsb','UAL987','2026-08-10T12:09:00Z','<takgateway_adsb hex="A1B2C3" flight="UAL987" registration="N123AB" aircraft_type="B738" aircraft_desc="Boeing 737-800" operator="United Airlines" owner_operator="United Airlines"/>'),
            event('ANDROID-ABC','eud_pli','ALPHA 1','2026-08-10T12:04:00Z',''),
            event('TAKGW-AIS-123456789','ais','SEA WOLF','2026-08-10T12:05:00Z','<remarks>AIS Vessel\nName: SEA WOLF\nMMSI: 123456789\nCallsign: WDF123</remarks><takgateway_external source="ais_vessels"/>'),
        ]
        write_chunk(base,rows)
        rebuilt=r.rebuild_replay_period_index(base)
        assert rebuilt['ok'], rebuilt
        state=r._replay_period_index_validate_now(base)
        assert state['valid'] and state['search_ready'], state
        periods=r.replay_api_periods(base,scan=False)['periods']
        assert periods, periods
        pid=periods[0]['id']

        # Once the persistent search index is built, normal search must not reopen
        # or decompress the recorded gzip chunks.
        original_gzip_open = r.gzip.open
        def no_recording_scan(*args, **kwargs):
            raise AssertionError('Replay search attempted to scan a recording chunk instead of SQLite')
        r.gzip.open = no_recording_scan
        try:
            probe = r.replay_api_search(pid,'UAL123',base=base)
            assert probe['ok'] and probe['result_count'] >= 1, probe
        finally:
            r.gzip.open = original_gzip_open

        for query, field, uid in [
            ('UAL 123','flight','TAKGATE-ADSB-V31-A1B2C3'),
            ('a1-b2-c3','icao','TAKGATE-ADSB-V31-A1B2C3'),
            ('n123ab','registration','TAKGATE-ADSB-V31-A1B2C3'),
            ('United Air','owner_operator','TAKGATE-ADSB-V31-A1B2C3'),
            ('737800','aircraft_model','TAKGATE-ADSB-V31-A1B2C3'),
            ('alpha1','eud_callsign','ANDROID-ABC'),
            ('androidabc','eud_uid','ANDROID-ABC'),
            ('sea wolf','vessel_name','TAKGW-AIS-123456789'),
            ('wdf123','ais_callsign','TAKGW-AIS-123456789'),
        ]:
            out=r.replay_api_search(pid,query,base=base)
            assert out['ok'] and out['result_count']>=1, (query,out)
            top=out['results'][0]
            assert top['uid']==uid and top['matched_field']==field, (query,top)
            assert top['occurrences'] and top['occurrences'][0]['seek_utc'], top

        alias=r.replay_api_search(pid,'UAL987',base=base)['results'][0]
        assert 'UAL123' in alias['identifiers']['flight'] and 'UAL987' in alias['identifiers']['flight'], alias
        assert r.replay_api_search(pid,'123456789',base=base)['result_count']==0  # MMSI intentionally excluded.
        assert r.replay_api_search(pid,'IMO123',base=base)['result_count']==0
        short=r.replay_api_search(pid,'x',base=base)
        assert not short['ok']
        print('TAK Gateway i193 whole-recording Replay Search tests passed')

def test_replay_search_i193():
    main()


if __name__=='__main__': main()
