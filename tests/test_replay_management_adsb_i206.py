#!/usr/bin/env python3
from __future__ import annotations

import gzip
import json
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_gateway_replay as r
import tak_input_gateway as adsb_gateway
from tak_gateway_runtime_common import current_adsb_range_miles, miles_to_nm


def configure(t: Path) -> Path:
    base = t / "replay"
    base.mkdir()
    r.STATE_DIR = t
    r.REPLAY_ENV = t / "replay.env"
    r.REPLAY_STATUS = t / "replay-status.json"
    r.REPLAY_RECORDER_HEALTH = t / "replay-recorder-health.json"
    r.REPLAY_CONTROL = t / "replay-control.json"
    r.REPLAY_LIVE_UIDS = t / "replay-live-uids.json"
    r.REPLAY_RECORDING_SESSIONS = t / "replay-recording-sessions.json"
    r.REPLAY_PERIOD_METADATA = t / "replay-period-metadata.json"
    r.REPLAY_PERIOD_INDEX_DB = t / "replay-period-index.sqlite3"
    r.REPLAY_PERIOD_INDEX_LOCK_FILE = t / "replay-period-index.rebuild.lock"
    r._replay_period_index_schema_ready = False
    r._replay_period_index_validation.clear()
    r._replay_period_index_threads.clear()
    r._replay_search_index_threads.clear()
    r._replay_state_checkpoint_threads.clear()
    r._chunk_index_cache.clear()
    r._controller_periods_cache["signature"] = None
    r._controller_periods_cache["payload"] = None
    r.REPLAY_ENV.write_text(
        f'TAKGW_REPLAY_RECORDING_ENABLE="true"\n'
        f'TAKGW_REPLAY_RECORDING_NAME="Legacy name"\n'
        f'TAKGW_REPLAY_DIR="{base}"\n'
        'TAKGW_REPLAY_RETENTION="14D"\n'
        'TAKGW_REPLAY_MAX_DISK="0"\n'
        'TAKGW_REPLAY_MIN_FREE="0"\n'
    )
    r.replay_period_index_clear(base)
    return base


def write_chunk(base: Path, stamp: str, provider: str = "") -> Path:
    when = r.dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    path = r.chunk_path(base, when)
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        if provider:
            recorded = when + r.dt.timedelta(minutes=1)
            cot = (
                f'<event version="2.0" uid="ADSB-{provider}-{path.stem}" type="a-f-A" '
                f'time="{recorded.isoformat()}" start="{recorded.isoformat()}" stale="{(recorded+r.dt.timedelta(minutes=2)).isoformat()}">'
                f'<point lat="34" lon="-118" hae="1000" ce="10" le="10"/>'
                f'<detail><takgateway_adsb provider="{provider}"/></detail></event>'
            )
            stream.write(json.dumps({"recorded_at": recorded.isoformat(), "source": "adsb", "uid": f"ADSB-{provider}-{path.stem}", "cot_type": "a-f-A", "cot": cot}) + "\n")
    return path


def test_new_gap_entry_gets_creation_time_name_without_renaming_legacy_entry() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i206-name-") as td:
        t = Path(td)
        base = configure(t)
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [{
            "id": "session-i206-name", "name": "Legacy name",
            "start_utc": "2026-09-03T12:00:00+00:00", "end_utc": "", "active": True,
        }])
        # Feature activation after the existing first segment began preserves its name.
        r.write_json(r.REPLAY_PERIOD_METADATA, {
            "renames": [], "merges": [], "entry_names": [],
            "entry_naming_i206_started_utc": "2026-09-03T12:20:00+00:00",
        })
        write_chunk(base, "2026-09-03T12:00:00+00:00")
        write_chunk(base, "2026-09-03T12:15:00+00:00")
        write_chunk(base, "2026-09-03T12:45:00+00:00")
        write_chunk(base, "2026-09-03T13:00:00+00:00")
        old_now = r.utc_now
        try:
            r.utc_now = lambda: r.dt.datetime.fromisoformat("2026-09-03T13:02:00+00:00")
            assert r.rebuild_replay_period_index(base)["ok"]
            periods = r.replay_periods(base)
        finally:
            r.utc_now = old_now
        assert len(periods) == 2, periods
        assert periods[0]["name"] == "Legacy name", periods[0]
        expected = r.dt.datetime.fromisoformat("2026-09-03T13:02:00+00:00").astimezone(r.server_local_tz()).strftime("%m-%d-%Y %H:%M")
        assert periods[1]["name"] == expected, periods[1]


def test_adsb_provider_fallback_and_failback_do_not_split_replay() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i206-fallback-") as td:
        t = Path(td)
        base = configure(t)
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [{
            "id": "session-i206-fallback", "name": "Fallback continuity",
            "start_utc": "2026-09-03T14:00:00+00:00", "end_utc": "2026-09-03T15:30:00+00:00", "active": False,
        }])
        r.write_json(r.REPLAY_PERIOD_METADATA, {
            "renames": [], "merges": [], "entry_names": [],
            "entry_naming_i206_started_utc": "2026-09-04T00:00:00+00:00",
        })
        providers = ["Airplanes.live", "ADSB.lol", "ADSB.lol", "Airplanes.live"]
        stamps = ["2026-09-03T14:00:00+00:00", "2026-09-03T14:15:00+00:00", "2026-09-03T14:30:00+00:00", "2026-09-03T14:45:00+00:00"]
        for stamp, provider in zip(stamps, providers):
            write_chunk(base, stamp, provider)
        assert r.rebuild_replay_period_index(base)["ok"]
        periods = r.replay_periods(base)
        assert len(periods) == 1, periods
        assert periods[0]["chunk_count"] == 4, periods[0]
        assert periods[0]["session_id"] == "session-i206-fallback", periods[0]


def test_bulk_delete_removes_only_selected_entries() -> None:
    with tempfile.TemporaryDirectory(prefix="takgw-i206-delete-") as td:
        t = Path(td)
        base = configure(t)
        r.write_json(r.REPLAY_RECORDING_SESSIONS, [{
            "id": "session-i206-delete", "name": "Delete test",
            "start_utc": "2026-09-03T10:00:00+00:00", "end_utc": "", "active": True,
        }])
        r.write_json(r.REPLAY_PERIOD_METADATA, {
            "renames": [], "merges": [], "entry_names": [],
            "entry_naming_i206_started_utc": "2026-09-04T00:00:00+00:00",
        })
        for stamp in (
            "2026-09-03T10:00:00+00:00", "2026-09-03T10:15:00+00:00",
            "2026-09-03T11:00:00+00:00", "2026-09-03T11:15:00+00:00",
            "2026-09-03T12:00:00+00:00", "2026-09-03T12:15:00+00:00",
        ):
            write_chunk(base, stamp)
        assert r.rebuild_replay_period_index(base)["ok"]
        periods = r.replay_periods(base)
        assert len(periods) == 3, periods
        ranges = [
            (r.dt.datetime.fromisoformat(periods[0]["start_utc"]), r.dt.datetime.fromisoformat(periods[0]["end_utc"])),
            (r.dt.datetime.fromisoformat(periods[2]["start_utc"]), r.dt.datetime.fromisoformat(periods[2]["end_utc"])),
        ]
        out = r.delete_replay_periods(ranges, base)
        assert out["entries_removed"] == 2, out
        remaining = r.replay_periods(base)
        assert len(remaining) == 1, remaining
        assert remaining[0]["start_utc"] == periods[1]["start_utc"], (remaining, periods)
        assert remaining[0]["chunk_count"] == 2, remaining[0]


def test_adsb_range_is_freeform_numeric_and_shared_by_both_public_providers() -> None:
    cfg = {
        "ADSB_PROFILE": "all", "ADSB_RANGE_MODE": "manual", "ADSB_RANGE_MILES": "37.5",
        "ADSB_SOURCE_TYPE": "airplanes_live", "ADSB_DYNAMIC_URL_ENABLE": "true",
        "ADSB_SOURCE_URL": "https://api.airplanes.live/v2/point/{lat}/{lon}/{radius_nm}",
        "ADSB_FALLBACK_URL": "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius_nm}",
    }
    assert current_adsb_range_miles(cfg) == 37.5
    radius_nm = miles_to_nm(37.5)
    assert radius_nm == 33
    fallback = adsb_gateway.fallback_url(cfg, 34.0, -118.0, radius_nm)
    assert fallback.endswith("/34.000000/-118.000000/33"), fallback
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    assert 'id="adsbRangeMilesI206"' in setup
    assert 'type="number" min="1" max="288" step="0.1"' in setup
    assert 'id="adsbRangeAutoI206"' in setup
    assert '<select name="ADSB_RANGE_NM">' not in setup


def test_replay_multiselect_webgui_contract() -> None:
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    assert 'id="replaySelectAll">Select All</button>' in setup
    assert 'id="replayDeleteSelected" disabled>Delete Selected</button>' in setup
    assert setup.index('id="replayDeleteSelected"') < setup.index('id="replayRebuildIndex"')
    assert "/replay-delete-periods" in setup
    assert "Clear All" in setup
    assert "delete_replay_periods" in setup


if __name__ == "__main__":
    test_new_gap_entry_gets_creation_time_name_without_renaming_legacy_entry()
    test_adsb_provider_fallback_and_failback_do_not_split_replay()
    test_bulk_delete_removes_only_selected_entries()
    test_adsb_range_is_freeform_numeric_and_shared_by_both_public_providers()
    test_replay_multiselect_webgui_contract()
    print("TAK Gateway i206 Replay management and ADS-B range tests passed")
