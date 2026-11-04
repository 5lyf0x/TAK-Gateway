#!/usr/bin/env python3
from __future__ import annotations

import io
import json
from pathlib import Path
import sys
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import tak_gateway_setup_web as web


def test_gap_duration_uses_actual_newest_first_utc_bounds() -> None:
    newer = {
        "start_utc": "2026-09-03T20:45:00+00:00",
        "end_utc": "2026-09-03T21:15:00+00:00",
    }
    older = {
        "start_utc": "2026-09-03T15:45:00+00:00",
        "end_utc": "2026-09-03T18:30:00+00:00",
    }
    assert web.replay_period_gap_seconds(newer, older) == 2 * 3600 + 15 * 60
    assert web.replay_gap_duration_display(2 * 3600 + 15 * 60) == "2 hours 15 minutes"
    html = web.replay_gap_row_html(newer, older)
    assert 'class="replay-period-gap-row"' in html
    assert 'data-gap-seconds="8100"' in html
    assert "2 hours 15 minutes gap" in html
    assert "checkbox" not in html
    assert "replay-merge-select" not in html


def test_gap_row_is_omitted_for_adjacent_or_overlapping_periods() -> None:
    newer = {"start_utc": "2026-09-03T18:30:00+00:00", "end_utc": "2026-09-03T19:00:00+00:00"}
    adjacent_older = {"start_utc": "2026-09-03T18:00:00+00:00", "end_utc": "2026-09-03T18:30:00+00:00"}
    overlapping_older = {"start_utc": "2026-09-03T18:00:00+00:00", "end_utc": "2026-09-03T18:45:00+00:00"}
    assert web.replay_period_gap_seconds(newer, adjacent_older) == 0
    assert web.replay_gap_row_html(newer, adjacent_older) == ""
    assert web.replay_period_gap_seconds(newer, overlapping_older) == 0
    assert web.replay_gap_row_html(newer, overlapping_older) == ""


def test_bulk_delete_post_route_reaches_json_handler() -> None:
    ranges = [
        {"start": "2026-09-03T10:00:00+00:00", "end": "2026-09-03T10:30:00+00:00"},
        {"start": "2026-09-03T12:00:00+00:00", "end": "2026-09-03T12:30:00+00:00"},
    ]
    body = urlencode({"token": "good-token", "ranges": json.dumps(ranges)}).encode("utf-8")

    class FakeHandler:
        path = "/replay-delete-periods"

        def __init__(self) -> None:
            self.headers = {
                "Content-Length": str(len(body)),
                "Content-Type": "application/x-www-form-urlencoded",
            }
            self.rfile = io.BytesIO(body)
            self.response_status = None
            self.response_headers = {}
            self.response_body = b""

        def reject_nonpublic_direct_http(self, path: str) -> bool:
            return False

        def authorized(self, token: str) -> bool:
            return token == "good-token"

        def send_response(self, status: int) -> None:
            self.response_status = status

        def send_header(self, name: str, value: str) -> None:
            self.response_headers[name] = value

        def end_headers(self) -> None:
            pass

        def safe_write(self, raw: bytes) -> bool:
            self.response_body += raw
            return True

        send_json = web.Handler.send_json
        send_html = web.Handler.send_html

    captured = []
    original_delete = web.replay_delete_periods
    try:
        def fake_delete(parsed_ranges):
            captured.extend(parsed_ranges)
            return {"ok": True, "entries_removed": len(parsed_ranges)}

        web.replay_delete_periods = fake_delete
        handler = FakeHandler()
        web.Handler.do_POST(handler)
    finally:
        web.replay_delete_periods = original_delete

    assert handler.response_status == 200
    assert handler.response_headers.get("Content-Type") == "application/json; charset=utf-8"
    payload = json.loads(handler.response_body.decode("utf-8"))
    assert payload == {"entries_removed": 2, "ok": True}
    assert len(captured) == 2
    assert captured[0][0].isoformat() == ranges[0]["start"]
    assert captured[1][1].isoformat() == ranges[1]["end"]


def test_i207_webgui_contract() -> None:
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    allowlist_line = next(line for line in setup.splitlines() if 'parsed.path not in (' in line)
    assert '"/replay-delete-periods"' in allowlist_line
    assert 'if parsed.path == "/replay-delete-periods":' in setup
    assert "replayReadJsonResponse(r, 'Replay delete')" in setup
    assert ".replay-period-gap-row {" in setup
    assert "background:#102027" in setup
    assert "replayPeriodListHtml(displayPeriods, selectedIndex)" in setup
    assert "replayGapRowHtml(item, displayPeriods[idx + 1])" in setup
    assert "querySelectorAll('[data-replay-period-row]')" in setup


if __name__ == "__main__":
    test_gap_duration_uses_actual_newest_first_utc_bounds()
    test_gap_row_is_omitted_for_adjacent_or_overlapping_periods()
    test_bulk_delete_post_route_reaches_json_handler()
    test_i207_webgui_contract()
    print("TAK Gateway i207 Replay WebGUI tests passed")
