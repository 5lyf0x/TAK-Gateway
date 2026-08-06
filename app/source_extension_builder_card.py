"""TAK Gateway Source Extension Builder Web GUI card."""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict

from tak_gateway_source_extensions import list_definitions


def e(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def source_extension_builder_card_html(token: str, collapsible_card_start, collapsible_close) -> str:
    rows = list_definitions()
    count = len(rows)
    enabled = sum(1 for row in rows if row.get("enabled"))
    status_text = f"{count} installed · {enabled} enabled" if count else "No extensions installed"
    return f'''{collapsible_card_start("Source Extensions", "Connect an external data source by pasting its URL. TAK Gateway analyzes the source, recommends the setup, preserves completed new-source drafts and installed-source edit recovery, previews the result, and keeps technical settings available only when needed.", "", enabled > 0, open=True, card_id="source-extensions")}
<link rel="stylesheet" href="/source-extension-builder.css?token={e(token)}">
<div id="sourceExtensionBuilder" class="se-root" data-token="{e(token)}">
  <div class="se-card-toolbar">
    <div>
      <div class="se-card-status"><span class="se-status-lamp {'se-status-on' if enabled else ''}"></span><strong>Source Extension Runtime</strong><span id="seInstalledSummary">{e(status_text)}</span></div>
      <p class="help">Paste a source URL, confirm what TAK Gateway detects, choose how it looks and where it appears, preview it on a map, and enable it. Completed new-source steps are saved as drafts; installed-source edits are preserved with the installed source.</p>
    </div>
    <div class="se-toolbar-actions">
      <button type="button" class="secondary" id="seImportButton">Import</button>
      <button type="button" id="seNewButton">New Source</button>
      <input id="seImportInput" type="file" accept=".tkgsource,application/zip" hidden>
    </div>
  </div>
  <div id="seInstalledList" class="se-installed-list"><div class="se-empty">Loading installed source extensions…</div></div>
</div>
<div id="seBuilderOverlay" class="se-overlay" aria-hidden="true">
  <section class="se-window" role="dialog" aria-modal="true" aria-labelledby="seBuilderTitle">
    <header class="se-window-head">
      <div><h2 id="seBuilderTitle">Source Extension Builder</h2><p id="seBuilderSubtitle">Automated setup with plain-language recommendations. Advanced settings remain available when needed.</p></div>
      <div class="se-window-head-actions"><span class="se-pill se-warn" id="seDraftStatus">Draft</span><button type="button" class="danger" id="seDiscardEdit" hidden>Discard Changes</button><button type="button" class="secondary" id="seCloseBuilder">Close</button></div>
    </header>
    <div class="se-builder-layout">
      <nav class="se-step-rail" aria-label="Source builder steps"><div id="seStepList"></div><div class="se-progress"><div id="seProgressFill"></div></div><div id="seProgressText">Step 1 of 7</div></nav>
      <main class="se-workspace"><div class="se-work-head"><div><h3 id="seStepTitle"></h3><p id="seStepHelp"></p></div><span id="seStepCount"></span></div><div id="seStepContent" class="se-content"></div></main>
    </div>
    <footer class="se-window-foot"><div><button type="button" class="secondary" id="seDefinitionPreview">Technical Definition</button><span class="se-autosave-note">Completed steps save automatically</span></div><div><button type="button" class="secondary" id="seBack">Back</button><button type="button" id="seNext">Next</button></div></footer>
  </section>
</div>
<div id="seDefinitionOverlay" class="se-overlay se-definition-overlay" aria-hidden="true"><section class="se-definition-window"><header><h2>Generated Source Definition</h2><button type="button" class="secondary" id="seCloseDefinition">Close</button></header><pre id="seDefinitionText"></pre></section></div>
<div id="seToast" class="se-toast" aria-live="polite"></div>
<script src="/source-extension-builder.js?token={e(token)}"></script>
{collapsible_close()}'''
