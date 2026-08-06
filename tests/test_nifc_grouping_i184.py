#!/usr/bin/env python3
from pathlib import Path
import datetime as dt
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import tak_external_sources as ext


def feature(irwin, name, min_lon, min_lat, max_lon, max_lat, *, discovered=1722297600000, updated=None, hole=False):
    outer=[[min_lon,min_lat],[max_lon,min_lat],[max_lon,max_lat],[min_lon,max_lat],[min_lon,min_lat]]
    rings=[outer]
    if hole:
        dx=(max_lon-min_lon)*0.25; dy=(max_lat-min_lat)*0.25
        rings.append([[min_lon+dx,min_lat+dy],[max_lon-dx,min_lat+dy],[max_lon-dx,max_lat-dy],[min_lon+dx,max_lat-dy],[min_lon+dx,min_lat+dy]])
    if updated is None:
        updated = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    return {"type":"Feature","properties":{"poly_IRWINID":irwin,"poly_IncidentName":name,"attr_IncidentTypeCategory":"WF","attr_POOState":"CA","attr_FireDiscoveryDateTime":discovered,"poly_PolygonDateTime":updated},"geometry":{"type":"Polygon","coordinates":rings}}


def result_template():
    return {}


def test_overlap_and_containment_dissolve_to_one_incident_polygon_and_label():
    outer=feature('IRWIN-1','ROCK',-117.0,34.0,-116.98,34.02)
    inner=feature('IRWIN-1','ROCK',-116.995,34.005,-116.99,34.01)
    r=result_template()
    incidents=ext.build_nifc_grouped_incidents([outer,inner],34.01,-116.99,20,False,r)
    assert len(incidents)==1
    assert len(incidents[0]['components'])==1
    assert r['overlap_or_containment_parts_removed']==1
    assert r['labels_planned']==1
    assert incidents[0]['representative']


def test_nearby_separate_parts_remain_multipolygon_with_one_incident_label():
    a=feature('IRWIN-2','ROCK',-117.000,34.000,-116.997,34.003)
    b=feature('IRWIN-2','ROCK',-116.996,34.000,-116.993,34.003)
    r=result_template()
    incidents=ext.build_nifc_grouped_incidents([a,b],34.0,-117.0,20,False,r)
    assert len(incidents)==1
    assert len(incidents[0]['components'])==2
    assert incidents[0]['geometry'].geom_type=='MultiPolygon'
    assert r['labels_planned']==1
    assert r['nearby_labels_suppressed']==1
    rows=ext.build_nifc_grouped_candidates([a,b],34.0,-117.0,20,False,{})
    assert sum(1 for row in rows if row['label_visible'])==1


def test_distant_components_with_authoritative_same_incident_still_use_one_label():
    a=feature('IRWIN-3','ROCK',-117.000,34.000,-116.997,34.003)
    b=feature('IRWIN-3','ROCK',-116.900,34.000,-116.897,34.003)
    r=result_template()
    rows=ext.build_nifc_grouped_candidates([a,b],34.0,-117.0,20,False,r)
    assert len(rows)==2
    assert sum(1 for row in rows if row['label_visible'])==1
    assert r['distant_components_same_incident']>=1


def test_different_perimeter_ids_can_merge_by_cautious_incident_signature_and_proximity():
    a=feature('IRWIN-A','ROCK',-117.000,34.000,-116.997,34.003)
    b=feature('IRWIN-B','ROCK',-116.996,34.000,-116.993,34.003)
    incidents=ext.build_nifc_grouped_incidents([a,b],34.0,-117.0,20,False,{})
    assert len(incidents)==1


def test_same_name_different_incidents_remain_separate_when_distant():
    a=feature('IRWIN-A','ROCK',-117.000,34.000,-116.997,34.003)
    b=feature('IRWIN-B','ROCK',-116.600,34.000,-116.597,34.003)
    incidents=ext.build_nifc_grouped_incidents([a,b],34.0,-117.0,40,False,{})
    assert len(incidents)==2



def test_range_selects_feature_without_clipping_remote_multipolygon_parts():
    near=feature('IRWIN-RANGE','RANGE FIRE',-117.000,34.000,-116.997,34.003)
    remote=feature('IRWIN-RANGE','RANGE FIRE',-116.700,34.000,-116.697,34.003)
    multi={
        'type':'Feature',
        'properties':dict(near['properties']),
        'geometry':{'type':'MultiPolygon','coordinates':[[near['geometry']['coordinates'][0]],[remote['geometry']['coordinates'][0]]]},
    }
    r={}
    incidents=ext.build_nifc_grouped_incidents([multi],34.0,-117.0,2,False,r)
    assert len(incidents)==1
    assert len(incidents[0]['components'])==2
    assert r['source_features_selected_with_full_geometry']==1
    assert r['source_polygon_parts_received']==2

def test_holes_are_filled_in_gateway_and_transport_geometry():
    a=feature('IRWIN-4','ROCK',-117.000,34.000,-116.990,34.010,hole=True)
    r={}
    incident=ext.build_nifc_grouped_incidents([a],34.0,-117.0,20,False,r)[0]
    assert r['interior_rings_preserved']==0
    assert r['interior_holes_removed']>=1
    assert all(len(part.interiors)==0 for part in incident['components'])
    gateway=ext.nifc_incident_gateway_feature(incident,3600)
    assert gateway is not None
    assert gateway['geometry']['type']=='Polygon'
    assert len(gateway['geometry']['coordinates'])==1
    assert incident['transport_components']
    assert all(len(part.interiors)==0 for part in incident['transport_components'])
    assert r['transport_holes_omitted']==0
    row=ext.build_nifc_grouped_candidates([a],34.0,-117.0,20,False,{})[0]
    counters={'polygons_over_vertex_limit':0,'skipped_too_many_vertices':0,'skipped_invalid_geometry':0,'polygons_simplified':0,'polygon_vertices_removed_by_simplify':0}
    cot=ext.nifc_perimeter_to_cot(
        row['feature'],3600,row['distance'],row['ring'],row['part_index'],500,counters,
        representative=row['representative'],label_visible=True,part_count=row['part_count'],
        incident_key=row['incident_key'],incident_uid=row['incident_uid'],interior_ring_count=row['interior_ring_count'],
    )[0]
    assert 'gateway_data_component="true"' in cot
    action,normalized=ext._gateway_data_normalize_cot(cot)
    assert action=='ignore' and normalized is None


def test_sub_ten_acre_component_is_filtered_before_incident_assembly():
    large=feature('IRWIN-SMALL','SMALL FILTER',-117.000,34.000,-116.996,34.004)
    tiny=feature('IRWIN-SMALL','SMALL FILTER',-116.990,34.000,-116.989,34.001)
    r={}
    incidents=ext.build_nifc_grouped_incidents([large,tiny],34.0,-117.0,20,False,r)
    assert len(incidents)==1
    assert len(incidents[0]['components'])==1
    assert r['sub_10_acre_components_filtered']==1
    assert all(value >= ext.NIFC_MIN_COMPONENT_ACRES for value in incidents[0]['component_acres'])


def test_all_sub_ten_acre_components_omit_incident():
    tiny=feature('IRWIN-TINY','TINY FIRE',-117.000,34.000,-116.999,34.001)
    r={}
    incidents=ext.build_nifc_grouped_incidents([tiny],34.0,-117.0,20,False,r)
    assert incidents==[]
    assert r['sub_10_acre_components_filtered']==1
    assert r['incidents_omitted_under_10_acres']==1


def test_same_name_distinct_incidents_keep_geometry_but_only_largest_label():
    large=feature('IRWIN-NAME-A','ROCK',-117.000,34.000,-116.994,34.006)
    smaller=feature('IRWIN-NAME-B','ROCK',-116.800,34.000,-116.796,34.004)
    r={}
    incidents=ext.build_nifc_grouped_incidents([large,smaller],34.0,-117.0,30,False,r)
    assert len(incidents)==2
    assert sum(1 for item in incidents if item['label_visible'])==1
    labeled=next(item for item in incidents if item['label_visible'])
    assert labeled['largest_component_acres']==max(item['largest_component_acres'] for item in incidents)
    assert r['duplicate_labels_suppressed']==1


def test_process_publishes_one_gateway_object_per_incident_and_one_label(monkeypatch):
    a=feature('IRWIN-5','ROCK',-117.000,34.000,-116.997,34.003)
    b=feature('IRWIN-5','ROCK',-116.996,34.000,-116.993,34.003)
    monkeypatch.setattr(ext,'resolve_nifc_center',lambda cfg:(34.0,-117.0,'test',{}))
    monkeypatch.setattr(ext,'fetch_nifc_fire_perimeters',lambda *args:({'type':'FeatureCollection','features':[a,b]},'test-url','-118,33,-116,35'))
    monkeypatch.setattr(ext,'send_external_cot_with_retries',lambda cot,cfg,attempts,source_label:(True,'ok',1))
    monkeypatch.setattr(ext,'update_external_uid_registry',lambda *args,**kwargs:None)
    queued=[]
    monkeypatch.setattr(ext,'queue_gateway_data_nifc_snapshot',lambda features:queued.extend(features))
    monkeypatch.setattr(ext,'atomic_write_json',lambda *args,**kwargs:None)
    result=ext.process_nifc_fire_perimeters({
        'EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES':'20',
        'EXTSRC_NIFC_FIRE_PERIMETERS_MAX_FEATURES':'100',
        'EXTSRC_NIFC_FIRE_PERIMETERS_MAX_POLYGON_VERTICES':'500',
    })
    assert result['polygons_published']==2
    assert result['incidents_published']==1
    assert result['labels_planned']==1
    assert result['labels_published']==1
    assert result['gateway_data_incidents_published']==1
    assert len(queued)==1 and queued[0]['geometry']['type']=='MultiPolygon'


def test_partial_send_failure_preserves_registry_and_gateway_snapshot(monkeypatch):
    a=feature('IRWIN-6','ROCK',-117.000,34.000,-116.997,34.003)
    b=feature('IRWIN-6','ROCK',-116.996,34.000,-116.993,34.003)
    monkeypatch.setattr(ext,'resolve_nifc_center',lambda cfg:(34.0,-117.0,'test',{}))
    monkeypatch.setattr(ext,'fetch_nifc_fire_perimeters',lambda *args:({'type':'FeatureCollection','features':[a,b]},'test-url','bbox'))
    calls={'n':0}
    def send(*args,**kwargs):
        calls['n']+=1
        return (calls['n']==1,'ok' if calls['n']==1 else 'timed out',3 if calls['n']>1 else 1)
    monkeypatch.setattr(ext,'send_external_cot_with_retries',send)
    preserved=[]; updated=[]; queued=[]
    monkeypatch.setattr(ext,'preserve_external_uid_registry',lambda sid,result,reason:preserved.append(reason))
    monkeypatch.setattr(ext,'update_external_uid_registry',lambda *args,**kwargs:updated.append(True))
    monkeypatch.setattr(ext,'queue_gateway_data_nifc_snapshot',lambda features:queued.extend(features))
    monkeypatch.setattr(ext,'atomic_write_json',lambda *args,**kwargs:None)
    result=ext.process_nifc_fire_perimeters({'EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES':'20'})
    assert result['state']=='degraded'
    assert result['registry_cleanup_deletes_sent']==0 if 'registry_cleanup_deletes_sent' in result else True
    assert preserved==['partial-publication-failure']
    assert updated==[] and queued==[]


def test_suspicious_empty_requires_count_confirmation(monkeypatch):
    responses=[{'type':'FeatureCollection','features':[]},{'type':'FeatureCollection','features':[]},{'type':'FeatureCollection','features':[]}]
    monkeypatch.setattr(ext,'_nifc_http_get_json',lambda url,**kwargs: ({'count':0} if 'returnCountOnly' in url else responses.pop(0)))
    monkeypatch.setattr(ext.time,'sleep',lambda *_:None)
    data,_,_=ext.fetch_nifc_fire_perimeters(34,-117,20,False)
    assert data['features']==[]
    assert responses==[]


def test_shapely_unavailable_retains_prior_registry(monkeypatch):
    monkeypatch.setattr(ext,'SHAPELY_AVAILABLE',False)
    monkeypatch.setattr(ext,'SHAPELY_IMPORT_ERROR','missing')
    preserved=[]
    monkeypatch.setattr(ext,'preserve_external_uid_registry',lambda sid,result,reason:preserved.append(reason))
    result=ext.process_nifc_fire_perimeters({})
    assert result['state']=='degraded'
    assert result['last_known_good_retained'] is True
    assert preserved==['shapely-unavailable']


def test_process_same_name_incidents_publish_one_visible_label(monkeypatch):
    large=feature('IRWIN-PROC-A','ROCK',-117.000,34.000,-116.994,34.006)
    smaller=feature('IRWIN-PROC-B','ROCK',-116.800,34.000,-116.796,34.004)
    monkeypatch.setattr(ext,'resolve_nifc_center',lambda cfg:(34.0,-117.0,'test',{}))
    monkeypatch.setattr(ext,'fetch_nifc_fire_perimeters',lambda *args:({'type':'FeatureCollection','features':[large,smaller]},'test-url','bbox'))
    sent=[]
    monkeypatch.setattr(ext,'send_external_cot_with_retries',lambda cot,cfg,attempts,source_label:sent.append(cot) or (True,'ok',1))
    monkeypatch.setattr(ext,'update_external_uid_registry',lambda *args,**kwargs:None)
    queued=[]
    monkeypatch.setattr(ext,'queue_gateway_data_nifc_snapshot',lambda features:queued.extend(features))
    monkeypatch.setattr(ext,'atomic_write_json',lambda *args,**kwargs:None)
    result=ext.process_nifc_fire_perimeters({'EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES':'30'})
    assert result['incidents_published']==2
    assert result['labels_published']==1
    assert result['duplicate_labels_suppressed']==1
    assert sum('<contact callsign="NIFC Wildfire: ROCK"/>' in cot for cot in sent)==1
    assert len(queued)==2
    assert sum(bool(item['properties']['label_visible']) for item in queued)==1


def test_process_all_tiny_incidents_publishes_empty_success(monkeypatch):
    tiny=feature('IRWIN-PROC-TINY','TINY FIRE',-117.000,34.000,-116.999,34.001)
    monkeypatch.setattr(ext,'resolve_nifc_center',lambda cfg:(34.0,-117.0,'test',{}))
    monkeypatch.setattr(ext,'fetch_nifc_fire_perimeters',lambda *args:({'type':'FeatureCollection','features':[tiny]},'test-url','bbox'))
    sent=[]; updated=[]; queued=[]; preserved=[]
    monkeypatch.setattr(ext,'send_external_cot_with_retries',lambda cot,cfg,attempts,source_label:sent.append(cot) or (True,'ok',1))
    monkeypatch.setattr(ext,'update_external_uid_registry',lambda *args,**kwargs:updated.append(True))
    monkeypatch.setattr(ext,'queue_gateway_data_nifc_snapshot',lambda features:queued.extend(features))
    monkeypatch.setattr(ext,'preserve_external_uid_registry',lambda *args,**kwargs:preserved.append(True))
    monkeypatch.setattr(ext,'atomic_write_json',lambda *args,**kwargs:None)
    result=ext.process_nifc_fire_perimeters({'EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES':'20'})
    assert result['state']=='ok-no-perimeters'
    assert result['incidents_omitted_under_10_acres']==1
    assert result['polygons_published']==0
    assert sent==[] and queued==[] and preserved==[]
    assert updated==[True]
