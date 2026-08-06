#!/usr/bin/env python3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_rebuild_index_button_and_endpoint_contract() -> None:
    setup = (ROOT / "app" / "tak_gateway_setup_web.py").read_text(encoding="utf-8")
    replay = (ROOT / "app" / "tak_gateway_replay.py").read_text(encoding="utf-8")

    rebuild_pos = setup.index('id="replayRebuildIndex"')
    merge_pos = setup.index('id="replayMergeSelected"')
    assert rebuild_pos < merge_pos
    assert "window.confirm('Rebuild the Replay period index" in setup
    assert "fetch('/replay-rebuild-index'" in setup
    assert 'parsed.path == "/replay-rebuild-index"' in setup
    assert 'start_replay_period_index_rebuild(requested_by="web-ui")' in setup
    assert "Rebuild already in progress." in setup
    assert "rebuildIndexButton.disabled = rebuilding" in setup
    assert "status.period_index" in setup

    assert "fcntl.LOCK_EX | fcntl.LOCK_NB" in replay
    assert "replay_chunks_rebuild" in replay
    assert "staging incomplete" in replay
    assert "Replay index rebuild complete" in replay
    assert '"already_in_progress": True' in replay
