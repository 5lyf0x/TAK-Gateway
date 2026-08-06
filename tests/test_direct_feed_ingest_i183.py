#!/usr/bin/env python3
from pathlib import Path
import socket
import sys
import threading
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import tak_gateway_runtime_common as common
import tak_direct_feed as direct


def cot(uid):
    return f'<event version="2.0" uid="{uid}" type="a-f-G" how="m-g"><point lat="34" lon="-117" hae="0" ce="10" le="10"/><detail/></event>'


def test_persistent_publisher_reuses_one_tcp_connection_for_large_batch():
    common._close_direct_feed_publisher()
    listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
    listener.bind(('127.0.0.1',0))
    port=listener.getsockname()[1]
    listener.listen(8)
    accepted=[]; received=[]; done=threading.Event()
    def server():
        conn,_=listener.accept(); accepted.append(1)
        with conn:
            conn.settimeout(2)
            buffer=b''
            while len(received)<500:
                chunk=conn.recv(65536)
                if not chunk: break
                buffer+=chunk
                events,buffer=direct.extract_complete_cot_events(buffer)
                received.extend(events)
        done.set()
    thread=threading.Thread(target=server,daemon=True); thread.start()
    for i in range(500):
        ok,msg=common.send_to_direct_feed(cot(f'TEST-{i}'),port=port,timeout=2)
        assert ok,msg
    assert done.wait(5)
    common._close_direct_feed_publisher(); listener.close()
    assert len(accepted)==1
    assert len(received)==500


def test_ingest_queue_is_bounded_and_batch_processor_contract_is_present():
    assert direct.INGEST_QUEUE_MAX == 4096
    assert direct.INGEST_PROCESSOR_THREADS >= 1
    source=(ROOT/'app/tak_direct_feed.py').read_text()
    assert 'handle_ingest_connection' in source
    assert 'queue_ingest_event' in source
    assert 'listen(64)' in source
    assert 'ingest_connections_accepted' in source
