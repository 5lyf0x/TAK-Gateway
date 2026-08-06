#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import tak_external_sources as ext
import tak_gateway_setup_web as web


def test_refreshing_preserves_last_completed_result():
    payload={
        'last_completed':{'state':'publishing','message':'67 objects','features_published':67,'fetch_completed_at':'2026-07-30T16:00:00+00:00'},
        'refreshing':True,'refresh_state':'building','refresh_message':'Building polygons','refresh_started_at':'2026-07-30T16:01:00+00:00','worker_pid':123,
    }
    runtime=ext._source_worker_runtime(payload)
    assert runtime['state']=='publishing'
    assert runtime['features_published']==67
    assert runtime['refreshing'] is True
    assert runtime['refresh_state']=='building'


def test_refresh_failure_retains_completed_payload(tmp_path,monkeypatch):
    monkeypatch.setattr(ext,'EXTERNAL_WORKER_DIR',tmp_path)
    path=ext.source_worker_status_path('nifc_fire_perimeters')
    ext.atomic_write_json(path,{'last_completed':{'state':'publishing','features_published':15},'refreshing':True})
    ext._finalize_source_worker_status('nifc_fire_perimeters',{'state':'degraded','last_known_good_retained':True,'last_error':'transient empty','fetch_completed_at':'now'})
    payload=ext.read_json(path,{})
    assert payload['last_completed']['features_published']==15
    assert payload['last_completed_retained'] is True
    assert payload['last_refresh_error']=='transient empty'


def test_progress_file_is_independent_per_source(tmp_path,monkeypatch):
    monkeypatch.setattr(ext,'EXTERNAL_WORKER_DIR',tmp_path)
    monkeypatch.setattr(ext,'_WORKER_MODE',True)
    ext.publish_source_progress('nws_alerts',{'state':'building','message':'Raster build'}, {})
    payload=ext.read_json(ext.source_worker_status_path('nws_alerts'),{})
    assert payload['refreshing'] is True
    assert payload['refresh_state']=='building'
    assert not ext.source_worker_status_path('nifc_fire_perimeters').exists()


def test_web_header_shows_refresh_without_discarding_last_result():
    status={'sources':[{'id':'nifc_fire_perimeters','enabled':True,'state':'publishing','incidents_published':15,'features_published':15,'refreshing':True,'refresh_state':'building','refresh_started_at':'2026-07-30T16:00:00+00:00'}]}
    html=web.source_status_header_html(status,'nifc_fire_perimeters')
    assert 'REFRESHING' in html
    assert 'last completed result retained' in html


def test_all_live_sources_have_isolated_worker_spec_and_no_overlap_contract():
    assert set(ext.SOURCE_WORKER_SPECS)=={'usgs_earthquakes','nws_alerts','nifc_fire_perimeters','nasa_firms','ais_vessels','nhc_tropical'}
    source=(ROOT/'app/tak_external_sources.py').read_text()
    assert 'isolated-per-source-process-workers' in source
    assert 'if source_id in workers:' in source
    assert 'coordinator_responsive_during_nws_build' in source
    assert 'next_cycle_scheduled_from_completion' in source
    assert ext.source_worker_deadline('nifc_fire_perimeters') == 300
