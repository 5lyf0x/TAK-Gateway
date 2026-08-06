#!/usr/bin/env python3
from pathlib import Path
import json
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import tak_gateway_meshtastic_geochat as mesh


def test_packet_parsing_and_utf8_chunking():
    packet={"from":0x1234abcd,"channel":2,"decoded":{"text":"hello"}}
    assert mesh.packet_node_id(packet)=="!1234abcd"
    assert mesh.packet_channel(packet)==2
    assert mesh.decoded_text(packet)=="hello"
    chunks=mesh.chunk_utf8_text("é"*200, 40)
    assert chunks and all(len(c.encode('utf-8')) <= 40 for c in chunks)
    assert ''.join(chunks)=="é"*200


def test_mesh_text_builds_normal_geochat_even_when_it_looks_like_command():
    cot=mesh.build_meshchat_cot("!12345678","NODE","takgate replay stop","MeshChat")
    assert 'GeoChat.MESHCHAT.' in cot
    assert '<remarks>takgate replay stop</remarks>' in cot
    assert 'commands="false"' in cot


def test_trusted_nodes_use_web_gui_key():
    trusted=mesh.trusted_node_set({"MESHCHAT_TRUSTED_NODES":"!ABCDEF12, !12345678"})
    assert trusted=={"!abcdef12","!12345678"}


def test_outbox_transmits_and_deletes():
    class FakeInterface:
        def __init__(self): self.sent=[]
        def sendText(self,text,channelIndex=None): self.sent.append((text,channelIndex))
    fake=FakeInterface()
    original_iface=mesh.interface
    original_outbox=mesh.OUTBOX
    try:
        with tempfile.TemporaryDirectory() as td:
            mesh.OUTBOX=Path(td)
            mesh.interface=fake
            path=mesh.OUTBOX/'0001.json'
            path.write_text(json.dumps({"sender":"ATAK1","message":"hello"}))
            count=mesh.process_outbox_once({"MESHCHAT_ENABLE":"true","MESHCHAT_CHANNEL_INDEX":"2"})
            assert count==1
            assert fake.sent==[("ATAK1: hello",2)]
            assert not path.exists()
    finally:
        mesh.interface=original_iface
        mesh.OUTBOX=original_outbox
