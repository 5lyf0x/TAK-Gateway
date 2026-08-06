#!/usr/bin/env python3
import datetime as dt
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import tak_external_sources as ext


def epoch_ms(value: dt.datetime) -> int:
    return int(value.timestamp() * 1000)


def fire_feature(
    irwin: str,
    updated: dt.datetime | None,
    *,
    name: str = "TEST FIRE",
    min_lon: float = -117.0,
    min_lat: float = 34.0,
    timestamp_field: str = "poly_PolygonDateTime",
):
    props = {
        "poly_IRWINID": irwin,
        "poly_IncidentName": name,
        "attr_IncidentTypeCategory": "WF",
        "attr_POOState": "CA",
        "attr_FireDiscoveryDateTime": epoch_ms(dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc)),
    }
    if updated is not None:
        props[timestamp_field] = epoch_ms(updated)
    max_lon = min_lon + 0.01
    max_lat = min_lat + 0.01
    return {
        "type": "Feature",
        "properties": props,
        "geometry": {
            "type": "Polygon",
            "coordinates": [[
                [min_lon, min_lat], [max_lon, min_lat], [max_lon, max_lat],
                [min_lon, max_lat], [min_lon, min_lat],
            ]],
        },
    }


def result_counters():
    return {
        "polygons_over_vertex_limit": 0,
        "skipped_too_many_vertices": 0,
        "skipped_invalid_geometry": 0,
        "polygons_simplified": 0,
        "polygon_vertices_removed_by_simplify": 0,
    }


def configure_temp_state(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(ext, "EXTERNAL_UID_REGISTRY", tmp_path / "external-uids.json")
    monkeypatch.setattr(ext, "EXTERNAL_UID_LOCK_FILE", tmp_path / ".external-uids.lock")
    monkeypatch.setattr(ext, "GATEWAY_DATA_SNAPSHOT_FILE", tmp_path / "gateway-data.json")
    monkeypatch.setattr(ext, "GATEWAY_DATA_LOCK_FILE", tmp_path / ".gateway-data.lock")
    monkeypatch.setattr(ext, "NIFC_LKG_FILE", tmp_path / "nifc-lkg.json")
    monkeypatch.setattr(ext, "NIFC_EMPTY_STATE_FILE", tmp_path / "nifc-empty.json")
    ext._GATEWAY_DATA_STATE = None
    ext._GATEWAY_DATA_PENDING_NIFC_FEATURES = None
    ext._GATEWAY_DATA_PENDING_COTS = []
    ext._GATEWAY_DATA_DIRTY = False


def test_ten_day_old_record_expires_under_one_day_policy():
    now = dt.datetime(2026, 8, 6, 16, 0, tzinfo=dt.timezone.utc)
    feature = fire_feature("IRWIN-OLD", now - dt.timedelta(days=10))
    result = {}
    current, suspicious = ext.filter_nifc_features_by_source_expiry([feature], 86400, result, now=now)
    assert current == []
    assert suspicious is False
    assert result["source_records_expired"] == 1
    assert result["source_records_current"] == 0
    assert result["expired_incident_candidates"] == 1
    assert result["oldest_source_update"].startswith("2026-07-27T16:00:00")
    assert result["earliest_source_expiry"].startswith("2026-07-28T16:00:00")


def test_expiry_boundary_is_absolute_and_not_renewed():
    now = dt.datetime(2026, 8, 6, 16, 0, tzinfo=dt.timezone.utc)
    expired_at_boundary = fire_feature("IRWIN-BOUNDARY", now - dt.timedelta(days=1))
    current_one_second = fire_feature("IRWIN-CURRENT", now - dt.timedelta(days=1) + dt.timedelta(seconds=1))
    result = {}
    current, suspicious = ext.filter_nifc_features_by_source_expiry(
        [expired_at_boundary, current_one_second], 86400, result, now=now
    )
    assert suspicious is False
    assert [row["properties"]["poly_IRWINID"] for row in current] == ["IRWIN-CURRENT"]
    assert result["source_records_expired"] == 1
    assert result["source_records_current"] == 1


def test_timestamp_priority_uses_perimeter_fields_not_discovery_or_attribute_refresh():
    now = dt.datetime(2026, 8, 6, 16, 0, tzinfo=dt.timezone.utc)
    feature = fire_feature("IRWIN-PRIORITY", now - dt.timedelta(days=10))
    feature["properties"]["poly_DateCurrent"] = epoch_ms(now - dt.timedelta(hours=2))
    feature["properties"]["attr_ModifiedOnDateTime_dt"] = epoch_ms(now - dt.timedelta(minutes=5))
    parsed, field, label = ext.nifc_source_freshness(feature["properties"], now)
    assert parsed == now - dt.timedelta(days=10)
    assert field == "poly_PolygonDateTime"
    assert label == "polygon-date-time"

    discovery_only = fire_feature("IRWIN-DISCOVERY", None)
    parsed, field, status = ext.nifc_source_freshness(discovery_only["properties"], now)
    assert parsed is None and field == "" and status == "missing"


def test_fallback_timestamp_is_counted_and_published_with_absolute_times():
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    source_time = now - dt.timedelta(hours=2)
    feature = fire_feature("IRWIN-FALLBACK", source_time, timestamp_field="poly_DateCurrent")
    result = {}
    current, suspicious = ext.filter_nifc_features_by_source_expiry([feature], 86400, result, now=now)
    assert suspicious is False and current == [feature]
    assert result["source_timestamp_fallback_count"] == 1
    assert result["source_timestamp_field_counts"] == {"poly_DateCurrent": 1}

    incident = ext.build_nifc_grouped_incidents(current, 34.0, -117.0, 20, False, {})[0]
    component = incident["transport_components"][0]
    ring = [(float(y), float(x)) for x, y in component.exterior.coords]
    built = ext.nifc_perimeter_to_cot(
        incident["feature"], 86400, incident["distance"], ring, 0, 500, result_counters(),
        representative=incident["representative"], incident_key=incident["incident_key"],
        incident_uid=incident["incident_uid"], source_updated_at=incident["source_updated_at"],
        source_timestamp_field=incident["source_timestamp_field"],
    )
    assert built is not None
    event = ET.fromstring(built[0])
    expected_event = ext._nifc_iso_millis(source_time)
    expected_stale = ext._nifc_iso_millis(source_time + dt.timedelta(days=1))
    assert event.get("time") == expected_event
    assert event.get("start") == expected_event
    assert event.get("stale") == expected_stale
    metadata = event.find("./detail/takgateway_external")
    assert metadata is not None
    assert metadata.get("source_timestamp_field") == "poly_DateCurrent"
    assert metadata.get("source_expiry_absolute") == "true"

    gateway = ext.nifc_incident_gateway_feature(incident, 86400)
    assert gateway is not None
    assert gateway["properties"]["event_time"] == expected_event
    assert gateway["properties"]["start_at"] == expected_event
    assert gateway["properties"]["stale_at"] == expected_stale


def test_mixed_fresh_and_expired_records_in_one_incident_keep_only_fresh_geometry():
    now = dt.datetime(2026, 8, 6, 16, 0, tzinfo=dt.timezone.utc)
    expired = fire_feature("IRWIN-MIXED", now - dt.timedelta(days=10), min_lon=-117.0)
    fresh = fire_feature("IRWIN-MIXED", now - dt.timedelta(hours=2), min_lon=-116.98)
    result = {}
    current, suspicious = ext.filter_nifc_features_by_source_expiry([expired, fresh], 86400, result, now=now)
    incidents = ext.build_nifc_grouped_incidents(current, 34.0, -117.0, 20, False, result)
    assert suspicious is False
    assert len(current) == 1
    assert len(incidents) == 1
    assert incidents[0]["merged_source_features"] == 1
    assert incidents[0]["source_updated_at"] == now - dt.timedelta(hours=2)
    assert result["source_records_expired"] == 1


def test_all_undated_or_suspicious_timestamp_coverage_retains_prior_state(monkeypatch, tmp_path):
    configure_temp_state(monkeypatch, tmp_path)
    undated_a = fire_feature("IRWIN-NODATE-A", None)
    undated_b = fire_feature("IRWIN-NODATE-B", None, min_lon=-116.98)
    monkeypatch.setattr(ext, "resolve_nifc_center", lambda cfg: (34.0, -117.0, "test", {}))
    monkeypatch.setattr(
        ext,
        "fetch_nifc_fire_perimeters",
        lambda *args: ({"type": "FeatureCollection", "features": [undated_a, undated_b]}, "url", "bbox"),
    )
    preserved = []
    monkeypatch.setattr(ext, "preserve_external_uid_registry", lambda sid, result, reason: preserved.append(reason))
    monkeypatch.setattr(ext, "send_external_cot_with_retries", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not publish")))
    result = ext.process_nifc_fire_perimeters({"EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES": "20"})
    assert result["state"] == "degraded"
    assert result["last_known_good_retained"] is True
    assert result["source_records_undated"] == 2
    assert result["source_timestamp_coverage_suspicious"] is True
    assert result["timestamp_validation_failed"] is True
    assert preserved == ["unsafe-source-timestamp-coverage"]
    assert ext._GATEWAY_DATA_PENDING_NIFC_FEATURES is None


def test_malformed_primary_can_use_valid_secondary_but_counts_fallback():
    now = dt.datetime(2026, 8, 6, 16, 0, tzinfo=dt.timezone.utc)
    feature = fire_feature("IRWIN-MALFORMED", None)
    feature["properties"]["poly_PolygonDateTime"] = "not-a-date"
    feature["properties"]["poly_DateCurrent"] = epoch_ms(now - dt.timedelta(hours=1))
    result = {}
    current, suspicious = ext.filter_nifc_features_by_source_expiry([feature], 86400, result, now=now)
    assert suspicious is False and current == [feature]
    assert result["source_records_invalid_timestamp"] == 0
    assert result["source_timestamp_fallback_count"] == 1


def test_successful_expiry_cleanup_sends_delete_and_gateway_tombstone(monkeypatch, tmp_path):
    configure_temp_state(monkeypatch, tmp_path)
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    expired = fire_feature("IRWIN-EXPIRED", now - dt.timedelta(days=10))
    old_parent_uid = ext.nifc_incident_uid(ext.nifc_incident_key(expired["properties"]))
    ext.atomic_write_json(ext.EXTERNAL_UID_REGISTRY, {
        "version": 1,
        "sources": {"nifc_fire_perimeters": {"old-logical": {"uids": ["OLD-NIFC-CHILD"], "last_seen": ext.now_iso()}}},
    })
    old_gateway_feature = {
        "type": "Feature",
        "id": old_parent_uid,
        "geometry": expired["geometry"],
        "properties": {
            "uid": old_parent_uid,
            "source": "nifc_fire_perimeters",
            "title": "Old NIFC",
            "event_time": ext._nifc_iso_millis(now - dt.timedelta(days=10)),
            "start_at": ext._nifc_iso_millis(now - dt.timedelta(days=10)),
            "stale_at": ext._nifc_iso_millis(now + dt.timedelta(days=3)),
            "metadata": {},
        },
        "style": {},
        "revision": 1,
    }
    ext.atomic_write_json(ext.GATEWAY_DATA_SNAPSHOT_FILE, {
        "api_version": ext.GATEWAY_DATA_API_VERSION,
        "revision": 1,
        "history_floor_revision": 0,
        "generated_at": ext.now_iso(),
        "objects": {old_parent_uid: old_gateway_feature},
        "deleted": [],
        "sources": {},
    })
    monkeypatch.setattr(ext, "resolve_nifc_center", lambda cfg: (34.0, -117.0, "test", {}))
    monkeypatch.setattr(
        ext,
        "fetch_nifc_fire_perimeters",
        lambda *args: ({"type": "FeatureCollection", "features": [expired]}, "url", "bbox"),
    )
    deletes = []
    monkeypatch.setattr(ext, "send_external_delete", lambda uid, cfg, reason: deletes.append((uid, reason)) or (True, "ok"))
    result = ext.process_nifc_fire_perimeters({"EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES": "20"})
    assert result["state"] == "ok-no-perimeters"
    assert result["source_records_expired"] == 1
    assert result["expiry_cleanup_transport_deletes_sent"] == 1
    assert result["expiry_cleanup_logical_objects_removed"] == 1
    assert result["gateway_data_tombstones_planned"] == 1
    assert deletes == [("OLD-NIFC-CHILD", "external-source-replaced-or-expired")]

    ext.commit_worker_gateway_data({"EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE": "true"})
    state = json.loads(ext.GATEWAY_DATA_SNAPSHOT_FILE.read_text())
    assert old_parent_uid not in state["objects"]
    tombstones = [row for row in state["deleted"] if row.get("uid") == old_parent_uid]
    assert tombstones
    assert tombstones[-1]["reason"] == "nifc-complete-snapshot-replaced"


def test_failed_delete_is_retained_for_retry(monkeypatch, tmp_path):
    configure_temp_state(monkeypatch, tmp_path)
    ext.atomic_write_json(ext.EXTERNAL_UID_REGISTRY, {
        "version": 1,
        "sources": {"nifc_fire_perimeters": {"logical": {"uids": ["RETRY-UID"], "last_seen": ext.now_iso()}}},
    })
    monkeypatch.setattr(ext, "send_external_delete", lambda *args, **kwargs: (False, "offline"))
    first = {}
    ext.update_external_uid_registry("nifc_fire_perimeters", [], {}, first)
    assert first["registry_cleanup_delete_errors"] == 1
    assert first["active_uid_count"] == 1
    registry = json.loads(ext.EXTERNAL_UID_REGISTRY.read_text())
    assert registry["sources"]["nifc_fire_perimeters"]["logical"]["uids"] == ["RETRY-UID"]

    monkeypatch.setattr(ext, "send_external_delete", lambda *args, **kwargs: (True, "ok"))
    second = {}
    ext.update_external_uid_registry("nifc_fire_perimeters", [], {}, second)
    assert second["registry_cleanup_deletes_sent"] == 1
    assert second["active_uid_count"] == 0


def test_failed_refresh_does_not_extend_gateway_expiry_and_stale_object_ages_out(monkeypatch, tmp_path):
    configure_temp_state(monkeypatch, tmp_path)
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    uid = "TAK-GATEWAY-NIFC-INCIDENT-FAILED-REFRESH"
    stale_text = ext._nifc_iso_millis(now - dt.timedelta(seconds=1))
    old_feature = {
        "type": "Feature",
        "id": uid,
        "geometry": fire_feature("IRWIN-FAIL", now - dt.timedelta(hours=2))["geometry"],
        "properties": {
            "uid": uid,
            "source": "nifc_fire_perimeters",
            "title": "NIFC Failure Test",
            "event_time": ext._nifc_iso_millis(now - dt.timedelta(days=1)),
            "start_at": ext._nifc_iso_millis(now - dt.timedelta(days=1)),
            "stale_at": stale_text,
            "metadata": {"source_expiry_absolute": "true"},
        },
        "style": {},
        "revision": 1,
    }
    ext.atomic_write_json(ext.GATEWAY_DATA_SNAPSHOT_FILE, {
        "api_version": ext.GATEWAY_DATA_API_VERSION,
        "revision": 1,
        "history_floor_revision": 0,
        "generated_at": ext.now_iso(),
        "objects": {uid: old_feature},
        "deleted": [],
        "sources": {},
    })
    monkeypatch.setattr(ext, "resolve_nifc_center", lambda cfg: (34.0, -117.0, "test", {}))
    monkeypatch.setattr(ext, "fetch_nifc_fire_perimeters", lambda *args: (_ for _ in ()).throw(ext.NIFCTransientFetchError("offline")))
    monkeypatch.setattr(ext, "preserve_external_uid_registry", lambda *args, **kwargs: None)
    result = ext.process_nifc_fire_perimeters({"EXTSRC_NIFC_FIRE_PERIMETERS_RANGE_MILES": "20"})
    assert result["state"] == "degraded"
    assert result["last_known_good_retained"] is True
    assert ext._GATEWAY_DATA_PENDING_NIFC_FEATURES is None

    ext.commit_worker_gateway_data({"EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE": "true"})
    state = json.loads(ext.GATEWAY_DATA_SNAPSHOT_FILE.read_text())
    assert uid not in state["objects"]
    stale_tombstones = [row for row in state["deleted"] if row.get("uid") == uid]
    assert stale_tombstones and stale_tombstones[-1]["reason"] == "stale"
