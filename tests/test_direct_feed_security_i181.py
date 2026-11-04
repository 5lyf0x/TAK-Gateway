#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import tak_direct_feed as direct

PLI = b'<event version="2.0" uid="TEST" type="a-f-G-U-C-I" how="m-g" time="2026-01-01T00:00:00Z" start="2026-01-01T00:00:00Z" stale="2099-01-01T00:00:00Z"><point lat="34" lon="-117" hae="0" ce="10" le="10"/><detail><contact callsign="TEST"/></detail></event>'

class FakeSocket:
    def __init__(self, chunks): self.chunks=list(chunks); self.closed=False
    def setsockopt(self,*a): pass
    def settimeout(self,*a): pass
    def recv(self,*a): return self.chunks.pop(0)
    def shutdown(self,*a): pass
    def close(self): self.closed=True


def run_client(allow):
    sock=FakeSocket([PLI, b""])
    seen=[]
    original=direct.process_inbound_cot
    direct.process_inbound_cot=lambda data, peer: seen.append((data,peer))
    try:
        direct.handle_client(sock, ("127.0.0.2", 12345), allow, False, False)
    finally:
        direct.process_inbound_cot=original
    return sock, seen


def test_inbound_disabled_discards_before_parsing():
    before=direct.stats["inbound_bytes_discarded"]
    sock, seen=run_client(False)
    assert sock.closed
    assert seen == []
    assert direct.stats["inbound_bytes_discarded"] >= before + len(PLI)
    assert direct.stats["last_inbound_discarded"]


def test_inbound_enabled_processes_complete_cot():
    _sock, seen=run_client(True)
    assert len(seen) == 1 and seen[0][0] == PLI


def test_no_text_command_surface_remains():
    assert not (ROOT / "app" / "tak_gateway_chat_commands.py").exists()
    text=(ROOT / "app" / "tak_direct_feed.py").read_text()
    assert "handle_takgate_command" not in text
    assert "takgate-command" not in text
