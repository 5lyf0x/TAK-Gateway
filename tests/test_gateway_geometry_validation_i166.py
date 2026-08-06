#!/usr/bin/env python3
from __future__ import annotations
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'app'))
import tak_external_sources as ext

def feature(uid,geometry,source='nws_alerts'):
    return {'type':'Feature','id':uid,'geometry':geometry,'properties':{'uid':uid,'source':source}}

def test_exact_geojson_structure_contract():
    ring=[[0,0],[1,0],[1,1],[0,0]]
    assert ext._gateway_data_validate_feature(feature('ok',{'type':'Polygon','coordinates':[ring]}))[0]
    assert ext._gateway_data_validate_feature(feature('ok-multi',{'type':'MultiPolygon','coordinates':[[ring]]},'nifc_fire_perimeters'))[0]
    bad=[
      {'type':'Polygon','coordinates':[[ring]]},
      {'type':'Polygon','coordinates':[ring,[]]},
      {'type':'Polygon','coordinates':[[[0,0],[1,0],[0,0]]]},
      {'type':'Polygon','coordinates':[[[0,0],[1,0],[1,1],[0,1]]]},
      {'type':'Polygon','coordinates':[[[0,0],[1,0],[float('nan'),1],[0,0]]]},
      {'type':'Polygon','coordinates':[[['.',0],[1,0],[1,1],['.',0]]]},
      {'type':'MultiPolygon','coordinates':[ring]},
      {'type':'MultiPolygon','coordinates':[[[]]]},
    ]
    for index,geometry in enumerate(bad):
        valid,reason=ext._gateway_data_validate_feature(feature(f'bad-{index}',geometry))
        assert not valid,(index,reason)

def test_persisted_malformed_nws_objects_are_removed_individually():
    ext._GATEWAY_DATA_INVALID_REMOVED=0; ext._GATEWAY_DATA_DIRTY=False
    good=feature('GOOD',{'type':'Point','coordinates':[1,2]},'usgs_earthquakes')
    bad1=feature('TAKGATE-NWS-V39-POLY-53612E55DDD3D4D8',{'type':'Polygon','coordinates':[[[[0,0],[1,0],[1,1],[0,0]]]]})
    bad2=feature('TAKGATE-NWS-V39-POLY-8F422DA0AD2F53C4',{'type':'Polygon','coordinates':[[[0,0],[1,0],[1,1],[0,0]],[]]})
    state={'revision':10,'objects':{'GOOD':good,bad1['id']:bad1,bad2['id']:bad2},'deleted':[]}
    removed=ext._gateway_data_sanitize_state(state)
    assert removed==2
    assert list(state['objects'])==['GOOD']
    assert len(state['deleted'])==2
    assert ext._GATEWAY_DATA_DIRTY is True

if __name__=='__main__': test_exact_geojson_structure_contract(); test_persisted_malformed_nws_objects_are_removed_individually(); print('Gateway strict geometry validation i166 tests passed')
