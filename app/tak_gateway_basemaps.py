#!/usr/bin/env python3
"""TAK Gateway basemap XML and local radar-composite tile helpers."""
from __future__ import annotations

import datetime as dt
from contextlib import contextmanager
import hashlib
import io
import threading
import json
import math
import os
import re
import shutil
import socket
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from tak_gateway_runtime_common import atomic_write_json, read_json, send_to_direct_feed, xml_attr, xml_text

STATE_DIR = Path("/var/lib/tak-gateway")
BASEMAP_STATE_DIR = STATE_DIR / "basemaps"
CUSTOM_XML_DIR = BASEMAP_STATE_DIR / "custom-xml"
PACKAGE_DIR = BASEMAP_STATE_DIR / "packages"
CACHE_DIR = BASEMAP_STATE_DIR / "tile-cache"
STATUS_FILE = BASEMAP_STATE_DIR / "status.json"
CUSTOM_INDEX = BASEMAP_STATE_DIR / "custom-basemaps.json"
LAST_FILESHARE_COT_FILE = BASEMAP_STATE_DIR / "last-fileshare-cot.xml"
LAST_GEOCHAT_COT_FILE = BASEMAP_STATE_DIR / "last-geochat-cot.xml"

RADAR_OPACITY = 0.90
SATELLITE_OPACITY = 0.68
DYNAMIC_OVERLAY_TTL_SECONDS = 10 * 60
RADAR_CACHE_TTL_SECONDS = DYNAMIC_OVERLAY_TTL_SECONDS
IMERG_METADATA_TTL_SECONDS = DYNAMIC_OVERLAY_TTL_SECONDS
GOES_CACHE_TTL_SECONDS = DYNAMIC_OVERLAY_TTL_SECONDS
RAINVIEWER_MANIFEST_TTL_SECONDS = DYNAMIC_OVERLAY_TTL_SECONDS
RAINVIEWER_MAX_NATIVE_ZOOM = 7
RAINVIEWER_TILE_SIZE = 512
RAINVIEWER_COLOR_SCHEME = 2  # Universal Blue (personal-use API supported palette)
RAINVIEWER_OPTIONS = "1_1"  # smoothed radar with snow colors
ESRI_CACHE_TTL_SECONDS = 30 * 24 * 60 * 60
DYNAMIC_SOURCE_CACHE_RETENTION_SECONDS = 36 * 60 * 60
TILE_TIMEOUT_SECONDS = 8
ZOOM_MIN = 2
ZOOM_MAX = 22
SMOKE_DETAIL_ZOOM_MIN = 5
SMOKE_DETAIL_ZOOM_MAX = 14

def _memory_gib() -> float:
    try:
        for line in Path("/proc/meminfo").read_text(errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                return max(0.0, float(line.split()[1]) / 1024.0 / 1024.0)
    except Exception:
        pass
    return 4.0


_CPU_COUNT = max(1, int(os.cpu_count() or 1))
_MEMORY_GIB = _memory_gib()
_DEFAULT_DOWNLOAD_WORKERS = 16 if _MEMORY_GIB >= 4.0 else 12
_DEFAULT_RENDER_WORKERS = min(4, _CPU_COUNT, 2 if _MEMORY_GIB < 4.0 else 4)
UPSTREAM_DOWNLOAD_WORKERS = max(4, min(32, int(os.environ.get("TAKGW_TILE_DOWNLOAD_WORKERS", str(_DEFAULT_DOWNLOAD_WORKERS)) or _DEFAULT_DOWNLOAD_WORKERS)))
RENDER_WORKERS = max(0, min(8, int(os.environ.get("TAKGW_TILE_RENDER_WORKERS", str(_DEFAULT_RENDER_WORKERS)) or _DEFAULT_RENDER_WORKERS)))
PREFETCH_WORKERS = max(1, min(4, int(os.environ.get("TAKGW_TILE_PREFETCH_WORKERS", "2") or 2)))
PREFETCH_QUEUE_LIMIT = max(8, min(256, int(os.environ.get("TAKGW_TILE_PREFETCH_QUEUE", "64") or 64)))
_DOWNLOAD_EXECUTOR = ThreadPoolExecutor(max_workers=UPSTREAM_DOWNLOAD_WORKERS, thread_name_prefix="takgw-tile-download")
_PREFETCH_EXECUTOR = ThreadPoolExecutor(max_workers=PREFETCH_WORKERS, thread_name_prefix="takgw-tile-prefetch")
_PROCESS_POOL = None
_PROCESS_POOL_GUARD = threading.Lock()
try:
    import urllib3
    _HTTP_TIMEOUT = urllib3.Timeout(connect=4.0, read=float(TILE_TIMEOUT_SECONDS))
    _HTTP_POOL = urllib3.PoolManager(num_pools=UPSTREAM_DOWNLOAD_WORKERS, maxsize=UPSTREAM_DOWNLOAD_WORKERS, block=True, timeout=_HTTP_TIMEOUT, retries=False)
except Exception:
    _HTTP_POOL = None
    _HTTP_TIMEOUT = None

DEFAULT_BASEMAPS = {
    # Keep the original IDs/paths for NOAA so previously distributed XMLs
    # remain usable. The setup card now exposes this pair as one group.
    "tg-imagery-radar": {
        "id": "tg-imagery-radar",
        "name": "TG-ESRI-Img+NOAA",
        "kind": "imagery",
        "source": "noaa",
        "path": "/tiles/esri-imagery-radar/{z}/{x}/{y}.png",
        "group_hidden": True,
    },
    "tg-street-radar": {
        "id": "tg-street-radar",
        "name": "TG-ESRI-Strt+NOAA",
        "kind": "street",
        "source": "noaa",
        "path": "/tiles/esri-street-radar/{z}/{x}/{y}.png",
        "group_hidden": True,
    },
    "tg-imagery-rainviewer": {
        "id": "tg-imagery-rainviewer",
        "name": "TG-ESRI-Img+RainViewer",
        "kind": "imagery",
        "source": "rainviewer",
        "path": "/tiles/esri-imagery-rainviewer/{z}/{x}/{y}.png",
        "group_hidden": True,
    },
    "tg-street-rainviewer": {
        "id": "tg-street-rainviewer",
        "name": "TG-ESRI-Strt+RainViewer",
        "kind": "street",
        "source": "rainviewer",
        "path": "/tiles/esri-street-rainviewer/{z}/{x}/{y}.png",
        "group_hidden": True,
    },
    "tg-imagery-imerg": {
        "id": "tg-imagery-imerg",
        "name": "TG-ESRI-Img+IMERG",
        "kind": "imagery",
        "source": "imerg",
        "path": "/tiles/esri-imagery-imerg/{z}/{x}/{y}.png",
        "group_hidden": True,
    },
    "tg-street-imerg": {
        "id": "tg-street-imerg",
        "name": "TG-ESRI-Strt+IMERG",
        "kind": "street",
        "source": "imerg",
        "path": "/tiles/esri-street-imerg/{z}/{x}/{y}.png",
        "group_hidden": True,
    },
    "tg-imagery-goes18": {
        "id": "tg-imagery-goes18",
        "name": "TG-ESRI-Img+GOES18-Pacific",
        "kind": "imagery",
        "source": "goes18",
        "path": "/tiles/esri-imagery-goes18/{z}/{x}/{y}.png",
        "group_hidden": True,
    },
    "tg-street-goes18": {
        "id": "tg-street-goes18",
        "name": "TG-ESRI-Strt+GOES18-Pacific",
        "kind": "street",
        "source": "goes18",
        "path": "/tiles/esri-street-goes18/{z}/{x}/{y}.png",
        "group_hidden": True,
    },
    "tg-imagery-goes19": {
        "id": "tg-imagery-goes19",
        "name": "TG-ESRI-Img+GOES19-Atlantic",
        "kind": "imagery",
        "source": "goes19",
        "path": "/tiles/esri-imagery-goes19/{z}/{x}/{y}.png",
        "group_hidden": True,
    },
    "tg-street-goes19": {
        "id": "tg-street-goes19",
        "name": "TG-ESRI-Strt+GOES19-Atlantic",
        "kind": "street",
        "source": "goes19",
        "path": "/tiles/esri-street-goes19/{z}/{x}/{y}.png",
        "group_hidden": True,
    },
    "esri-clarity": {
        "id": "esri-clarity",
        "name": "ESRI: Clarity",
        "kind": "static-xml",
        "xml": '<?xml version="1.0" encoding="UTF-8"?>\n<customMapSource>\n    <name>ESRI: Clarity</name>\n    <minZoom>1</minZoom>\n    <maxZoom>20</maxZoom>\n    <tileType>jpg</tileType>\n    <tileUpdate>None</tileUpdate>\n    <url>https://clarity.maptiles.arcgis.com/arcgis/rest/services/World_Imagery/MapServer/tile/{$z}/{$y}/{$x}</url>\n    <backgroundColor>#000000</backgroundColor>\n</customMapSource>\n',
    },
    "esri-world-topo": {
        "id": "esri-world-topo",
        "name": "ESRI: World Topo",
        "kind": "static-xml",
        "xml": '<?xml version="1.0" encoding="UTF-8"?>\n<customMapSource>\n    <name>ESRI: World Topo</name>\n    <minZoom>1</minZoom>\n    <maxZoom>20</maxZoom>\n    <tileType>jpg</tileType>\n    <tileUpdate>None</tileUpdate>\n    <url>https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{$z}/{$y}/{$x}</url>\n    <backgroundColor>#000000</backgroundColor>\n</customMapSource>\n',
    },
    "google-satellite": {
        "id": "google-satellite",
        "name": "Google: Satellite",
        "kind": "static-xml",
        "xml": '<?xml version="1.0" encoding="UTF-8"?>\n<customMapSource>\n    <name>Google: Satellite</name>\n    <minZoom>0</minZoom>\n    <maxZoom>20</maxZoom>\n    <tileType>jpg</tileType>\n    <tileUpdate>None</tileUpdate>\n    <url>https://mt1.google.com/vt/lyrs=s&amp;x={$x}&amp;y={$y}&amp;z={$z}</url>\n    <backgroundColor>#000000</backgroundColor>\n</customMapSource>\n',
    },
    "google-roadmap-standard": {
        "id": "google-roadmap-standard",
        "name": "Google: Roadmap Standard",
        "kind": "static-xml",
        "xml": '<?xml version="1.0" encoding="UTF-8"?>\n<customMapSource>\n    <name>Google: Roadmap Standard</name>\n    <minZoom>0</minZoom>\n    <maxZoom>20</maxZoom>\n    <tileType>jpg</tileType>\n    <tileUpdate>None</tileUpdate>\n    <url>https://mt1.google.com/vt/lyrs=m&amp;x={$x}&amp;y={$y}&amp;z={$z}</url>\n    <backgroundColor>#000000</backgroundColor>\n</customMapSource>\n',
    },
    "google-terrain": {
        "id": "google-terrain",
        "name": "Google: Terrain",
        "kind": "static-xml",
        "xml": '<?xml version="1.0" encoding="UTF-8"?>\n<customMapSource>\n    <name>Google: Terrain</name>\n    <minZoom>0</minZoom>\n    <maxZoom>20</maxZoom>\n    <tileType>jpg</tileType>\n    <tileUpdate>None</tileUpdate>\n    <url>https://mt1.google.com/vt/lyrs=p&amp;x={$x}&amp;y={$y}&amp;z={$z}</url>\n    <backgroundColor>#000000</backgroundColor>\n</customMapSource>\n',
    },
}

BASEMAP_GROUPS = {
    "group-esri-noaa": {
        "id": "group-esri-noaa",
        "name": "ESRI + NOAA Radar",
        "helper": "Pushes two basemaps: Street and Imagery.",
        "children": ["tg-imagery-radar", "tg-street-radar"],
    },
    "group-esri-rainviewer": {
        "id": "group-esri-rainviewer",
        "name": "ESRI + RainViewer",
        "helper": "Pushes two basemaps: Street and Imagery.",
        "children": ["tg-imagery-rainviewer", "tg-street-rainviewer"],
    },
    "group-esri-imerg": {
        "id": "group-esri-imerg",
        "name": "ESRI + NASA IMERG",
        "helper": "Pushes two basemaps: Street and Imagery. Global satellite-estimated precipitation.",
        "children": ["tg-imagery-imerg", "tg-street-imerg"],
    },
    "group-esri-goes18": {
        "id": "group-esri-goes18",
        "name": "ESRI + GOES-18 Pacific",
        "helper": "Pushes two basemaps: Street and Imagery. GOES-West GeoColor satellite imagery.",
        "children": ["tg-imagery-goes18", "tg-street-goes18"],
    },
    "group-esri-goes19": {
        "id": "group-esri-goes19",
        "name": "ESRI + GOES-19 Atlantic",
        "helper": "Pushes two basemaps: Street and Imagery. GOES-East GeoColor satellite imagery.",
        "children": ["tg-imagery-goes19", "tg-street-goes19"],
    },
}

ESRI_TILE_URLS = {
    "imagery": "https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    "street": "https://services.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
}

NOAA_RADAR_EXPORT_URL = "https://mapservices.weather.noaa.gov/eventdriven/rest/services/radar/radar_base_reflectivity_time/ImageServer/exportImage"
RAINVIEWER_MANIFEST_URL = "https://api.rainviewer.com/public/weather-maps.json"
IMERG_ARCGIS_ITEM_ID = "e92c832b62f84b41a736ce93d354ea7c"
IMERG_ITEM_INFO_URL = f"https://gis.earthdata.nasa.gov/portal/sharing/rest/content/items/{IMERG_ARCGIS_ITEM_ID}?f=json"
GOES_LATEST_URLS = {
    "goes18": "https://cdn.star.nesdis.noaa.gov/GOES18/ABI/FD/GEOCOLOR/5424x5424.jpg",
    "goes19": "https://cdn.star.nesdis.noaa.gov/GOES19/ABI/FD/GEOCOLOR/5424x5424.jpg",
}
GOES_SUBSATELLITE_LONGITUDE = {"goes18": -137.0, "goes19": -75.2}
GOES_SCAN_HALF_ANGLE = 0.151844


def ensure_basemap_dirs() -> None:
    for path in (BASEMAP_STATE_DIR, CUSTOM_XML_DIR, PACKAGE_DIR, CACHE_DIR):
        path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(BASEMAP_STATE_DIR, 0o750)
    except Exception:
        pass


def safe_filename(name: str, suffix: str = ".xml") -> str:
    base = re.sub(r"[^A-Za-z0-9._+-]+", "-", str(name or "basemap")).strip(".-_") or "basemap"
    if not base.lower().endswith(suffix.lower()):
        base += suffix
    return base[:96]


def _gateway_reachable_host() -> str:
    """Choose a non-loopback address that an EUD can use to reach the gateway."""
    configured = os.environ.get("TAK_GATEWAY_PUBLIC_HOST", "").strip()
    if configured:
        return configured

    # A UDP connect selects the address of the active default route without
    # sending application data. This normally yields the gateway LAN/VPN IP.
    probe = None
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("192.0.2.1", 9))
        candidate = str(probe.getsockname()[0] or "").strip()
        if candidate and not candidate.startswith("127.") and candidate != "0.0.0.0":
            return candidate
    except Exception:
        pass
    finally:
        try:
            if probe is not None:
                probe.close()
        except Exception:
            pass

    try:
        hostname = socket.gethostname().strip()
        for item in socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM):
            candidate = str(item[4][0] or "").strip()
            if candidate and not candidate.startswith("127.") and candidate != "0.0.0.0":
                return candidate
        if hostname:
            return hostname
    except Exception:
        pass
    return "tak-gateway"


def public_base_url(host_header: str = "") -> str:
    """Return an ATAK-reachable HTTP base URL for public tile endpoints.

    Never embed a loopback or wildcard address from a local request in exported
    basemap XML. ATAK interprets those addresses as the EUD itself, not the TAK
    Gateway host. Valid LAN hostnames/IPs are preserved; missing ports use the
    public setup-web/tile port.
    """
    raw = (host_header or "").strip().rstrip("/")
    if raw and "://" not in raw:
        raw = "http://" + raw

    hostname = ""
    port: Optional[int] = None
    if raw:
        try:
            parsed = urllib.parse.urlsplit(raw)
            hostname = (parsed.hostname or "").strip().lower()
            port = parsed.port
        except (TypeError, ValueError):
            hostname = ""
            port = None

    unusable_hosts = {"", "localhost", "localhost.localdomain", "0.0.0.0", "::", "::1"}
    if hostname in unusable_hosts or hostname.startswith("127."):
        hostname = _gateway_reachable_host()
        port = 8090
    elif port is None:
        port = 8090

    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    return f"http://{hostname}:{port}"



def smoke_cache_token_for_xml() -> str:
    try:
        token_file = STATE_DIR / "smoke-airquality" / "cache-token.txt"
        token = token_file.read_text(errors="replace").strip()
        if token:
            return re.sub(r"[^A-Za-z0-9_.-]", "", token)[:64] or "v69"
    except Exception:
        pass
    return "v69"


def append_query_param(url: str, key: str, value: str) -> str:
    sep = "&" if "?" in url else "?"
    return url + sep + urllib.parse.urlencode({key: value})

def default_xml(basemap_id: str, base_url: str) -> str:
    bm = DEFAULT_BASEMAPS.get(basemap_id)
    if not bm:
        raise KeyError(basemap_id)
    if str(bm.get("kind") or "") == "static-xml":
        return str(bm.get("xml") or "")
    url = base_url.rstrip("/") + bm["path"].replace("{z}", "{$z}").replace("{x}", "{$x}").replace("{y}", "{$y}")
    if str(bm.get("kind") or "") == "smoke-esri-composite":
        url = append_query_param(url, "tgsmoke", smoke_cache_token_for_xml())
    return custom_map_source_xml(
        bm["name"],
        url,
        int(bm.get("min_zoom", ZOOM_MIN)),
        int(bm.get("max_zoom", ZOOM_MAX)),
        transparent_background=(str(bm.get("kind") or "") == "smoke-airquality"),
    )


def custom_map_source_xml(name: str, url: str, min_zoom: int = ZOOM_MIN, max_zoom: int = ZOOM_MAX, transparent_background: bool = False) -> str:
    bg = "#00000000" if transparent_background else "#000000"
    return f'''<?xml version="1.0" encoding="UTF-8"?>\n<customMapSource>\n  <name>{xml_text(name)}</name>\n  <minZoom>{int(min_zoom)}</minZoom>\n  <maxZoom>{int(max_zoom)}</maxZoom>\n  <tileType>png</tileType>\n  <url><![CDATA[{url}]]></url>\n  <tileUpdate>None</tileUpdate>\n  <backgroundColor>{bg}</backgroundColor>\n  <ignoreErrors>true</ignoreErrors>\n  <serverParts></serverParts>\n</customMapSource>\n'''

def load_custom_entries() -> List[Dict[str, Any]]:
    data = read_json(CUSTOM_INDEX, {"entries": []}) or {"entries": []}
    entries = data.get("entries") if isinstance(data, dict) else []
    if not isinstance(entries, list):
        return []
    clean: List[Dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        bid = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        filename = str(item.get("filename") or "").strip()
        if bid and name and filename:
            clean.append({"id": bid, "name": name, "filename": filename, "source": str(item.get("source") or "file"), "added_at": item.get("added_at", "")})
    return clean


def save_custom_entries(entries: List[Dict[str, Any]]) -> None:
    ensure_basemap_dirs()
    atomic_write_json(CUSTOM_INDEX, {"entries": entries, "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})


def record_basemap_status(state: str, message: str = "", **extra: Any) -> Dict[str, Any]:
    """Record a TAK Basemaps card-scoped status message."""
    ensure_basemap_dirs()
    status: Dict[str, Any] = {
        "state": state,
        "message": message,
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    status.update(extra)
    atomic_write_json(STATUS_FILE, status)
    return status


def add_custom_xml(name: str, xml_text_content: str, source: str = "file") -> Dict[str, Any]:
    ensure_basemap_dirs()
    name = (name or "Custom Basemap").strip()[:80] or "Custom Basemap"
    content = (xml_text_content or "").strip()
    if not content.startswith("<") or "MapSource" not in content:
        raise ValueError("XML content does not look like a MOBAC/ATAK map source XML file.")
    bid = "custom-" + uuid.uuid4().hex[:12]
    filename = safe_filename(name)
    path = CUSTOM_XML_DIR / filename
    # Avoid filename collisions while preserving user-friendly names.
    if path.exists():
        filename = safe_filename(f"{name}-{bid[-6:]}")
        path = CUSTOM_XML_DIR / filename
    path.write_text(content + ("\n" if not content.endswith("\n") else ""))
    try:
        os.chmod(path, 0o640)
    except Exception:
        pass
    entries = load_custom_entries()
    entry = {"id": bid, "name": name, "filename": filename, "source": source, "added_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    entries.append(entry)
    save_custom_entries(entries)
    return entry


def add_custom_xml_url(name: str, url: str) -> Dict[str, Any]:
    url = (url or "").strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("XML URL must start with http:// or https://")
    req = urllib.request.Request(url, headers={"User-Agent": "TAK-Gateway-Basemaps/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read(1_500_000)
    text = raw.decode("utf-8", errors="replace")
    return add_custom_xml(name, text, source=url)


def delete_custom_entry(entry_id: str) -> bool:
    ensure_basemap_dirs()
    entries = load_custom_entries()
    kept: List[Dict[str, Any]] = []
    removed = None
    for entry in entries:
        if entry.get("id") == entry_id:
            removed = entry
        else:
            kept.append(entry)
    if removed:
        try:
            (CUSTOM_XML_DIR / str(removed.get("filename", ""))).unlink(missing_ok=True)
        except Exception:
            pass
        save_custom_entries(kept)
        return True
    return False


def all_basemap_rows() -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for group in BASEMAP_GROUPS.values():
        rows.append({
            "id": group["id"],
            "name": group["name"],
            "helper": group.get("helper", ""),
            "builtin": True,
            "group": True,
        })
    for bm in DEFAULT_BASEMAPS.values():
        if bm.get("group_hidden"):
            continue
        rows.append({"id": bm["id"], "name": bm["name"], "helper": "", "builtin": True, "group": False})
    for entry in load_custom_entries():
        rows.append({"id": entry["id"], "name": entry["name"], "helper": "User-added XML basemap.", "builtin": False, "group": False, "filename": entry.get("filename", "")})
    return rows


def expand_basemap_ids(selected_ids: List[str]) -> List[str]:
    expanded: List[str] = []
    seen = set()
    for item in selected_ids:
        children = BASEMAP_GROUPS.get(item, {}).get("children") or [item]
        for child in children:
            child = str(child or "").strip()
            if child and child not in seen:
                seen.add(child)
                expanded.append(child)
    return expanded


def xml_for_id(basemap_id: str, base_url: str) -> Tuple[str, str]:
    if basemap_id in DEFAULT_BASEMAPS:
        return DEFAULT_BASEMAPS[basemap_id]["name"], default_xml(basemap_id, base_url)
    for entry in load_custom_entries():
        if entry.get("id") == basemap_id:
            path = CUSTOM_XML_DIR / entry["filename"]
            return entry["name"], path.read_text(errors="replace")
    raise KeyError(basemap_id)


def tile_bbox_mercator(z: int, x: int, y: int) -> Tuple[float, float, float, float]:
    n = 2 ** z
    lon_w = x / n * 360.0 - 180.0
    lon_e = (x + 1) / n * 360.0 - 180.0
    lat_n_rad = math.atan(math.sinh(math.pi * (1 - 2 * y / n)))
    lat_s_rad = math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n)))
    lat_n = math.degrees(lat_n_rad)
    lat_s = math.degrees(lat_s_rad)
    origin_shift = 20037508.342789244
    xmin = lon_w * origin_shift / 180.0
    xmax = lon_e * origin_shift / 180.0

    def lat_to_y(lat: float) -> float:
        return math.log(math.tan((90.0 + lat) * math.pi / 360.0)) / (math.pi / 180.0) * origin_shift / 180.0

    return xmin, lat_to_y(lat_s), xmax, lat_to_y(lat_n)


def cache_path(category: str, key: str, suffix: str = ".png") -> Path:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    safe_suffix = suffix if suffix.startswith(".") else "." + suffix
    return CACHE_DIR / category / digest[:2] / f"{digest}{safe_suffix}"


def read_cache(path: Path, ttl: int) -> Optional[bytes]:
    try:
        if path.exists() and time.time() - path.stat().st_mtime <= ttl:
            return path.read_bytes()
    except Exception:
        return None
    return None


def read_cache_any(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes() if path.exists() else None
    except Exception:
        return None


def write_cache(path: Path, data: bytes) -> None:
    """Atomically publish a disposable cache object without per-tile fsync.

    Closing the temporary file flushes Python buffers before the atomic replace.
    A cache miss can always be regenerated, so forcing every tile to stable
    storage would add avoidable latency to cold map loads without protecting
    authoritative Gateway state.
    """
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        with tmp.open("wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        except Exception:
            pass


_URL_LOCKS: Dict[str, threading.Lock] = {}
_TILE_LOCKS: Dict[str, threading.Lock] = {}
_LOCK_USERS: Dict[Tuple[int, str], int] = {}
_LOCKS_GUARD = threading.RLock()
_URL_REFRESHING: set = set()
_PREFETCH_PENDING: set = set()
_PRUNE_MARKS: set = set()
_DYNAMIC_CACHE_PRUNE_GUARD = threading.Lock()
_DYNAMIC_CACHE_PRUNE_LAST = 0.0
_TILE_LOCAL = threading.local()


@contextmanager
def _keyed_lock(table: Dict[str, threading.Lock], key: str):
    """Single-flight lock whose registry entry disappears after the last waiter.

    A permanent lock per URL/tile would grow without bound while users pan the
    map. Reference counting keeps deduplication race-safe while ensuring the
    registry returns to zero after active and waiting callers finish.
    """
    registry_key = (id(table), key)
    with _LOCKS_GUARD:
        lock = table.get(key)
        if lock is None:
            lock = threading.Lock()
            table[key] = lock
        _LOCK_USERS[registry_key] = _LOCK_USERS.get(registry_key, 0) + 1
    lock.acquire()
    try:
        yield
    finally:
        lock.release()
        with _LOCKS_GUARD:
            remaining = _LOCK_USERS.get(registry_key, 1) - 1
            if remaining <= 0:
                _LOCK_USERS.pop(registry_key, None)
                if table.get(key) is lock:
                    table.pop(key, None)
            else:
                _LOCK_USERS[registry_key] = remaining


def _set_tile_meta(**values: Any) -> None:
    current = dict(getattr(_TILE_LOCAL, "meta", {}) or {})
    current.update(values)
    _TILE_LOCAL.meta = current


def consume_tile_meta() -> Dict[str, Any]:
    current = dict(getattr(_TILE_LOCAL, "meta", {}) or {})
    _TILE_LOCAL.meta = {}
    return current


def _http_get_bytes(url: str, max_bytes: int) -> Tuple[bytes, int]:
    started = time.perf_counter()
    if _HTTP_POOL is not None:
        response = _HTTP_POOL.request(
            "GET",
            url,
            headers={"User-Agent": "TAK-Gateway-Basemap-Tiles/1.1-i192", "Accept": "image/*,application/json,*/*;q=0.5"},
            preload_content=False,
            timeout=_HTTP_TIMEOUT,
            retries=False,
        )
        try:
            if int(response.status or 0) >= 400:
                raise RuntimeError(f"upstream HTTP {response.status}")
            data = response.read(max(1, int(max_bytes)) + 1)
        finally:
            response.release_conn()
    else:
        req = urllib.request.Request(url, headers={"User-Agent": "TAK-Gateway-Basemap-Tiles/1.1-i192"})
        with urllib.request.urlopen(req, timeout=TILE_TIMEOUT_SECONDS) as resp:
            data = resp.read(max(1, int(max_bytes)) + 1)
    if len(data) > max_bytes:
        raise ValueError("upstream response exceeded the configured tile limit")
    return data, int((time.perf_counter() - started) * 1000)


def _prune_dynamic_source_cache() -> None:
    cutoff = time.time() - DYNAMIC_SOURCE_CACHE_RETENTION_SECONDS
    root = CACHE_DIR / "url-dynamic"
    try:
        for path in root.rglob("*.bin") if root.exists() else ():
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except Exception:
                pass
        # Remove empty hash-prefix directories left by pruning.
        for directory in sorted((item for item in root.iterdir() if item.is_dir()), reverse=True) if root.exists() else ():
            try:
                directory.rmdir()
            except OSError:
                pass
    except Exception:
        pass


def _maybe_schedule_dynamic_cache_prune() -> None:
    global _DYNAMIC_CACHE_PRUNE_LAST
    now = time.monotonic()
    with _DYNAMIC_CACHE_PRUNE_GUARD:
        if now - _DYNAMIC_CACHE_PRUNE_LAST < 3600:
            return
        _DYNAMIC_CACHE_PRUNE_LAST = now
    _PREFETCH_EXECUTOR.submit(_prune_dynamic_source_cache)


def _refresh_url_cache(url: str, path: Path, max_bytes: int, refresh_key: str, cache_category: str) -> None:
    try:
        data, _elapsed = _http_get_bytes(url, max_bytes)
        if data:
            write_cache(path, data)
            if cache_category == "url-dynamic":
                _maybe_schedule_dynamic_cache_prune()
    except Exception:
        pass
    finally:
        with _LOCKS_GUARD:
            _URL_REFRESHING.discard(refresh_key)


def fetch_url_bytes(
    url: str,
    ttl: int,
    max_bytes: int = 3_000_000,
    stale_while_revalidate: bool = True,
    *,
    cache_variant: str = "",
    cache_category: str = "url",
) -> bytes:
    """Fetch through a pooled, generation-aware single-flight cache.

    Dynamic source URLs often remain constant while their bytes change. A
    generation variant prevents a tile rendered immediately after a 10-minute
    boundary from accidentally reusing the previous source frame.
    """
    identity = str(url) + ("\n" + str(cache_variant) if cache_variant else "")
    path = cache_path(cache_category, identity, ".bin")
    cached = read_cache(path, ttl)
    if cached is not None:
        _set_tile_meta(upstream_cache="HIT")
        return cached
    stale = read_cache_any(path)
    if stale is not None and stale_while_revalidate:
        with _LOCKS_GUARD:
            if identity not in _URL_REFRESHING:
                _URL_REFRESHING.add(identity)
                _DOWNLOAD_EXECUTOR.submit(_refresh_url_cache, url, path, max_bytes, identity, cache_category)
        _set_tile_meta(upstream_cache="STALE")
        return stale
    with _keyed_lock(_URL_LOCKS, identity):
        cached = read_cache(path, ttl)
        if cached is not None:
            _set_tile_meta(upstream_cache="HIT-AFTER-WAIT")
            return cached
        data, elapsed = _http_get_bytes(url, max_bytes)
        if data:
            write_cache(path, data)
            if cache_category == "url-dynamic":
                _maybe_schedule_dynamic_cache_prune()
        _set_tile_meta(upstream_cache="MISS", upstream_ms=elapsed)
        return data


def blank_png() -> bytes:
    try:
        from PIL import Image
        image = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        output = io.BytesIO()
        image.save(output, format="PNG", optimize=False)
        return output.getvalue()
    except Exception:
        return b""


def latest_rainviewer_frame() -> Tuple[str, str]:
    raw = fetch_url_bytes(RAINVIEWER_MANIFEST_URL, RAINVIEWER_MANIFEST_TTL_SECONDS, 1_000_000)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    host = str(data.get("host") or "").strip().rstrip("/")
    radar = data.get("radar") if isinstance(data, dict) else None
    past = radar.get("past") if isinstance(radar, dict) else None
    frames = [item for item in (past or []) if isinstance(item, dict) and str(item.get("path") or "").strip()]
    if not host or not frames:
        raise ValueError("RainViewer manifest did not contain an available past-radar frame.")
    latest = max(frames, key=lambda item: int(item.get("time") or 0))
    return host, str(latest.get("path") or "").strip()


def rainviewer_radar_image(z: int, x: int, y: int):
    """Render one cached 256px RainViewer overlay tile.

    RainViewer remains native at z7/512px. The expensive crop/resize is done
    only once per overlay generation and then served from the final overlay
    cache. TAK Map never asks Gateway to composite it with the base layer.
    """
    from PIL import Image

    native_z = min(int(z), RAINVIEWER_MAX_NATIVE_ZOOM)
    scale = 1 << max(0, int(z) - native_z)
    native_x = int(x) // scale
    native_y = int(y) // scale
    host, frame_path = latest_rainviewer_frame()
    radar_url = (
        f"{host}{frame_path}/{RAINVIEWER_TILE_SIZE}/{native_z}/{native_x}/{native_y}/"
        f"{RAINVIEWER_COLOR_SCHEME}/{RAINVIEWER_OPTIONS}.png"
    )
    raw = fetch_url_bytes(
        radar_url, DYNAMIC_OVERLAY_TTL_SECONDS,
        cache_variant=frame_path, cache_category="url-dynamic",
    )
    image = Image.open(io.BytesIO(raw)).convert("RGBA")
    if image.size != (RAINVIEWER_TILE_SIZE, RAINVIEWER_TILE_SIZE):
        image = image.resize((RAINVIEWER_TILE_SIZE, RAINVIEWER_TILE_SIZE), Image.Resampling.BILINEAR)
    if scale > 1:
        child_x = int(x) % scale
        child_y = int(y) % scale
        left = int(round(child_x * RAINVIEWER_TILE_SIZE / scale))
        top = int(round(child_y * RAINVIEWER_TILE_SIZE / scale))
        right = int(round((child_x + 1) * RAINVIEWER_TILE_SIZE / scale))
        bottom = int(round((child_y + 1) * RAINVIEWER_TILE_SIZE / scale))
        if right <= left or bottom <= top:
            raise ValueError("RainViewer overzoom crop became empty.")
        image = image.crop((left, top, right, bottom))
    return image.resize((256, 256), Image.Resampling.BILINEAR)


def apply_overlay_opacity(image, opacity: float):
    opacity = max(0.0, min(1.0, float(opacity)))
    if opacity < 1.0:
        _r, _g, _b, alpha = image.split()
        alpha = alpha.point(lambda px: int(px * opacity))
        image.putalpha(alpha)
    return image


def apply_radar_opacity(image):
    return apply_overlay_opacity(image, RADAR_OPACITY)


def _arcgis_image_export(service_url: str, z: int, x: int, y: int, ttl: int, *, stale_while_revalidate: bool = True, generation: str = "") -> bytes:
    xmin, ymin, xmax, ymax = tile_bbox_mercator(z, x, y)
    params = {
        "bbox": f"{xmin},{ymin},{xmax},{ymax}",
        "bboxSR": "3857",
        "imageSR": "3857",
        "size": "256,256",
        "format": "png32",
        "transparent": "true",
        "f": "image",
    }
    return fetch_url_bytes(
        service_url.rstrip("/") + "/exportImage?" + urllib.parse.urlencode(params),
        ttl,
        stale_while_revalidate=stale_while_revalidate,
        cache_variant=generation,
        cache_category="url-dynamic" if generation else "url",
    )


def imerg_service_url() -> str:
    raw = fetch_url_bytes(IMERG_ITEM_INFO_URL, IMERG_METADATA_TTL_SECONDS, 1_000_000)
    info = json.loads(raw.decode("utf-8", errors="replace"))
    url = str(info.get("url") or "").strip()
    if not url or "ImageServer" not in url:
        raise ValueError("NASA IMERG ArcGIS item did not provide an ImageServer URL.")
    return url


def _tile_lon_lat(z: int, x: int, y: int, px: float, py: float) -> Tuple[float, float]:
    n = 2.0 ** z
    world_x = (x + px / 256.0) / n
    world_y = (y + py / 256.0) / n
    lon = world_x * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * world_y))))
    return lon, lat


def _goes_pixel(lon_deg: float, lat_deg: float, lon0_deg: float, image_size: int) -> Optional[Tuple[float, float]]:
    req = 6378137.0
    rpol = 6356752.31414
    height = 42164160.0
    lon = math.radians(lon_deg)
    lat = math.radians(max(-89.999, min(89.999, lat_deg)))
    lon0 = math.radians(lon0_deg)
    phi_c = math.atan((rpol * rpol) / (req * req) * math.tan(lat))
    rc = rpol / math.sqrt(1.0 - ((req * req - rpol * rpol) / (req * req)) * math.cos(phi_c) ** 2)
    sx = height - rc * math.cos(phi_c) * math.cos(lon - lon0)
    sy = -rc * math.cos(phi_c) * math.sin(lon - lon0)
    sz = rc * math.sin(phi_c)
    if height * (height - sx) < sy * sy + (req * req / (rpol * rpol)) * sz * sz:
        return None
    scan_x = math.atan2(-sy, sx)
    scan_y = math.atan2(sz, math.sqrt(sx * sx + sy * sy))
    half = GOES_SCAN_HALF_ANGLE
    if abs(scan_x) > half or abs(scan_y) > half:
        return None
    col = (scan_x + half) / (2.0 * half) * (image_size - 1)
    row = (half - scan_y) / (2.0 * half) * (image_size - 1)
    if col < 0 or row < 0 or col >= image_size or row >= image_size:
        return None
    return col, row


def _goes_mesh_overlay_worker(raw: bytes, source: str, z: int, x: int, y: int) -> bytes:
    """Reproject a GOES tile with a coarse adaptive mesh, not 65,536 Python pixels."""
    from PIL import Image, ImageChops

    src = Image.open(io.BytesIO(raw)).convert("RGB")
    size = int(src.size[0])
    lon0 = GOES_SUBSATELLITE_LONGITUDE[source]
    step = 8
    points: Dict[Tuple[int, int], Optional[Tuple[float, float]]] = {}
    for py in range(0, 257, step):
        for px in range(0, 257, step):
            lon, lat = _tile_lon_lat(z, x, y, float(px), float(py))
            points[(px, py)] = _goes_pixel(lon, lat, lon0, size)
    mesh = []
    for top in range(0, 256, step):
        bottom = min(256, top + step)
        for left in range(0, 256, step):
            right = min(256, left + step)
            ul = points.get((left, top)); ur = points.get((right, top))
            ll = points.get((left, bottom)); lr = points.get((right, bottom))
            if not all((ul, ur, ll, lr)):
                continue
            # PIL QUAD order: upper-left, lower-left, lower-right, upper-right.
            mesh.append(((left, top, right, bottom), (ul[0], ul[1], ll[0], ll[1], lr[0], lr[1], ur[0], ur[1])))
    if not mesh:
        return blank_png()
    projected = src.transform((256, 256), Image.Transform.MESH, mesh, resample=Image.Resampling.BILINEAR)
    rgba = projected.convert("RGBA")
    rgb = rgba.convert("RGB")
    # Make the black full-disk background transparent while retaining Earth.
    max_channel = ImageChops.lighter(ImageChops.lighter(rgb.getchannel("R"), rgb.getchannel("G")), rgb.getchannel("B"))
    alpha = max_channel.point(lambda value: 255 if value >= 5 else 0)
    rgba.putalpha(alpha)
    output = io.BytesIO()
    rgba.save(output, format="PNG", optimize=False)
    return output.getvalue()


def _compose_png_worker(base_raw: bytes, overlay_raw: bytes, opacity: float) -> bytes:
    from PIL import Image

    base = Image.open(io.BytesIO(base_raw)).convert("RGBA")
    if base.size != (256, 256):
        base = base.resize((256, 256), Image.Resampling.BILINEAR)
    overlay = Image.open(io.BytesIO(overlay_raw)).convert("RGBA")
    if overlay.size != (256, 256):
        overlay = overlay.resize((256, 256), Image.Resampling.BILINEAR)
    overlay = apply_overlay_opacity(overlay, opacity)
    base.alpha_composite(overlay)
    output = io.BytesIO()
    base.save(output, format="PNG", optimize=False)
    return output.getvalue()


def _render_pool():
    global _PROCESS_POOL
    if _PROCESS_POOL is None and RENDER_WORKERS > 0:
        with _PROCESS_POOL_GUARD:
            if _PROCESS_POOL is None:
                _PROCESS_POOL = ProcessPoolExecutor(max_workers=RENDER_WORKERS)
    return _PROCESS_POOL


def _run_render(function, *args):
    pool = _render_pool()
    if pool is None:
        return function(*args)
    try:
        return pool.submit(function, *args).result(timeout=max(20, TILE_TIMEOUT_SECONDS * 4))
    except Exception:
        return function(*args)


def _overlay_generation(source: str) -> str:
    if source == "rainviewer":
        try:
            _host, frame = latest_rainviewer_frame()
            return "rv-" + hashlib.sha1(frame.encode("utf-8")).hexdigest()[:16]
        except Exception:
            pass
    return f"g{int(time.time() // DYNAMIC_OVERLAY_TTL_SECONDS)}"


def _overlay_cache_path(source: str, generation: str, z: int, x: int, y: int) -> Path:
    return CACHE_DIR / "overlay-final" / source / generation / str(z) / str(x) / f"{y}.png"


def _composite_cache_path(kind: str, source: str, generation: str, z: int, x: int, y: int) -> Path:
    return CACHE_DIR / "composite-final" / f"{kind}-{source}" / generation / str(z) / str(x) / f"{y}.png"


def _prune_generation_dirs(root: Path, current_generation: str, keep: int = 3) -> None:
    """Keep only the current and newest prior completed overlay generations."""
    mark = f"{root}:{current_generation}"
    with _LOCKS_GUARD:
        if mark in _PRUNE_MARKS:
            return
        # This set is only a de-duplication hint. Bound it so generations from
        # years of operation cannot accumulate forever.
        if len(_PRUNE_MARKS) >= 512:
            _PRUNE_MARKS.clear()
        _PRUNE_MARKS.add(mark)
    try:
        rows = [item for item in root.iterdir() if item.is_dir()] if root.exists() else []
        rows.sort(key=lambda item: item.stat().st_mtime, reverse=True)
        keep_names = {current_generation}
        keep_names.update(item.name for item in rows[:max(1, int(keep))])
        for item in rows:
            if item.name not in keep_names:
                shutil.rmtree(item, ignore_errors=True)
    except Exception:
        pass


def _latest_prior_tile(root: Path, current_generation: str, z: int, x: int, y: int) -> Optional[Path]:
    candidates: List[Path] = []
    try:
        for generation_dir in root.iterdir():
            if generation_dir.name == current_generation or not generation_dir.is_dir():
                continue
            candidate = generation_dir / str(z) / str(x) / f"{y}.png"
            if candidate.is_file():
                candidates.append(candidate)
    except Exception:
        return None
    return max(candidates, key=lambda item: item.stat().st_mtime, default=None)


def _render_overlay_bytes(source: str, z: int, x: int, y: int, generation: str = "") -> bytes:
    if source == "noaa":
        # A new generation must be rendered from a fresh upstream response. The
        # caller already serves the previous completed tile while this blocks.
        return _arcgis_image_export(
            NOAA_RADAR_EXPORT_URL.rsplit("/exportImage", 1)[0], z, x, y,
            DYNAMIC_OVERLAY_TTL_SECONDS, stale_while_revalidate=False, generation=generation,
        )
    if source == "imerg":
        return _arcgis_image_export(
            imerg_service_url(), z, x, y, DYNAMIC_OVERLAY_TTL_SECONDS,
            stale_while_revalidate=False, generation=generation,
        )
    if source == "rainviewer":
        image = rainviewer_radar_image(z, x, y)
        output = io.BytesIO(); image.save(output, format="PNG", optimize=False)
        return output.getvalue()
    if source in ("goes18", "goes19"):
        raw = fetch_url_bytes(
            GOES_LATEST_URLS[source], DYNAMIC_OVERLAY_TTL_SECONDS, 30_000_000,
            stale_while_revalidate=False,
            cache_variant=generation,
            cache_category="url-dynamic",
        )
        return _run_render(_goes_mesh_overlay_worker, raw, source, z, x, y)
    raise KeyError(source)


def _render_overlay_cache(source: str, generation: str, z: int, x: int, y: int) -> Tuple[bytes, Dict[str, Any]]:
    path = _overlay_cache_path(source, generation, z, x, y)
    key = f"overlay:{source}:{generation}:{z}:{x}:{y}"
    with _keyed_lock(_TILE_LOCKS, key):
        existing = read_cache_any(path)
        if existing is not None:
            return existing, {"cache": "HIT-AFTER-WAIT", "generation": generation, "render_ms": 0}
        started = time.perf_counter()
        raw = _render_overlay_bytes(source, z, x, y, generation)
        if not raw:
            raw = blank_png()
        write_cache(path, raw)
        _prune_generation_dirs(CACHE_DIR / "overlay-final" / source, generation, keep=3)
        return raw, {"cache": "MISS", "generation": generation, "render_ms": int((time.perf_counter() - started) * 1000)}


def _background_overlay_refresh(source: str, generation: str, z: int, x: int, y: int, pending_key: str = "") -> None:
    try:
        _render_overlay_cache(source, generation, z, x, y)
    except Exception:
        pass
    finally:
        if pending_key:
            with _LOCKS_GUARD:
                _PREFETCH_PENDING.discard(pending_key)


def _resource_pressure_high() -> bool:
    """Avoid speculative work when CPU or available memory is constrained."""
    try:
        load = float(os.getloadavg()[0])
        if load > max(2.0, float(_CPU_COUNT) * 1.5):
            return True
    except Exception:
        pass
    try:
        available_kib = 0
        for line in Path("/proc/meminfo").read_text(errors="replace").splitlines():
            if line.startswith("MemAvailable:"):
                available_kib = int(line.split()[1]); break
        if available_kib and available_kib < 512 * 1024:
            return True
    except Exception:
        pass
    return False


def _schedule_overlay_prefetch(source: str, generation: str, z: int, x: int, y: int) -> None:
    if z < ZOOM_MIN or z > ZOOM_MAX or _resource_pressure_high():
        return
    maximum = 2 ** z
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        nx, ny = x + dx, y + dy
        if nx < 0 or ny < 0 or nx >= maximum or ny >= maximum:
            continue
        path = _overlay_cache_path(source, generation, z, nx, ny)
        if path.exists():
            continue
        key = f"{source}:{generation}:{z}:{nx}:{ny}"
        with _LOCKS_GUARD:
            if len(_PREFETCH_PENDING) >= PREFETCH_QUEUE_LIMIT or key in _PREFETCH_PENDING:
                continue
            _PREFETCH_PENDING.add(key)
        _PREFETCH_EXECUTOR.submit(_background_overlay_refresh, source, generation, z, nx, ny, key)


def overlay_tile(source: str, z: int, x: int, y: int, *, allow_stale: bool = True, prefetch: bool = True) -> bytes:
    if z < ZOOM_MIN or z > ZOOM_MAX or x < 0 or y < 0 or x >= 2 ** z or y >= 2 ** z:
        _set_tile_meta(cache="BLANK", generation="invalid", render_ms=0, upstream_ms=0, source=source, tile_type="overlay")
        return blank_png()
    generation = _overlay_generation(source)
    path = _overlay_cache_path(source, generation, z, x, y)
    current = read_cache_any(path)
    if current is not None:
        _set_tile_meta(cache="HIT", generation=generation, render_ms=0, source=source, tile_type="overlay")
        if prefetch:
            _schedule_overlay_prefetch(source, generation, z, x, y)
        return current
    prior = _latest_prior_tile(CACHE_DIR / "overlay-final" / source, generation, z, x, y) if allow_stale else None
    if prior is not None:
        pending = f"refresh:{source}:{generation}:{z}:{x}:{y}"
        with _LOCKS_GUARD:
            if pending not in _PREFETCH_PENDING:
                _PREFETCH_PENDING.add(pending)
                _PREFETCH_EXECUTOR.submit(_background_overlay_refresh, source, generation, z, x, y, pending)
        raw = read_cache_any(prior) or blank_png()
        _set_tile_meta(cache="STALE", generation=generation, render_ms=0, source=source, tile_type="overlay")
        if prefetch:
            _schedule_overlay_prefetch(source, generation, z, x, y)
        return raw
    raw, meta = _render_overlay_cache(source, generation, z, x, y)
    _set_tile_meta(source=source, tile_type="overlay", **meta)
    if prefetch:
        _schedule_overlay_prefetch(source, generation, z, x, y)
    return raw


def _render_composite_cache(kind: str, source: str, generation: str, z: int, x: int, y: int) -> Tuple[bytes, Dict[str, Any]]:
    path = _composite_cache_path(kind, source, generation, z, x, y)
    key = f"composite:{kind}:{source}:{generation}:{z}:{x}:{y}"
    with _keyed_lock(_TILE_LOCKS, key):
        existing = read_cache_any(path)
        if existing is not None:
            return existing, {"cache": "HIT-AFTER-WAIT", "generation": generation, "render_ms": 0}
        started = time.perf_counter()
        esri_url = ESRI_TILE_URLS[kind].format(z=z, x=x, y=y)
        base_future = _DOWNLOAD_EXECUTOR.submit(fetch_url_bytes, esri_url, ESRI_CACHE_TTL_SECONDS)
        overlay_future = _DOWNLOAD_EXECUTOR.submit(overlay_tile, source, z, x, y, allow_stale=True, prefetch=False)
        base = base_future.result(timeout=max(12, TILE_TIMEOUT_SECONDS * 2))
        overlay = overlay_future.result(timeout=max(20, TILE_TIMEOUT_SECONDS * 4))
        opacity = SATELLITE_OPACITY if source in ("goes18", "goes19") else RADAR_OPACITY
        raw = _run_render(_compose_png_worker, base, overlay, opacity)
        write_cache(path, raw)
        _prune_generation_dirs(CACHE_DIR / "composite-final" / f"{kind}-{source}", generation, keep=3)
        return raw, {"cache": "MISS", "generation": generation, "render_ms": int((time.perf_counter() - started) * 1000)}


def _background_composite_refresh(kind: str, source: str, generation: str, z: int, x: int, y: int, pending_key: str) -> None:
    try:
        _render_composite_cache(kind, source, generation, z, x, y)
    except Exception:
        pass
    finally:
        with _LOCKS_GUARD:
            _PREFETCH_PENDING.discard(pending_key)


def composite_tile(kind: str, source: str, z: int, x: int, y: int) -> bytes:
    """Return an ATAK-compatible server-composited tile with final-result caching."""
    if z < ZOOM_MIN or z > ZOOM_MAX or x < 0 or y < 0 or x >= 2 ** z or y >= 2 ** z:
        _set_tile_meta(cache="BLANK", generation="invalid", render_ms=0, source=source, tile_type="composite")
        return blank_png()
    kind = "street" if kind == "street" else "imagery"
    generation = _overlay_generation(source)
    path = _composite_cache_path(kind, source, generation, z, x, y)
    current = read_cache_any(path)
    if current is not None:
        _set_tile_meta(cache="HIT", generation=generation, render_ms=0, source=source, tile_type="composite")
        return current
    prior = _latest_prior_tile(CACHE_DIR / "composite-final" / f"{kind}-{source}", generation, z, x, y)
    if prior is not None:
        pending = f"composite-refresh:{kind}:{source}:{generation}:{z}:{x}:{y}"
        with _LOCKS_GUARD:
            if pending not in _PREFETCH_PENDING:
                _PREFETCH_PENDING.add(pending)
                _PREFETCH_EXECUTOR.submit(_background_composite_refresh, kind, source, generation, z, x, y, pending)
        raw = read_cache_any(prior) or blank_png()
        _set_tile_meta(cache="STALE", generation=generation, render_ms=0, source=source, tile_type="composite")
        return raw
    raw, meta = _render_composite_cache(kind, source, generation, z, x, y)
    _set_tile_meta(source=source, tile_type="composite", **meta)
    return raw


def esri_base_tile(kind: str, z: int, x: int, y: int) -> bytes:
    if z < ZOOM_MIN or z > ZOOM_MAX or x < 0 or y < 0 or x >= 2 ** z or y >= 2 ** z:
        _set_tile_meta(cache="BLANK", generation="base", render_ms=0, source="esri", tile_type="base")
        return blank_png()
    kind = "street" if kind == "street" else "imagery"
    url = ESRI_TILE_URLS[kind].format(z=z, x=x, y=y)
    started = time.perf_counter()
    raw = fetch_url_bytes(url, ESRI_CACHE_TTL_SECONDS)
    meta = dict(getattr(_TILE_LOCAL, "meta", {}) or {})
    _set_tile_meta(cache=meta.get("upstream_cache", "UNKNOWN"), generation="base-30d", render_ms=int((time.perf_counter() - started) * 1000), source="esri", tile_type="base")
    return raw


def smoke_esri_composite_tile(kind: str, z: int, x: int, y: int) -> bytes:
    """Legacy compatibility endpoint for removed Smoke+ESRI basemaps.

    v69 removes NOAA HMS Smoke / AirNow basemap entries from the setup web UI.
    If an EUD still has an older TG-Smoke+ESRI XML installed, serve the plain
    matching Esri base tile instead of trying to render the removed smoke layer.
    """
    return esri_base_tile("street" if kind == "street" else "imagery", z, x, y)


def package_manifest(package_name: str, contents: List[str]) -> str:
    """Build an ATAK-style missionpackage v2 manifest for basemap XML packages.

    v51 keeps the v50 known-good mapsource archive path and manifest
    root/schema from v50 in the form ATAK EUDs commonly generate for data packages:
    missionpackage -> MapPackage + Contents/Content. The zipEntry values must
    match the paths written into the ZIP exactly.
    """
    create_time = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    display_name = package_name[:-4] if package_name.lower().endswith(".zip") else package_name
    body = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<missionpackage version="2">',
        f'  <MapPackage name="{xml_attr(display_name)}" createTime="{xml_attr(create_time)}" creatorUid="takgateway" tool="TAK Gateway"/>',
        '  <Contents>',
    ]
    for item in contents:
        content_uid = "tak-gateway-basemap-" + hashlib.sha1(item.encode("utf-8")).hexdigest()[:16]
        body.append(f'    <Content zipEntry="{xml_attr(item)}" contentType="Imagery" ignore="false">')
        body.append(f'      <Parameter name="uid" value="{xml_attr(content_uid)}"/>')
        body.append('    </Content>')
    body += ['  </Contents>', '</missionpackage>', '']
    return "\n".join(body)


def build_package(selected_ids: List[str], host_header: str = "") -> Dict[str, Any]:
    ensure_basemap_dirs()
    base_url = public_base_url(host_header)
    ids = expand_basemap_ids([x for x in selected_ids if x])
    if not ids:
        raise ValueError("No basemaps selected.")
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    package_name = f"tak-gateway-basemaps-{ts}.zip"
    package_display_name = f"TAK Gateway Basemaps {ts}"
    package_uid = "TAKGATEWAY-BASEMAP-PACKAGE-" + hashlib.sha1(package_name.encode("utf-8")).hexdigest()[:16]
    package_path = PACKAGE_DIR / package_name
    contents: List[str] = []
    xml_items: List[Tuple[str, str, str]] = []
    for bid in ids:
        name, xml = xml_for_id(bid, base_url)
        filename = "atak/imagery/mobile/mapsources/" + safe_filename(name)
        contents.append(filename)
        xml_items.append((filename, name, xml))
    manifest = package_manifest(package_name, contents)
    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("MANIFEST/manifest.xml", manifest)
        for filename, _name, xml in xml_items:
            zf.writestr(filename, xml)
    raw = package_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    url = f"{base_url}/basemaps/package/{urllib.parse.quote(package_name)}"
    status = {
        "state": "package-built",
        "delivery_mode": "tak-data-package-fileshare-missionpackage-v2-mapsources",
        "package_layout": "atak/imagery/mobile/mapsources",
        "manifest_schema": "missionpackage-v2-mappackage",
        "package_name": package_name,
        "package_display_name": package_display_name,
        "package_uid": package_uid,
        "package_url": url,
        "size_bytes": len(raw),
        "sha256": sha,
        "selected_ids": ids,
        "selected_names": [name for _fn, name, _xml in xml_items],
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    atomic_write_json(STATUS_FILE, status)
    return status


def build_xml_push(selected_ids: List[str], host_header: str = "") -> Dict[str, Any]:
    """Build an unzipped/XML-only push plan for selected basemaps.

    v48 sends selected basemap XML files individually instead of wrapping them
    in a TAK data package. ATAK builds that do not auto-import the file-transfer
    notice can still use the All Chat XML links.
    """
    ensure_basemap_dirs()
    base_url = public_base_url(host_header)
    ids = expand_basemap_ids([x for x in selected_ids if x])
    if not ids:
        raise ValueError("No basemaps selected.")
    items: List[Dict[str, Any]] = []
    for bid in ids:
        name, xml = xml_for_id(bid, base_url)
        raw = xml.encode("utf-8")
        filename = safe_filename(name)
        url = f"{base_url}/basemaps/xml/{urllib.parse.quote(bid)}.xml"
        items.append({
            "id": bid,
            "name": name,
            "filename": filename,
            "url": url,
            "size_bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        })
    status = {
        "state": "xml-built",
        "delivery_mode": "individual-xml",
        "xml_count": len(items),
        "xml_items": items,
        "selected_ids": ids,
        "selected_names": [item["name"] for item in items],
        "message": f"Built {len(items)} unzipped basemap XML file(s) for push.",
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    atomic_write_json(STATUS_FILE, status)
    return status


def cot_time_pair(stale_seconds: int = 300) -> Tuple[str, str]:
    now = dt.datetime.now(dt.timezone.utc)
    stale = now + dt.timedelta(seconds=stale_seconds)
    return now.isoformat(timespec="milliseconds").replace("+00:00", "Z"), stale.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def write_debug_cot(path: Path, cot: str) -> None:
    """Write the exact generated CoT to disk for field troubleshooting."""
    try:
        ensure_basemap_dirs()
        path.write_text(cot + ("\n" if not cot.endswith("\n") else ""), encoding="utf-8")
        try:
            os.chmod(path, 0o640)
        except Exception:
            pass
    except Exception:
        pass


def make_file_notice_cot(pkg: Dict[str, Any]) -> str:
    """Build the real TAK fileshare/data-package announcement CoT.

    v51 keeps the v50 ZIP and manifest stable, but changes the package
    announcement from a generic file hint into a dedicated fileshare event.
    ATAK receives this separately from the All Chat fallback message; if it
    recognizes the fileshare event, it should request senderUrl over HTTP and
    import the TAK data package.
    """
    t, stale = cot_time_pair(900)
    uid = str(pkg.get("package_uid") or ("TAKGATEWAY-BASEMAP-PACKAGE-" + uuid.uuid4().hex[:12]))
    name = str(pkg.get("package_name") or "tak-gateway-basemaps.zip")
    display_name = str(pkg.get("package_display_name") or "TAK Gateway Basemaps")
    url = str(pkg.get("package_url") or "")
    size = str(pkg.get("size_bytes") or "")
    sha = str(pkg.get("sha256") or "")
    sender_uid = "TAKGATEWAY"
    sender_callsign = "TAKGATE"
    remarks = f"TAK Gateway basemap data package: {url}"
    cot = (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="b-m-r" how="h-e" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="0.0" lon="0.0" hae="0.0" ce="9999999.0" le="9999999.0"/>'
        f'<detail>'
        f'<contact callsign="{xml_attr(sender_callsign)}" endpoint="*:-1:stcp"/>'
        f'<uid Droid="{xml_attr(sender_callsign)}"/>'
        f'<remarks>{xml_text(remarks)}</remarks>'
        f'<fileshare '
        f'name="{xml_attr(display_name)}" '
        f'filename="{xml_attr(name)}" '
        f'senderCallsign="{xml_attr(sender_callsign)}" '
        f'senderUid="{xml_attr(sender_uid)}" '
        f'senderUrl="{xml_attr(url)}" '
        f'senderURL="{xml_attr(url)}" '
        f'sha256="{xml_attr(sha)}" '
        f'sha256sum="{xml_attr(sha)}" '
        f'sizeInBytes="{xml_attr(size)}" '
        f'size="{xml_attr(size)}" '
        f'contentType="application/zip" '
        f'mimeType="application/zip"/>'
        f'<ackrequest uid="{xml_attr(uid)}" ackrequested="true" tag="{xml_attr(uid)}"/>'
        f'</detail></event>'
    )
    write_debug_cot(LAST_FILESHARE_COT_FILE, cot)
    return cot

def make_geochat_notice_cot(pkg: Dict[str, Any]) -> str:
    t, stale = cot_time_pair(600)
    uid = "GeoChat.TAKGATE.BASEMAPS." + uuid.uuid4().hex[:12]
    room = "All Chat"
    message = f"TAK Gateway basemap data package ready: {pkg.get('package_url','')}"
    cot = (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="b-t-f" how="h-g-i-g-o" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'<__chat parent="RootContactGroup" groupOwner="false" messageId="{xml_attr(uid)}" chatroom="{xml_attr(room)}" id="{xml_attr(room)}" senderCallsign="TAKGATE">'
        f'<chatgrp uid0="{xml_attr(room)}" uid1="TAKGATE" id="{xml_attr(room)}"/>'
        f'</__chat>'
        f'<link uid="TAKGATE" type="a-f-G-U-C-I" relation="p-p"/>'
        f'<contact callsign="TAKGATE"/>'
        f'<remarks>{xml_text(message)}</remarks>'
        f'</detail></event>'
    )
    write_debug_cot(LAST_GEOCHAT_COT_FILE, cot)
    return cot

def make_xml_file_notice_cot(item: Dict[str, Any]) -> str:
    t, stale = cot_time_pair(600)
    uid = "TAKGATE-BASEMAP-XML-" + uuid.uuid4().hex[:12]
    name = item.get("filename") or safe_filename(item.get("name", "basemap"))
    url = item.get("url", "")
    size = str(item.get("size_bytes", ""))
    sha = str(item.get("sha256", ""))
    remarks = f"TAK Gateway basemap XML ready: {url}"
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="b-f-t-r" how="h-g-i-g-o" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'<contact callsign="TAKGATE Basemaps"/>'
        f'<remarks>{xml_text(remarks)}</remarks>'
        f'<__file name="{xml_attr(name)}" size="{xml_attr(size)}" sha256sum="{xml_attr(sha)}" senderUrl="{xml_attr(url)}"/>'
        f'<fileshare filename="{xml_attr(name)}" sizeInBytes="{xml_attr(size)}" sha256="{xml_attr(sha)}" senderUrl="{xml_attr(url)}"/>'
        f'</detail></event>'
    )


def make_xml_geochat_notice_cot(item: Dict[str, Any]) -> str:
    t, stale = cot_time_pair(600)
    uid = "GeoChat.TAKGATE.BASEMAPXML." + uuid.uuid4().hex[:12]
    room = "All Chat"
    message = f"TAK Gateway basemap XML ready ({item.get('name','Basemap')}): {item.get('url','')}"
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="b-t-f" how="h-g-i-g-o" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'<__chat parent="RootContactGroup" groupOwner="false" messageId="{xml_attr(uid)}" chatroom="{xml_attr(room)}" id="{xml_attr(room)}" senderCallsign="TAKGATE">'
        f'<chatgrp uid0="{xml_attr(room)}" uid1="TAKGATE" id="{xml_attr(room)}"/>'
        f'</__chat>'
        f'<link uid="TAKGATE" type="a-f-G-U-C-I" relation="p-p"/>'
        f'<contact callsign="TAKGATE"/>'
        f'<remarks>{xml_text(message)}</remarks>'
        f'</detail></event>'
    )


def push_xmls_to_direct_feed(push: Dict[str, Any]) -> Dict[str, Any]:
    results = []
    for item in push.get("xml_items") or []:
        for cot in (make_xml_file_notice_cot(item), make_xml_geochat_notice_cot(item)):
            ok, msg = send_to_direct_feed(cot)
            results.append({"ok": ok, "message": msg, "name": item.get("name", "")})
    status = read_json(STATUS_FILE, {}) or {}
    sent_any = any(r.get("ok") for r in results)
    status.update({
        "state": "push-sent" if sent_any else "push-failed",
        "delivery_mode": "individual-xml",
        "push_results": results,
        "message": (
            f"Sent {len(status.get('xml_items') or [])} unzipped basemap XML file(s) to connected EUDs."
            if sent_any else
            "Could not send basemap XML file notices to Direct EUD Feed."
        ),
        "pushed_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    })
    atomic_write_json(STATUS_FILE, status)
    return status


def push_package_to_direct_feed(pkg: Dict[str, Any]) -> Dict[str, Any]:
    results = []
    cot_items = (("fileshare", make_file_notice_cot(pkg)), ("geochat", make_geochat_notice_cot(pkg)))
    for kind, cot in cot_items:
        ok, msg = send_to_direct_feed(cot)
        results.append({"ok": ok, "message": msg, "kind": kind})
    status = read_json(STATUS_FILE, {}) or {}
    sent_any = any(r.get("ok") for r in results)
    status.update({
        "state": "push-sent" if sent_any else "push-failed",
        "delivery_mode": "tak-data-package-fileshare-missionpackage-v2-mapsources",
        "manifest_schema": "missionpackage-v2-mappackage",
        "push_results": results,
        "fileshare_cot_path": str(LAST_FILESHARE_COT_FILE),
        "geochat_cot_path": str(LAST_GEOCHAT_COT_FILE),
        "message": (f"Sent real fileshare CoT data-package announcement plus All Chat notice. Package XMLs remain under atak/imagery/mobile/mapsources/: {status.get('package_url','')}" if sent_any else "Could not send basemap fileshare/data-package notice to Direct EUD Feed."),
        "pushed_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    })
    atomic_write_json(STATUS_FILE, status)
    return status
