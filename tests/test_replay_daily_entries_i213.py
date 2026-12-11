#!/usr/bin/env python3
"""i213 Playback UI daily chunks, safe delete and stable Replay API tests."""
from __future__ import annotations
import datetime as dt
import importlib
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import tak_gateway_replay as replay
import tak_gateway_setup_web as web

UTC=dt.timezone.utc


def make_windows(tmp_path, start, count, hours=1):
    windows=[]
    for i in range(count):
        a=start+dt.timedelta(hours=i*hours)
        b=a+dt.timedelta(hours=hours)
        path=str(tmp_path/f'chunk{i:04}.gz')
        windows.append({'start_utc':a.isoformat(),'end_utc':b.isoformat(),'path':path,
                        'size_bytes':1234,'event_count':4,'sources':['eud_pli']})
    return windows


def make_parent(windows, name='10-19-2026 08:45'):
    a=windows[0]['start_utc']
    b=windows[-1]['end_utc']
    return {'start_utc':a,'end_utc':b,'start':'2026-10-19 08:45','end':'2026-11-02 08:45',
            'name':name,'size_bytes':sum(x['size_bytes'] for x in windows),
            'size_display':'1 MB','chunk_count':len(windows),
            'paths':[w['path'] for w in windows],'session_id':'test-session',
            'session_active':False}


def test_fourteen_day_recording_has_fourteen_chunk_safe_entries(tmp_path,monkeypatch):
    monkeypatch.setattr(replay,'period_metadata',lambda:{'daily_names':[]})
    monkeypatch.setattr(replay,'server_local_tz',lambda: UTC)
    start=dt.datetime(2026,10,19,8,45,tzinfo=UTC)
    windows=make_windows(tmp_path,start,336)
    parent=make_parent(windows)
    entries=replay.replay_daily_periods(tmp_path,[parent],windows)
    assert len(entries)==14
    assert all(p['duration_seconds']==86400 for p in entries)
    assert all(p['daily_chunk_safe'] for p in entries)
    assert all(p['chunk_count']==24 for p in entries)
    assert entries[0]['display_start']=='Oct 19 2026 08:45'
    assert entries[0]['display_end']=='Oct 20 2026 08:45'
    assert entries[0]['name']=='Oct 19 2026 08:45'
    assert entries[-1]['display_end']=='Nov 02 2026 08:45'
    assert len({path for p in entries for path in p['paths']})==len(windows)
    assert all(p['parent_start_utc']==parent['start_utc'] and p['parent_end_utc']==parent['end_utc'] for p in entries)


def test_partial_window_and_chunk_boundaries_no_shared_paths(tmp_path,monkeypatch):
    monkeypatch.setattr(replay,'period_metadata',lambda:{})
    start=dt.datetime(2026,1,1,19,32,tzinfo=UTC)
    windows=make_windows(tmp_path,start,8,hours=5)
    entries=replay.replay_daily_periods(tmp_path,[make_parent(windows,'Custom Name')],windows)
    assert len(entries)==2
    assert entries[0]['duration_seconds']==20*3600
    assert entries[1]['duration_seconds']==20*3600
    assert all(p['duration_seconds']<=86400 for p in entries)
    assert not set(entries[0]['paths']) & set(entries[1]['paths'])
    assert all(p['name']=='Custom Name' for p in entries)


def test_years_and_months_are_not_omitted_in_date_ranges(tmp_path,monkeypatch):
    monkeypatch.setattr(replay,'period_metadata',lambda:{})
    monkeypatch.setattr(replay,'server_local_tz',lambda: UTC)
    start=dt.datetime(2026,12,31,19,32,tzinfo=UTC)
    windows=make_windows(tmp_path,start,2,hours=12)
    x=replay.replay_daily_periods(tmp_path,[make_parent(windows)],windows)[0]
    assert x['display_start']=='Dec 31 2026 19:32'
    assert x['display_end']=='Jan 01 2027 19:32'
    assert x['display_start']+' - '+x['display_end']=='Dec 31 2026 19:32 - Jan 01 2027 19:32'


def test_delete_one_middle_day_preserves_adjacent_chunks(tmp_path,monkeypatch):
    start=dt.datetime(2026,1,1,8,45,tzinfo=UTC)
    windows=make_windows(tmp_path,start,6,hours=12)
    for w in windows: Path(w['path']).write_bytes(b'RECORDED_CHUNK')
    parent=make_parent(windows,'Preserve original name')
    monkeypatch.setattr(replay,'replay_periods',lambda base=None:[parent])
    monkeypatch.setattr(replay,'replay_windows',lambda base=None:windows)
    monkeypatch.setattr(replay,'REPLAY_PERIOD_METADATA',tmp_path/'metadata.json')
    monkeypatch.setattr(replay,'replay_period_index_remove_paths',lambda *a,**k:None)
    monkeypatch.setattr(replay,'replay_period_index_touch',lambda *a,**k:None)
    monkeypatch.setattr(replay,'invalidate_chunk_index',lambda *a,**k:None)
    monkeypatch.setattr(replay,'invalidate_controller_recordings_cache',lambda *a,**k:None)
    monkeypatch.setattr(replay,'write_status',lambda *a,**k:None)
    monkeypatch.setattr(replay,'_replay_cleanup_deleted_period_metadata',lambda *a,**k:pytest.fail('partial day must not clean parent metadata'))
    entries=replay.replay_daily_periods(tmp_path)
    assert len(entries)==3
    middle=entries[1]
    a=dt.datetime.fromisoformat(middle['start_utc'])
    b=dt.datetime.fromisoformat(middle['end_utc'])
    result=replay.delete_replay_daily_periods([(a,b)],tmp_path)
    assert result['entries_removed']==1
    assert result['chunks_removed']==2
    assert not Path(windows[2]['path']).exists()
    assert not Path(windows[3]['path']).exists()
    assert all(Path(windows[i]['path']).exists() for i in (0,1,4,5))


def test_delete_rejects_stale_selection_and_index_fallback(tmp_path,monkeypatch):
    start=dt.datetime(2026,1,1,8,45,tzinfo=UTC)
    windows=make_windows(tmp_path,start,6,hours=12)
    for w in windows: Path(w['path']).write_bytes(b'NO_DELETE')
    parent=make_parent(windows)
    monkeypatch.setattr(replay,'replay_periods',lambda base=None:[parent])
    monkeypatch.setattr(replay,'replay_windows',lambda base=None:windows)
    monkeypatch.setattr(replay,'REPLAY_PERIOD_METADATA',tmp_path/'metadata.json')
    a=start+dt.timedelta(hours=13)
    b=start+dt.timedelta(hours=35)
    with pytest.raises(ValueError,match='changed'):
        replay.delete_replay_daily_periods([(a,b)],tmp_path)
    assert all(Path(w['path']).exists() for w in windows)
    monkeypatch.setattr(replay,'replay_windows',lambda base=None:[])
    with pytest.raises(ValueError,match='index is incomplete'):
        replay.delete_replay_daily_periods([(start,start+dt.timedelta(hours=72))],tmp_path)
    assert all(Path(w['path']).exists() for w in windows)


def test_rename_daily_preserves_canonical_recording_name(tmp_path,monkeypatch):
    start=dt.datetime(2026,1,1,8,45,tzinfo=UTC)
    windows=make_windows(tmp_path,start,6,hours=12)
    parent=make_parent(windows,'Original Recording')
    monkeypatch.setattr(replay,'replay_periods',lambda base=None:[parent])
    monkeypatch.setattr(replay,'replay_windows',lambda base=None:windows)
    monkeypatch.setattr(replay,'REPLAY_PERIOD_METADATA',tmp_path/'metadata.json')
    monkeypatch.setattr(replay,'replay_period_index_touch',lambda *a,**k:None)
    middle=replay.replay_daily_periods(tmp_path)[1]
    a=dt.datetime.fromisoformat(middle['start_utc'])
    b=dt.datetime.fromisoformat(middle['end_utc'])
    out=replay.rename_replay_daily_period(a,b,'Day Two',tmp_path)
    assert out['ok']
    updated=replay.replay_daily_periods(tmp_path)
    assert [x['name'] for x in updated]==['Original Recording','Day Two','Original Recording']
    assert parent['name']=='Original Recording'


def test_ui_does_not_rewrite_public_replay_api_periods(monkeypatch):
    canonical={'periods':[{'start_utc':'2026-01-01T00:00:00+00:00'}], 'playback_active':False}
    monkeypatch.setattr(web,'replay_status_summary',lambda:canonical.copy())
    monkeypatch.setattr(web,'replay_daily_periods',lambda periods:[{'start_utc':'2026-01-02T00:00:00+00:00'}])
    monkeypatch.setattr(web,'read_json_file',lambda *a,**k:{})
    ui=web.replay_status_for_ui()
    assert ui['periods'][0]['start_utc'].startswith('2026-01-02')
    assert canonical['periods'][0]['start_utc'].startswith('2026-01-01')


def test_static_playback_contract():
    text=(ROOT/'app/tak_gateway_setup_web.py').read_text()
    assert '.replay-period-viewport { height:456px; min-height:456px; max-height:456px;' in text
    assert 'display_start' in text and 'display_end' in text
    assert "params.set('view', 'daily')" in text
    assert "fields.get(\"view\") == \"daily\"" in text
    assert 'data-parent-start-utc' in text and 'data-parent-end-utc' in text
    assert "groups.length !== 2 || mergeSelected.disabled" in text
