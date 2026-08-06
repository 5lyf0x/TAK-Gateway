from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"


def test_preview_map_uses_one_responsive_coordinate_space():
    js = (APP / "source-extension-builder.js").read_text()
    css = (APP / "source-extension-builder.css").read_text()
    assert "const width = 720, height = 330" not in js
    assert 'preserveAspectRatio="none"' not in js
    assert "Math.round(element.clientWidth)" in js
    assert "Math.round(element.clientHeight)" in js
    assert "svg.setAttribute('viewBox', `0 0 ${width} ${height}`)" in js
    assert "svg.setAttribute('width', String(width))" in js
    assert "svg.setAttribute('height', String(height))" in js
    assert "ResizeObserver" in js
    assert "drawInteractivePreviewMap" in js
    assert ".se-map-preview svg{width:auto;height:auto" in css


def test_preview_map_is_interactive_read_only_without_fit_button():
    js = (APP / "source-extension-builder.js").read_text()
    for required in (
        'data-se-map-zoom="in"',
        'data-se-map-zoom="out"',
        "element.addEventListener('pointerdown'",
        "element.addEventListener('pointermove'",
        "element.addEventListener('wheel'",
        "element.addEventListener('dblclick'",
        "pinchDistance",
        "touch-action:none",
        "previewMapViews",
    ):
        assert required in js or required in (APP / "source-extension-builder.css").read_text()
    assert "Fit to data" not in js
    assert "fit-to-data" not in js.lower()
    assert "refreshAppearancePreview" in js
    refresh = js[js.index("function refreshAppearancePreview"):js.index("function bindStep")]
    assert "drawInteractivePreviewMap('seAppearanceMap')" in refresh
    assert "host.innerHTML = mapPreviewHtml" not in refresh


def test_preview_technical_diagnostics_and_crs_contract():
    js = (APP / "source-extension-builder.js").read_text()
    assert "previewDiagnosticsHtml" in js
    assert "Detected CRS" in js
    assert "Geographic bounds" in js
    assert "WGS 84 (EPSG:4326)" in js
    assert "GeoJSON longitude, latitude" in js
    assert "previewBoundsText" in js


def test_source_extension_card_actions_are_compact_and_same_row():
    card = (APP / "source_extension_builder_card.py").read_text()
    css = (APP / "source-extension-builder.css").read_text()
    assert 'id="seImportButton">Import</button>' in card
    assert 'Import .tkgsource' not in card
    assert card.index('id="seImportButton"') < card.index('id="seNewButton"')
    assert ".se-toolbar-actions{flex-wrap:nowrap" in css
    assert "@media(max-width:650px){.se-toolbar-actions{flex-wrap:wrap}" in css
