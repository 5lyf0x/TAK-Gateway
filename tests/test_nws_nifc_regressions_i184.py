#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import tak_external_sources as ext


def square_feature(uid='NWS-1'):
    return {
      'type':'Feature',
      'id':uid,
      'properties':{
        'id':uid,'event':'Red Flag Warning','severity':'Severe','sent':'2026-07-30T18:00:00Z',
        'expires':'2026-07-31T18:00:00Z','headline':'Test warning','description':'Test',
      },
      'geometry':{'type':'Polygon','coordinates':[[[-117.01,34.00],[-117.00,34.00],[-117.00,34.01],[-117.01,34.01],[-117.01,34.00]]]},
    }


def test_nws_successful_publication_branch_has_no_undefined_candidate(monkeypatch):
    monkeypatch.setattr(ext,'resolve_adsb_center',lambda **kwargs:(34.0,-117.0,'test'))
    monkeypatch.setattr(ext,'fetch_nws_active_alerts',lambda:{'type':'FeatureCollection','features':[square_feature()]})
    monkeypatch.setattr(ext,'send_external_cot',lambda cot,cfg:(True,'ok'))
    monkeypatch.setattr(ext,'update_external_uid_registry',lambda *args,**kwargs:None)
    monkeypatch.setattr(ext,'send_external_cot_with_retries',lambda *args,**kwargs:(True,'ok',1))
    monkeypatch.setattr(ext,'publish_source_progress',lambda *args,**kwargs:None)
    result=ext.process_nws_alerts({
      'EXTSRC_NWS_ALERTS_RANGE_MILES':'100',
      'EXTSRC_NWS_ALERTS_MIN_SEVERITY':'Advisory',
      'EXTSRC_NWS_ALERTS_MAX_FEATURES':'10',
      'EXTSRC_NWS_ALERTS_MERGE_POLYGONS':'false',
      'EXTSRC_NWS_ALERTS_MERGE_ACROSS_ALERTS':'false',
      'EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE':'full-original-shape',
    })
    assert result['features_published'] >= 1
    assert result['labels_published'] >= 1
    assert 'candidate' not in result.get('last_error','')


def test_hole_transport_uses_one_outer_shell_not_triangulation():
    polygon=ext.ShapelyPolygon(
      [(-117,34),(-116.9,34),(-116.9,34.1),(-117,34.1),(-117,34)],
      [[(-116.98,34.02),(-116.92,34.02),(-116.92,34.08),(-116.98,34.08),(-116.98,34.02)]],
    )
    result={}
    parts=ext.nifc_hole_free_transport_parts(polygon,result)
    assert len(parts)==1
    assert len(parts[0].interiors)==0
    assert result['transport_holes_omitted']==1
    assert result['transport_hole_free_parts']==1


def test_nifc_transport_budget_blocks_publication_and_retains_lkg(monkeypatch):
    feature=square_feature('FIRE-1')
    feature['properties'].update({
      'poly_IRWINID':'IRWIN-1','poly_IncidentName':'TEST FIRE','attr_IncidentTypeCategory':'WF','attr_POOState':'CA',
      'poly_PolygonDateTime':int(ext.dt.datetime.now(ext.dt.timezone.utc).timestamp()*1000),
    })
    components=[]
    for i in range(ext.NIFC_MAX_TRANSPORT_COMPONENTS_PER_INCIDENT+1):
        x=-117+(i*0.001)
        components.append(ext.ShapelyPolygon([(x,34),(x+0.0005,34),(x+0.0005,34.0005),(x,34.0005),(x,34)]))
    incident={
      'incident_key':'irwin:test','incident_uid':'TAKGATE-NIFC-TEST','feature':feature,
      'geometry':ext.ShapelyMultiPolygon(components),'components':components,'transport_components':components,
      'representative':(34,-117),'distance':0,'merged_source_features':1,'merged_source_polygon_parts':len(components),
    }
    monkeypatch.setattr(ext,'resolve_nifc_center',lambda cfg:(34,-117,'test',{}))
    monkeypatch.setattr(ext,'fetch_nifc_fire_perimeters',lambda *args:({'type':'FeatureCollection','features':[feature]},'url','bbox'))
    monkeypatch.setattr(ext,'build_nifc_grouped_incidents',lambda *args:[incident])
    sent=[]; preserved=[]
    monkeypatch.setattr(ext,'send_external_cot_with_retries',lambda *args,**kwargs:sent.append(True) or (True,'ok',1))
    monkeypatch.setattr(ext,'preserve_external_uid_registry',lambda sid,result,reason:preserved.append(reason))
    monkeypatch.setattr(ext,'publish_source_progress',lambda *args,**kwargs:None)
    monkeypatch.setattr(ext,'atomic_write_json',lambda *args,**kwargs:None)
    result=ext.process_nifc_fire_perimeters({'EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES':'20'})
    assert result['state']=='degraded'
    assert result['transport_budget_exceeded'] is True
    assert result['last_known_good_retained'] is True
    assert sent==[]
    assert preserved==['transport-budget-exceeded']


def test_wfigs_rate_limit_retry_honors_retry_after(monkeypatch):
    calls={'n':0}; sleeps=[]
    def getter(url,**kwargs):
        calls['n']+=1
        if calls['n']==1:
            raise ext.NIFCRateLimitError('429',retry_after=12)
        return {'type':'FeatureCollection','features':[square_feature('FIRE')]}
    monkeypatch.setattr(ext,'_nifc_http_get_json',getter)
    monkeypatch.setattr(ext.time,'sleep',lambda seconds:sleeps.append(seconds))
    monkeypatch.setattr(ext.random,'uniform',lambda a,b:1.0)
    data,_,_=ext.fetch_nifc_fire_perimeters(34,-117,20,False)
    assert data['features']
    assert sleeps==[12]
