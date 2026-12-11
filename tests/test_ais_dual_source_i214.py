#!/usr/bin/env python3
"""Deterministic offline dual AIS integration fixtures; no public sockets required."""
from __future__ import annotations
import sys, time, unittest
from pathlib import Path
from unittest.mock import patch
APP=Path(__file__).resolve().parents[1]/'app'
sys.path.insert(0, str(APP))
import tak_gateway_ais_fusion as fusion
import tak_external_sources as ext

MMSI='311000397'

def position(lat=33.7, lon=-118.2, name='OVATION OF THE SEAS'):
    return {'mmsi':MMSI, 'lat':lat,'lon':lon,'sog':10.5,'cog':145.0,'ship_name':name}

class DualAIS(unittest.TestCase):
    def test_mmsi_validation(self):
        self.assertEqual(fusion.valid_mmsi(311000397), MMSI)
        self.assertEqual(fusion.valid_mmsi('000000001'), '000000001')
        self.assertFalse(fusion.valid_mmsi('12345-789'))
        self.assertFalse(fusion.valid_mmsi('000000000'))

    def test_openwaters_subscribe(self):
        s=ext._ais_provider_subscription('openwaters', {}, [[[33.0,-119.0],[34.0,-118.0]]])
        self.assertEqual(s['bbox'], [[33.,-119.,34.,-118.]])
        self.assertTrue(s['snapshot'])

    def test_two_provider_one_record_freshest_position_wins(self):
        t=time.time()-25
        state=fusion.AisFusionState()
        state.absorb('aisstream',position(),None,t,'PositionReport', 'aisstream')
        state.absorb('openwaters',position(34.,-118.2),None,t-2,'PositionReport','aishub')
        state.absorb('openwaters',position(33.8,-118.25),None,t+2,'PositionReport','aishub')
        state.absorb('aisstream',position(34.2,-118.2),None,t+2,'PositionReport','aisstream')
        vessels,stats=state.view(600)
        self.assertEqual(len(vessels),1)
        self.assertEqual(vessels[MMSI]['lat'],33.8)
        self.assertEqual(vessels[MMSI]['_position_provider'],'openwaters')
        self.assertEqual(set(vessels[MMSI]['_provider_seen']),{'aisstream','openwaters'})
        self.assertGreaterEqual(stats['aisstream']['duplicates'],1)

    def test_static_data_does_not_move_position(self):
        state=fusion.AisFusionState(); t=time.time()-20
        state.absorb('aisstream',position(name=''),None,t,'PositionReport')
        state.absorb('openwaters',None,{'mmsi':MMSI,'ship_name':'OVATION OF THE SEAS','ais_type_code':60},t+10,'ShipStaticData')
        vessel=state.view(600)[0][MMSI]
        self.assertEqual(vessel['ship_name'],'OVATION OF THE SEAS')
        self.assertEqual(vessel['ais_type_code'],60)
        self.assertEqual(vessel['lat'],33.7)

    def test_stale_positions_expire_even_if_static_is_recent(self):
        state=fusion.AisFusionState(); now=time.time()
        state.absorb('aisstream',position(),None,now-1000,'PositionReport')
        state.absorb('openwaters',None,{'mmsi':MMSI,'ship_name':'OVATION'},now-1,'ShipStaticData')
        self.assertFalse(state.view(600)[0])

    def test_provider_disconnect_does_not_clear_recent_position(self):
        state=fusion.AisFusionState();now=time.time()
        state.absorb('aisstream',position(),None,now-15,'PositionReport')
        state.source_state('aisstream',connected=False,state='scheduled-idle')
        self.assertEqual(len(state.view(600)[0]),1)

    def test_restart_preserves_journal_and_freshness(self):
        state=fusion.AisFusionState();t=time.time()-30
        state.absorb('aisstream',position(),None,t,'PositionReport')
        restored=fusion.AisFusionState(state.disk_snapshot())
        self.assertEqual(restored.view(600)[0][MMSI]['lat'],33.7)
        self.assertEqual(len(fusion.AisFusionState({'saved_at':'2026-01-01','vessels':{MMSI:position()}}).view(600)[0]),0)

    def test_aisstream_and_class_b_extraction(self):
        for mtype in ('PositionReport','StandardClassBPositionReport','ExtendedClassBPositionReport'):
            report={'UserID':311000397,'Latitude':33.7,'Longitude':-118.2,'Sog':10.8}
            ev={'MessageType':mtype,'Message':{mtype:report},'MetaData':{'MMSI':311000397,'time_utc':'2026-11-07T07:47:01Z'}}
            self.assertEqual(ext.aisstream_extract_vessel(ev)['mmsi'],MMSI)

    def test_openwaters_envelope_and_static(self):
        state=fusion.AisFusionState()
        t=__import__('datetime').datetime.fromtimestamp(time.time()-800, __import__('datetime').timezone.utc).isoformat()
        m={'type':'event','mmsi':311000397,'msg_type':'PositionReport','time':t,'lat':33.7,'lon':-118.2,
           'source':'aishub','message':{'UserID':311000397,'Sog':10.8}}
        ext._ais_inbound('openwaters',m,state)
        # historical message outside TTL should not be treated as current
        self.assertFalse(state.view(600)[0]);self.assertEqual(len(state.entries),1)

    def test_cached_preloaded_path_has_no_legacy_aisstream_fetch(self):
        cfg={'EXTSRC_AIS_VESSELS_API_KEY':'', 'EXTSRC_AIS_VESSELS_MAX_FEATURES':'1000',
             'EXTSRC_AIS_VESSELS_STALE_MINUTES':'10','EXTSRC_AIS_VESSELS_FILTER':'all'}
        with patch.object(ext,'resolve_adsb_center',return_value=(33.7,-118.2,'test')), \
             patch.object(ext,'read_ais_watchlist',return_value=[]), \
             patch.object(ext,'send_external_cot',return_value=(True,'')), \
             patch.object(ext,'update_external_uid_registry'), \
             patch.object(ext,'write_ais_live_state'), \
             patch.object(ext,'ais_record_connection_success',side_effect=AssertionError('old cache overwrite')), \
             patch.object(ext,'fetch_aisstream_vessels',side_effect=AssertionError('old fetch')):
             result=ext.process_ais_vessels(cfg, {MMSI:position()}, {'openwaters':{'connected':True}})
        self.assertEqual(result['vessels_received'],1)
        self.assertEqual(result['vessels_published'],1)

if __name__=='__main__': unittest.main()
