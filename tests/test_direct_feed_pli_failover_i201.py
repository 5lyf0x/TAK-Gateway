#!/usr/bin/env python3
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import tak_direct_feed as direct

TAKRIG_PLI = b'<event version="2.0" uid="TAK-RIG-A7F2" type="a-f-G-E-V-C-J-M" how="m-g" time="2026-08-13T22:00:00Z" start="2026-08-13T22:00:00Z" stale="2099-08-13T22:00:30Z"><point lat="34.100000" lon="-117.200000" hae="100" ce="4" le="5"/><detail><takv device="Test" platform="TAK Rig" version="0.18.1-r33-r1"/><contact callsign="RIG-1" endpoint="*:-1:stcp"/><uid Droid="RIG-1"/><__group role="Team Member" name="Cyan"/><track course="90" speed="5"/></detail></event>'
ATAK_PLI = b'<event version="2.0" uid="ANDROID-ATAK-1" type="a-f-G-U-C" how="m-g"><point lat="34.2" lon="-117.3" hae="100" ce="5" le="5"/><detail><takv device="Android" platform="ATAK" version="5.5"/><contact callsign="ATAK-1"/><uid Droid="ATAK-1"/><__group role="Team Member" name="Cyan"/><track course="0" speed="0"/></detail></event>'
HEARTBEAT = b'<event version="2.0" uid="TAKGATE-OTS-OBSERVER" type="t-x-c-t" how="m-g"><point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/><detail/></event>'


class FakeSocket:
    def __init__(self, name):
        self.name = name
        self.sent = []
        self.shutdown_called = False
    def sendall(self, data):
        self.sent.append(bytes(data))
    def shutdown(self, *_args):
        self.shutdown_called = True
    def close(self):
        pass


def reset_state():
    with direct.clients_lock:
        direct.clients.clear()
        direct.client_peers.clear()
    with direct.direct_client_uids_lock:
        direct.direct_client_uids.clear()
    with direct.ots_seen_uids_lock:
        direct.ots_seen_uids.clear()
    with direct.pli_failover_lock:
        direct.pli_failover_enabled = True
        direct.pli_failover_ots_connected = False
        direct.pli_failover_failback_ready_at = 0.0
        direct.pli_failover_evidence_seconds = 20
        direct.pli_failover_grace_seconds = 20
    direct.stats["eud_pli_ots_duplicate_suppressed_count"] = 0
    direct.stats["eud_pli_failover_mode"] = "Direct Feed Fallback"
    direct.stats["ots_observer_eud_count"] = 0


def force_ots_primary():
    now = time.monotonic()
    with direct.pli_failover_lock:
        direct.pli_failover_enabled = True
        direct.pli_failover_ots_connected = True
        direct.pli_failover_failback_ready_at = now - 1.0
    return now


def test_per_recipient_suppression_keeps_direct_only_client_served():
    reset_state()
    source = FakeSocket("source")
    ots_target = FakeSocket("ots-target")
    direct_only = FakeSocket("direct-only")
    with direct.clients_lock:
        direct.clients.update((source, ots_target, direct_only))
    direct.note_direct_client_uid(source, "TAK-RIG-A7F2")
    direct.note_direct_client_uid(ots_target, "ANDROID-ATAK-1")
    direct.note_direct_client_uid(direct_only, "ANDROID-DIRECT-ONLY")
    now = force_ots_primary()
    direct.note_ots_uid("TAK-RIG-A7F2", now)
    direct.note_ots_uid("ANDROID-ATAK-1", now)

    sent = direct.send_eud_pli_to_clients(TAKRIG_PLI, exclude_conn=source, source_uid="TAK-RIG-A7F2")

    assert sent == 1
    assert ots_target.sent == []
    assert len(direct_only.sent) == 1
    assert direct.stats["eud_pli_ots_duplicate_suppressed_count"] == 1


def test_ots_connected_is_not_enough_without_source_path_evidence():
    reset_state()
    source = FakeSocket("source")
    ots_target = FakeSocket("ots-target")
    with direct.clients_lock:
        direct.clients.update((source, ots_target))
    direct.note_direct_client_uid(source, "TAK-RIG-A7F2")
    direct.note_direct_client_uid(ots_target, "ANDROID-ATAK-1")
    now = force_ots_primary()
    direct.note_ots_uid("ANDROID-ATAK-1", now)

    sent = direct.send_eud_pli_to_clients(TAKRIG_PLI, exclude_conn=source, source_uid="TAK-RIG-A7F2")

    assert sent == 1
    assert len(ots_target.sent) == 1


def test_ots_connected_is_not_enough_without_recipient_path_evidence():
    reset_state()
    source = FakeSocket("source")
    direct_target = FakeSocket("direct-target")
    with direct.clients_lock:
        direct.clients.update((source, direct_target))
    direct.note_direct_client_uid(source, "TAK-RIG-A7F2")
    direct.note_direct_client_uid(direct_target, "ANDROID-DIRECT-ONLY")
    now = force_ots_primary()
    direct.note_ots_uid("TAK-RIG-A7F2", now)

    sent = direct.send_eud_pli_to_clients(TAKRIG_PLI, exclude_conn=source, source_uid="TAK-RIG-A7F2")

    assert sent == 1
    assert len(direct_target.sent) == 1


def test_failback_transition_relays_everything_until_grace_finishes():
    reset_state()
    source = FakeSocket("source")
    target = FakeSocket("target")
    with direct.clients_lock:
        direct.clients.update((source, target))
    direct.note_direct_client_uid(source, "TAK-RIG-A7F2")
    direct.note_direct_client_uid(target, "ANDROID-ATAK-1")
    now = time.monotonic()
    with direct.pli_failover_lock:
        direct.pli_failover_enabled = True
        direct.pli_failover_ots_connected = True
        direct.pli_failover_failback_ready_at = now + 20.0
    direct.note_ots_uid("TAK-RIG-A7F2", now)
    direct.note_ots_uid("ANDROID-ATAK-1", now)

    assert direct.eud_pli_failover_mode(now) == "Transition"
    sent = direct.send_eud_pli_to_clients(TAKRIG_PLI, exclude_conn=source, source_uid="TAK-RIG-A7F2")
    assert sent == 1
    assert len(target.sent) == 1


def test_ots_loss_activates_direct_feed_fallback_immediately(monkeypatch):
    reset_state()
    now = force_ots_primary()
    direct.note_ots_uid("TAK-RIG-A7F2", now)
    monkeypatch.setattr(direct, "write_status", lambda *a, **k: None)
    direct.set_ots_observer_connection(False, state="disconnected", error="test outage")
    assert direct.eud_pli_failover_mode() == "Direct Feed Fallback"
    assert direct.ots_seen_uids == {}


def test_stale_ots_uid_evidence_stops_duplicate_suppression():
    reset_state()
    source = FakeSocket("source")
    target = FakeSocket("target")
    with direct.clients_lock:
        direct.clients.update((source, target))
    direct.note_direct_client_uid(source, "TAK-RIG-A7F2")
    direct.note_direct_client_uid(target, "ANDROID-ATAK-1")
    now = force_ots_primary()
    old = now - 60.0
    direct.note_ots_uid("TAK-RIG-A7F2", old)
    direct.note_ots_uid("ANDROID-ATAK-1", old)
    sent = direct.send_eud_pli_to_clients(TAKRIG_PLI, exclude_conn=source, source_uid="TAK-RIG-A7F2")
    assert sent == 1
    assert len(target.sent) == 1


def test_ots_observer_learns_only_valid_eud_pli():
    reset_state()
    assert direct.observe_ots_event(TAKRIG_PLI) == "TAK-RIG-A7F2"
    assert "TAK-RIG-A7F2" in direct.ots_seen_uids
    assert direct.observe_ots_event(HEARTBEAT) is None


def test_ots_observer_rejects_expired_pli_as_path_evidence():
    reset_state()
    expired = TAKRIG_PLI.replace(b'2099-08-13T22:00:30Z', b'2000-08-13T22:00:30Z')
    assert direct.observe_ots_event(expired) is None
    assert "TAK-RIG-A7F2" not in direct.ots_seen_uids


def test_i201_config_and_status_contract():
    env = (ROOT / "examples" / "direct-feed.env.example").read_text()
    setup = (ROOT / "app" / "tak_gateway_setup_web.py").read_text()
    source = (ROOT / "app" / "tak_direct_feed.py").read_text()
    assert 'DIRECT_FEED_EUD_PLI_FAILOVER_ENABLE="true"' in env
    assert 'DIRECT_FEED_EUD_PLI_OTS_EVIDENCE_SECONDS="20"' in env
    assert 'DIRECT_FEED_EUD_PLI_FAILBACK_GRACE_SECONDS="20"' in env
    assert 'DIRECT_FEED_ALLOW_INBOUND_COT="false"' in env
    assert 'eud_pli_failover_mode' in source
    assert 'should_suppress_eud_pli_for_recipient' in source
    assert 'ots_pli_observer_loop' in source
    assert 'ots duplicates suppressed' in setup.lower()
