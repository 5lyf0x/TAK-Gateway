#!/usr/bin/env python3
from pathlib import Path
import os
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"


def test_release_contract():
    assert (ROOT / "VERSION").read_text().strip() == "v1.1.0"
    assert (ROOT / "ITERATION").read_text().strip() == "i215"
    readme = (ROOT / "README.md").read_text()
    manifest = (ROOT / "MANIFEST.md").read_text()
    changelog = (ROOT / "CHANGELOG.md").read_text()
    installer = (ROOT / "install.sh").read_text()
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    external = (APP / "tak_external_sources.py").read_text()
    replay = (APP / "tak_gateway_replay.py").read_text()
    fabric = (APP / "tak_gateway_nws_raster_fabric.py").read_text()
    env_example = (ROOT / "examples" / "external-sources.env.example").read_text()
    direct_example = (ROOT / "examples" / "direct-feed.env.example").read_text()
    priority = (APP / "tak_gateway_priority_chain.py").read_text()
    priority_js = (APP / "priority_chain_card.js").read_text()
    basemaps = (APP / "tak_gateway_basemaps.py").read_text()
    cli = (APP / "tak_gateway_cli.py").read_text()
    source_extensions = (APP / "tak_gateway_source_extensions.py").read_text()
    source_builder_js = (APP / "source-extension-builder.js").read_text()
    source_builder_css = (APP / "source-extension-builder.css").read_text()
    source_unit = (ROOT / "systemd" / "tak-source-extensions.service").read_text()

    assert readme.startswith("# TAK Gateway v1.1.0")
    assert "tak-gateway-v1.1.0-i215.zip" in readme
    assert "tak-gateway-public-setup-v215" in readme
    assert "Polygon Extent" in changelog
    assert "Full Original Shape" in changelog
    assert "nws-coverage-v12" in changelog
    assert "Public Release - i215 Manifest" in manifest
    assert "test_nws_gaussian_contours_i178.py" in manifest
    assert "test_nws_polygon_extent_i179.py" in manifest
    assert "test_release_i197.py" in manifest
    assert "test_nhc_current_circle_i212.py" in manifest
    assert "test_replay_daily_entries_i213.py" in manifest
    assert changelog.startswith("## v1.1.0 i215")
    assert "## Features" in readme
    assert "## Integrations" in readme
    assert "## Security notes" in readme
    assert "## Install" in readme
    assert "certificate" in readme.lower()
    assert "Replay API" in readme
    assert 'server_version = "tak-gateway-setup/20.0-i215"' in setup
    assert "External Sources i215 coordinator starting" in external
    assert 'NWS_COVERAGE_CACHE_VERSION = "nws-coverage-v12"' in external
    assert 'EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE="clip-range"' in env_example
    assert 'name="EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE"' in setup
    assert 'class="nws-polygon-extent-row"' in setup
    assert "Clip to Range - Recommended" in setup
    assert "Full Original Shape" in setup
    assert "Smaller cells can require a lot of CPU/RAM." in setup
    assert 'reason="polygon-extent-change"' in setup
    assert 'normalize_nws_polygon_extent_mode_gui' in setup
    assert 'EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE' in setup
    assert 'NWS_POLYGON_EXTENT_CLIP_RANGE = "clip-range"' in external
    assert 'NWS_POLYGON_EXTENT_FULL_ORIGINAL = "full-original"' in external
    assert 'NWS_RASTER_FABRIC_FULL_SHAPE_MAX_FINE_CELLS = 12_000_000' in external
    assert 'maximum_total_fine_cells=fine_cell_limit' in external
    assert 'coverage_full_shape_safety_fallback' in external
    assert 'polygon_extent_mode' in external
    assert 'Removed incompatible NWS coverage cache' in installer
    assert 'nws-coverage-v12' in installer
    assert 'maximum_total_fine_cells: Optional[int] = None' in fabric
    assert 'def _estimate_fine_grid_cells' in fabric
    assert 'estimated total fine grid' in fabric
    assert "gaussian-marching-squares-exclusive" in fabric
    assert "def _marching_squares_geometry" in fabric
    assert 'NWS_RASTER_FABRIC_DEFAULT_OUTPUT_CELL_METERS = 300' in external
    assert 'class="nws-settings-grid"' in setup
    assert '.nws-settings-grid { display:grid; grid-template-columns:repeat(4' in setup
    assert 'maybe_consume_nws_rebuild_request()' in external
    assert '_FORCED_FETCH_REASON.pop("nws_alerts"' in external
    assert 'NWS-V45-POLY' in external

    assert "test_ais_icons_timing_i184.py" in manifest
    assert "app/assets/ais-civil.png" in manifest
    assert "app/assets/ais-law.png" in manifest
    assert "source-cycle-timing" in setup
    assert "Last fetch + prepare" in setup
    assert "total_cycle_duration_seconds" in external
    assert "isolated-per-source-process-workers" in external
    assert "gateway_data_component=\"true\"" in external
    assert "incident-level-multipolygon" in external
    assert "NIFC_FETCH_ATTEMPTS = 3" in external
    assert "last_known_good_retained" in external
    assert "test_external_source_workers_i184.py" in manifest
    assert "test_nifc_grouping_i184.py" in manifest
    assert "test_nifc_stale_lifecycle_i192.py" in manifest
    assert "Enforces NIFC stale time against authoritative WFIGS perimeter timestamps" in changelog
    assert "NIFC_SOURCE_TIMESTAMP_FIELDS" in external
    assert "def filter_nifc_features_by_source_expiry" in external
    assert 'source_expiry_absolute="true"' in external
    assert "source_records_expired" in external
    assert "gateway_data_tombstones_planned" in external
    assert "unsafe-source-timestamp-coverage" in external
    assert 'icon_variant="{xml_attr(icon_variant)}"' in external
    assert '<track course="" speed=' in external
    assert 'NIFC_MIN_COMPONENT_ACRES = 10.0' in external
    assert 'def _nifc_fill_all_holes' in external
    assert 'def _nifc_filter_small_components' in external
    assert 'duplicate_labels_suppressed' in external
    assert 'sub_10_acre_components_filtered' in external
    assert 'Preserving persistent Replay period index' in installer
    assert 'rebuild_replay_period_index' not in installer
    assert 'test_replay_index_install_i184.py' in manifest
    assert 'test_nws_nifc_regressions_i184.py' in manifest
    assert 'test_replay_index_rebuild_i185.py' in manifest
    assert 'test_replay_index_ui_i185.py' in manifest
    assert 'REPLAY_PERIOD_INDEX_SCHEMA_VERSION = 8' in replay
    assert 'replay_chunks_rebuild' in replay
    assert 'replay_search_aliases' in replay
    assert 'replay_search_chunks' in replay
    assert 'replay_period_identities' in replay
    assert 'def _replay_period_resolve' in replay
    assert 'stable_id' in replay
    assert 'def replay_api_search' in replay
    assert 'REPLAY_SEARCH_FIELDS' in replay
    assert 'path == "/api/replay/v1/search"' in setup
    assert '/api/replay/v1/search' in setup
    assert 'tests/test_replay_search_i193.py' in manifest
    assert 'tests/test_replay_period_identity_i194.py' in manifest
    assert 'fcntl.LOCK_EX | fcntl.LOCK_NB' in replay
    assert 'Rebuild already in progress.' in replay
    assert 'id="replayRebuildIndex"' in setup
    assert setup.index('id="replayRebuildIndex"') < setup.index('id="replayMergeSelected"')
    assert '/replay-rebuild-index' in setup

    assert "app/tak_gateway_priority_chain.py" in manifest
    assert "app/priority_chain_card.js" in manifest
    assert "docs/PRIORITY-CHAIN.md" in manifest
    assert "tests/test_priority_chain_i186.py" in manifest
    assert "tests/test_release_i197.py" in manifest
    replay = (ROOT / "app" / "tak_gateway_replay.py").read_text()
    setup = (ROOT / "app" / "tak_gateway_setup_web.py").read_text()
    for marker in ("REPLAY_PERIOD_INDEX_SCHEMA_VERSION = 8", "REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS = 15 * 60", "replay_state_checkpoints", "replay_period_identity_aliases", "lineage_key", "def replay_api_state", "def replay_maintenance_status", "def _start_replay_post_index_maintenance", "def rebuild_replay_state_checkpoints"):
        assert marker in replay, marker
    for marker in ("period_id", "def _replay_state_prune_checkpoints", "def _replay_state_adopt_legacy_checkpoints", '"extending"', '"pruning"'):
        assert marker in replay, marker
    assert 'path == "/api/replay/v1/state"' in setup or '"/api/replay/v1/state"' in setup
    assert "tests/test_replay_state_i195.py" in manifest
    assert "tests/test_replay_maintenance_i196.py" in manifest
    assert "tests/test_replay_index_status_i197.py" in manifest
    assert "tests/test_replay_rolling_checkpoints_i198.py" in manifest
    assert "tests/test_replay_checkpoint_safety_i199.py" in manifest
    assert "tests/test_direct_feed_pli_relay_i200.py" in manifest
    assert "tests/test_direct_feed_pli_failover_i201.py" in manifest
    assert "tests/test_direct_feed_runtime_ui_i202.py" in manifest
    assert "tests/test_replay_continuity_i204.py" in manifest
    assert "tests/test_replay_retention_i205.py" in manifest
    assert "tests/test_replay_management_adsb_i206.py" in manifest
    assert "tests/test_replay_webgui_i207.py" in manifest
    assert 'id="replaySelectAll">Select All</button>' in setup
    assert 'id="replayDeleteSelected" disabled>Delete Selected</button>' in setup
    assert setup.index('id="replayDeleteSelected"') < setup.index('id="replayRebuildIndex"')
    assert '/replay-delete-periods' in setup
    assert 'id="adsbRangeMilesI206"' in setup
    assert '<select name="ADSB_RANGE_NM">' not in setup
    assert 'def delete_replay_periods' in replay
    assert 'def _replay_i206_entry_name' in replay
    assert "app/tak_gateway_replay_recorder.py" in manifest
    assert "systemd/tak-replay-recorder.service" in manifest
    assert "tak-replay-recorder.service" in installer
    assert '"tak-replay-recorder.service"' in cli
    assert "Adds a dedicated always-on Replay continuity watchdog service" in changelog
    assert "ensure_recording_continuity_tick" in replay
    assert "cleanup_wall_clock_retention" in replay
    assert "retention_keep_from" in replay
    assert "genuine recording gap" in replay.lower()
    assert "tests/test_adsb_fallback_filters_i203.py" in manifest
    assert 'DIRECT_FEED_EUD_PLI_RELAY_ENABLE="true"' in direct_example
    assert 'DIRECT_FEED_EUD_PLI_FAILOVER_ENABLE="true"' in direct_example
    assert 'DIRECT_FEED_EUD_PLI_OTS_EVIDENCE_SECONDS="20"' in direct_example
    assert 'DIRECT_FEED_EUD_PLI_FAILBACK_GRACE_SECONDS="20"' in direct_example
    assert "OTS Primary" in (APP / "tak_direct_feed.py").read_text()
    assert "process_eud_pli_relay" in (APP / "tak_direct_feed.py").read_text()
    assert "Replay Index Status" in setup
    assert "applyReplayMaintenanceStatus(status)" in setup
    assert "identity_count" in replay and "alias_count" in replay
    assert 'id="priorityChainCard"' in setup
    assert 'Priority Callsigns' in setup
    assert 'Last-known maximum age (minutes)' in setup
    assert 'Current Active Center' in setup
    assert 'id="priorityCopyFallback"' in setup
    assert 'id="priorityChooseFallbackMap"' in setup
    assert 'id="priorityViewResolvedMap"' in setup
    assert 'id="priorityHistoryDate"' in setup
    assert '/priority-chain-history-download' in setup
    assert 'PRIORITY_SOURCE_{source_id.upper()}' in setup and 'SOURCE_IDS = ("adsb", "usgs", "nws", "nifc", "firms", "ais", "nhc")' in priority
    assert 'UPWARD_REQUIRED_PLI = 3' in priority
    assert 'priority-chain-resolution-' in priority
    assert 'switched downward immediately' in priority
    assert '/tiles/smoke-esri-street/' in priority_js
    assert 'TILE_CACHE_LIMIT_BYTES = 20 * 1024 * 1024' in priority_js
    assert 'DEFAULT_MAP_ZOOM = 8' in priority_js
    assert 'PREFETCH_CONCURRENCY = 2' in priority_js
    assert 'requestIdleCallback' in priority_js
    assert 'requestAnimationFrame(renderMapNow)' in priority_js
    assert "tiles.innerHTML = ''" not in priority_js
    assert 'priority-drag-handle' in setup
    assert 'draggable="true"' in setup
    assert 'callsign.lower()' in setup
    assert 'priority-fallback-actions' in setup
    assert 'font-size:14px' in setup
    assert '::-webkit-inner-spin-button' in setup and 'opacity:1; margin:0; padding:0;' in setup
    assert 'DIRECT_FEED_PRIORITY_PLI_ENABLE="true"' in direct_example
    assert 'DIRECT_FEED_PRIORITY_PLI_ENABLE' in setup
    assert 'TAK Server / OTS Connection' in setup
    write_cache_body = basemaps.split('def write_cache', 1)[1].split('def _keyed_lock', 1)[0]
    assert 'os.fsync' not in write_cache_body


    assert "app/tak_gateway_source_extensions.py" in manifest
    assert "app/source-extension-builder.js" in manifest
    assert "app/source-extension-builder.css" in manifest
    assert "app/source_extension_builder_card.py" in manifest
    assert "systemd/tak-source-extensions.service" in manifest
    assert "docs/SOURCE-EXTENSIONS.md" in manifest
    assert "tests/test_source_extension_builder_i190.py" in manifest
    assert "tests/test_source_extension_analyzer_i190.py" in manifest
    assert "tests/test_source_extension_routes_i190.py" in manifest
    assert "tests/test_source_extension_edit_state_i190.py" in manifest
    assert "tests/test_source_extension_preview_map_i190.py" in manifest
    assert 'RUNTIME_VERSION = "source-extension-runtime-v1-i192"' in source_extensions
    assert 'version="i192"' in source_extensions
    assert "scheduleDropdownHtml" in source_builder_js
    assert "Every 6 hours — Recommended" not in source_builder_js
    assert "data-se-run" in source_builder_js
    assert "/api/source-extensions/v1/run" in source_builder_js
    assert "/api/source-extensions/v1/export?token=" in source_builder_js
    assert ".se-map-preview" in source_builder_css
    assert ".se-update-grid" in source_builder_css
    assert "NoNewPrivileges=true" in source_unit
    assert "ReadWritePaths=/etc/tak-gateway/source-extensions" in source_unit
    assert "tak-source-extensions.service" in installer
    assert '"tak-source-extensions.service"' in cli
    assert "/etc/tak-gateway/source-extensions/definitions" in installer
    assert "/var/lib/tak-gateway/source-extensions/drafts" in installer
    assert "/var/lib/tak-gateway/source-extensions/edit-sessions" in installer
    assert "/var/lib/tak-gateway/source-extensions/edit-session-secrets" in installer
    assert "/api/source-extensions/v1/edit-session" in setup
    assert "restoreExplicitOperatorConfiguration" in source_builder_js
    assert "assessAnalysisMerge" in source_builder_js
    assert "drawInteractivePreviewMap" in source_builder_js
    assert "ResizeObserver" in source_builder_js
    assert "Fit to data" not in source_builder_js
    assert 'id="seImportButton">Import</button>' in (APP / "source_extension_builder_card.py").read_text()
    assert "Unsaved edit" in source_builder_js
    assert "/run/tak-gateway/source-extensions" in installer
    assert "ensure_tak_gateway_tmpfiles_rule" in installer
    assert "SOURCE_EXTENSIONS_READY" in installer
    assert "tests/test_gateway_data_source_extensions_i192.py" in manifest
    assert 'SOURCE_EXTENSION_SOURCE_PREFIX = "source_extension:"' in external
    assert 'SOURCE_EXTENSION_REGISTRY_VERSION = "source-extension-registry-v1-i192"' in external
    assert '"dynamic_source_discovery": True' in setup
    assert '"source_extension_registry": True' in setup
    assert '"zero_object_source_rows": True' in setup
    assert '"source_registry"' in setup
    assert 'def _refresh_gateway_data_source_registry' in source_extensions


def test_existing_safety_contracts_remain():
    external = (APP / "tak_external_sources.py").read_text()
    replay = (APP / "tak_gateway_replay.py").read_text()
    setup = (APP / "tak_gateway_setup_web.py").read_text()
    assert "AIS_CONNECTION_STATE" in external and "AIS_VESSEL_CACHE_STATE" in external
    assert "AISStream unavailable: HTTP 503 Service Unavailable" in external
    assert not re.search(
        r"REPLAY[^\n]{0,40}TIMEOUT\s*=\s*(?:1[2-9][0-9]|[2-9][0-9]{2,})",
        setup + replay,
        re.I,
    )
    assert "period_index" in replay
    for marker in ("REPLAY_PERIOD_INDEX_SCHEMA_VERSION = 8", "REPLAY_STATE_CHECKPOINT_INTERVAL_SECONDS = 15 * 60", "replay_state_checkpoints", "def replay_api_state", "def rebuild_replay_state_checkpoints"):
        assert marker in replay, marker
    assert 'path == "/api/replay/v1/state"' in setup or '"/api/replay/v1/state"' in setup
    manifest = (ROOT / "MANIFEST.md").read_text()
    assert "tests/test_replay_state_i195.py" in manifest
    assert "tests/test_release_i197.py" in manifest


if __name__ == "__main__":
    test_release_contract()
    test_existing_safety_contracts_remain()
    print("TAK Gateway i213 release contract tests passed")
    sys.stdout.flush()
    os._exit(0)
