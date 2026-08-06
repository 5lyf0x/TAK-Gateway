(function () {
  'use strict';
  var root = document.getElementById('priorityChainCard');
  if (!root) return;
  var setupToken = __TOKEN_JSON__;
  var statusTimer = null;

  function normalizeCallsignDisplay(value) {
    return String(value || '').trim().replace(/\s+/g, ' ').toLowerCase();
  }
  function canonicalCallsign(value) {
    return normalizeCallsignDisplay(value).toUpperCase();
  }
  function escapeQuery(value) {
    return encodeURIComponent(String(value || ''));
  }
  function fetchJson(path) {
    var sep = path.indexOf('?') >= 0 ? '&' : '?';
    return fetch(path + sep + 'token=' + escapeQuery(setupToken), {cache:'no-store'}).then(function (response) {
      if (!response.ok) throw new Error('Request failed: ' + response.status);
      return response.json();
    });
  }
  function setDot(dot, state) {
    if (!dot) return;
    dot.className = 'priority-dot ' + (state || 'offline');
  }
  function activeLabel(status) {
    var key = String(status.active_key || 'none');
    if (key === 'fallback') return 'Fallback';
    if (key === 'none') return 'No center available';
    return key;
  }

  var callsignList = root.querySelector('.priority-callsign-list');
  var draggedCallsignRow = null;
  function renumberCallsignRows() {
    if (!callsignList) return;
    callsignList.querySelectorAll('.priority-callsign-row').forEach(function (row, index) {
      var number = row.querySelector('.priority-callsign-number');
      var input = row.querySelector('input[type=text]');
      var handle = row.querySelector('.priority-drag-handle');
      if (number) number.textContent = String(index + 1) + '.';
      if (input) input.name = 'PRIORITY_CALLSIGN_' + String(index + 1);
      if (handle) handle.setAttribute('aria-label', 'Drag priority callsign ' + String(index + 1));
    });
  }
  root.querySelectorAll('.priority-callsign-row input[type=text]').forEach(function (input) {
    input.value = normalizeCallsignDisplay(input.value);
    input.addEventListener('input', function () {
      var start = input.selectionStart;
      var end = input.selectionEnd;
      var lower = String(input.value || '').toLowerCase();
      if (lower !== input.value) {
        input.value = lower;
        try { input.setSelectionRange(start, end); } catch (ignore) {}
      }
    });
    input.addEventListener('blur', function () {
      input.value = normalizeCallsignDisplay(input.value);
    });
  });
  if (callsignList) {
    callsignList.addEventListener('dragstart', function (event) {
      var handle = event.target.closest ? event.target.closest('.priority-drag-handle') : null;
      if (!handle) {
        event.preventDefault();
        return;
      }
      draggedCallsignRow = handle.closest('.priority-callsign-row');
      if (!draggedCallsignRow) return;
      draggedCallsignRow.classList.add('dragging');
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', draggedCallsignRow.querySelector('input[type=text]').value || 'priority-callsign');
      }
    });
    callsignList.addEventListener('dragover', function (event) {
      if (!draggedCallsignRow) return;
      event.preventDefault();
      var target = event.target.closest ? event.target.closest('.priority-callsign-row') : null;
      if (!target || target === draggedCallsignRow) return;
      var rect = target.getBoundingClientRect();
      var before = event.clientY < rect.top + rect.height / 2;
      callsignList.insertBefore(draggedCallsignRow, before ? target : target.nextSibling);
      renumberCallsignRows();
    });
    callsignList.addEventListener('drop', function (event) {
      if (!draggedCallsignRow) return;
      event.preventDefault();
      renumberCallsignRows();
    });
    callsignList.addEventListener('dragend', function () {
      if (draggedCallsignRow) draggedCallsignRow.classList.remove('dragging');
      draggedCallsignRow = null;
      renumberCallsignRows();
    });
  }

  var latestResolvedPoint = null;
  function refreshStatus() {
    fetchJson('/priority-chain-status-json').then(function (status) {
      var rows = Array.isArray(status.callsigns) ? status.callsigns : [];
      var byCallsign = {};
      rows.forEach(function (row) { byCallsign[canonicalCallsign(row.callsign)] = row; });
      root.querySelectorAll('.priority-callsign-row').forEach(function (rowEl) {
        var input = rowEl.querySelector('input[type=text]');
        var statusEl = rowEl.querySelector('.priority-live-status');
        var dot = statusEl ? statusEl.querySelector('.priority-dot') : null;
        var textEl = statusEl ? statusEl.querySelector('.priority-live-text') : null;
        var key = canonicalCallsign(input ? input.value : '');
        var row = key ? byCallsign[key] : null;
        if (!key) {
          setDot(dot, 'offline');
          if (textEl) textEl.textContent = 'Not configured';
        } else if (!row) {
          setDot(dot, 'offline');
          if (textEl) textEl.textContent = 'Save to monitor';
        } else {
          setDot(dot, row.display_state || 'offline');
          if (textEl) textEl.textContent = row.display_text || 'Offline';
          if (statusEl) statusEl.title = row.reason || '';
        }
      });
      var activeText = document.getElementById('priorityActiveCenter');
      var activeDot = document.getElementById('priorityActiveDot');
      var resolvedText = document.getElementById('priorityResolvedCenter');
      var resolvedDot = document.getElementById('priorityResolvedDot');
      if (activeText) activeText.textContent = activeLabel(status);
      if (resolvedText) resolvedText.textContent = status.resolved_center || 'Not available';
      setDot(activeDot, status.active_state === 'live' ? 'live' : status.active_state === 'last-known' ? 'last-known' : status.active_state === 'fallback' ? 'last-known' : 'offline');
      setDot(resolvedDot, status.resolved_center ? (status.active_state === 'live' ? 'live' : 'last-known') : 'offline');
      latestResolvedPoint = tryParseLatLon(status.resolved_center);
      if (latestResolvedPoint) queueResolvedPrefetch(latestResolvedPoint);
      if (Array.isArray(status.history_dates)) updateHistoryDates(status.history_dates);
    }).catch(function () {}).finally(function () {
      statusTimer = window.setTimeout(refreshStatus, 2000);
    });
  }

  var historySelect = document.getElementById('priorityHistoryDate');
  var historyText = document.getElementById('priorityHistoryText');
  var historyDatesSignature = '';
  function updateHistoryDates(dates) {
    if (!historySelect) return;
    var clean = dates.filter(function (value) { return /^\d{4}-\d{2}-\d{2}$/.test(String(value)); });
    var signature = clean.join('|');
    if (signature === historyDatesSignature) return;
    var previous = historySelect.value;
    historySelect.innerHTML = '';
    if (!clean.length) {
      var empty = document.createElement('option');
      empty.value = '';
      empty.textContent = 'No history files';
      historySelect.appendChild(empty);
    } else {
      clean.forEach(function (date) {
        var option = document.createElement('option');
        option.value = date;
        option.textContent = date;
        historySelect.appendChild(option);
      });
      if (clean.indexOf(previous) >= 0) historySelect.value = previous;
    }
    historyDatesSignature = signature;
    loadHistory();
  }
  function loadHistory() {
    if (!historySelect || !historyText) return;
    var date = historySelect.value;
    if (!date) {
      historyText.textContent = 'No resolution history has been recorded yet.';
      return;
    }
    fetchJson('/priority-chain-history-json?date=' + escapeQuery(date)).then(function (data) {
      historyText.textContent = data.text || 'No events were recorded for this date.';
    }).catch(function (error) {
      historyText.textContent = 'History could not be loaded: ' + error.message;
    });
  }
  if (historySelect) historySelect.addEventListener('change', loadHistory);
  var downloadHistory = document.getElementById('priorityDownloadHistory');
  if (downloadHistory) downloadHistory.addEventListener('click', function () {
    var date = historySelect ? historySelect.value : '';
    if (!date) return;
    window.location.href = '/priority-chain-history-download?date=' + escapeQuery(date) + '&token=' + escapeQuery(setupToken);
  });

  function fallbackCopy(text, button) {
    var original = button.textContent;
    function done() {
      button.textContent = 'Copied';
      window.setTimeout(function () { button.textContent = original; }, 1200);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(function () { legacyCopy(text); done(); });
    } else {
      legacyCopy(text); done();
    }
  }
  function legacyCopy(text) {
    var area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    try { document.execCommand('copy'); } catch (ignore) {}
    area.remove();
  }
  var fallbackInput = document.getElementById('priorityFallback');
  var copyFallback = document.getElementById('priorityCopyFallback');
  if (copyFallback) copyFallback.addEventListener('click', function () { fallbackCopy(fallbackInput ? fallbackInput.value.trim() : '', copyFallback); });
  var resolvedText = document.getElementById('priorityResolvedCenter');
  var copyResolved = document.getElementById('priorityCopyResolved');
  if (copyResolved) copyResolved.addEventListener('click', function () { fallbackCopy(resolvedText ? resolvedText.textContent.trim() : '', copyResolved); });

  var overlay = document.getElementById('priorityMapOverlay');
  var viewport = document.getElementById('priorityMapViewport');
  var tiles = document.getElementById('priorityMapTiles');
  var marker = document.getElementById('priorityMapMarker');
  var mapCoordinates = document.getElementById('priorityMapCoordinates');
  var mapTitle = document.getElementById('priorityMapTitle');
  var mapSubtitle = document.getElementById('priorityMapSubtitle');
  var mapInstruction = document.getElementById('priorityMapInstruction');
  var confirmMap = document.getElementById('priorityConfirmMap');
  var cancelMap = document.getElementById('priorityCancelMap');
  var closeMapButton = document.getElementById('priorityCloseMap');
  var DEFAULT_MAP_ZOOM = 8;
  var TILE_SIZE = 256;
  var TILE_OVERSCAN_PX = 64;
  var TILE_CACHE_LIMIT_BYTES = 20 * 1024 * 1024;
  var PREFETCH_CONCURRENCY = 2;
  var mapMode = 'view';
  var mapCenter = {lat:34.625781, lon:-116.823463};
  var selected = {lat:34.625781, lon:-116.823463};
  var zoom = DEFAULT_MAP_ZOOM;
  var drag = null;
  var renderFrame = null;
  var cleanupTimer = null;
  var latestDesiredNodeKeys = new Set();
  var tileNodes = new Map();
  var tileCache = new Map();
  var tileCacheBytes = 0;
  var mapViews = {select:null, view:null};
  var webGuiLoaded = false;
  var prefetchQueue = [];
  var prefetchQueued = new Set();
  var prefetchActive = 0;
  var lastFallbackPrefetchSignature = '';
  var lastResolvedPrefetchSignature = '';
  var resolvedPrefetchTimer = null;

  function clampLat(lat) { return Math.max(-85.05112878, Math.min(85.05112878, lat)); }
  function worldSize(z) { return TILE_SIZE * Math.pow(2, z); }
  function project(lat, lon, z) {
    var size = worldSize(z);
    var x = (lon + 180) / 360 * size;
    var sin = Math.sin(clampLat(lat) * Math.PI / 180);
    var y = (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * size;
    return {x:x, y:y};
  }
  function unproject(x, y, z) {
    var size = worldSize(z);
    var lon = x / size * 360 - 180;
    var n = Math.PI - 2 * Math.PI * y / size;
    var lat = 180 / Math.PI * Math.atan(Math.sinh(n));
    return {lat:clampLat(lat), lon:((lon + 540) % 360) - 180};
  }
  function tryParseLatLon(text) {
    var parts = String(text || '').split(',').map(function (value) { return parseFloat(value.trim()); });
    if (parts.length === 2 && isFinite(parts[0]) && isFinite(parts[1]) && parts[0] >= -90 && parts[0] <= 90 && parts[1] >= -180 && parts[1] <= 180) {
      return {lat:parts[0], lon:parts[1]};
    }
    return null;
  }
  function parseLatLon(text) {
    return tryParseLatLon(text) || {lat:34.625781, lon:-116.823463};
  }
  function formatLatLon(point) { return point.lat.toFixed(6) + ', ' + point.lon.toFixed(6); }
  function tileUrl(z, x, y) {
    return '/tiles/smoke-esri-street/' + z + '/' + x + '/' + y + '.png';
  }
  function expectedViewportSize() {
    return {
      width: Math.max(300, Math.min(1050, window.innerWidth - 76)),
      height: Math.max(340, Math.min(Math.round(window.innerHeight * 0.62), 590))
    };
  }
  function tileGrid(center, gridZoom, width, height) {
    var centerPx = project(center.lat, center.lon, gridZoom);
    var left = centerPx.x - width / 2;
    var top = centerPx.y - height / 2;
    var startX = Math.floor((left - TILE_OVERSCAN_PX) / TILE_SIZE);
    var endX = Math.floor((left + width + TILE_OVERSCAN_PX) / TILE_SIZE);
    var startY = Math.floor((top - TILE_OVERSCAN_PX) / TILE_SIZE);
    var endY = Math.floor((top + height + TILE_OVERSCAN_PX) / TILE_SIZE);
    var maxTile = Math.pow(2, gridZoom);
    var grid = [];
    for (var ty = startY; ty <= endY; ty++) {
      if (ty < 0 || ty >= maxTile) continue;
      for (var tx = startX; tx <= endX; tx++) {
        var wrappedX = ((tx % maxTile) + maxTile) % maxTile;
        grid.push({
          nodeKey:gridZoom + ':' + tx + ':' + ty,
          cacheKey:gridZoom + ':' + wrappedX + ':' + ty,
          z:gridZoom,
          tx:tx,
          ty:ty,
          wrappedX:wrappedX,
          left:tx * TILE_SIZE - left,
          top:ty * TILE_SIZE - top,
          url:tileUrl(gridZoom, wrappedX, ty)
        });
      }
    }
    return grid;
  }
  function touchTileCache(cacheKey, entry) {
    tileCache.delete(cacheKey);
    tileCache.set(cacheKey, entry);
  }
  function protectedCacheKeys() {
    var keys = new Set();
    tileNodes.forEach(function (node) {
      if (node && node.dataset && node.dataset.cacheKey) keys.add(node.dataset.cacheKey);
    });
    return keys;
  }
  function pruneTileCache() {
    if (tileCacheBytes <= TILE_CACHE_LIMIT_BYTES) return;
    var protectedKeys = protectedCacheKeys();
    var entries = Array.from(tileCache.entries());
    for (var index = 0; index < entries.length && tileCacheBytes > TILE_CACHE_LIMIT_BYTES; index++) {
      var cacheKey = entries[index][0];
      var entry = entries[index][1];
      if (!entry || entry.promise || protectedKeys.has(cacheKey)) continue;
      tileCache.delete(cacheKey);
      tileCacheBytes = Math.max(0, tileCacheBytes - Number(entry.size || 0));
      if (entry.objectUrl) URL.revokeObjectURL(entry.objectUrl);
    }
  }
  function fetchTile(cacheKey, url) {
    var entry = tileCache.get(cacheKey);
    if (entry && entry.objectUrl) {
      touchTileCache(cacheKey, entry);
      return Promise.resolve(entry.objectUrl);
    }
    if (entry && entry.promise) return entry.promise;
    entry = entry || {objectUrl:'', size:0, promise:null};
    entry.promise = fetch(url, {cache:'force-cache', credentials:'same-origin'}).then(function (response) {
      if (!response.ok) throw new Error('Tile request failed: ' + response.status);
      return response.blob();
    }).then(function (blob) {
      entry.objectUrl = URL.createObjectURL(blob);
      entry.size = Number(blob.size || 0);
      tileCacheBytes += entry.size;
      entry.promise = null;
      touchTileCache(cacheKey, entry);
      pruneTileCache();
      return entry.objectUrl;
    }).catch(function (error) {
      entry.promise = null;
      if (!entry.objectUrl) tileCache.delete(cacheKey);
      throw error;
    });
    tileCache.set(cacheKey, entry);
    return entry.promise;
  }
  function attachTileImage(image, spec) {
    image.dataset.cacheKey = spec.cacheKey;
    image.classList.remove('loaded');
    fetchTile(spec.cacheKey, spec.url).then(function (objectUrl) {
      if (!image.isConnected || image.dataset.cacheKey !== spec.cacheKey) return;
      image.onload = function () { image.classList.add('loaded'); };
      image.src = objectUrl;
      if (image.complete) image.classList.add('loaded');
    }).catch(function () {
      if (!image.isConnected || image.dataset.cacheKey !== spec.cacheKey) return;
      image.onload = function () { image.classList.add('loaded'); };
      image.src = spec.url;
    });
  }
  function removeObsoleteTiles() {
    tileNodes.forEach(function (image, nodeKey) {
      if (latestDesiredNodeKeys.has(nodeKey)) return;
      image.remove();
      tileNodes.delete(nodeKey);
    });
    pruneTileCache();
  }
  function renderMapNow() {
    renderFrame = null;
    if (!viewport || !tiles || !marker || !mapCoordinates) return;
    var rect = viewport.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    var centerPx = project(mapCenter.lat, mapCenter.lon, zoom);
    var left = centerPx.x - rect.width / 2;
    var top = centerPx.y - rect.height / 2;
    tileNodes.forEach(function (image) {
      if (Number(image.dataset.zoom) !== zoom) return;
      image.style.left = (Number(image.dataset.tx) * TILE_SIZE - left) + 'px';
      image.style.top = (Number(image.dataset.ty) * TILE_SIZE - top) + 'px';
    });
    var grid = tileGrid(mapCenter, zoom, rect.width, rect.height);
    var desired = new Set();
    grid.forEach(function (spec) {
      desired.add(spec.nodeKey);
      var image = tileNodes.get(spec.nodeKey);
      if (!image) {
        image = document.createElement('img');
        image.className = 'priority-map-tile';
        image.alt = '';
        image.draggable = false;
        image.decoding = 'async';
        image.dataset.zoom = String(spec.z);
        image.dataset.tx = String(spec.tx);
        image.dataset.ty = String(spec.ty);
        image.style.left = spec.left + 'px';
        image.style.top = spec.top + 'px';
        tileNodes.set(spec.nodeKey, image);
        tiles.appendChild(image);
        attachTileImage(image, spec);
      } else {
        image.style.left = spec.left + 'px';
        image.style.top = spec.top + 'px';
      }
    });
    latestDesiredNodeKeys = desired;
    if (cleanupTimer) window.clearTimeout(cleanupTimer);
    cleanupTimer = window.setTimeout(removeObsoleteTiles, 220);
    var selectedPx = project(selected.lat, selected.lon, zoom);
    marker.style.left = (selectedPx.x - left) + 'px';
    marker.style.top = (selectedPx.y - top) + 'px';
    mapCoordinates.textContent = formatLatLon(selected);
  }
  function scheduleRender() {
    if (renderFrame !== null) return;
    renderFrame = window.requestAnimationFrame(renderMapNow);
  }
  function saveCurrentMapView() {
    mapViews[mapMode] = {center:{lat:mapCenter.lat, lon:mapCenter.lon}, zoom:zoom};
  }
  function openMap(mode, point) {
    mapMode = mode;
    selected = {lat:point.lat, lon:point.lon};
    var saved = mapViews[mode];
    if (saved) {
      mapCenter = {lat:saved.center.lat, lon:saved.center.lon};
      zoom = saved.zoom;
    } else {
      mapCenter = {lat:point.lat, lon:point.lon};
      zoom = DEFAULT_MAP_ZOOM;
    }
    overlay.classList.add('open');
    overlay.setAttribute('aria-hidden', 'false');
    viewport.classList.toggle('selecting', mode === 'select');
    if (mode === 'select') {
      mapTitle.textContent = 'Choose Fallback Location';
      mapSubtitle.textContent = 'Click the map, review the coordinates, then confirm.';
      mapInstruction.textContent = 'Selected coordinates';
      confirmMap.classList.remove('priority-hidden');
      cancelMap.textContent = 'Cancel';
    } else {
      mapTitle.textContent = 'Resolved Center Location';
      mapSubtitle.textContent = 'View-only location for the current resolved center.';
      mapInstruction.textContent = 'Resolved coordinates';
      confirmMap.classList.add('priority-hidden');
      cancelMap.textContent = 'Close';
    }
    scheduleRender();
  }
  function closeMap() {
    saveCurrentMapView();
    overlay.classList.remove('open');
    overlay.setAttribute('aria-hidden', 'true');
  }
  var chooseFallbackMap = document.getElementById('priorityChooseFallbackMap');
  if (chooseFallbackMap) chooseFallbackMap.addEventListener('click', function () { openMap('select', parseLatLon(fallbackInput ? fallbackInput.value : '')); });
  var viewResolvedMap = document.getElementById('priorityViewResolvedMap');
  if (viewResolvedMap) viewResolvedMap.addEventListener('click', function () {
    var point = tryParseLatLon(resolvedText ? resolvedText.textContent : '');
    if (point) openMap('view', point);
  });
  if (closeMapButton) closeMapButton.addEventListener('click', closeMap);
  if (cancelMap) cancelMap.addEventListener('click', closeMap);
  if (confirmMap) confirmMap.addEventListener('click', function () {
    if (fallbackInput) fallbackInput.value = formatLatLon(selected);
    queueFallbackPrefetch(selected);
    closeMap();
  });
  if (overlay) overlay.addEventListener('click', function (event) { if (event.target === overlay) closeMap(); });
  if (viewport) {
    viewport.addEventListener('pointerdown', function (event) {
      drag = {x:event.clientX, y:event.clientY, startX:event.clientX, startY:event.clientY, center:project(mapCenter.lat,mapCenter.lon,zoom)};
      viewport.setPointerCapture(event.pointerId);
      viewport.classList.add('dragging');
    });
    viewport.addEventListener('pointermove', function (event) {
      if (!drag) return;
      var dx = event.clientX - drag.x;
      var dy = event.clientY - drag.y;
      mapCenter = unproject(drag.center.x - dx, drag.center.y - dy, zoom);
      scheduleRender();
    });
    viewport.addEventListener('pointerup', function (event) {
      if (!drag) return;
      var moved = Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY);
      if (moved < 6 && mapMode === 'select') {
        var rect = viewport.getBoundingClientRect();
        var centerPx = project(mapCenter.lat,mapCenter.lon,zoom);
        selected = unproject(centerPx.x + event.clientX - rect.left - rect.width / 2, centerPx.y + event.clientY - rect.top - rect.height / 2, zoom);
      }
      drag = null;
      viewport.classList.remove('dragging');
      scheduleRender();
    });
    viewport.addEventListener('pointercancel', function () { drag = null; viewport.classList.remove('dragging'); });
    viewport.addEventListener('wheel', function (event) {
      event.preventDefault();
      zoom = Math.max(2, Math.min(18, zoom + (event.deltaY < 0 ? 1 : -1)));
      scheduleRender();
    }, {passive:false});
  }
  var zoomIn = document.getElementById('priorityMapZoomIn');
  var zoomOut = document.getElementById('priorityMapZoomOut');
  if (zoomIn) zoomIn.addEventListener('click', function () { zoom = Math.min(18, zoom + 1); scheduleRender(); });
  if (zoomOut) zoomOut.addEventListener('click', function () { zoom = Math.max(2, zoom - 1); scheduleRender(); });
  window.addEventListener('resize', function () { if (overlay && overlay.classList.contains('open')) scheduleRender(); });

  function prefetchSignature(point) {
    var size = expectedViewportSize();
    return tileGrid(point, DEFAULT_MAP_ZOOM, size.width, size.height).map(function (spec) { return spec.cacheKey; }).join('|');
  }
  function enqueuePrefetch(point) {
    if (!webGuiLoaded || !point) return;
    var size = expectedViewportSize();
    tileGrid(point, DEFAULT_MAP_ZOOM, size.width, size.height).forEach(function (spec) {
      if (tileCache.has(spec.cacheKey) || prefetchQueued.has(spec.cacheKey)) return;
      prefetchQueued.add(spec.cacheKey);
      prefetchQueue.push(spec);
    });
    pumpPrefetchQueue();
  }
  function pumpPrefetchQueue() {
    while (prefetchActive < PREFETCH_CONCURRENCY && prefetchQueue.length) {
      var spec = prefetchQueue.shift();
      prefetchQueued.delete(spec.cacheKey);
      prefetchActive += 1;
      fetchTile(spec.cacheKey, spec.url).catch(function () {}).finally(function () {
        prefetchActive -= 1;
        pumpPrefetchQueue();
      });
    }
  }
  function queueFallbackPrefetch(point) {
    if (!webGuiLoaded || !point) return;
    var signature = prefetchSignature(point);
    if (signature === lastFallbackPrefetchSignature) return;
    lastFallbackPrefetchSignature = signature;
    enqueuePrefetch(point);
  }
  function queueResolvedPrefetch(point) {
    if (!webGuiLoaded || !point) return;
    if (resolvedPrefetchTimer) window.clearTimeout(resolvedPrefetchTimer);
    resolvedPrefetchTimer = window.setTimeout(function () {
      var signature = prefetchSignature(point);
      if (signature === lastResolvedPrefetchSignature) return;
      lastResolvedPrefetchSignature = signature;
      enqueuePrefetch(point);
    }, 750);
  }
  function startMapPrecache() {
    webGuiLoaded = true;
    queueFallbackPrefetch(tryParseLatLon(fallbackInput ? fallbackInput.value : ''));
    if (!latestResolvedPoint) latestResolvedPoint = tryParseLatLon(resolvedText ? resolvedText.textContent : '');
    if (latestResolvedPoint) queueResolvedPrefetch(latestResolvedPoint);
  }
  function scheduleMapPrecacheAfterLoad() {
    var start = function () {
      if (typeof window.requestIdleCallback === 'function') {
        window.requestIdleCallback(startMapPrecache, {timeout:2000});
      } else {
        window.setTimeout(startMapPrecache, 500);
      }
    };
    if (document.readyState === 'complete') window.setTimeout(start, 0);
    else window.addEventListener('load', start, {once:true});
  }

  refreshStatus();
  loadHistory();
  scheduleMapPrecacheAfterLoad();
  window.addEventListener('beforeunload', function () {
    if (statusTimer) window.clearTimeout(statusTimer);
    if (cleanupTimer) window.clearTimeout(cleanupTimer);
    if (resolvedPrefetchTimer) window.clearTimeout(resolvedPrefetchTimer);
    if (renderFrame !== null) window.cancelAnimationFrame(renderFrame);
    tileCache.forEach(function (entry) { if (entry && entry.objectUrl) URL.revokeObjectURL(entry.objectUrl); });
  });
})();
