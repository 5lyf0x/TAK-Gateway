#!/usr/bin/env python3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_installer_preserves_existing_replay_index_without_rebuild():
    installer = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert 'echo "Preserving persistent Replay period index..."' in installer
    assert "from tak_gateway_replay import REPLAY_PERIOD_INDEX_DB, replay_dir, replay_period_index_clear" in installer
    assert "if index_exists:" in installer
    assert "Replay index preserved" in installer
    assert "elif not has_recordings:" in installer
    assert "replay_period_index_clear(base)" in installer
    assert "background startup validation will repair it" in installer
    assert "from tak_gateway_replay import rebuild_replay_period_index" not in installer
    assert "result = rebuild_replay_period_index()" not in installer
