#!/usr/bin/env python3
import json
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import tak_external_sources as ext
import tak_gateway_setup_web as setup


def _feature(uid: str, revision: int = 1):
    return {
        "type": "Feature",
        "id": uid,
        "revision": revision,
        "geometry": {"type": "Point", "coordinates": [-77.0, 38.9]},
        "properties": {"uid": uid, "source": "nws_alerts"},
    }


def test_full_snapshot_includes_retained_tombstones():
    with tempfile.TemporaryDirectory() as td:
        snapshot = Path(td) / "snapshot.json"
        snapshot.write_text(json.dumps({
            "revision": 12,
            "history_floor_revision": 0,
            "objects": {
                "CURRENT": _feature("CURRENT", 12),
                "REVIVED": _feature("REVIVED", 10),
            },
            "deleted": [
                {"uid": "OLD-A", "revision": 4},
                {"uid": "OLD-A", "revision": 7},
                {"uid": "OLD-B", "revision": 11},
                {"uid": "REVIVED", "revision": 5},
            ],
            "sources": {},
        }))
        old = setup.EXTERNAL_SNAPSHOT_FILE
        setup.EXTERNAL_SNAPSHOT_FILE = snapshot
        try:
            full = setup.Handler.gateway_data_snapshot_payload(None, 0)
            assert full["full"] is True
            assert full["deleted_uids"] == ["OLD-A", "OLD-B"]
            incremental = setup.Handler.gateway_data_snapshot_payload(None, 8)
            assert incremental["full"] is False
            assert incremental["deleted_uids"] == ["OLD-B"]
        finally:
            setup.EXTERNAL_SNAPSHOT_FILE = old


def test_install_snapshot_retirement_records_pre_v43_tombstones():
    state = {
        "revision": 20,
        "objects": {
            "TAKGATE-NWS-V39-POLY-OLD": _feature("TAKGATE-NWS-V39-POLY-OLD", 18),
            "TAKGATE-NWS-V40-POLY-OLD": _feature("TAKGATE-NWS-V40-POLY-OLD", 19),
            "TAKGATE-NWS-V41-POLY-OLD": _feature("TAKGATE-NWS-V41-POLY-OLD", 20),
            "TAKGATE-NWS-V42-POLY-CURRENT": _feature("TAKGATE-NWS-V42-POLY-CURRENT", 21),
            "TAKGATE-NWS-V40-POLY-OTHER": {
                **_feature("TAKGATE-NWS-V40-POLY-OTHER", 17),
                "properties": {"uid": "TAKGATE-NWS-V40-POLY-OTHER", "source": "other"},
            },
        },
        "deleted": [],
        "sources": {},
    }
    removed = ext._gateway_data_retire_uid_prefixes(
        state,
        (ext.NWS_V39_UID_PREFIX, ext.NWS_V40_UID_PREFIX, ext.NWS_V41_UID_PREFIX, ext.NWS_V42_UID_PREFIX),
        source_id="nws_alerts",
        reason="test-pre-v43-retirement",
    )
    assert removed == 4
    assert "TAKGATE-NWS-V42-POLY-CURRENT" not in state["objects"]
    assert "TAKGATE-NWS-V40-POLY-OTHER" in state["objects"]
    assert {row["uid"] for row in state["deleted"]} == {
        "TAKGATE-NWS-V39-POLY-OLD",
        "TAKGATE-NWS-V40-POLY-OLD",
        "TAKGATE-NWS-V41-POLY-OLD",
        "TAKGATE-NWS-V42-POLY-CURRENT",
    }
    assert all(row["reason"] == "test-pre-v43-retirement" for row in state["deleted"])


def test_nws_v43_retires_v39_v40_v41_and_v42_generations():
    feature = {
        "id": "alert-1",
        "properties": {
            "id": "alert-1",
            "event": "Flood Warning",
            "severity": "Severe",
        },
    }
    zone = {"zone_id": "zone-1"}
    built = ext.nws_alert_polygon_to_cot(
        feature,
        600,
        1.0,
        [(38.0, -77.0), (38.1, -77.0), (38.1, -76.9), (38.0, -77.0)],
        zone,
        0,
        120,
    )
    assert built is not None
    _cot, uid, legacy_uids, _vertices, _original = built
    assert uid.startswith("TAKGATE-NWS-V45-POLY-")
    assert any(value.startswith("TAKGATE-NWS-V39-POLY-") for value in legacy_uids)
    assert any(value.startswith("TAKGATE-NWS-V40-POLY-") for value in legacy_uids)
    assert any(value.startswith("TAKGATE-NWS-V41-POLY-") for value in legacy_uids)
    assert any(value.startswith("TAKGATE-NWS-V42-POLY-") for value in legacy_uids)
    assert any(value.startswith("TAKGATE-NWS-V43-POLY-") for value in legacy_uids)
    assert any(value.startswith("TAKGATE-NWS-V44-POLY-") for value in legacy_uids)


def test_pre_v43_cleanup_collects_registry_snapshot_and_known_invalid_uids():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        registry = base / "registry.json"
        snapshot = base / "snapshot.json"
        state = base / "cleanup.json"
        registry.write_text(json.dumps({
            "sources": {
                "nws_alerts": {
                    "logical": {
                        "uids": [
                            "TAKGATE-NWS-V39-POLY-REGISTRY",
                            "TAKGATE-NWS-V40-POLY-REGISTRY",
                            "TAKGATE-NWS-V41-POLY-REGISTRY",
                            "TAKGATE-NWS-V42-POLY-REGISTRY",
                            "TAKGATE-NWS-V43-POLY-REGISTRY",
                            "TAKGATE-NWS-V44-POLY-REGISTRY",
                        ]
                    }
                }
            }
        }))
        snapshot.write_text(json.dumps({
            "objects": {
                "TAKGATE-NWS-V39-POLY-SNAPSHOT": _feature("TAKGATE-NWS-V39-POLY-SNAPSHOT"),
                "TAKGATE-NWS-V40-POLY-SNAPSHOT": _feature("TAKGATE-NWS-V40-POLY-SNAPSHOT"),
                "TAKGATE-NWS-V41-POLY-SNAPSHOT": _feature("TAKGATE-NWS-V41-POLY-SNAPSHOT"),
                "TAKGATE-NWS-V42-POLY-SNAPSHOT": _feature("TAKGATE-NWS-V42-POLY-SNAPSHOT"),
                "TAKGATE-NWS-V43-POLY-SNAPSHOT": _feature("TAKGATE-NWS-V43-POLY-SNAPSHOT"),
                "TAKGATE-NWS-V44-POLY-SNAPSHOT": _feature("TAKGATE-NWS-V44-POLY-SNAPSHOT"),
                "OTHER": _feature("OTHER"),
            }
        }))
        old_registry = ext.EXTERNAL_UID_REGISTRY
        old_snapshot = ext.GATEWAY_DATA_SNAPSHOT_FILE
        old_state = ext.NWS_PRE_V44_CLEANUP_STATE
        old_sender = ext.send_external_delete
        ext.EXTERNAL_UID_REGISTRY = registry
        ext.GATEWAY_DATA_SNAPSHOT_FILE = snapshot
        ext.NWS_PRE_V44_CLEANUP_STATE = state
        sent = []
        ext.send_external_delete = lambda uid, cfg, reason="": (sent.append((uid, reason)) or True, "ok")
        try:
            uids = ext.collect_nws_pre_v44_cleanup_uids()
            assert "TAKGATE-NWS-V39-POLY-REGISTRY" in uids
            assert "TAKGATE-NWS-V39-POLY-SNAPSHOT" in uids
            assert "TAKGATE-NWS-V40-POLY-REGISTRY" in uids
            assert "TAKGATE-NWS-V40-POLY-SNAPSHOT" in uids
            assert "TAKGATE-NWS-V41-POLY-REGISTRY" in uids
            assert "TAKGATE-NWS-V41-POLY-SNAPSHOT" in uids
            assert "TAKGATE-NWS-V42-POLY-REGISTRY" in uids
            assert "TAKGATE-NWS-V42-POLY-SNAPSHOT" in uids
            assert "TAKGATE-NWS-V43-POLY-REGISTRY" in uids
            assert "TAKGATE-NWS-V43-POLY-SNAPSHOT" in uids
            assert "TAKGATE-NWS-V44-POLY-REGISTRY" in uids
            assert "TAKGATE-NWS-V44-POLY-SNAPSHOT" in uids
            assert ext.NWS_KNOWN_INVALID_V39_UIDS.issubset(set(uids))
            result = ext.maybe_run_nws_pre_v44_cleanup({})
            assert result["completed"] is True
            assert result["delete_errors"] == 0
            assert {uid for uid, _reason in sent} == set(uids)
        finally:
            ext.EXTERNAL_UID_REGISTRY = old_registry
            ext.GATEWAY_DATA_SNAPSHOT_FILE = old_snapshot
            ext.NWS_PRE_V44_CLEANUP_STATE = old_state
            ext.send_external_delete = old_sender


if __name__ == "__main__":
    test_full_snapshot_includes_retained_tombstones()
    test_install_snapshot_retirement_records_pre_v43_tombstones()
    test_nws_v43_retires_v39_v40_v41_and_v42_generations()
    test_pre_v43_cleanup_collects_registry_snapshot_and_known_invalid_uids()
    print("Gateway Data tombstone and NWS pre-V43 retirement compatibility tests passed")
