(function () {
  'use strict';

  const root = document.getElementById('sourceExtensionBuilder');
  if (!root) return;

  const token = root.dataset.token || '';
  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[char]);
  const clone = (value) => JSON.parse(JSON.stringify(value));

  const steps = [
    ['Connect & Analyze', 'Paste the source address. TAK Gateway will retrieve a safe sample and recommend the configuration.'],
    ['Confirm Data', 'Confirm what the source contains and which records you want to include.'],
    ['Appearance', 'Choose how the source will look in TAK Map and compatible TAK clients.'],
    ['Updates', 'Choose how often TAK Gateway should check the source and what to do during an outage.'],
    ['Publish', 'Choose where the validated source data should be available.'],
    ['Preview', 'Run a complete test without publishing or deleting anything.'],
    ['Activate & Export', 'Save the source, enable it on this Gateway, or export a reusable package.']
  ];

  const defaultDefinition = () => ({
    schema: 'tak-gateway-source-extension-v1',
    schema_version: 1,
    id: 'new-source',
    name: 'New Source',
    description: '',
    publisher: '',
    version: '1.0.0',
    attribution: '',
    license: '',
    enabled: false,
    autostart: true,
    audit_note: '',
    connector: {
      type: 'http-json',
      method: 'GET',
      url: '',
      headers: {},
      query: {},
      body: '',
      auth: { type: 'none', header_name: 'X-API-Key', query_name: 'api_key', username: '' },
      tls_verify: true,
      allow_private_network: false,
      follow_redirects: false
    },
    retrieval: {
      interval_seconds: 300,
      timeout_seconds: 10,
      max_response_mb: 20,
      retry_seconds: 60,
      max_records: 1000
    },
    records: { path: '$.features[*]', mode: 'full-snapshot' },
    mapping: {
      uid: '$.id',
      name: '$.properties.name',
      description: '$.properties.description',
      status: '$.properties.status',
      observed_at: '',
      geometry: '$.geometry',
      latitude: '',
      longitude: '',
      altitude: '',
      remarks_template: '{description}',
      group_by: ''
    },
    processing: {
      make_valid: true,
      remove_holes: false,
      dissolve: false,
      decompose_multi: false,
      simplify: false,
      simplify_tolerance: 0.0001,
      max_transport_vertices: 500,
      minimum_component_area: 0,
      minimum_component_area_unit: 'acres',
      representative_point: true,
      coverage_validate: false,
      coverage_clean: false,
      coverage_simplify: false
    },
    presentation: {
      registry_id: 'tak.generic.neutral',
      cot_type: 'a-n-G-U-C',
      sidc: 'SNGPU----------',
      usericon: '',
      affiliation: 'neutral',
      label_template: '{name}',
      stroke_argb: '-16776961',
      fill_argb: '536871167',
      stroke_width: 2,
      labels_visible: true
    },
    filters: [],
    lifecycle: {
      failure_behavior: 'pause-preserve-lkg',
      stale_seconds: 3600,
      missing_record: 'remove-after-successful-snapshot',
      delete_confirmation_cycles: 1
    },
    publication: {
      gateway_data_tak_map: true,
      direct_feed: false,
      tak_server_destinations: false,
      recording_replay: false
    }
  });

  const freshState = () => {
    const definition = defaultDefinition();
    const guided = {
      sourceUrl: '',
      serviceType: 'unknown',
      originalArcgisLayerUrl: '',
      authRequired: false,
      categoryPath: '',
      categoryValue: '',
      categoryOptions: [],
      arcgisFields: [],
      updatePreset: '300',
      customIntervalValue: 5,
      customIntervalUnit: 'minutes',
      keepLastGood: true,
      iconSearch: '',
      showLabelSymbol: false,
      noOutline: false,
      noFill: false,
      strokeOpacity: 100,
      fillOpacity: 20,
      advancedOpen: {}
    };
    return {
      step: 0,
      complete: new Set(),
      definition,
      secrets: {},
      sample: null,
      sampleMeta: null,
      analysis: null,
      dryRun: null,
      icons: [],
      registrySource: '',
      editing: false,
      installedSourceId: '',
      editSessionSaving: false,
      editSessionSavedAt: '',
      analysisMergeNotice: null,
      baseDefinition: null,
      importValidation: null,
      recommended: { definition: clone(definition), guided: clone(guided) },
      draftSaving: false,
      draftSavedAt: '',
      draftId: '',
      guided
    };
  };

  let state = freshState();
  const previewMapViews = new Map();

  function resetPreviewMapViews() {
    previewMapViews.clear();
  }

  function workingStateSnapshot() {
    return {
      definition: clone(state.definition),
      guided: clone(state.guided),
      sample: clone(state.sample),
      sampleMeta: clone(state.sampleMeta),
      analysis: clone(state.analysis),
      dryRun: clone(state.dryRun),
      analysisMergeNotice: clone(state.analysisMergeNotice),
      complete: new Set([...state.complete]),
      recommended: clone(state.recommended)
    };
  }

  function restoreWorkingState(snapshot) {
    if (!snapshot) return;
    state.definition = clone(snapshot.definition);
    state.guided = clone(snapshot.guided);
    state.sample = clone(snapshot.sample);
    state.sampleMeta = clone(snapshot.sampleMeta);
    state.analysis = clone(snapshot.analysis);
    state.dryRun = clone(snapshot.dryRun);
    state.analysisMergeNotice = clone(snapshot.analysisMergeNotice);
    state.complete = new Set([...(snapshot.complete || [])]);
    state.recommended = clone(snapshot.recommended);
  }

  function builderStatePayload() {
    return {
      definition: clone(state.definition),
      guided: clone(state.guided),
      sample: clone(state.sample),
      sample_meta: clone(state.sampleMeta),
      analysis: clone(state.analysis),
      dry_run: clone(state.dryRun),
      analysis_merge_notice: clone(state.analysisMergeNotice),
      completed_steps: [...state.complete].sort((a, b) => a - b)
    };
  }

  function applyRecoveredBuilderState(recovered, installedDefinition) {
    const working = recovered?.builder_state || {};
    initializeEditedState(working.definition || installedDefinition, true, true);
    if (working.guided && typeof working.guided === 'object') state.guided = { ...state.guided, ...clone(working.guided), advancedOpen: {} };
    state.sample = clone(working.sample ?? null);
    state.sampleMeta = clone(working.sample_meta ?? null);
    state.analysis = clone(working.analysis ?? null);
    state.dryRun = clone(working.dry_run ?? null);
    state.analysisMergeNotice = clone(working.analysis_merge_notice ?? null);
    state.complete = new Set(Array.isArray(working.completed_steps) ? working.completed_steps.map(Number).filter((value) => value >= 0 && value < steps.length) : [...Array(steps.length).keys()]);
    state.editSessionSavedAt = recovered.saved_at || '';
    initializeGuidedStyle();
    captureRecommendedState();
  }

  function toast(message, error) {
    const el = $('seToast');
    el.textContent = message;
    el.className = 'se-toast se-show' + (error ? ' se-error' : '');
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { el.className = 'se-toast'; }, 3500);
  }

  async function api(path, options = {}) {
    const separator = path.includes('?') ? '&' : '?';
    const response = await fetch(path + separator + 'token=' + encodeURIComponent(token), {
      cache: 'no-store',
      ...options,
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) }
    });
    let data = {};
    try {
      data = await response.json();
    } catch (_) {
      data = { ok: false, error: await response.text() };
    }
    if (!response.ok || data.ok === false) {
      throw new Error(data.error || data.message || ('Request failed: ' + response.status));
    }
    return data;
  }

  function get(object, path) {
    return path.split('.').reduce((value, key) => value && value[key] !== undefined ? value[key] : undefined, object);
  }

  function set(object, path, value) {
    const parts = path.split('.');
    let target = object;
    parts.slice(0, -1).forEach((key) => {
      if (!target[key] || typeof target[key] !== 'object') target[key] = {};
      target = target[key];
    });
    target[parts[parts.length - 1]] = value;
  }

  function slug(value) {
    return String(value || '').trim().toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 96) || 'source-extension';
  }

  function titleFromToken(value) {
    return String(value || '')
      .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
      .replace(/[_-]+/g, ' ')
      .replace(/\b\w/g, (char) => char.toUpperCase())
      .trim();
  }

  function parseJsonObject(value, label) {
    if (!String(value || '').trim()) return {};
    let parsed;
    try { parsed = JSON.parse(value); } catch (_) { throw new Error(label + ' must be valid JSON.'); }
    if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') throw new Error(label + ' must be a JSON object.');
    return parsed;
  }

  function field(label, path, value, type = 'text', help = '', required = false) {
    const id = 'se-' + path.replace(/[^a-z0-9]/gi, '-');
    return `<div class="se-field"><label for="${id}">${esc(label)}${required ? ' <span class="se-required">*</span>' : ''}</label><input id="${id}" data-path="${esc(path)}" type="${type}" value="${esc(value ?? '')}">${help ? `<p class="se-help">${esc(help)}</p>` : ''}</div>`;
  }

  function guidedField(label, key, value, type = 'text', help = '', required = false) {
    const id = 'se-guided-' + key.replace(/[^a-z0-9]/gi, '-');
    return `<div class="se-field"><label for="${id}">${esc(label)}${required ? ' <span class="se-required">*</span>' : ''}</label><input id="${id}" data-guided="${esc(key)}" type="${type}" value="${esc(value ?? '')}">${help ? `<p class="se-help">${esc(help)}</p>` : ''}</div>`;
  }

  function textarea(label, path, value, help = '') {
    const id = 'se-' + path.replace(/[^a-z0-9]/gi, '-');
    return `<div class="se-field"><label for="${id}">${esc(label)}</label><textarea id="${id}" data-path="${esc(path)}">${esc(value ?? '')}</textarea>${help ? `<p class="se-help">${esc(help)}</p>` : ''}</div>`;
  }

  function select(label, path, value, options, help = '') {
    const id = 'se-' + path.replace(/[^a-z0-9]/gi, '-');
    return `<div class="se-field"><label for="${id}">${esc(label)}</label><select id="${id}" data-path="${esc(path)}">${options.map(([optionValue, optionLabel]) => `<option value="${esc(optionValue)}" ${String(optionValue) === String(value) ? 'selected' : ''}>${esc(optionLabel)}</option>`).join('')}</select>${help ? `<p class="se-help">${esc(help)}</p>` : ''}</div>`;
  }

  function guidedSelect(label, key, value, options, help = '') {
    const id = 'se-guided-' + key.replace(/[^a-z0-9]/gi, '-');
    return `<div class="se-field"><label for="${id}">${esc(label)}</label><select id="${id}" data-guided="${esc(key)}">${options.map(([optionValue, optionLabel]) => `<option value="${esc(optionValue)}" ${String(optionValue) === String(value) ? 'selected' : ''}>${esc(optionLabel)}</option>`).join('')}</select>${help ? `<p class="se-help">${esc(help)}</p>` : ''}</div>`;
  }

  function numberField(label, path, value, min, max, step, help = '') {
    const id = 'se-' + path.replace(/[^a-z0-9]/gi, '-');
    return `<div class="se-field"><label for="${id}">${esc(label)}</label><div class="se-number-wrap"><input id="${id}" data-path="${esc(path)}" data-number="true" type="number" value="${esc(value)}" min="${min}" max="${max}" step="${step}"><div class="se-stepper"><button type="button" data-step-target="${id}" data-step-direction="1" aria-label="Increase ${esc(label)}">▲</button><button type="button" data-step-target="${id}" data-step-direction="-1" aria-label="Decrease ${esc(label)}">▼</button></div></div>${help ? `<p class="se-help">${esc(help)}</p>` : ''}</div>`;
  }

  function check(label, path, checked, help = '') {
    const id = 'se-' + path.replace(/[^a-z0-9]/gi, '-');
    return `<label class="se-check" for="${id}"><input id="${id}" type="checkbox" data-path="${esc(path)}" ${checked ? 'checked' : ''}><span><strong>${esc(label)}</strong>${help ? `<span class="se-help" style="display:block">${esc(help)}</span>` : ''}</span></label>`;
  }

  function guidedCheck(label, key, checked, help = '') {
    const id = 'se-guided-' + key.replace(/[^a-z0-9]/gi, '-');
    return `<label class="se-check" for="${id}"><input id="${id}" type="checkbox" data-guided="${esc(key)}" ${checked ? 'checked' : ''}><span><strong>${esc(label)}</strong>${help ? `<span class="se-help" style="display:block">${esc(help)}</span>` : ''}</span></label>`;
  }

  function section(title, body, note = '') {
    return `<section class="se-section"><div class="se-section-head"><h4>${esc(title)}</h4>${note ? `<span>${esc(note)}</span>` : ''}</div>${body}</section>`;
  }

  function advanced(body, summary = 'Advanced Settings', key = '') {
    const safeKey = key || slug(summary);
    const open = !!state.guided.advancedOpen?.[safeKey];
    return `<details class="se-advanced" data-advanced-key="${esc(safeKey)}" ${open ? 'open' : ''}><summary>${esc(summary)}</summary><div class="se-advanced-body">${body}</div></details>`;
  }

  function statusBox(title, message, status = '') {
    const pill = status ? `<span class="se-pill ${status === 'ok' ? 'se-ok' : status === 'bad' ? 'se-bad' : 'se-warn'}">${status === 'ok' ? 'Ready' : status === 'bad' ? 'Action needed' : 'Pending'}</span>` : '';
    return `<div class="se-status-box"><div class="se-inline">${pill}<strong>${esc(title)}</strong></div><p>${esc(message)}</p></div>`;
  }

  function geometryFamily() {
    const types = sampleGeometryTypes();
    if (!types.length) return 'unknown';
    if (types.every((type) => /Polygon/i.test(type))) return 'polygon';
    if (types.every((type) => /LineString/i.test(type))) return 'line';
    if (types.every((type) => /Point/i.test(type))) return 'point';
    return 'mixed';
  }

  function captureRecommendedState() {
    state.recommended = { definition: clone(state.definition), guided: clone(state.guided) };
  }

  function initializeGuidedStyle() {
    state.guided.strokeOpacity = argbAlphaPercent(state.definition.presentation.stroke_argb, 100);
    state.guided.fillOpacity = argbAlphaPercent(state.definition.presentation.fill_argb, 20);
    state.guided.noOutline = state.guided.strokeOpacity === 0;
    state.guided.noFill = state.guided.fillOpacity === 0;
    state.guided.authRequired = (state.definition.connector.auth?.type || 'none') !== 'none';
  }

  function resetStepToRecommended(index) {
    const snapshot = state.recommended;
    if (!snapshot) return;
    const copyPaths = (paths) => paths.forEach((path) => set(state.definition, path, clone(get(snapshot.definition, path))));
    if (index === 0) {
      copyPaths(['connector']);
      state.guided.sourceUrl = snapshot.guided.sourceUrl;
      state.guided.authRequired = snapshot.guided.authRequired;
      state.guided.serviceType = snapshot.guided.serviceType;
      state.guided.originalArcgisLayerUrl = snapshot.guided.originalArcgisLayerUrl;
    } else if (index === 1) {
      copyPaths(['name', 'id', 'description', 'publisher', 'attribution', 'license', 'version', 'records', 'mapping', 'filters']);
      state.guided.categoryPath = snapshot.guided.categoryPath;
      state.guided.categoryValue = snapshot.guided.categoryValue;
    } else if (index === 2) {
      copyPaths(['presentation', 'processing']);
      state.guided.iconSearch = '';
      state.guided.showLabelSymbol = snapshot.guided.showLabelSymbol;
      state.guided.noOutline = snapshot.guided.noOutline;
      state.guided.noFill = snapshot.guided.noFill;
      state.guided.strokeOpacity = snapshot.guided.strokeOpacity;
      state.guided.fillOpacity = snapshot.guided.fillOpacity;
    } else if (index === 3) {
      copyPaths(['retrieval', 'lifecycle']);
      state.guided.updatePreset = snapshot.guided.updatePreset;
      state.guided.customIntervalValue = snapshot.guided.customIntervalValue;
      state.guided.customIntervalUnit = snapshot.guided.customIntervalUnit;
      state.guided.keepLastGood = snapshot.guided.keepLastGood;
    } else if (index === 4) {
      copyPaths(['publication']);
    } else if (index === 5) {
      state.dryRun = null;
    } else if (index === 6) {
      copyPaths(['autostart', 'audit_note']);
    }
    state.guided.advancedOpen = {};
    render();
    toast('This step was reset to the recommended settings.');
    if (state.complete.has(index)) saveDraftProgress(index, true);
  }

  function resetActionHtml(index) {
    return `<div class="se-reset-row"><button type="button" class="secondary" id="seResetRecommended" data-reset-step="${index}">Reset to Recommended</button><span>Only this step will be reset.</span></div>`;
  }

  function suggestion(fieldName) {
    return (state.analysis?.suggestions || []).find((item) => item.field === fieldName);
  }

  function applyRecommendations() {
    let count = 0;
    (state.analysis?.suggestions || []).forEach((item) => {
      if (item.status === 'recommended' && item.value) {
        set(state.definition, item.field, item.value);
        count += 1;
      }
    });
    applyAutomaticDefaults();
    return count;
  }

  function recordsFromPayload(payload, recordsPath) {
    if (!payload) return [];
    if (Array.isArray(payload)) return payload.filter((item) => item && typeof item === 'object');
    if (Array.isArray(payload.features)) return payload.features.filter((item) => item && typeof item === 'object');
    if (recordsPath && /^\$\.[A-Za-z0-9_]+\[\*\]$/.test(recordsPath)) {
      const key = recordsPath.slice(2, -3);
      if (Array.isArray(payload[key])) return payload[key].filter((item) => item && typeof item === 'object');
    }
    return typeof payload === 'object' ? [payload] : [];
  }

  function geometryFamilyFor(payload, definition) {
    const records = recordsFromPayload(payload, definition?.records?.path);
    const path = definition?.mapping?.geometry || '$.geometry';
    const kinds = new Set();
    records.slice(0, 100).forEach((record) => {
      const geometry = readPath(record, path);
      if (geometry?.type) kinds.add(String(geometry.type));
    });
    const hasPolygon = [...kinds].some((value) => /Polygon/i.test(value));
    const hasLine = [...kinds].some((value) => /LineString/i.test(value));
    const hasPoint = [...kinds].some((value) => /Point/i.test(value));
    const count = [hasPolygon, hasLine, hasPoint].filter(Boolean).length;
    return count > 1 ? 'mixed' : hasPolygon ? 'polygon' : hasLine ? 'line' : hasPoint ? 'point' : 'unknown';
  }

  function mappedPathExists(path, payload, recordsPath) {
    if (!path) return true;
    const records = recordsFromPayload(payload, recordsPath).slice(0, 100);
    return records.some((record) => readPath(record, path) !== undefined);
  }

  function restoreExplicitOperatorConfiguration(savedDefinition, savedGuided) {
    const preserved = [
      'name', 'id', 'description', 'publisher', 'version', 'attribution', 'license',
      'records', 'mapping', 'filters', 'processing', 'presentation', 'retrieval',
      'lifecycle', 'publication', 'autostart', 'audit_note'
    ];
    preserved.forEach((path) => { const value = get(savedDefinition, path); if (value !== undefined) set(state.definition, path, clone(value)); });
    const guidedKeys = [
      'authRequired', 'categoryPath', 'categoryValue', 'updatePreset',
      'customIntervalValue', 'customIntervalUnit', 'keepLastGood', 'iconSearch',
      'showLabelSymbol', 'noOutline', 'noFill', 'strokeOpacity', 'fillOpacity'
    ];
    guidedKeys.forEach((key) => { if (savedGuided[key] !== undefined) state.guided[key] = clone(savedGuided[key]); });
    state.guided.advancedOpen = {};
  }

  function assessAnalysisMerge(previousSnapshot) {
    const previousFamily = geometryFamilyFor(previousSnapshot.sample, previousSnapshot.definition);
    const currentFamily = geometryFamilyFor(state.sample, state.definition);
    const reviewSteps = new Set();
    const reasons = [];
    const mappingPaths = ['uid', 'name', 'description', 'status', 'observed_at', 'geometry', 'latitude', 'longitude', 'altitude'];
    const invalidMappings = mappingPaths.filter((key) => {
      const path = state.definition.mapping?.[key];
      return path && !mappedPathExists(path, state.sample, state.definition.records?.path);
    });
    if (invalidMappings.length) {
      reviewSteps.add(1);
      reviewSteps.add(5);
      reasons.push(`Mapped fields need review: ${invalidMappings.join(', ')}.`);
    }
    if (previousFamily !== 'unknown' && currentFamily !== 'unknown' && previousFamily !== currentFamily) {
      reviewSteps.add(1);
      reviewSteps.add(2);
      reviewSteps.add(5);
      reasons.push(`Geometry changed from ${previousFamily} to ${currentFamily}.`);
    }
    const previousCategoryPath = previousSnapshot.guided?.categoryPath || '';
    if (previousCategoryPath && !mappedPathExists(previousCategoryPath, state.sample, state.definition.records?.path)) {
      reviewSteps.add(1);
      reviewSteps.add(5);
      reasons.push('The saved category filter field is no longer present in the analyzed records.');
    }
    reviewSteps.forEach((step) => state.complete.delete(step));
    state.complete.add(0);
    state.complete.delete(5);
    if (!reviewSteps.has(5)) reasons.push('The previous preview was cleared because the source was analyzed again.');
    state.analysisMergeNotice = {
      preserved: 'Appearance, updates, publication, lifecycle, activation, filters, mappings, and advanced operator choices were preserved.',
      review_steps: [...reviewSteps].sort((a, b) => a - b),
      reasons
    };
  }

  function sampleEvidenceText() {
    const records = recordsFromSample().slice(0, 40);
    const evidence = [];
    const walk = (value, prefix = '', depth = 0) => {
      if (depth > 3 || value === null || value === undefined) return;
      if (Array.isArray(value)) {
        value.slice(0, 4).forEach((item) => walk(item, prefix, depth + 1));
        return;
      }
      if (typeof value === 'object') {
        Object.entries(value).slice(0, 80).forEach(([key, item]) => {
          const path = prefix ? `${prefix}.${key}` : key;
          evidence.push(path);
          walk(item, path, depth + 1);
        });
        return;
      }
      if (typeof value === 'string' || typeof value === 'number') evidence.push(String(value));
    };
    records.forEach((record) => walk(record));
    return evidence.join(' ').toLowerCase();
  }

  function sourceLooksLikeReferenceData() {
    const family = geometryFamily();
    if (family !== 'polygon' && family !== 'line') return false;
    const evidence = sampleEvidenceText();
    const referenceTerms = [
      'boundary', 'boundaries', 'reference', 'administrative', 'jurisdiction',
      'airspace', 'operations area', 'military operations area', 'restricted area',
      'warning area', 'district', 'region', 'zone', 'parcel', 'county', 'province',
      'territory', 'planning area', 'service area', 'coverage area'
    ];
    const operationalTerms = [
      'live position', 'current position', 'real-time', 'realtime', 'active alert',
      'detection time', 'last observed', 'incident update', 'tracking', 'telemetry'
    ];
    const referenceScore = referenceTerms.filter((term) => evidence.includes(term)).length;
    const operationalScore = operationalTerms.filter((term) => evidence.includes(term)).length;
    return referenceScore > operationalScore;
  }

  function setCustomIntervalParts(seconds) {
    const value = Math.max(10, Math.min(86400, Number(seconds || 300)));
    if (value >= 86400 && value % 86400 === 0) {
      state.guided.customIntervalValue = value / 86400;
      state.guided.customIntervalUnit = 'days';
    } else if (value >= 3600 && value % 3600 === 0) {
      state.guided.customIntervalValue = value / 3600;
      state.guided.customIntervalUnit = 'hours';
    } else {
      state.guided.customIntervalValue = Math.round(value / 60 * 100) / 100;
      state.guided.customIntervalUnit = 'minutes';
    }
  }

  function customIntervalSeconds() {
    const raw = Math.max(0.01, Number(state.guided.customIntervalValue || 1));
    const multiplier = state.guided.customIntervalUnit === 'days' ? 86400 : state.guided.customIntervalUnit === 'hours' ? 3600 : 60;
    return Math.max(10, Math.min(86400, Math.round(raw * multiplier)));
  }

  function applyAutomaticDefaults() {
    const analysis = state.analysis || {};
    const timestamp = suggestion('mapping.observed_at');
    const format = String(analysis.format || '');
    const family = geometryFamily();
    const hasTimestamp = timestamp?.status === 'recommended';

    state.definition.records.mode = 'full-snapshot';
    state.definition.lifecycle.missing_record = 'remove-after-successful-snapshot';
    state.definition.lifecycle.failure_behavior = 'pause-preserve-lkg';
    state.definition.processing.make_valid = family === 'polygon' || family === 'mixed';
    state.definition.processing.representative_point = family === 'polygon';
    state.definition.processing.dissolve = false;
    state.definition.processing.remove_holes = false;
    state.definition.processing.simplify = false;

    const referenceData = sourceLooksLikeReferenceData();
    // Dataset-maintenance timestamps do not make a reference/boundary layer
    // operationally dynamic. Geometry and record semantics take precedence.
    if (referenceData || ((family === 'polygon' || family === 'line') && !hasTimestamp)) {
      state.definition.retrieval.interval_seconds = 21600;
    } else if (hasTimestamp && family === 'point') {
      state.definition.retrieval.interval_seconds = 300;
    } else if (hasTimestamp) {
      state.definition.retrieval.interval_seconds = 3600;
    } else {
      state.definition.retrieval.interval_seconds = format.includes('GeoJSON') ? 3600 : 300;
    }
    state.guided.updatePreset = String(state.definition.retrieval.interval_seconds);
    setCustomIntervalParts(state.definition.retrieval.interval_seconds);

    if (family === 'polygon') {
      chooseDefaultIcon('neutral');
      state.definition.presentation.affiliation = 'neutral';
      state.definition.presentation.stroke_argb = percentAndHexToArgb('#2979b8', 100);
      state.definition.presentation.fill_argb = percentAndHexToArgb('#2979b8', 20);
      state.definition.presentation.stroke_width = 2;
      state.guided.showLabelSymbol = false;
    } else if (family === 'line') {
      chooseDefaultIcon('neutral');
      state.definition.presentation.affiliation = 'neutral';
      state.definition.presentation.stroke_argb = percentAndHexToArgb('#2979b8', 100);
      state.definition.presentation.fill_argb = percentAndHexToArgb('#2979b8', 0);
      state.definition.presentation.stroke_width = 3;
      state.guided.showLabelSymbol = false;
    } else if (family === 'point') {
      if (!state.definition.presentation.registry_id) chooseDefaultIcon('neutral');
      state.guided.showLabelSymbol = true;
    }
    initializeGuidedStyle();

    if (state.definition.name === 'New Source' || !state.definition.name.trim()) {
      state.definition.name = inferSourceName();
      state.definition.id = slug(state.definition.name);
    }
    if (!state.definition.description) {
      const count = analysis.record_count_sample || 0;
      const typeText = sampleGeometryTypes().join(', ') || 'mapped';
      state.definition.description = `External ${typeText} source analyzed by TAK Gateway (${count} sampled record${count === 1 ? '' : 's'}).`;
    }
  }

  function inferSourceName() {
    const input = state.guided.originalArcgisLayerUrl || state.guided.sourceUrl || state.definition.connector.url;
    try {
      const url = new URL(input);
      const parts = url.pathname.split('/').filter(Boolean);
      const serviceIndex = parts.findIndex((part) => /^(FeatureServer|MapServer)$/i.test(part));
      if (serviceIndex > 0) return titleFromToken(parts[serviceIndex - 1]);
      const meaningful = [...parts].reverse().find((part) => !/^\d+$/.test(part) && !/^(query|api|data|feed|geojson|json)$/i.test(part));
      if (meaningful) return titleFromToken(meaningful.replace(/\.(geo)?json$/i, ''));
      return titleFromToken(url.hostname.split('.')[0]);
    } catch (_) {
      return 'New Source';
    }
  }

  function chooseDefaultIcon(affiliation = 'neutral') {
    const preferredId = affiliation === 'neutral' ? 'tak.generic.neutral' : 'tak.generic.friendly';
    const icon = state.icons.find((item) => item.id === preferredId);
    if (icon) applyIcon(icon);
  }

  function applyIcon(icon) {
    if (!icon) return;
    state.definition.presentation.registry_id = icon.id || '';
    state.definition.presentation.cot_type = icon.cot_type || '';
    state.definition.presentation.sidc = icon.sidc || '';
    state.definition.presentation.usericon = icon.usericon || '';
    const id = String(icon.id || '').toLowerCase();
    if (id.includes('neutral')) state.definition.presentation.affiliation = 'neutral';
    else if (id.includes('unknown')) state.definition.presentation.affiliation = 'unknown';
    else if (id.includes('hostile')) state.definition.presentation.affiliation = 'hostile';
    else state.definition.presentation.affiliation = 'friendly';
  }

  function prepareSimpleConnection() {
    if (!state.guided.authRequired) state.definition.connector.auth.type = 'none';
    else if ((state.definition.connector.auth?.type || 'none') === 'none') state.definition.connector.auth.type = 'api-key-header';
    let raw = String(state.guided.sourceUrl || '').trim();
    if (!raw) throw new Error('Paste the source URL before continuing.');
    let parsed;
    try { parsed = new URL(raw); } catch (_) { throw new Error('Enter a valid HTTP or HTTPS source URL.'); }
    if (!['http:', 'https:'].includes(parsed.protocol)) throw new Error('Only HTTP and HTTPS sources are supported.');

    const embeddedQuery = {};
    parsed.searchParams.forEach((value, key) => { embeddedQuery[key] = value; });
    parsed.search = '';

    const layerMatch = parsed.pathname.match(/\/(FeatureServer|MapServer)\/(\d+)\/?$/i);
    const queryMatch = parsed.pathname.match(/\/(FeatureServer|MapServer)\/(\d+)\/query\/?$/i);
    if (layerMatch || queryMatch) {
      const match = layerMatch || queryMatch;
      const layerPath = parsed.pathname.replace(/\/query\/?$/i, '').replace(/\/$/, '');
      state.guided.originalArcgisLayerUrl = parsed.origin + layerPath;
      state.guided.serviceType = 'arcgis-feature-layer';
      state.definition.connector.type = 'http-geojson';
      state.definition.connector.method = 'GET';
      state.definition.connector.url = parsed.origin + layerPath + '/query';
      state.definition.connector.query = {
        where: embeddedQuery.where || state.definition.connector.query.where || '1=1',
        outFields: embeddedQuery.outFields || '*',
        returnGeometry: embeddedQuery.returnGeometry || 'true',
        outSR: embeddedQuery.outSR || '4326',
        resultRecordCount: embeddedQuery.resultRecordCount || '100',
        f: 'geojson'
      };
      Object.entries(embeddedQuery).forEach(([key, value]) => { state.definition.connector.query[key] = value; });
      state.definition.retrieval.max_records = Math.max(100, Number(state.definition.connector.query.resultRecordCount || 100));
      return;
    }

    state.guided.serviceType = 'http';
    state.guided.originalArcgisLayerUrl = '';
    state.definition.connector.url = raw;
    state.definition.connector.query = { ...(state.definition.connector.query || {}), ...embeddedQuery };
    if (Object.keys(embeddedQuery).length) {
      state.definition.connector.url = parsed.toString();
    }
    if (/\.geojson$/i.test(parsed.pathname) || /geojson/i.test(embeddedQuery.f || '')) {
      state.definition.connector.type = 'http-geojson';
    }
  }

  function recordsFromSample() {
    const payload = state.sample;
    if (!payload) return [];
    if (Array.isArray(payload)) return payload.filter((item) => item && typeof item === 'object');
    if (Array.isArray(payload.features)) return payload.features.filter((item) => item && typeof item === 'object');
    const path = suggestion('records.path')?.value || state.definition.records.path;
    if (path && /^\$\.[A-Za-z0-9_]+\[\*\]$/.test(path)) {
      const key = path.slice(2, -3);
      if (Array.isArray(payload[key])) return payload[key].filter((item) => item && typeof item === 'object');
    }
    return typeof payload === 'object' ? [payload] : [];
  }

  function readPath(record, path) {
    if (!path) return undefined;
    const clean = String(path).replace(/^\$\.?/, '');
    if (!clean) return record;
    return clean.split('.').reduce((value, key) => value && value[key] !== undefined ? value[key] : undefined, record);
  }

  function sampleGeometryTypes() {
    const geometryPath = suggestion('mapping.geometry')?.value || state.definition.mapping.geometry;
    const types = new Set();
    recordsFromSample().slice(0, 100).forEach((record) => {
      const geometry = readPath(record, geometryPath);
      if (geometry && typeof geometry === 'object' && geometry.type) types.add(String(geometry.type));
    });
    return [...types];
  }

  function detectCategoryOptions() {
    const records = recordsFromSample().slice(0, 100);
    if (records.length < 2) return [];
    const candidates = new Map();
    const geometryPath = String(suggestion('mapping.geometry')?.value || state.definition.mapping.geometry || '');
    const excludedLeaves = new Set(['type', 'geometry', 'coordinates', 'id', 'objectid', 'shape', 'shape__area', 'shape__length']);
    const walk = (value, prefix, output, depth = 0) => {
      if (!value || typeof value !== 'object' || Array.isArray(value) || depth > 2) return;
      Object.entries(value).forEach(([key, child]) => {
        const path = prefix ? `${prefix}.${key}` : `$.${key}`;
        if (path === geometryPath || path.startsWith(geometryPath + '.')) return;
        if (child && typeof child === 'object' && !Array.isArray(child)) walk(child, path, output, depth + 1);
        else output[path] = child;
      });
    };
    records.forEach((record) => {
      const flat = {};
      walk(record, '$', flat);
      Object.entries(flat).forEach(([path, value]) => {
        if (!['string', 'number', 'boolean'].includes(typeof value) || value === '' || value == null) return;
        const leaf = path.split('.').pop().toLowerCase();
        if (excludedLeaves.has(leaf)) return;
        if (!candidates.has(path)) candidates.set(path, []);
        candidates.get(path).push(String(value).trim());
      });
    });
    const ranked = [];
    candidates.forEach((values, path) => {
      const unique = [...new Set(values)].sort((a, b) => a.localeCompare(b));
      const coverage = values.length / records.length;
      if (coverage < 0.7 || unique.length < 2 || unique.length > 30) return;
      const leaf = path.split('.').pop().toLowerCase();
      let score = coverage * 35 + Math.max(0, 28 - unique.length);
      if (/(category|class|kind|group|specialuse|airspace.*type|type$)/.test(leaf)) score += 65;
      if (/(status|state|condition)/.test(leaf)) score += 25;
      if (/(floor|ceiling|reference|unit|uom)/.test(leaf)) score -= 25;
      if (/(name|description|title|url|agency|region|area)/.test(leaf)) score -= 20;
      ranked.push({ path, fieldName: path.replace(/^\$\.properties\./, '').replace(/^\$\./, ''), label: titleFromToken(path.split('.').pop()), values: unique, score, source: 'sample' });
    });
    return ranked.sort((a, b) => b.score - a.score).slice(0, 5);
  }

  function updateDetectedCategories() {
    const combined = [...(state.guided.arcgisFields || []), ...detectCategoryOptions()];
    const deduped = new Map();
    combined.forEach((item) => {
      if (!item?.path || !item.values?.length) return;
      const existing = deduped.get(item.path);
      if (!existing || Number(item.score || 0) > Number(existing.score || 0)) deduped.set(item.path, item);
    });
    state.guided.categoryOptions = [...deduped.values()].sort((a, b) => Number(b.score || 0) - Number(a.score || 0)).slice(0, 8);
    if (state.guided.categoryOptions.length) {
      const current = state.guided.categoryOptions.find((item) => item.path === state.guided.categoryPath);
      if (!current) {
        state.guided.categoryPath = state.guided.categoryOptions[0].path;
        state.guided.categoryValue = '';
      }
    } else {
      state.guided.categoryPath = '';
      state.guided.categoryValue = '';
    }
  }

  function applyCategorySelection() {
    const path = state.guided.categoryPath;
    const value = state.guided.categoryValue;
    state.definition.filters = (state.definition.filters || []).filter((rule) => rule._guided_category !== true);
    if (state.guided.serviceType === 'arcgis-feature-layer') {
      if (!value) state.definition.connector.query.where = '1=1';
      else {
        const option = (state.guided.categoryOptions || []).find((item) => item.path === path);
        const fieldName = option?.fieldName || path.replace(/^\$\.properties\./, '').replace(/^\$\./, '');
        const safeValue = String(value).replace(/'/g, "''");
        state.definition.connector.query.where = `${fieldName}='${safeValue}'`;
      }
    }
    if (path && value) state.definition.filters.push({ path, operator: 'equals', value, _guided_category: true });
  }

  function arcgisFieldScore(field) {
    const name = String(field.name || '').toLowerCase();
    const alias = String(field.alias || '').toLowerCase();
    const text = `${name} ${alias}`;
    if (/objectid|globalid|shape|area|length/.test(text)) return -100;
    let score = 0;
    if (/special.*use|airspace.*type|category|class|kind|group|type\b/.test(text)) score += 90;
    if (/status|state|condition/.test(text)) score += 40;
    if (/floor|ceiling|reference|unit|uom/.test(text)) score -= 30;
    if (/name|description|title|agency|region|url/.test(text)) score -= 20;
    if (/String/i.test(String(field.type || ''))) score += 15;
    if (field.domain?.codedValues?.length) score += 30;
    return score;
  }

  async function fetchWithTemporaryDefinition(definition) {
    const result = await api('/api/source-extensions/v1/fetch-sample', {
      method: 'POST',
      body: JSON.stringify({ definition, secrets: state.secrets })
    });
    return result.payload;
  }

  async function loadArcgisCategoryMetadata() {
    if (state.guided.serviceType !== 'arcgis-feature-layer' || !state.guided.originalArcgisLayerUrl) return;
    try {
      const metadataDefinition = clone(state.definition);
      metadataDefinition.connector.type = 'http-json';
      metadataDefinition.connector.method = 'GET';
      metadataDefinition.connector.url = state.guided.originalArcgisLayerUrl;
      metadataDefinition.connector.query = { f: 'json' };
      const metadata = await fetchWithTemporaryDefinition(metadataDefinition);
      const fields = Array.isArray(metadata?.fields) ? metadata.fields : [];
      const candidates = fields
        .filter((field) => /String|SmallInteger|Integer/i.test(String(field.type || '')))
        .map((field) => ({ field, score: arcgisFieldScore(field) }))
        .filter((item) => item.score > 0)
        .sort((a, b) => b.score - a.score)
        .slice(0, 6);
      const options = [];
      for (const item of candidates) {
        const field = item.field;
        let values = (field.domain?.codedValues || []).map((entry) => String(entry.name ?? entry.code)).filter(Boolean);
        if (!values.length) {
          const queryDefinition = clone(state.definition);
          queryDefinition.connector.type = 'http-json';
          queryDefinition.connector.method = 'GET';
          queryDefinition.connector.url = state.guided.originalArcgisLayerUrl.replace(/\/$/, '') + '/query';
          queryDefinition.connector.query = {
            where: '1=1', outFields: field.name, returnGeometry: 'false',
            returnDistinctValues: 'true', orderByFields: field.name,
            resultRecordCount: '50', f: 'json'
          };
          try {
            const payload = await fetchWithTemporaryDefinition(queryDefinition);
            values = (payload?.features || []).map((feature) => feature?.attributes?.[field.name]).filter((value) => value !== null && value !== undefined && String(value).trim() !== '').map(String);
          } catch (_) {
            values = [];
          }
        }
        values = [...new Set(values)].sort((a, b) => a.localeCompare(b)).slice(0, 50);
        if (values.length >= 2) options.push({
          path: `$.properties.${field.name}`,
          fieldName: field.name,
          label: field.alias || titleFromToken(field.name),
          values,
          score: item.score + 40,
          source: 'arcgis-metadata'
        });
      }
      state.guided.arcgisFields = options;
    } catch (_) {
      state.guided.arcgisFields = [];
    }
  }

  function serviceLabel() {
    if (state.guided.serviceType === 'arcgis-feature-layer') return 'ArcGIS Feature Layer';
    if (state.definition.connector.type === 'http-geojson') return 'GeoJSON web source';
    return 'JSON web source';
  }

  function analysisSummaryHtml() {
    if (!state.analysis) return statusBox('Not analyzed yet', 'Paste a source address and select Connect and Analyze.', 'warn');
    const count = state.analysis.record_count_sample || 0;
    const geometryTypes = sampleGeometryTypes();
    const uid = suggestion('mapping.uid');
    const name = suggestion('mapping.name');
    const timestamp = suggestion('mapping.observed_at');
    const warnings = state.analysis.warnings || [];
    return `<div class="se-guided-summary">
      <div class="se-summary-hero"><span class="se-summary-icon">✓</span><div><strong>${esc(count)} record${count === 1 ? '' : 's'} analyzed</strong><p>TAK Gateway identified this as ${esc(state.analysis.format || serviceLabel())}${geometryTypes.length ? ` with ${esc(geometryTypes.join(', '))} geometry` : ''}.</p></div></div>
      <div class="se-summary-grid">
        <div><span>Stable identity</span><strong>${uid?.status === 'recommended' ? 'Found' : 'Needs review'}</strong></div>
        <div><span>Display name</span><strong>${name?.status === 'recommended' ? 'Found' : 'Needs review'}</strong></div>
        <div><span>Location / shape</span><strong>${suggestion('mapping.geometry')?.status === 'recommended' || suggestion('mapping.latitude')?.status === 'recommended' ? 'Found' : 'Needs review'}</strong></div>
        <div><span>Source time</span><strong>${timestamp?.status === 'recommended' ? 'Found' : 'Not provided'}</strong></div>
      </div>
      ${warnings.length ? `<div class="se-plain-warning"><strong>${warnings.length} note${warnings.length === 1 ? '' : 's'}</strong><p>${esc(warnings[0])}</p></div>` : ''}
      ${state.analysisMergeNotice ? `<div class="se-status-box se-merge-summary"><strong>Existing configuration preserved</strong><p>${esc(state.analysisMergeNotice.preserved || '')}</p>${(state.analysisMergeNotice.reasons || []).length ? `<ul>${state.analysisMergeNotice.reasons.map((reason) => `<li>${esc(reason)}</li>`).join('')}</ul>` : ''}</div>` : ''}
    </div>`;
  }

  function technicalAnalysisHtml() {
    if (!state.analysis) return '';
    const rows = (state.analysis.suggestions || []).map((item) => `<tr><td>${esc(item.field)}</td><td>${esc(item.value || item.status)}</td><td>${esc(item.confidence || '')}</td><td>${esc(item.reason || '')}</td></tr>`).join('');
    const findings = (state.analysis.findings || []).map((item) => `<li><strong>${esc(item.category)}</strong> — ${esc(item.message)}</li>`).join('');
    return `<div class="se-status-box"><strong>Analyzer evidence</strong><p>Analyzer: ${esc(state.analysis.analyzer_version || 'unknown')} · ${esc(state.analysis.field_count_analyzed || 0)} fields compared across ${esc(state.analysis.record_count_sample || 0)} records.</p></div><div class="se-table-wrap"><table class="se-table"><thead><tr><th>Target</th><th>Recommendation</th><th>Confidence</th><th>Reason</th></tr></thead><tbody>${rows}</tbody></table></div>${findings ? `<ul class="se-findings">${findings}</ul>` : ''}`;
  }

  function authFields() {
    const auth = state.definition.connector.auth || {};
    const type = auth.type || 'none';
    if (type === 'api-key-header') return `${field('Header name', 'connector.auth.header_name', auth.header_name || 'X-API-Key')}${field('API key', 'secrets.api_key', state.secrets.api_key || '', 'password', 'Stored separately and excluded from exports.')}`;
    if (type === 'api-key-query') return `${field('Query parameter name', 'connector.auth.query_name', auth.query_name || 'api_key')}${field('API key', 'secrets.api_key', state.secrets.api_key || '', 'password', 'Stored separately and excluded from exports.')}`;
    if (type === 'bearer') return field('Bearer token', 'secrets.bearer_token', state.secrets.bearer_token || '', 'password', 'Stored separately and excluded from exports.');
    if (type === 'basic') return `${field('Username', 'connector.auth.username', auth.username || '')}${field('Password', 'secrets.password', state.secrets.password || '', 'password', 'Stored separately and excluded from exports.')}`;
    return '<div class="se-status-box"><strong>No credentials required</strong><p>TAK Gateway will make an unauthenticated request.</p></div>';
  }

  function renderRail() {
    const list = $('seStepList');
    list.innerHTML = steps.map((step, index) => `<button type="button" class="se-step-button ${index === state.step ? 'se-active' : ''} ${state.complete.has(index) ? 'se-complete' : ''}" data-se-step="${index}"><span class="se-step-num">${index + 1}</span><span class="se-step-name">${esc(step[0])}</span><span class="se-step-mark">${state.complete.has(index) ? '✓' : '·'}</span></button>`).join('');
    list.querySelectorAll('[data-se-step]').forEach((button) => button.addEventListener('click', () => {
      try { syncVisible(); } catch (error) { toast(error.message, true); return; }
      state.step = Number(button.dataset.seStep);
      render();
    }));
    $('seProgressFill').style.width = ((state.step + 1) / steps.length * 100) + '%';
    $('seProgressText').textContent = `Step ${state.step + 1} of ${steps.length}`;
  }

  function friendlyGeometryLabel() {
    const family = geometryFamily();
    if (family === 'polygon') return 'Areas / polygons';
    if (family === 'line') return 'Lines / routes';
    if (family === 'point') return 'Points / locations';
    if (family === 'mixed') return 'Mixed map objects';
    return 'Location data';
  }

  function plainMappingSummaryHtml() {
    const rows = [
      ['Data', friendlyGeometryLabel(), 'mapping.geometry'],
      ['Name', suggestion('mapping.name')?.label || titleFromToken((state.definition.mapping.name || '').split('.').pop()), 'mapping.name'],
      ['Description', state.definition.mapping.description ? titleFromToken(state.definition.mapping.description.split('.').pop()) : 'Not provided', 'mapping.description'],
      ['Status', state.definition.mapping.status ? titleFromToken(state.definition.mapping.status.split('.').pop()) : 'Not provided', 'mapping.status'],
      ['Identity', suggestion('mapping.uid')?.status === 'recommended' ? 'Stable source-provided ID' : 'Needs review', 'mapping.uid'],
      ['Source time', state.definition.mapping.observed_at ? titleFromToken(state.definition.mapping.observed_at.split('.').pop()) : 'Not provided; Gateway retrieval time will be recorded', 'mapping.observed_at']
    ];
    return `<div class="se-confirm-list">${rows.map(([label, value, target]) => `<div><span>${esc(label)}</span><strong>${esc(value || 'Not detected')}</strong><button type="button" class="secondary se-small-button" data-open-mapping="${esc(target)}">Change</button></div>`).join('')}</div>`;
  }

  function sampleExamplesHtml() {
    const records = recordsFromSample().slice(0, 6);
    const namePath = state.definition.mapping.name;
    const descriptionPath = state.definition.mapping.description;
    if (!records.length) return '<div class="se-empty">No sample records are available.</div>';
    return `<div class="se-example-grid">${records.map((record, index) => {
      const name = readPath(record, namePath) ?? `Record ${index + 1}`;
      const description = readPath(record, descriptionPath) ?? '';
      return `<div class="se-example"><strong>${esc(name)}</strong>${description ? `<span>${esc(String(description).slice(0, 150))}</span>` : ''}</div>`;
    }).join('')}</div>`;
  }

  function scheduleText(seconds) {
    const value = Number(seconds || 300);
    if (value === 60) return 'Every minute';
    if (value === 300) return 'Every 5 minutes';
    if (value === 3600) return 'Every hour';
    if (value === 21600) return 'Every 6 hours';
    if (value === 86400) return 'Daily';
    if (value < 3600) return `Every ${Math.max(1, Math.round(value / 60 * 10) / 10)} minutes`;
    if (value < 86400) return `Every ${Math.round(value / 3600 * 10) / 10} hours`;
    return `Every ${Math.round(value / 86400 * 10) / 10} days`;
  }

  function scheduleDelayText(seconds) {
    const value = Number(seconds || 300);
    if (value === 60) return 'one minute';
    if (value === 300) return '5 minutes';
    if (value === 3600) return 'one hour';
    if (value === 21600) return '6 hours';
    if (value === 86400) return 'one day';
    if (value < 3600) return `${Math.max(1, Math.round(value / 60 * 10) / 10)} minutes`;
    if (value < 86400) return `${Math.round(value / 3600 * 10) / 10} hours`;
    return `${Math.round(value / 86400 * 10) / 10} days`;
  }

  function recommendedUpdateSeconds() {
    return Number(state.recommended?.definition?.retrieval?.interval_seconds || state.definition.retrieval.interval_seconds || 300);
  }

  function recommendationReason() {
    if (sourceLooksLikeReferenceData()) return 'Best for slow-changing reference and boundary data.';
    const family = geometryFamily();
    if (family === 'point' && suggestion('mapping.observed_at')?.status === 'recommended') return 'Best for frequently updated operational point data.';
    if (suggestion('mapping.observed_at')?.status === 'recommended') return 'Balanced for data that includes current source timestamps.';
    return 'Selected from the detected source structure and update evidence.';
  }

  function scheduleDropdownHtml() {
    const recommended = String(recommendedUpdateSeconds());
    const current = String(state.guided.updatePreset || state.definition.retrieval.interval_seconds);
    const options = [
      ['60', 'Every minute'], ['300', 'Every 5 minutes'], ['3600', 'Every hour'],
      ['21600', 'Every 6 hours'], ['86400', 'Daily'], ['custom', 'Custom']
    ].map(([value, label]) => [value, label + (value === recommended ? ' — Recommended' : '')]);
    const custom = current === 'custom' ? `<div class="se-custom-interval"><div class="se-field"><label for="se-guided-customIntervalValue">Custom interval</label><div class="se-number-wrap"><input id="se-guided-customIntervalValue" data-guided="customIntervalValue" data-number="true" type="number" value="${esc(state.guided.customIntervalValue)}" min="0.01" max="1440" step="0.25"><div class="se-stepper"><button type="button" data-step-target="se-guided-customIntervalValue" data-step-direction="1" aria-label="Increase custom interval">▲</button><button type="button" data-step-target="se-guided-customIntervalValue" data-step-direction="-1" aria-label="Decrease custom interval">▼</button></div></div></div>${guidedSelect('Unit', 'customIntervalUnit', state.guided.customIntervalUnit, [['minutes', 'Minutes'], ['hours', 'Hours'], ['days', 'Days']])}</div>` : '';
    const selectedText = scheduleDelayText(state.definition.retrieval.interval_seconds);
    return `<div class="se-update-grid">${guidedSelect('Check for updates', 'updatePreset', current, options, 'This changes only how often TAK Gateway checks the source for new data.')}<div class="se-next-check"><span>Next expected check</span><strong>In approximately ${esc(selectedText)}</strong><small>Manual runs do not alter the saved schedule.</small></div></div>${custom}`;
  }

  function publicationSummary() {
    const publication = state.definition.publication;
    const rows = [];
    if (publication.gateway_data_tak_map) rows.push('Gateway Data/TAK Map');
    if (publication.tak_server_destinations) rows.push('Configured TAK Servers, including OTS');
    if (publication.direct_feed) rows.push('Direct Feed');
    if (publication.recording_replay) rows.push('Recording and Replay');
    return rows.length ? rows.join(', ') : 'No destinations selected';
  }

  function argbAlphaPercent(value, fallback = 100) {
    const number = Number(value);
    if (!Number.isFinite(number)) return fallback;
    return Math.round((((number >>> 0) >>> 24) & 0xFF) / 255 * 100);
  }

  function percentAndHexToArgb(hex, percent) {
    const rgb = parseInt(String(hex || '#000000').replace('#', ''), 16) & 0xFFFFFF;
    const alpha = Math.max(0, Math.min(255, Math.round(Number(percent || 0) / 100 * 255)));
    return String(((alpha << 24) | rgb) | 0);
  }

  function setArgbAlpha(value, percent) {
    return percentAndHexToArgb(argbToHex(value, '#000000'), percent);
  }

  function opacityControl(label, path, percent, disabled = false) {
    const id = 'se-opacity-' + path.replace(/[^a-z0-9]/gi, '-');
    return `<div class="se-field se-opacity-field"><label for="${id}">${esc(label)} <output id="${id}-value">${esc(percent)}%</output></label><input id="${id}" type="range" min="0" max="100" step="1" value="${esc(percent)}" data-opacity-path="${esc(path)}" ${disabled ? 'disabled' : ''}></div>`;
  }

  function geometryParts(geometry) {
    if (!geometry || typeof geometry !== 'object') return [];
    const type = String(geometry.type || '');
    const coordinates = geometry.coordinates;
    if (type === 'Point') return [{ kind: 'point', coordinates: [coordinates] }];
    if (type === 'MultiPoint') return (coordinates || []).map((point) => ({ kind: 'point', coordinates: [point] }));
    if (type === 'LineString') return [{ kind: 'line', coordinates: coordinates || [] }];
    if (type === 'MultiLineString') return (coordinates || []).map((line) => ({ kind: 'line', coordinates: line || [] }));
    if (type === 'Polygon') return (coordinates || []).map((ring) => ({ kind: 'polygon', coordinates: ring || [] }));
    if (type === 'MultiPolygon') return (coordinates || []).flatMap((polygon) => (polygon || []).map((ring) => ({ kind: 'polygon', coordinates: ring || [] })));
    if (type === 'GeometryCollection') return (geometry.geometries || []).flatMap(geometryParts);
    return [];
  }

  function previewFeatures(limit = 30) {
    const geometryPath = state.definition.mapping.geometry;
    const namePath = state.definition.mapping.name;
    return recordsFromSample().slice(0, limit).map((record, index) => ({
      name: String(readPath(record, namePath) ?? `Record ${index + 1}`),
      geometry: readPath(record, geometryPath)
    })).filter((feature) => feature.geometry && geometryParts(feature.geometry).length);
  }

  function worldPoint(lon, lat, zoom) {
    const size = 256 * Math.pow(2, zoom);
    const safeLat = Math.max(-85.05112878, Math.min(85.05112878, Number(lat)));
    const x = (Number(lon) + 180) / 360 * size;
    const sin = Math.sin(safeLat * Math.PI / 180);
    const y = (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * size;
    return [x, y];
  }

  function lonLatFromWorld(x, y, zoom) {
    const size = 256 * Math.pow(2, zoom);
    const wrappedX = ((Number(x) % size) + size) % size;
    const safeY = Math.max(0, Math.min(size, Number(y)));
    const lon = wrappedX / size * 360 - 180;
    const n = Math.PI - 2 * Math.PI * safeY / size;
    const lat = 180 / Math.PI * Math.atan(Math.sinh(n));
    return [lon, Math.max(-85.05112878, Math.min(85.05112878, lat))];
  }

  function previewBounds(features = previewFeatures()) {
    const all = [];
    features.forEach((feature) => geometryParts(feature.geometry).forEach((part) => part.coordinates.forEach((point) => {
      if (Array.isArray(point) && Number.isFinite(Number(point[0])) && Number.isFinite(Number(point[1]))) all.push([Number(point[0]), Number(point[1])]);
    })));
    if (!all.length) return null;
    let minLon = Math.min(...all.map((point) => point[0]));
    let maxLon = Math.max(...all.map((point) => point[0]));
    let minLat = Math.min(...all.map((point) => point[1]));
    let maxLat = Math.max(...all.map((point) => point[1]));
    if (minLon === maxLon) { minLon -= .05; maxLon += .05; }
    if (minLat === maxLat) { minLat -= .05; maxLat += .05; }
    return { minLon, minLat, maxLon, maxLat };
  }

  function previewBoundsText(bounds = previewBounds()) {
    if (!bounds) return 'No geographic bounds detected';
    return `${bounds.minLon.toFixed(5)}, ${bounds.minLat.toFixed(5)} to ${bounds.maxLon.toFixed(5)}, ${bounds.maxLat.toFixed(5)}`;
  }

  function previewCrsText() {
    const query = state.definition.connector?.query || {};
    const url = String(state.definition.connector?.url || '');
    const outSr = String(query.outSR || query.outSr || '');
    const format = String(query.f || '').toLowerCase();
    if (outSr === '4326' || format === 'geojson' || /[?&]f=geojson(?:&|$)/i.test(url)) return 'WGS 84 (EPSG:4326) · GeoJSON longitude, latitude';
    const sampleCrs = state.sample?.crs?.properties?.name || state.sample?.spatialReference?.latestWkid || state.sample?.spatialReference?.wkid;
    return sampleCrs ? `Detected source CRS: ${sampleCrs}` : 'GeoJSON coordinates assumed WGS 84 longitude, latitude';
  }

  function previewDiagnosticsHtml() {
    return `<div class="se-preview-diagnostics"><div><span>Detected CRS</span><strong>${esc(previewCrsText())}</strong></div><div><span>Geographic bounds</span><strong>${esc(previewBoundsText())}</strong></div></div>`;
  }

  function previewSignature(features, bounds) {
    return JSON.stringify([
      state.definition.id || '', state.definition.mapping.geometry || '', features.length,
      bounds.minLon.toFixed(7), bounds.minLat.toFixed(7), bounds.maxLon.toFixed(7), bounds.maxLat.toFixed(7)
    ]);
  }

  function fitPreviewView(bounds, width, height) {
    let zoom = 2;
    for (let candidate = 18; candidate >= 1; candidate -= 1) {
      const northWest = worldPoint(bounds.minLon, bounds.maxLat, candidate);
      const southEast = worldPoint(bounds.maxLon, bounds.minLat, candidate);
      if (Math.abs(southEast[0] - northWest[0]) <= width * .78 && Math.abs(southEast[1] - northWest[1]) <= height * .70) {
        zoom = candidate;
        break;
      }
    }
    return {
      centerLon: (bounds.minLon + bounds.maxLon) / 2,
      centerLat: (bounds.minLat + bounds.maxLat) / 2,
      zoom
    };
  }

  function mapPreviewHtml(id = 'seMapPreview') {
    const features = previewFeatures();
    if (!features.length) return `<div class="se-map-empty">Map preview will appear after a source with usable geometry is analyzed.</div>`;
    if (!previewBounds(features)) return '<div class="se-map-empty">No previewable coordinates were found.</div>';
    return `<div id="${esc(id)}" class="se-map-preview" data-se-preview-map="true" role="application" tabindex="0" aria-label="Interactive map preview of analyzed source geometry"><div class="se-map-tiles" aria-hidden="true"></div><svg aria-hidden="true"><g class="se-map-shapes"></g><g class="se-map-labels"></g></svg><div class="se-map-controls" aria-label="Map zoom controls"><button type="button" data-se-map-zoom="in" aria-label="Zoom in">+</button><button type="button" data-se-map-zoom="out" aria-label="Zoom out">−</button></div><div class="se-map-caption">Sample preview · ${esc(features.length)} record${features.length === 1 ? '' : 's'}</div></div>`;
  }

  function setPreviewCenterFromWorld(view, world, zoom) {
    const converted = lonLatFromWorld(world[0], world[1], zoom);
    view.centerLon = converted[0];
    view.centerLat = converted[1];
    view.zoom = zoom;
  }

  function zoomPreviewMap(id, delta, anchorX, anchorY) {
    const element = $(id);
    const view = previewMapViews.get(id);
    if (!element || !view) return;
    const width = element.clientWidth;
    const height = element.clientHeight;
    const oldZoom = view.zoom;
    const newZoom = Math.max(1, Math.min(18, oldZoom + delta));
    if (newZoom === oldZoom || !width || !height) return;
    const ax = Number.isFinite(anchorX) ? anchorX : width / 2;
    const ay = Number.isFinite(anchorY) ? anchorY : height / 2;
    const oldCenter = worldPoint(view.centerLon, view.centerLat, oldZoom);
    const oldAnchor = [oldCenter[0] + ax - width / 2, oldCenter[1] + ay - height / 2];
    const scale = Math.pow(2, newZoom - oldZoom);
    const newAnchor = [oldAnchor[0] * scale, oldAnchor[1] * scale];
    const newCenter = [newAnchor[0] - ax + width / 2, newAnchor[1] - ay + height / 2];
    setPreviewCenterFromWorld(view, newCenter, newZoom);
    drawInteractivePreviewMap(id);
  }

  function drawInteractivePreviewMap(id, forceFit = false) {
    const element = $(id);
    if (!element || !element.isConnected) return;
    const width = Math.max(1, Math.round(element.clientWidth));
    const height = Math.max(1, Math.round(element.clientHeight));
    if (width < 20 || height < 20) {
      window.setTimeout(() => drawInteractivePreviewMap(id, forceFit), 40);
      return;
    }
    const features = previewFeatures();
    const bounds = previewBounds(features);
    if (!features.length || !bounds) return;
    const signature = previewSignature(features, bounds);
    let view = previewMapViews.get(id);
    if (!view || forceFit || view.signature !== signature) {
      view = { ...fitPreviewView(bounds, width, height), signature };
      previewMapViews.set(id, view);
    }
    const zoom = Math.max(1, Math.min(18, Math.round(view.zoom)));
    view.zoom = zoom;
    const center = worldPoint(view.centerLon, view.centerLat, zoom);
    const left = center[0] - width / 2;
    const top = center[1] - height / 2;
    const tileCount = Math.pow(2, zoom);
    const tiles = [];
    for (let y = Math.floor(top / 256); y <= Math.floor((top + height) / 256); y += 1) {
      if (y < 0 || y >= tileCount) continue;
      for (let x = Math.floor(left / 256); x <= Math.floor((left + width) / 256); x += 1) {
        const wrappedX = ((x % tileCount) + tileCount) % tileCount;
        tiles.push(`<img alt="" draggable="false" loading="lazy" src="/tiles/smoke-esri-street/${zoom}/${wrappedX}/${y}.png?token=${encodeURIComponent(token)}" style="left:${Math.round(x * 256 - left)}px;top:${Math.round(y * 256 - top)}px">`);
      }
    }
    const local = (point) => {
      const projected = worldPoint(point[0], point[1], zoom);
      let x = projected[0] - left;
      const worldSize = 256 * Math.pow(2, zoom);
      while (x < -worldSize / 2) x += worldSize;
      while (x > width + worldSize / 2) x -= worldSize;
      return [x, projected[1] - top];
    };
    const stroke = argbToHex(state.definition.presentation.stroke_argb, '#2979b8');
    const strokeOpacity = argbAlphaPercent(state.definition.presentation.stroke_argb, 100) / 100;
    const fill = argbToHex(state.definition.presentation.fill_argb, '#2979b8');
    const fillOpacity = argbAlphaPercent(state.definition.presentation.fill_argb, 20) / 100;
    const widthValue = Number(state.definition.presentation.stroke_width || 2);
    const shapes = [];
    const labels = [];
    features.forEach((feature, featureIndex) => {
      const parts = geometryParts(feature.geometry);
      const labelPoints = [];
      parts.forEach((part) => {
        const points = part.coordinates.map(local);
        if (!points.length) return;
        labelPoints.push(...points);
        if (part.kind === 'point') {
          shapes.push(`<circle cx="${points[0][0].toFixed(1)}" cy="${points[0][1].toFixed(1)}" r="5" fill="${fill}" fill-opacity="${Math.max(fillOpacity, .75)}" stroke="${stroke}" stroke-opacity="${strokeOpacity}" stroke-width="${widthValue}"></circle>`);
        } else {
          const d = points.map((point, index) => `${index ? 'L' : 'M'}${point[0].toFixed(1)},${point[1].toFixed(1)}`).join(' ') + (part.kind === 'polygon' ? ' Z' : '');
          shapes.push(`<path d="${d}" fill="${part.kind === 'polygon' ? fill : 'none'}" fill-opacity="${part.kind === 'polygon' ? fillOpacity : 0}" stroke="${stroke}" stroke-opacity="${strokeOpacity}" stroke-width="${widthValue}" vector-effect="non-scaling-stroke"></path>`);
        }
      });
      if (state.definition.presentation.labels_visible && featureIndex < 10 && labelPoints.length) {
        const x = labelPoints.reduce((sum, point) => sum + point[0], 0) / labelPoints.length;
        const y = labelPoints.reduce((sum, point) => sum + point[1], 0) / labelPoints.length;
        labels.push(`<text x="${x.toFixed(1)}" y="${y.toFixed(1)}" text-anchor="middle">${esc(feature.name.slice(0, 42))}</text>`);
      }
    });
    const tileHost = element.querySelector('.se-map-tiles');
    const svg = element.querySelector('svg');
    const shapeHost = element.querySelector('.se-map-shapes');
    const labelHost = element.querySelector('.se-map-labels');
    if (tileHost) tileHost.innerHTML = tiles.join('');
    if (svg) {
      svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
      svg.setAttribute('width', String(width));
      svg.setAttribute('height', String(height));
      svg.setAttribute('preserveAspectRatio', 'xMinYMin meet');
    }
    if (shapeHost) shapeHost.innerHTML = shapes.join('');
    if (labelHost) labelHost.innerHTML = labels.join('');
    element.dataset.seMapWidth = String(width);
    element.dataset.seMapHeight = String(height);
    element.dataset.seMapZoom = String(zoom);
    element.dataset.seMapCenterLon = String(view.centerLon);
    element.dataset.seMapCenterLat = String(view.centerLat);
  }

  function wireInteractivePreviewMap(element) {
    if (!element || element.dataset.seMapWired === 'true') return;
    element.dataset.seMapWired = 'true';
    const id = element.id;
    const pointers = new Map();
    let dragStart = null;
    let pinchDistance = 0;

    element.querySelectorAll('[data-se-map-zoom]').forEach((button) => button.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      zoomPreviewMap(id, button.dataset.seMapZoom === 'in' ? 1 : -1);
      element.focus({ preventScroll: true });
    }));

    element.addEventListener('wheel', (event) => {
      event.preventDefault();
      const rect = element.getBoundingClientRect();
      zoomPreviewMap(id, event.deltaY < 0 ? 1 : -1, event.clientX - rect.left, event.clientY - rect.top);
    }, { passive: false });

    element.addEventListener('dblclick', (event) => {
      if (event.target.closest('.se-map-controls')) return;
      event.preventDefault();
      const rect = element.getBoundingClientRect();
      zoomPreviewMap(id, 1, event.clientX - rect.left, event.clientY - rect.top);
    });

    element.addEventListener('pointerdown', (event) => {
      if (event.target.closest('.se-map-controls')) return;
      element.focus({ preventScroll: true });
      element.setPointerCapture?.(event.pointerId);
      pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (pointers.size === 1) {
        const view = previewMapViews.get(id);
        if (view) dragStart = { x: event.clientX, y: event.clientY, center: worldPoint(view.centerLon, view.centerLat, view.zoom), zoom: view.zoom };
      } else if (pointers.size === 2) {
        const values = [...pointers.values()];
        pinchDistance = Math.hypot(values[1].x - values[0].x, values[1].y - values[0].y);
        dragStart = null;
      }
      element.classList.add('se-map-dragging');
    });

    element.addEventListener('pointermove', (event) => {
      if (!pointers.has(event.pointerId)) return;
      pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (pointers.size === 1 && dragStart) {
        const view = previewMapViews.get(id);
        if (!view) return;
        const dx = event.clientX - dragStart.x;
        const dy = event.clientY - dragStart.y;
        setPreviewCenterFromWorld(view, [dragStart.center[0] - dx, dragStart.center[1] - dy], dragStart.zoom);
        drawInteractivePreviewMap(id);
      } else if (pointers.size === 2) {
        const values = [...pointers.values()];
        const distance = Math.hypot(values[1].x - values[0].x, values[1].y - values[0].y);
        if (pinchDistance > 0 && (distance > pinchDistance * 1.25 || distance < pinchDistance * .80)) {
          const rect = element.getBoundingClientRect();
          const midpointX = (values[0].x + values[1].x) / 2 - rect.left;
          const midpointY = (values[0].y + values[1].y) / 2 - rect.top;
          zoomPreviewMap(id, distance > pinchDistance ? 1 : -1, midpointX, midpointY);
          pinchDistance = distance;
        }
      }
    });

    const endPointer = (event) => {
      pointers.delete(event.pointerId);
      if (pointers.size === 1) {
        const remaining = [...pointers.values()][0];
        const view = previewMapViews.get(id);
        dragStart = view ? { x: remaining.x, y: remaining.y, center: worldPoint(view.centerLon, view.centerLat, view.zoom), zoom: view.zoom } : null;
      } else if (!pointers.size) {
        dragStart = null;
        pinchDistance = 0;
        element.classList.remove('se-map-dragging');
      }
    };
    element.addEventListener('pointerup', endPointer);
    element.addEventListener('pointercancel', endPointer);

    element.addEventListener('keydown', (event) => {
      const view = previewMapViews.get(id);
      if (!view) return;
      if (event.key === '+' || event.key === '=') { event.preventDefault(); zoomPreviewMap(id, 1); return; }
      if (event.key === '-' || event.key === '_') { event.preventDefault(); zoomPreviewMap(id, -1); return; }
      const offsets = { ArrowLeft: [-64, 0], ArrowRight: [64, 0], ArrowUp: [0, -64], ArrowDown: [0, 64] };
      const offset = offsets[event.key];
      if (!offset) return;
      event.preventDefault();
      const center = worldPoint(view.centerLon, view.centerLat, view.zoom);
      setPreviewCenterFromWorld(view, [center[0] + offset[0], center[1] + offset[1]], view.zoom);
      drawInteractivePreviewMap(id);
    });

    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(() => {
        if (!element.isConnected) { observer.disconnect(); return; }
        drawInteractivePreviewMap(id);
      });
      observer.observe(element);
    } else {
      window.addEventListener('resize', () => element.isConnected && drawInteractivePreviewMap(id));
    }
  }

  function initializePreviewMaps() {
    document.querySelectorAll('[data-se-preview-map="true"]').forEach((element) => {
      wireInteractivePreviewMap(element);
      drawInteractivePreviewMap(element.id);
    });
  }

  function render() {
    renderRail();
    $('seStepTitle').textContent = steps[state.step][0];
    $('seStepHelp').textContent = steps[state.step][1];
    $('seStepCount').textContent = `${state.step + 1} / ${steps.length}`;
    $('seStepContent').innerHTML = stepContent(state.step) + resetActionHtml(state.step);
    $('seBack').disabled = state.step === 0;
    $('seNext').textContent = state.step === steps.length - 1 ? 'Done' : 'Next';
    $('seNext').disabled = state.step === 0 && !state.analysis;
    bindStep();
    window.requestAnimationFrame(initializePreviewMaps);
  }

  function stepContent(index) {
    const definition = state.definition;
    const connector = definition.connector;
    const retrieval = definition.retrieval;
    const lifecycle = definition.lifecycle;
    const publication = definition.publication;

    if (index === 0) {
      const recognized = state.guided.serviceType === 'arcgis-feature-layer'
        ? statusBox('ArcGIS layer recognized', 'TAK Gateway will request records as GeoJSON and build the technical query automatically.', 'ok')
        : state.guided.sourceUrl ? statusBox('Web source ready', 'TAK Gateway will inspect the response and determine its format.', 'warn') : '';
      return section('Connect a web source', `<div class="se-guided-lead"><div class="se-guided-number">1</div><div><strong>Paste the source address</strong><p>Use the public data page, a direct JSON/GeoJSON link, or an ArcGIS layer URL. TAK Gateway handles the technical request.</p></div></div>
        <div class="se-grid se-guided-connect">${guidedField('Source URL', 'sourceUrl', state.guided.sourceUrl || connector.url, 'url', 'Example: an ArcGIS FeatureServer layer or a direct GeoJSON link.', true)}${guidedSelect('Does this source require a login or API key?', 'authRequired', state.guided.authRequired ? 'yes' : 'no', [['no', 'No'], ['yes', 'Yes']])}</div>
        ${state.guided.authRequired ? `<div class="se-grid" style="margin-top:10px">${select('Credential type', 'connector.auth.type', connector.auth.type === 'none' ? 'api-key-header' : connector.auth.type, [['api-key-header', 'API key'], ['api-key-query', 'API key in the URL'], ['bearer', 'Bearer token'], ['basic', 'Username and password']])}</div><div id="seAuthFields" class="se-grid se-three" style="margin-top:10px">${authFields()}</div>` : ''}
        ${recognized}
        <div class="se-primary-action"><button type="button" id="seFetchAnalyze">${state.analysis ? 'Connect and Analyze Again' : 'Connect and Analyze'}</button><span>Controlled source checks · nothing is published</span></div>
        ${state.analysis ? analysisSummaryHtml() : statusBox('Ready to analyze', 'TAK Gateway will identify records, geometry, names, categories, and safe operating defaults.', 'warn')}
        ${advanced(`<div class="se-grid se-three">${select('Connector type', 'connector.type', connector.type, [['http-json', 'HTTP JSON'], ['http-geojson', 'HTTP GeoJSON']])}${select('HTTP method', 'connector.method', connector.method, [['GET', 'GET'], ['POST', 'POST']])}${field('Generated endpoint', 'connector.url', connector.url, 'url')}${textarea('Query parameters (JSON)', 'connector.query', JSON.stringify(connector.query || {}, null, 2))}${textarea('Headers (JSON)', 'connector.headers', JSON.stringify(connector.headers || {}, null, 2))}${textarea('Request body', 'connector.body', connector.body || '')}</div><div class="se-check-grid" style="margin-top:10px">${check('Verify TLS certificates', 'connector.tls_verify', connector.tls_verify)}${check('Follow HTTP redirects', 'connector.follow_redirects', connector.follow_redirects)}${check('Allow private-network endpoint', 'connector.allow_private_network', connector.allow_private_network, 'Requires explicit administrator review.')}</div>`, 'Advanced Connection Settings', 'connection')}`);
    }

    if (index === 1) {
      const categoryGroups = state.guided.categoryOptions || [];
      const categoryFieldOptions = [['', 'Do not filter by a category']].concat(categoryGroups.map((item) => [item.path, item.label || titleFromToken(item.path.split('.').pop())]));
      const activeGroup = categoryGroups.find((item) => item.path === state.guided.categoryPath);
      const valueOptions = [['', 'Include all records']].concat((activeGroup?.values || []).map((value) => [value, value]));
      const categoryLabel = activeGroup ? `Which ${activeGroup.label || 'category'} should be included?` : 'Which records should be included?';
      return `${section('What TAK Gateway found', analysisSummaryHtml())}
        ${section('Confirm the important fields', plainMappingSummaryHtml())}
        ${section('Example records', sampleExamplesHtml(), 'Verify that the names and descriptions look correct')}
        ${section('Name this source', `<div class="se-grid se-three">${field('Source name', 'name', definition.name, 'text', 'Generated automatically; use a clearer name if helpful.', true)}${field('Publisher / organization', 'publisher', definition.publisher, 'text', 'Optional.')}${field('Attribution', 'attribution', definition.attribution, 'text', 'Optional text displayed with the source.')}${textarea('Description', 'description', definition.description, 'A plain-language description for other operators.')}</div>`)}
        ${categoryGroups.length ? section('Choose which records to include', `<div class="se-grid">${guidedSelect('Filter records by', 'categoryPath', state.guided.categoryPath, categoryFieldOptions, 'TAK Gateway ranked meaningful categories and excluded structural geometry fields.')}${guidedSelect(categoryLabel, 'categoryValue', state.guided.categoryValue, valueOptions, 'Choose one category or include all records.')}</div><p class="se-help">For recognized ArcGIS layers, the selected filter is sent to the source so unnecessary records are not downloaded.</p>`) : ''}
        ${advanced(`${technicalAnalysisHtml()}<div class="se-grid se-three" style="margin-top:10px">${field('Extension ID', 'id', definition.id)}${field('Version', 'version', definition.version)}${field('License', 'license', definition.license)}${field('Record collection path', 'records.path', definition.records.path)}${field('Stable object ID', 'mapping.uid', definition.mapping.uid)}${field('Display name', 'mapping.name', definition.mapping.name)}${field('Description field', 'mapping.description', definition.mapping.description)}${field('Status field', 'mapping.status', definition.mapping.status)}${field('Source timestamp', 'mapping.observed_at', definition.mapping.observed_at)}${field('GeoJSON geometry', 'mapping.geometry', definition.mapping.geometry)}${field('Latitude', 'mapping.latitude', definition.mapping.latitude)}${field('Longitude', 'mapping.longitude', definition.mapping.longitude)}</div>`, 'Advanced Mapping and Analyzer Evidence', 'mapping')}`;
    }

    if (index === 2) return appearanceHtml();

    if (index === 3) {
      const keepLast = lifecycle.failure_behavior === 'pause-preserve-lkg';
      const recommendedSeconds = recommendedUpdateSeconds();
      const recommendationSelected = Number(state.definition.retrieval.interval_seconds) === recommendedSeconds;
      return `${section('Update schedule', `<div class="se-recommendation se-update-recommendation"><div><span>Recommended for this source</span><strong>${esc(scheduleText(recommendedSeconds))}</strong><p>${esc(recommendationReason())}</p></div><em>${recommendationSelected ? 'Selected' : 'Recommended'}</em></div>${scheduleDropdownHtml()}`)}
        ${section('If the source becomes unavailable', `<div class="se-choice-grid se-choice-two se-outage-choices"><label class="se-choice-card ${keepLast ? 'se-choice-selected' : ''}"><input type="radio" name="seFailureBehavior" data-guided="keepLastGood" value="true" ${keepLast ? 'checked' : ''}><span><strong>Keep displaying the last successful data <em>Recommended</em></strong><small>A temporary outage will not remove valid source data from the map.</small></span></label><label class="se-choice-card ${!keepLast ? 'se-choice-selected' : ''}"><input type="radio" name="seFailureBehavior" data-guided="keepLastGood" value="false" ${!keepLast ? 'checked' : ''}><span><strong>Allow data to expire normally</strong><small>Objects may disappear when their configured stale time is reached.</small></span></label></div><p class="se-lkg-note">Last-known-good data is the most recent complete source cycle TAK Gateway received successfully.</p>`)}
        ${advanced(`<div class="se-grid se-three">${numberField('Request timeout (seconds)', 'retrieval.timeout_seconds', retrieval.timeout_seconds, 2, 120, 1)}${numberField('Retry after failure (seconds)', 'retrieval.retry_seconds', retrieval.retry_seconds, 10, 3600, 1)}${numberField('Maximum response (MB)', 'retrieval.max_response_mb', retrieval.max_response_mb, 1, 100, 1)}${numberField('Maximum records per cycle', 'retrieval.max_records', retrieval.max_records, 1, 10000, 1)}${select('Source response model', 'records.mode', definition.records.mode, [['full-snapshot', 'Complete list each time'], ['incremental', 'Changes only']])}${select('Missing-record behavior', 'lifecycle.missing_record', lifecycle.missing_record, [['remove-after-successful-snapshot', 'Remove after a successful complete refresh'], ['retain', 'Keep until stale or explicitly deleted']])}${numberField('Object stale time (seconds)', 'lifecycle.stale_seconds', lifecycle.stale_seconds, 60, 2592000, 60)}${numberField('Delete confirmation cycles', 'lifecycle.delete_confirmation_cycles', lifecycle.delete_confirmation_cycles, 1, 10, 1)}</div>`, 'Advanced Update and Lifecycle Settings', 'updates')}`;
    }

    if (index === 4) {
      return section('Where should this source appear?', `<div class="se-destination-grid">${check('Gateway Data/TAK Map', 'publication.gateway_data_tak_map', publication.gateway_data_tak_map, 'Displays the source in TAK Map and exposes it through Gateway Data.')}${check('ATAK and configured TAK Servers', 'publication.tak_server_destinations', publication.tak_server_destinations, 'Publishes validated TAK objects to OTS or other configured TAK Server destinations.')}${check('Direct Feed', 'publication.direct_feed', publication.direct_feed, 'Publishes through configured Direct Feed connections.')}${check('Recording and Replay', 'publication.recording_replay', publication.recording_replay, 'Includes this source in future TAK Gateway recordings.')}</div><div class="se-status-box" style="margin-top:12px"><strong>Source monitoring is automatic</strong><p>Health, last success, record counts, errors, and last-known-good age are collected for every source.</p></div>`);
    }

    if (index === 5) return previewHtml();
    return activationHtml();
  }

  function recommendedUpdateText() {
    return scheduleText(state.definition.retrieval.interval_seconds);
  }

  function appearanceHtml() {
    const presentation = state.definition.presentation;
    const family = geometryFamily();
    const search = state.guided.iconSearch.toLowerCase();
    const icons = state.icons.filter((icon) => !search || `${icon.name} ${icon.category} ${icon.id} ${icon.sidc} ${icon.cot_type}`.toLowerCase().includes(search)).slice(0, 120);
    const selected = state.icons.find((icon) => icon.id === presentation.registry_id);
    const symbolBrowser = `<div class="se-field"><label for="seIconSearch">Search the TAK icon registry</label><input id="seIconSearch" type="search" value="${esc(state.guided.iconSearch)}" placeholder="Search fire, vehicle, medical, aircraft…"><p class="se-help">Uses the same shared registry as TAK Map, including registered ATAK custom icons.</p></div><div class="se-icon-guided-grid"><div class="se-icon-list">${icons.length ? icons.map((icon) => iconOption(icon)).join('') : '<div class="se-empty">No matching registry icons. Try a broader term or use the generic neutral fallback.</div>'}</div><div id="seIconDetail" class="se-icon-detail">${iconDetailHtml(selected)}</div></div>`;

    const outlineControls = `<div class="se-style-control"><div class="se-style-head"><strong>Outline</strong>${guidedCheck('No outline', 'noOutline', state.guided.noOutline)}</div><div class="se-grid se-three"><div class="se-field"><label for="seStrokeColor">Color</label><input id="seStrokeColor" type="color" data-color-path="presentation.stroke_argb" value="${argbToHex(presentation.stroke_argb, '#2979b8')}" ${state.guided.noOutline ? 'disabled' : ''}></div>${opacityControl('Opacity', 'presentation.stroke_argb', state.guided.noOutline ? 0 : state.guided.strokeOpacity, state.guided.noOutline)}${numberField('Width', 'presentation.stroke_width', presentation.stroke_width, 0.5, 10, 0.5)}</div></div>`;
    const fillControls = `<div class="se-style-control"><div class="se-style-head"><strong>Fill</strong>${guidedCheck('No fill', 'noFill', state.guided.noFill)}</div><div class="se-grid"><div class="se-field"><label for="seFillColor">Color</label><input id="seFillColor" type="color" data-color-path="presentation.fill_argb" value="${argbToHex(presentation.fill_argb, '#2979b8')}" ${state.guided.noFill ? 'disabled' : ''}></div>${opacityControl('Opacity', 'presentation.fill_argb', state.guided.noFill ? 0 : state.guided.fillOpacity, state.guided.noFill)}</div></div>`;
    const labels = `<div class="se-grid">${check('Show labels', 'presentation.labels_visible', presentation.labels_visible, 'Displays the mapped record name on the map.')}${field('Label text', 'presentation.label_template', presentation.label_template, 'text', 'Usually {name}.')}</div>`;
    const map = section('Live map preview', `<div id="seAppearanceMapHost">${mapPreviewHtml('seAppearanceMap')}</div>`, 'Uses the current sample and selected style');

    let primary = '';
    if (family === 'point') {
      primary = `${section('Choose the point symbol', symbolBrowser)}${section('Labels', labels)}`;
    } else if (family === 'line') {
      primary = `${section('Line appearance', `${outlineControls}${labels}`)}`;
    } else if (family === 'polygon') {
      primary = `${section('Polygon appearance', `${outlineControls}${fillControls}${labels}`)}${section('Optional label symbol', `${guidedCheck('Show a TAK symbol at the polygon label', 'showLabelSymbol', state.guided.showLabelSymbol, 'Most area sources only need a boundary, fill, and text label.')}${state.guided.showLabelSymbol ? symbolBrowser : '<div class="se-status-box"><strong>No symbol selected</strong><p>The polygon will use its boundary, fill, and text label. Neutral transport metadata is retained for TAK compatibility.</p></div>'}`)}`;
    } else {
      primary = `${section('Map appearance', `${outlineControls}${fillControls}${labels}`)}${section('TAK symbol', symbolBrowser)}`;
    }

    return `${section('Detected geometry', `<div class="se-geometry-banner"><span>${family === 'polygon' ? '▱' : family === 'line' ? '╱' : family === 'point' ? '●' : '◆'}</span><div><strong>${esc(friendlyGeometryLabel())}</strong><p>Only controls that apply to this geometry are shown.</p></div></div>`)}${primary}${map}
      ${advanced(`${previewDiagnosticsHtml()}<div class="se-grid se-three">${field('Registry ID', 'presentation.registry_id', presentation.registry_id)}${field('CoT type', 'presentation.cot_type', presentation.cot_type)}${field('SIDC', 'presentation.sidc', presentation.sidc)}${field('User icon metadata', 'presentation.usericon', presentation.usericon)}${select('Affiliation', 'presentation.affiliation', presentation.affiliation, [['friendly', 'Friendly'], ['neutral', 'Neutral'], ['unknown', 'Unknown'], ['hostile', 'Hostile']])}${field('Stroke ARGB', 'presentation.stroke_argb', presentation.stroke_argb)}${field('Fill ARGB', 'presentation.fill_argb', presentation.fill_argb)}</div><div class="se-check-grid" style="margin-top:10px">${check('Repair invalid geometry', 'processing.make_valid', state.definition.processing.make_valid)}${check('Use a representative point for polygon labels', 'processing.representative_point', state.definition.processing.representative_point)}${check('Remove polygon holes', 'processing.remove_holes', state.definition.processing.remove_holes)}${check('Dissolve matching records', 'processing.dissolve', state.definition.processing.dissolve)}${check('Simplify geometry', 'processing.simplify', state.definition.processing.simplify)}</div><div class="se-grid se-three" style="margin-top:10px">${numberField('Maximum transport vertices', 'processing.max_transport_vertices', state.definition.processing.max_transport_vertices, 20, 50000, 10)}${numberField('Minimum component area', 'processing.minimum_component_area', state.definition.processing.minimum_component_area, 0, 1000000, 1)}${select('Area unit', 'processing.minimum_component_area_unit', state.definition.processing.minimum_component_area_unit, [['acres', 'Acres'], ['square-miles', 'Square miles'], ['square-kilometers', 'Square kilometers']])}</div>`, 'Advanced Symbol and Geometry Settings', 'appearance')}`;
  }

  function iconOption(icon) {
    const selected = icon.id === state.definition.presentation.registry_id;
    const initials = String(icon.name || '?').split(/\s+/).slice(0, 2).map((part) => part[0]).join('').toUpperCase();
    return `<button type="button" class="se-icon-option ${selected ? 'se-selected' : ''}" data-icon-id="${esc(icon.id)}"><span class="se-icon-preview">${esc(initials)}</span><span><strong>${esc(icon.name)}</strong><span>${esc(icon.category || 'General')}</span></span></button>`;
  }

  function iconDetailHtml(icon) {
    if (!icon) return '<div class="se-empty">Select an icon to preview its TAK mapping.</div>';
    return `<h4>${esc(icon.name)}</h4><div class="se-icon-data"><div><span>Category</span><span>${esc(icon.category || '')}</span></div><div><span>Registry</span><span>${esc(icon.id || '')}</span></div><div><span>ATAK compatibility</span><span>${icon.usericon || icon.cot_type || icon.sidc ? 'Registry-backed' : 'Generic fallback'}</span></div><div><span>Source</span><span>${esc(icon.source || state.registrySource || '')}</span></div></div>`;
  }

  function argbToHex(value, fallback) {
    const number = Number(value);
    if (!Number.isFinite(number)) return fallback;
    const unsigned = number >>> 0;
    return '#' + (unsigned & 0xFFFFFF).toString(16).padStart(6, '0');
  }

  function hexToArgb(hex, existing) {
    const percent = argbAlphaPercent(existing, 100);
    return percentAndHexToArgb(hex, percent);
  }

  function argbToRgba(value, fallback) {
    const number = Number(value);
    if (!Number.isFinite(number)) return fallback;
    const unsigned = number >>> 0;
    const alpha = ((unsigned >>> 24) & 0xFF) / 255;
    const red = (unsigned >>> 16) & 0xFF;
    const green = (unsigned >>> 8) & 0xFF;
    const blue = unsigned & 0xFF;
    return `rgba(${red},${green},${blue},${alpha.toFixed(3)})`;
  }

  function previewHtml() {
    const configuration = `<div class="se-preview-plan"><div><span>Source</span><strong>${esc(state.definition.name)}</strong></div><div><span>Update schedule</span><strong>${esc(recommendedUpdateText())}</strong></div><div><span>Destinations</span><strong>${esc(publicationSummary())}</strong></div><div><span>Data type</span><strong>${esc(friendlyGeometryLabel())}</strong></div></div>`;
    if (!state.dryRun) {
      return `${section('What will be tested', configuration)}${section('Map preview', `<div id="sePreviewMapHost">${mapPreviewHtml('sePreviewMap')}</div>`)}${section('Test before publishing', `${statusBox('No preview has been run', 'TAK Gateway will process the sample exactly as configured. Nothing will be published or deleted.', 'warn')}<div class="se-primary-action"><button type="button" id="seRunPreview">Run Preview</button><span>A successful preview is required before enabling the source</span></div>`)}`;
    }
    const objects = state.dryRun.objects || [];
    const invalid = Number(state.dryRun.invalid_count || 0);
    const filtered = Number(state.dryRun.records_filtered || 0);
    const warnings = [];
    if (invalid) warnings.push(`${invalid} record${invalid === 1 ? ' was' : 's were'} skipped because the data could not be converted safely.`);
    if (filtered) warnings.push(`${filtered} record${filtered === 1 ? ' was' : 's were'} excluded by the selected filter.`);
    return `${section('Preview result', `<div class="se-preview-result ${state.dryRun.ok ? 'se-preview-ok' : 'se-preview-bad'}"><strong>${state.dryRun.ok ? 'Ready to enable' : 'Needs attention'}</strong><p>${esc(state.dryRun.valid_count || 0)} valid ${esc(friendlyGeometryLabel().toLowerCase())} · ${invalid} rejected · ${filtered} filtered</p></div><div class="se-metrics"><div class="se-metric"><span>Records received</span><strong>${esc(state.dryRun.record_count || state.analysis?.record_count_sample || 0)}</strong></div><div class="se-metric"><span>Valid</span><strong>${esc(state.dryRun.valid_count || 0)}</strong></div><div class="se-metric"><span>Rejected</span><strong>${esc(invalid)}</strong></div><div class="se-metric"><span>Filtered</span><strong>${esc(filtered)}</strong></div></div>${warnings.length ? `<div class="se-plain-warning" style="margin-top:10px"><strong>Review</strong><p>${esc(warnings.join(' '))}</p></div>` : '<div class="se-success-note">No conversion errors were reported in this preview.</div>'}`)}
      ${section('Map preview', `<div id="sePreviewMapHost">${mapPreviewHtml('sePreviewMap')}</div>`)}
      ${section('Example objects', objects.length ? `<div class="se-example-grid">${objects.slice(0, 8).map((object) => `<div class="se-example"><strong>${esc(object.name || object.callsign || 'Unnamed object')}</strong><span>${esc(object.geometry_type || friendlyGeometryLabel())}</span></div>`).join('')}</div>` : '<div class="se-empty">No preview objects were returned.</div>')}
      ${section('What will happen when enabled', configuration)}
      <div class="se-inline" style="margin-top:12px"><button type="button" id="seRunPreview">Run Preview Again</button></div>
      ${advanced(`${previewDiagnosticsHtml()}${objects.length ? `<div class="se-table-wrap"><table class="se-table"><thead><tr><th>Name</th><th>Geometry</th><th>UID</th><th>CoT objects</th></tr></thead><tbody>${objects.slice(0, 25).map((object) => `<tr><td>${esc(object.name || object.callsign || '')}</td><td>${esc(object.geometry_type || '')}</td><td>${esc(object.uid || '')}</td><td>${esc(object.cot_count || 0)}</td></tr>`).join('')}</tbody></table></div>` : ''}<pre class="se-code">${esc(JSON.stringify(state.dryRun, null, 2))}</pre>`, 'Advanced Preview Details', 'preview')}`;
  }

  function activationHtml() {
    const recoveryCopy = state.installedSourceId
      ? '<div class="se-status-box" style="margin-top:10px"><strong>Installed source edit recovery</strong><p>Completed edit steps are preserved with this installed source and do not create a separate Draft entry. Saving applies the changes and clears the recovery session.</p></div>'
      : '<div class="se-status-box" style="margin-top:10px"><strong>Drafts are saved automatically</strong><p>Each completed step has already been saved as a draft. Activating or saving disabled converts the draft into an installed source.</p></div>';
    return `${section('Activate on this TAK Gateway', `<div class="se-activation-choice"><button type="button" class="se-action-card" id="seSaveDisabled"><strong>Save Disabled</strong><span>Keep the completed source without polling or publishing it.</span></button><button type="button" class="se-action-card se-action-primary" id="seEnableNow" ${state.dryRun?.ok ? '' : 'disabled'}><strong>Enable Now</strong><span>${state.dryRun?.ok ? 'Start this source using the validated configuration.' : 'Run a successful preview first.'}</span></button></div><div class="se-grid" style="margin-top:12px">${check('Automatically start this source when TAK Gateway starts', 'autostart', state.definition.autostart)}${textarea('Audit note', 'audit_note', state.definition.audit_note || '', 'Optional explanation recorded with this change.')}</div>${recoveryCopy}`)}
      ${section('Export a reusable package', `<div class="se-status-box"><strong>Credentials are never included</strong><p>The exported package contains the source definition and checksums. Another Gateway must provide its own credentials and pass a local preview before activation.</p></div><div class="se-inline" style="margin-top:10px"><button type="button" class="secondary" id="seExportPackage">Export</button></div>`)}
      ${state.importValidation ? section('Imported package validation', `<div class="se-permissions"><div class="se-permission"><b>✓</b><div><strong>Package integrity</strong><p>${esc(state.importValidation.package_integrity || 'validated')}</p></div></div><div class="se-permission"><b>✓</b><div><strong>Checksum</strong><p>${state.importValidation.checksum_valid ? 'Valid' : 'Not valid'}</p></div></div><div class="se-permission"><b>i</b><div><strong>Signature</strong><p>${esc(state.importValidation.signature_status || 'unsigned')}</p></div></div></div>`) : ''}`;
  }

  function syncVisible() {
    document.querySelectorAll('#seStepContent [data-path]').forEach((element) => {
      if (element.type === 'radio' && !element.checked) return;
      let value = element.type === 'checkbox' ? element.checked : element.value;
      if (element.dataset.number === 'true') value = Number(value);
      if (element.dataset.path === 'connector.headers') value = parseJsonObject(value, 'Headers');
      if (element.dataset.path === 'connector.query') value = parseJsonObject(value, 'Query parameters');
      if (element.dataset.path.startsWith('secrets.')) state.secrets[element.dataset.path.split('.')[1]] = value;
      else set(state.definition, element.dataset.path, value);
    });
    document.querySelectorAll('#seStepContent [data-guided]').forEach((element) => {
      if (element.type === 'radio' && !element.checked) return;
      let value = element.type === 'checkbox' ? element.checked : element.value;
      if (element.dataset.guided === 'authRequired') value = String(value) === 'yes';
      if (element.dataset.guided === 'keepLastGood') value = String(value) === 'true';
      state.guided[element.dataset.guided] = value;
    });
    document.querySelectorAll('#seStepContent [data-color-path]').forEach((element) => {
      const path = element.dataset.colorPath;
      set(state.definition, path, hexToArgb(element.value, get(state.definition, path)));
    });
    document.querySelectorAll('#seStepContent [data-opacity-path]').forEach((element) => {
      const path = element.dataset.opacityPath;
      const percent = Number(element.value);
      set(state.definition, path, setArgbAlpha(get(state.definition, path), percent));
      if (path === 'presentation.stroke_argb') state.guided.strokeOpacity = percent;
      if (path === 'presentation.fill_argb') state.guided.fillOpacity = percent;
    });

    if (state.guided.noOutline) state.definition.presentation.stroke_argb = setArgbAlpha(state.definition.presentation.stroke_argb, 0);
    else state.definition.presentation.stroke_argb = setArgbAlpha(state.definition.presentation.stroke_argb, state.guided.strokeOpacity);
    if (state.guided.noFill) state.definition.presentation.fill_argb = setArgbAlpha(state.definition.presentation.fill_argb, 0);
    else state.definition.presentation.fill_argb = setArgbAlpha(state.definition.presentation.fill_argb, state.guided.fillOpacity);

    if (state.guided.updatePreset && state.guided.updatePreset !== 'custom') state.definition.retrieval.interval_seconds = Number(state.guided.updatePreset);
    else if (state.guided.updatePreset === 'custom') state.definition.retrieval.interval_seconds = customIntervalSeconds();
    state.definition.lifecycle.failure_behavior = state.guided.keepLastGood === false ? 'error-expire-normally' : 'pause-preserve-lkg';
    if (!state.guided.authRequired) state.definition.connector.auth.type = 'none';
    if (state.definition.name && (state.definition.id === 'new-source' || !state.editing)) state.definition.id = slug(state.definition.name);
    applyCategorySelection();
  }

  function refreshAppearancePreview() {
    try { syncVisible(); } catch (_) { return; }
    if ($('seAppearanceMap')) drawInteractivePreviewMap('seAppearanceMap');
    document.querySelectorAll('[data-opacity-path]').forEach((input) => {
      const output = document.getElementById(input.id + '-value');
      if (output) output.textContent = `${input.value}%`;
    });
  }

  function bindStep() {
    document.querySelectorAll('[data-step-target]').forEach((button) => button.addEventListener('click', () => {
      const input = document.getElementById(button.dataset.stepTarget);
      if (!input) return;
      const direction = Number(button.dataset.stepDirection || 1);
      direction > 0 ? input.stepUp() : input.stepDown();
      input.dispatchEvent(new Event('change', { bubbles: true }));
    }));

    const authRequired = $('se-guided-authRequired');
    if (authRequired) authRequired.addEventListener('change', () => { syncVisible(); if (state.guided.authRequired && state.definition.connector.auth.type === 'none') state.definition.connector.auth.type = 'api-key-header'; render(); });
    const authType = $('se-connector-auth-type');
    if (authType) authType.addEventListener('change', () => { syncVisible(); render(); });
    const fetchAnalyze = $('seFetchAnalyze');
    if (fetchAnalyze) fetchAnalyze.addEventListener('click', fetchAndAnalyze);

    const categoryPath = $('se-guided-categoryPath');
    if (categoryPath) categoryPath.addEventListener('change', () => { syncVisible(); state.guided.categoryValue = ''; render(); });
    const categoryValue = $('se-guided-categoryValue');
    if (categoryValue) categoryValue.addEventListener('change', () => { syncVisible(); applyCategorySelection(); });

    const updatePreset = $('se-guided-updatePreset');
    if (updatePreset) updatePreset.addEventListener('change', () => {
      syncVisible();
      if (state.guided.updatePreset === 'custom') setCustomIntervalParts(state.definition.retrieval.interval_seconds);
      render();
    });
    const customValue = $('se-guided-customIntervalValue');
    const customUnit = $('se-guided-customIntervalUnit');
    [customValue, customUnit].filter(Boolean).forEach((input) => input.addEventListener('change', () => { syncVisible(); render(); }));
    document.querySelectorAll('input[name="seFailureBehavior"]').forEach((input) => input.addEventListener('change', () => { syncVisible(); render(); }));

    const search = $('seIconSearch');
    if (search) search.addEventListener('input', () => {
      state.guided.iconSearch = search.value;
      const cursor = search.selectionStart;
      render();
      const next = $('seIconSearch');
      if (next) { next.focus(); next.setSelectionRange(cursor, cursor); }
    });
    document.querySelectorAll('[data-icon-id]').forEach((button) => button.addEventListener('click', () => {
      syncVisible();
      applyIcon(state.icons.find((item) => item.id === button.dataset.iconId));
      render();
    }));

    document.querySelectorAll('[data-color-path], [data-opacity-path]').forEach((input) => input.addEventListener('input', refreshAppearancePreview));
    ['se-guided-noOutline', 'se-guided-noFill', 'se-guided-showLabelSymbol'].forEach((id) => {
      const input = $(id);
      if (input) input.addEventListener('change', () => {
        syncVisible();
        if (id === 'se-guided-showLabelSymbol' && !state.guided.showLabelSymbol) chooseDefaultIcon('neutral');
        render();
      });
    });
    ['se-presentation-labels-visible', 'se-presentation-label-template', 'se-presentation-stroke-width'].forEach((id) => {
      const input = $(id);
      if (input) input.addEventListener('change', refreshAppearancePreview);
    });

    document.querySelectorAll('[data-open-mapping]').forEach((button) => button.addEventListener('click', () => {
      state.guided.advancedOpen.mapping = true;
      render();
      const target = $('se-' + button.dataset.openMapping.replace(/[^a-z0-9]/gi, '-'));
      if (target) { target.focus(); target.scrollIntoView({ block: 'center' }); }
    }));

    const reset = $('seResetRecommended');
    if (reset) reset.addEventListener('click', () => resetStepToRecommended(Number(reset.dataset.resetStep)));
    const runPreview = $('seRunPreview');
    if (runPreview) runPreview.addEventListener('click', runPreviewTest);
    const saveDisabled = $('seSaveDisabled');
    if (saveDisabled) saveDisabled.addEventListener('click', () => saveDefinition(false));
    const enableNow = $('seEnableNow');
    if (enableNow) enableNow.addEventListener('click', () => saveDefinition(true));
    const exportPackage = $('seExportPackage');
    if (exportPackage) exportPackage.addEventListener('click', exportDefinition);

    document.querySelectorAll('.se-advanced').forEach((details) => details.addEventListener('toggle', () => {
      const key = details.dataset.advancedKey || 'advanced';
      state.guided.advancedOpen[key] = details.open;
    }));
  }

  async function fetchAndAnalyze() {
    let previousSnapshot = null;
    try {
      syncVisible();
      previousSnapshot = workingStateSnapshot();
      prepareSimpleConnection();
      const preservedDefinition = clone(state.definition);
      const preservedGuided = clone(state.guided);
      const button = $('seFetchAnalyze');
      if (button) { button.disabled = true; button.textContent = 'Connecting and analyzing…'; }
      const fetched = await api('/api/source-extensions/v1/fetch-sample', {
        method: 'POST', body: JSON.stringify({ definition: state.definition, secrets: state.secrets })
      });
      const analyzed = await api('/api/source-extensions/v1/analyze', {
        method: 'POST', body: JSON.stringify({ payload: fetched.payload })
      });
      state.sample = fetched.payload;
      state.sampleMeta = fetched.meta;
      state.analysis = analyzed.analysis;
      applyRecommendations();
      await loadArcgisCategoryMetadata();
      updateDetectedCategories();
      initializeGuidedStyle();
      captureRecommendedState();
      if (state.installedSourceId) {
        restoreExplicitOperatorConfiguration(preservedDefinition, preservedGuided);
        updateDetectedCategories();
        initializeGuidedStyle();
        assessAnalysisMerge(previousSnapshot);
      } else {
        state.complete.add(0);
        state.dryRun = null;
      }
      await saveDraftProgress(0, true);
      toast(state.installedSourceId ? 'Source reanalyzed. Existing configuration was preserved.' : 'Source connected and analyzed successfully.');
      render();
    } catch (error) {
      if (state.installedSourceId && previousSnapshot) restoreWorkingState(previousSnapshot);
      toast(error.message, true);
      render();
    }
  }

  async function runPreviewTest() {
    try {
      syncVisible();
      if (!state.sample) throw new Error('Connect and analyze the source before running a preview.');
      const button = $('seRunPreview');
      if (button) { button.disabled = true; button.textContent = 'Running preview…'; }
      const result = await api('/api/source-extensions/v1/dry-run', {
        method: 'POST', body: JSON.stringify({ definition: state.definition, secrets: state.secrets, payload: state.sample })
      });
      state.dryRun = result;
      state.complete.add(5);
      await saveDraftProgress(5, true);
      toast(result.ok ? 'Preview passed.' : 'Preview found problems.', !result.ok);
      render();
    } catch (error) {
      toast(error.message, true);
      render();
    }
  }

  async function saveDraftProgress(stepIndex, quiet = false) {
    if ((!state.analysis && !state.installedSourceId) || state.draftSaving || state.editSessionSaving) return;
    if (state.installedSourceId) {
      state.editSessionSaving = true;
      try {
        const result = await api('/api/source-extensions/v1/edit-session/save', {
          method: 'POST',
          body: JSON.stringify({
            definition: state.definition, secrets: state.secrets || {},
            builder_state: builderStatePayload(), completed_steps: [...state.complete]
          })
        });
        state.editSessionSavedAt = result.saved_at || '';
        $('seDraftStatus').className = 'se-pill se-ok';
        $('seDraftStatus').textContent = 'Changes Saved';
        const discard = $('seDiscardEdit');
        if (discard) discard.hidden = false;
        if (!quiet) toast('Unsaved changes were preserved with this installed source.');
        await loadInstalled();
      } catch (error) {
        $('seDraftStatus').className = 'se-pill se-bad';
        $('seDraftStatus').textContent = 'Recovery Error';
        toast('Unsaved changes could not be preserved: ' + error.message, true);
      } finally {
        state.editSessionSaving = false;
      }
      return;
    }
    state.draftSaving = true;
    try {
      const draftDefinition = clone(state.definition);
      draftDefinition.enabled = false;
      if (state.draftId && state.draftId !== draftDefinition.id) {
        try { await api('/api/source-extensions/v1/draft/delete', { method: 'POST', body: JSON.stringify({ id: state.draftId }) }); } catch (_) {}
      }
      const result = await api('/api/source-extensions/v1/draft/save', {
        method: 'POST',
        body: JSON.stringify({ definition: draftDefinition, secrets: state.secrets || {}, completed_step: stepIndex })
      });
      state.draftSavedAt = result.saved_at || '';
      state.draftId = draftDefinition.id;
      $('seDraftStatus').className = 'se-pill se-ok';
      $('seDraftStatus').textContent = 'Draft Saved';
      if (!quiet) toast('Draft saved.');
      await loadInstalled();
    } catch (error) {
      $('seDraftStatus').className = 'se-pill se-bad';
      $('seDraftStatus').textContent = 'Draft Error';
      toast('Draft could not be saved: ' + error.message, true);
    } finally {
      state.draftSaving = false;
    }
  }

  async function saveDefinition(enable) {
    try {
      syncVisible();
      state.definition.enabled = !!enable;
      if (enable && !state.dryRun?.ok) throw new Error('Run a successful preview before enabling this source.');
      const result = await api('/api/source-extensions/v1/save', {
        method: 'POST',
        body: JSON.stringify({ definition: state.definition, secrets: state.secrets })
      });
      state.definition = result.definition;
      state.editing = true;
      state.installedSourceId = state.definition.id;
      state.editSessionSavedAt = '';
      state.baseDefinition = clone(state.definition);
      state.complete.add(6);
      $('seDraftStatus').className = 'se-pill ' + (enable ? 'se-ok' : 'se-warn');
      $('seDraftStatus').textContent = enable ? 'Enabled' : 'Saved Disabled';
      const discard = $('seDiscardEdit');
      if (discard) discard.hidden = true;
      toast(enable ? 'Source saved and enabled.' : 'Source saved disabled.');
      await loadInstalled();
      closeBuilder();
    } catch (error) {
      toast(error.message, true);
    }
  }

  async function exportDefinition() {
    try {
      syncVisible();
      const response = await fetch('/api/source-extensions/v1/export?token=' + encodeURIComponent(token), {
        method: 'POST',
        cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ definition: state.definition })
      });
      if (!response.ok) {
        let message = 'Package export failed: ' + response.status;
        try {
          const data = await response.json();
          message = data.error || data.message || message;
        } catch (_) {
          try { message = (await response.text()) || message; } catch (_) {}
        }
        throw new Error(message);
      }
      const blob = await response.blob();
      const disposition = response.headers.get('Content-Disposition') || '';
      const encodedMatch = disposition.match(/filename\*=UTF-8''([^;]+)/i);
      const plainMatch = disposition.match(/filename="?([^";]+)"?/i);
      let filename = slug(state.definition.id) + '-' + slug(state.definition.version || '1.0.0') + '.tkgsource';
      if (encodedMatch) {
        try { filename = decodeURIComponent(encodedMatch[1]); } catch (_) { filename = encodedMatch[1]; }
      } else if (plainMatch) {
        filename = plainMatch[1];
      }
      const objectUrl = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = objectUrl;
      link.download = filename;
      link.style.display = 'none';
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(objectUrl), 1500);
      toast('Package export started. The source was not installed or changed.');
    } catch (error) {
      toast(error.message, true);
    }
  }

  function technicalDefinitionText() {
    return JSON.stringify(state.definition, null, 2);
  }

  async function loadIcons() {
    try {
      const data = await api('/api/source-extensions/v1/icons');
      state.icons = data.icons || [];
      state.registrySource = data.source || '';
    } catch (error) {
      state.icons = [];
      state.registrySource = 'Registry unavailable';
      toast(error.message, true);
    }
  }

  async function loadInstalled() {
    try {
      const data = await api('/api/source-extensions/v1/list');
      const rows = data.extensions || [];
      const installedIds = new Set(rows.map((item) => item.id));
      const drafts = (data.drafts || []).filter((item) => !installedIds.has(item.id));
      const summary = [];
      if (rows.length) summary.push(`${rows.length} installed`, `${rows.filter((item) => item.enabled).length} enabled`);
      if (drafts.length) summary.push(`${drafts.length} draft${drafts.length === 1 ? '' : 's'}`);
      $('seInstalledSummary').textContent = summary.length ? summary.join(' · ') : 'No extensions installed';
      const list = $('seInstalledList');
      const html = [];
      if (drafts.length) html.push(`<div class="se-list-heading">Saved drafts</div>${drafts.map(draftRow).join('')}`);
      if (rows.length) html.push(`<div class="se-list-heading">Installed sources</div>${rows.map(installedRow).join('')}`);
      list.innerHTML = html.length ? html.join('') : '<div class="se-empty">No source extensions are installed. Choose New Source or Import .tkgsource.</div>';
      bindInstalled();
    } catch (error) {
      $('seInstalledList').innerHTML = `<div class="se-empty">${esc(error.message)}</div>`;
    }
  }

  function draftRow(row) {
    const step = Number(row.completed_step);
    const progress = Number.isFinite(step) && step >= 0 ? `Completed through step ${Math.min(step + 1, steps.length)} of ${steps.length}` : 'Draft saved';
    return `<div class="se-installed-row se-draft-row"><div class="se-installed-main"><div class="se-installed-title"><strong>${esc(row.name)}</strong><span class="se-pill se-warn">Draft</span></div><div class="se-installed-meta">${esc(row.id)} · ${esc(row.endpoint_host || 'Endpoint not set')}</div><div class="se-installed-message">${esc(progress)}${row.saved_at ? ` · ${esc(row.saved_at)}` : ''}</div></div><div class="se-installed-actions"><button type="button" class="secondary" data-se-resume-draft="${esc(row.id)}">Resume</button><button type="button" class="danger" data-se-delete-draft="${esc(row.id)}">Delete Draft</button></div></div>`;
  }

  function formatStatusTime(value) {
    if (!value) return 'Not yet';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString();
  }

  function installedRow(row) {
    const status = row.status || {};
    const running = status.state === 'running' || status.state === 'queued';
    const statusClass = status.state === 'healthy' || status.state === 'degraded' ? 'se-ok' : status.state === 'error' || status.state === 'paused-lkg' ? 'se-bad' : 'se-warn';
    const lastRun = status.completed_at || status.last_success || '';
    const nextRun = row.enabled ? (row.next_scheduled_at ? formatStatusTime(row.next_scheduled_at) : 'Pending scheduler') : 'Disabled';
    const records = status.objects_valid ?? status.records_received;
    const details = `<div class="se-installed-stats"><span><b>Last run</b>${esc(formatStatusTime(lastRun))}</span><span><b>Next scheduled</b>${esc(nextRun)}</span><span><b>Records</b>${records === undefined || records === null ? '—' : esc(records)}</span></div>`;
    const message = status.last_error && !running ? status.last_error : (status.message || 'No source cycle has completed.');
    const editBadge = row.has_edit_session ? '<span class="se-pill se-warn">Unsaved edit</span>' : '';
    const editMessage = row.has_edit_session && row.edit_session_saved_at ? `<div class="se-installed-message">Unsaved changes preserved ${esc(formatStatusTime(row.edit_session_saved_at))}.</div>` : '';
    return `<div class="se-installed-row"><div class="se-installed-main"><div class="se-installed-title"><strong>${esc(row.name)}</strong><span class="se-pill ${row.enabled ? 'se-ok' : 'se-warn'}">${row.enabled ? 'Enabled' : 'Disabled'}</span><span class="se-pill ${statusClass}">${esc(status.state || 'not run')}</span>${editBadge}</div><div class="se-installed-meta">${esc(row.id)} · v${esc(row.version || '')} · ${esc(row.endpoint_host || 'No endpoint')}</div><div class="se-installed-message">${esc(message)}</div>${editMessage}${details}</div><div class="se-installed-actions"><button type="button" class="secondary" data-se-run="${esc(row.id)}" ${running ? 'disabled' : ''}>${running ? 'Running…' : 'Run'}</button><button type="button" class="secondary" data-se-edit="${esc(row.id)}">${row.has_edit_session ? 'Resume Edit' : 'Edit'}</button><button type="button" class="secondary" data-se-toggle="${esc(row.id)}" data-enabled="${row.enabled ? 'true' : 'false'}">${row.enabled ? 'Disable' : 'Enable'}</button><button type="button" class="secondary" data-se-export="${esc(row.id)}">Export</button><button type="button" class="danger" data-se-delete="${esc(row.id)}">Delete</button></div></div>`;
  }

  function bindInstalled() {
    document.querySelectorAll('[data-se-run]').forEach((button) => button.addEventListener('click', async () => {
      const sourceId = button.dataset.seRun;
      button.disabled = true;
      button.textContent = 'Running…';
      try {
        await api('/api/source-extensions/v1/run', { method: 'POST', body: JSON.stringify({ id: sourceId }) });
        toast('Source cycle started.');
        await loadInstalled();
        pollManualRun(sourceId);
      } catch (error) {
        toast(error.message, true);
        await loadInstalled();
      }
    }));
    document.querySelectorAll('[data-se-edit]').forEach((button) => button.addEventListener('click', () => editSource(button.dataset.seEdit)));
    document.querySelectorAll('[data-se-resume-draft]').forEach((button) => button.addEventListener('click', () => editDraft(button.dataset.seResumeDraft)));
    document.querySelectorAll('[data-se-delete-draft]').forEach((button) => button.addEventListener('click', async () => {
      if (!confirm('Delete draft ' + button.dataset.seDeleteDraft + '?')) return;
      try {
        await api('/api/source-extensions/v1/draft/delete', { method: 'POST', body: JSON.stringify({ id: button.dataset.seDeleteDraft }) });
        toast('Draft deleted.');
        loadInstalled();
      } catch (error) { toast(error.message, true); }
    }));
    document.querySelectorAll('[data-se-toggle]').forEach((button) => button.addEventListener('click', async () => {
      try {
        const enabled = button.dataset.enabled !== 'true';
        await api('/api/source-extensions/v1/enable', { method: 'POST', body: JSON.stringify({ id: button.dataset.seToggle, enabled }) });
        toast(enabled ? 'Source enabled.' : 'Source disabled.');
        loadInstalled();
      } catch (error) { toast(error.message, true); }
    }));
    document.querySelectorAll('[data-se-export]').forEach((button) => button.addEventListener('click', () => {
      window.location.href = '/api/source-extensions/v1/export?id=' + encodeURIComponent(button.dataset.seExport) + '&token=' + encodeURIComponent(token);
    }));
    document.querySelectorAll('[data-se-delete]').forEach((button) => button.addEventListener('click', async () => {
      if (!confirm('Delete source extension ' + button.dataset.seDelete + '? Definition, secrets, status, and last-known-good state will be removed.')) return;
      try {
        await api('/api/source-extensions/v1/delete', { method: 'POST', body: JSON.stringify({ id: button.dataset.seDelete }) });
        toast('Source extension deleted.');
        loadInstalled();
      } catch (error) { toast(error.message, true); }
    }));
  }

  function pollManualRun(sourceId, attempt = 0) {
    if (attempt > 180) return;
    window.setTimeout(async () => {
      try {
        const data = await api('/api/source-extensions/v1/status?id=' + encodeURIComponent(sourceId));
        await loadInstalled();
        if (data.status?.state === 'running' || data.status?.state === 'queued') pollManualRun(sourceId, attempt + 1);
        else toast(data.status?.state === 'healthy' || data.status?.state === 'degraded' ? 'Source cycle completed.' : (data.status?.message || 'Source cycle finished.'), data.status?.state === 'error' || data.status?.state === 'paused-lkg');
      } catch (_) {
        pollManualRun(sourceId, attempt + 1);
      }
    }, 1000);
  }

  function sourceUrlForDefinition(definition) {
    const url = String(definition.connector?.url || '');
    if (/\/(FeatureServer|MapServer)\/\d+\/query\/?$/i.test(url)) return url.replace(/\/query\/?$/i, '');
    return url;
  }

  function initializeEditedState(definition, editing = true, installed = false) {
    resetPreviewMapViews();
    const icons = state.icons;
    const registrySource = state.registrySource;
    state = freshState();
    state.definition = clone(definition);
    state.icons = icons;
    state.registrySource = registrySource;
    state.editing = editing;
    state.installedSourceId = installed ? state.definition.id : '';
    state.baseDefinition = installed ? clone(state.definition) : null;
    if (installed) state.complete = new Set([...Array(steps.length).keys()]);
    state.guided.sourceUrl = sourceUrlForDefinition(state.definition);
    state.guided.updatePreset = ['60', '300', '3600', '21600', '86400'].includes(String(state.definition.retrieval.interval_seconds)) ? String(state.definition.retrieval.interval_seconds) : 'custom';
    setCustomIntervalParts(state.definition.retrieval.interval_seconds);
    state.guided.keepLastGood = state.definition.lifecycle.failure_behavior === 'pause-preserve-lkg';
    state.guided.serviceType = /\/(FeatureServer|MapServer)\/\d+\/query\/?$/i.test(state.definition.connector.url) ? 'arcgis-feature-layer' : 'http';
    state.guided.originalArcgisLayerUrl = state.guided.serviceType === 'arcgis-feature-layer' ? sourceUrlForDefinition(state.definition) : '';
    initializeGuidedStyle();
    captureRecommendedState();
  }

  async function editSource(id) {
    try {
      const data = await api('/api/source-extensions/v1/definition?id=' + encodeURIComponent(id));
      let recovered = null;
      try {
        const sessionData = await api('/api/source-extensions/v1/edit-session?id=' + encodeURIComponent(id));
        recovered = sessionData.edit_session;
      } catch (_) {
        recovered = null;
      }
      if (recovered) {
        const resume = confirm('Unsaved changes are preserved for this installed source. Select OK to resume them, or Cancel to discard them and open the saved configuration.');
        if (resume) {
          applyRecoveredBuilderState(recovered, data.definition);
        } else {
          await api('/api/source-extensions/v1/edit-session/delete', { method: 'POST', body: JSON.stringify({ id }) });
          recovered = null;
          initializeEditedState(data.definition, true, true);
        }
      } else {
        initializeEditedState(data.definition, true, true);
      }
      openBuilder();
      $('seDraftStatus').className = 'se-pill ' + (recovered ? 'se-ok' : (state.definition.enabled ? 'se-ok' : 'se-warn'));
      $('seDraftStatus').textContent = recovered ? 'Changes Saved' : (state.definition.enabled ? 'Enabled' : 'Saved');
      const discard = $('seDiscardEdit');
      if (discard) discard.hidden = !recovered;
    } catch (error) { toast(error.message, true); }
  }

  async function editDraft(id) {
    try {
      const data = await api('/api/source-extensions/v1/draft?id=' + encodeURIComponent(id));
      initializeEditedState(data.draft.definition, false);
      state.draftSavedAt = data.draft.saved_at || '';
      state.draftId = data.draft.definition.id;
      const completed = Number(data.draft.completed_step);
      if (Number.isFinite(completed) && completed >= 0) for (let index = 0; index <= Math.min(completed, steps.length - 1); index += 1) state.complete.add(index);
      openBuilder();
      $('seDraftStatus').className = 'se-pill se-ok';
      $('seDraftStatus').textContent = 'Draft Saved';
    } catch (error) { toast(error.message, true); }
  }

  function openBuilder() {
    state.step = 0;
    $('seBuilderOverlay').classList.add('se-open');
    $('seBuilderOverlay').setAttribute('aria-hidden', 'false');
    const discard = $('seDiscardEdit');
    if (discard) discard.hidden = !(state.installedSourceId && state.editSessionSavedAt);
    render();
  }

  async function discardInstalledEdit() {
    if (!state.installedSourceId) return;
    if (!confirm('Discard the unsaved changes for this installed source? The installed configuration will not be changed.')) return;
    try {
      await api('/api/source-extensions/v1/edit-session/delete', { method: 'POST', body: JSON.stringify({ id: state.installedSourceId }) });
      state.editSessionSavedAt = '';
      const discard = $('seDiscardEdit');
      if (discard) discard.hidden = true;
      closeBuilder();
      await loadInstalled();
      toast('Unsaved changes discarded. The installed source was not changed.');
    } catch (error) { toast(error.message, true); }
  }

  function closeBuilder() {
    $('seBuilderOverlay').classList.remove('se-open');
    $('seBuilderOverlay').setAttribute('aria-hidden', 'true');
  }

  async function newSource() {
    resetPreviewMapViews();
    await loadIcons();
    const icons = state.icons;
    const registrySource = state.registrySource;
    state = freshState();
    state.icons = icons;
    state.registrySource = registrySource;
    state.guided.keepLastGood = true;
    chooseDefaultIcon('neutral');
    initializeGuidedStyle();
    captureRecommendedState();
    $('seDraftStatus').className = 'se-pill se-warn';
    $('seDraftStatus').textContent = 'Draft';
    openBuilder();
  }

  async function importFile(file) {
    resetPreviewMapViews();
    try {
      if (!file) return;
      const raw = await file.arrayBuffer();
      let binary = '';
      const bytes = new Uint8Array(raw);
      for (let index = 0; index < bytes.length; index += 0x8000) binary += String.fromCharCode(...bytes.subarray(index, index + 0x8000));
      const data = await api('/api/source-extensions/v1/import', {
        method: 'POST',
        body: JSON.stringify({ filename: file.name, data_base64: btoa(binary) })
      });
      const icons = state.icons;
      const registrySource = state.registrySource;
      state = freshState();
      state.definition = data.definition;
      state.icons = icons;
      state.registrySource = registrySource;
      state.secrets = {};
      state.editing = true;
      state.importValidation = data.validation;
      state.guided.sourceUrl = sourceUrlForDefinition(state.definition);
      state.guided.updatePreset = ['60', '300', '3600', '21600', '86400'].includes(String(state.definition.retrieval.interval_seconds)) ? String(state.definition.retrieval.interval_seconds) : 'custom';
    setCustomIntervalParts(state.definition.retrieval.interval_seconds);
      state.guided.keepLastGood = state.definition.lifecycle.failure_behavior === 'pause-preserve-lkg';
      initializeGuidedStyle();
      captureRecommendedState();
      toast('Package imported disabled. Connect, analyze, and preview it before activation.');
      await loadInstalled();
      openBuilder();
    } catch (error) {
      toast(error.message, true);
    } finally {
      $('seImportInput').value = '';
    }
  }

  $('seNewButton').addEventListener('click', newSource);
  $('seImportButton').addEventListener('click', () => $('seImportInput').click());
  $('seImportInput').addEventListener('change', (event) => importFile(event.target.files[0]));
  $('seCloseBuilder').addEventListener('click', closeBuilder);
  $('seDiscardEdit').addEventListener('click', discardInstalledEdit);
  $('seBack').addEventListener('click', () => {
    try { syncVisible(); } catch (error) { toast(error.message, true); return; }
    if (state.step > 0) { state.step -= 1; render(); }
  });
  $('seNext').addEventListener('click', async () => {
    try {
      syncVisible();
      const completedStep = state.step;
      state.complete.add(completedStep);
      await saveDraftProgress(completedStep, true);
      if (state.step < steps.length - 1) { state.step += 1; render(); }
      else toast('Source setup reviewed.');
    } catch (error) { toast(error.message, true); }
  });
  $('seDefinitionPreview').addEventListener('click', () => {
    try { syncVisible(); } catch (error) { toast(error.message, true); return; }
    $('seDefinitionText').textContent = technicalDefinitionText();
    $('seDefinitionOverlay').classList.add('se-open');
    $('seDefinitionOverlay').setAttribute('aria-hidden', 'false');
  });
  $('seCloseDefinition').addEventListener('click', () => {
    $('seDefinitionOverlay').classList.remove('se-open');
    $('seDefinitionOverlay').setAttribute('aria-hidden', 'true');
  });
  $('seBuilderOverlay').addEventListener('click', (event) => {
    if (event.target === $('seBuilderOverlay')) closeBuilder();
  });

  loadIcons().then(loadInstalled);
})();
