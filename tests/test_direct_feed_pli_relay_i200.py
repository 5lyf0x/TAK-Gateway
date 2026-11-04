#!/usr/bin/env python3
from pathlib import Path
import sys
import time
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import tak_direct_feed as direct

TAKRIG_PLI = b'<event version="2.0" uid="TAK-RIG-A7F2" type="a-f-G-E-V-C-J-M" how="m-g" time="2026-08-13T22:00:00Z" start="2026-08-13T22:00:00Z" stale="2026-08-13T22:00:30Z"><point lat="34.100000" lon="-117.200000" hae="100" ce="4" le="5"/><detail><takv device="Test" platform="TAK Rig" version="0.18.1-r33-r1"/><contact callsign="RIG-1" endpoint="*:-1:stcp"/><uid Droid="RIG-1"/><__group role="Team Member" name="Cyan"/><track course="90" speed="5"/></detail></event>'
HEARTBEAT = b'<event version="2.0" uid="TAK-RIG-A7F2-ping" type="t-x-c-t" how="m-g"><point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/><detail/></event>'
STATIC_POINT = b'<event version="2.0" uid="POINT-1" type="a-f-G-E-V-C-J-M" how="h-e"><point lat="34.1" lon="-117.2" hae="0" ce="5" le="5"/><detail><contact callsign="POINT-1"/></detail></event>'

class FakeSocket:
    def __init__(self):
        self.sent=[]
        self.shutdown_called=False
    def sendall(self,data): self.sent.append(bytes(data))
    def shutdown(self,*_a): self.shutdown_called=True
    def close(self): pass


def reset_state():
    with direct.clients_lock:
        direct.clients.clear(); direct.client_peers.clear()
    with direct.eud_pli_cache_lock:
        direct.eud_pli_cache.clear()
    for key in (
        "eud_pli_cache_count","eud_pli_learned_count","eud_pli_relay_count",
        "eud_pli_replay_count","eud_pli_expired_count","eud_pli_rejected_count",
        "eud_pli_playback_suppressed_count",
    ):
        direct.stats[key]=0


def test_tak_rig_jeep_pli_relays_to_other_client_without_sender_echo(monkeypatch):
    reset_state()
    source=FakeSocket(); other=FakeSocket()
    with direct.clients_lock:
        direct.clients.update((source,other))
        direct.client_peers[source]="10.0.0.10:1000"; direct.client_peers[other]="10.0.0.11:1001"
    monkeypatch.setattr(direct,"update_eud_position",lambda pos:{"accepted":True})
    monkeypatch.setattr(direct,"record_cot",lambda *_a,**_k:False)
    monkeypatch.setattr(direct,"playback_active",lambda:False)
    result=direct.process_eud_pli_relay(TAKRIG_PLI,"10.0.0.10:1000",source)
    assert result is True
    assert source.sent == []
    assert len(other.sent) == 1
    root=ET.fromstring(other.sent[0].decode().strip())
    assert root.attrib["uid"] == "TAK-RIG-A7F2"
    assert root.attrib["type"] == "a-f-G-E-V-C-J-M"
    assert direct.stats["eud_pli_cache_count"] == 1
    assert direct.stats["eud_pli_relay_count"] == 1


def test_heartbeat_and_static_point_are_not_eud_pli(monkeypatch):
    reset_state(); source=FakeSocket(); other=FakeSocket()
    with direct.clients_lock: direct.clients.update((source,other))
    monkeypatch.setattr(direct,"update_eud_position",lambda pos:{"accepted":True})
    assert direct.process_eud_pli_relay(HEARTBEAT,"peer",source) is None
    assert direct.process_eud_pli_relay(STATIC_POINT,"peer",source) is None
    assert source.sent == [] and other.sent == []
    assert direct.eud_pli_cache == {}


def test_cached_pli_seeds_new_client_with_refreshed_stale(monkeypatch):
    reset_state(); source=FakeSocket(); newcomer=FakeSocket()
    with direct.clients_lock: direct.clients.update((source,newcomer))
    with direct.eud_pli_cache_lock:
        direct.eud_pli_cache["TAK-RIG-A7F2"]={
            "raw":TAKRIG_PLI,"uid":"TAK-RIG-A7F2","callsign":"RIG-1","type":"a-f-G-E-V-C-J-M",
            "last_seen":time.monotonic(),"sender_conn":source,"peer":"peer",
        }
    monkeypatch.setattr(direct,"playback_active",lambda:False)
    sent=direct.replay_cached_eud_pli_to_client(newcomer)
    assert sent == 1 and len(newcomer.sent) == 1
    root=ET.fromstring(newcomer.sent[0].decode().strip())
    assert root.attrib["type"] == "a-f-G-E-V-C-J-M"
    assert root.attrib["stale"] > root.attrib["time"]


def test_relay_recognizes_pli_but_suppresses_live_delivery_during_replay(monkeypatch):
    reset_state(); source=FakeSocket(); other=FakeSocket()
    with direct.clients_lock: direct.clients.update((source,other))
    monkeypatch.setattr(direct,"update_eud_position",lambda pos:{"accepted":True})
    monkeypatch.setattr(direct,"record_cot",lambda *_a,**_k:False)
    monkeypatch.setattr(direct,"playback_active",lambda:True)
    assert direct.process_eud_pli_relay(TAKRIG_PLI,"peer",source) is True
    assert other.sent == []
    assert direct.stats["eud_pli_playback_suppressed_count"] == 1


def test_security_config_keeps_general_inbound_off_while_pli_relay_defaults_on():
    direct_example=(ROOT/'examples/direct-feed.env.example').read_text()
    setup=(ROOT/'app/tak_gateway_setup_web.py').read_text()
    assert 'DIRECT_FEED_ALLOW_INBOUND_COT="false"' in direct_example
    assert 'DIRECT_FEED_EUD_PLI_RELAY_ENABLE="true"' in direct_example
    assert '"DIRECT_FEED_ALLOW_INBOUND_COT": "false"' in setup
    assert 'DIRECT_FEED_EUD_PLI_RELAY_ENABLE' in setup
    assert 'handle_takgate_command' not in (ROOT/'app/tak_direct_feed.py').read_text()


def test_handle_client_frames_plain_tcp_and_relays_tak_rig_pli(monkeypatch):
    import socket
    import threading
    reset_state()
    source_client, source_server = socket.socketpair()
    target_client, target_server = socket.socketpair()
    target_client.settimeout(2.0)
    monkeypatch.setattr(direct, "update_eud_position", lambda pos: {"accepted": True})
    monkeypatch.setattr(direct, "record_cot", lambda *_a, **_k: False)
    monkeypatch.setattr(direct, "playback_active", lambda: False)
    with direct.clients_lock:
        direct.clients.add(target_server)
        direct.client_peers[target_server] = "target"
    thread = threading.Thread(
        target=direct.handle_client,
        args=(source_server, ("127.0.0.2", 42420), False, False, True),
        daemon=True,
    )
    thread.start()
    try:
        source_client.sendall(TAKRIG_PLI)
        data = target_client.recv(65536)
        assert b'uid="TAK-RIG-A7F2"' in data
        assert b'type="a-f-G-E-V-C-J-M"' in data
    finally:
        try: source_client.shutdown(socket.SHUT_RDWR)
        except OSError: pass
        source_client.close()
        target_client.close()
        direct.retire_client(target_server, "test complete")
        try: target_server.close()
        except OSError: pass
        thread.join(timeout=2.0)


def test_priority_callsign_uses_existing_validation_once(monkeypatch):
    reset_state(); source=FakeSocket(); other=FakeSocket()
    with direct.clients_lock: direct.clients.update((source,other))
    calls={"priority":0,"generic":0}
    monkeypatch.setattr(direct,"priority_callsign_configured",lambda callsign: callsign == "RIG-1")
    def priority(*_a,**_k): calls["priority"] += 1; return True
    def generic(_pos): calls["generic"] += 1; return {"accepted":True}
    monkeypatch.setattr(direct,"process_priority_position_cot",priority)
    monkeypatch.setattr(direct,"update_eud_position",generic)
    monkeypatch.setattr(direct,"record_cot",lambda *_a,**_k:False)
    monkeypatch.setattr(direct,"playback_active",lambda:False)
    assert direct.process_eud_pli_relay(TAKRIG_PLI,"peer",source,priority_position_ingest=True) is True
    assert calls == {"priority":1,"generic":0}
