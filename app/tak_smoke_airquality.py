#!/usr/bin/env python3
"""NOAA HMS Smoke + AirNow PM2.5 AQI transparent overlay tiles.

This module generates the transparent NOAA HMS Smoke / AirNow AQI raster
used by the TG-Smoke+ESRI Img and TG-Smoke+ESRI Street composite mapsources:
transparent outside NOAA HMS smoke polygons and AQI-colored inside smoke
polygons when nearby AirNow PM2.5 monitor support exists.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import math
import os
import re
import shutil
import time
import urllib.parse
import urllib.request
import zipfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET

try:
    from PIL import Image, ImageDraw, ImageFilter
    PIL_AVAILABLE = True
except Exception:
    Image = None
    ImageDraw = None
    ImageFilter = None
    PIL_AVAILABLE = False

try:
    from shapely.geometry import Polygon as ShapelyPolygon, box as shapely_box, Point as ShapelyPoint
    SHAPELY_AVAILABLE = True
except Exception:
    ShapelyPolygon = None
    shapely_box = None
    ShapelyPoint = None
    SHAPELY_AVAILABLE = False

from tak_gateway_runtime_common import (
    STATE_DIR, ETC_DIR, parse_env, bool_env, atomic_write_json, read_json,
    resolve_adsb_center, now_iso, parse_float,
)

EXTERNAL_ENV = ETC_DIR / "external-sources.env"
SMOKE_DIR = STATE_DIR / "smoke-airquality"
SOURCE_DIR = SMOKE_DIR / "source"
TILE_CACHE_DIR = SMOKE_DIR / "tiles"
STATUS_FILE = SMOKE_DIR / "status.json"
DATASET_FILE = SOURCE_DIR / "dataset.json"
TILE_STATUS_FILE = SMOKE_DIR / "tile-status.json"

HMS_LATEST_SMOKE_KML_URL = "https://www.ospo.noaa.gov/Products/land/hms/data/latest_smoke_final.kml"
HMS_ARCGIS_FEATURESERVER_URL = "https://services2.arcgis.com/C8EMgrsFcRFL6LrL/arcgis/rest/services/NOAA_Satellite_Smoke_Detection_(v1)/FeatureServer"
HMS_ARCGIS_QUERY_URL = HMS_ARCGIS_FEATURESERVER_URL + "/0/query"
HMS_ARCHIVE_KML_BASE_URL = "https://satepsanone.nesdis.noaa.gov/pub/FIRE/web/HMS/Smoke_Polygons/KML"
HMS_SHAPEFILE_INDEX_URL = "https://satepsanone.nesdis.noaa.gov/pub/FIRE/web/HMS/Smoke_Polygons/Shapefile/"
AIRNOW_PM25_LAYER_QUERY_URL = "https://services.arcgis.com/cJ9YHowT8TU7DUyn/arcgis/rest/services/Air%20Now%20Current%20Monitor%20Data%20Public/FeatureServer/0/query"
CACHE_TOKEN_FILE = SMOKE_DIR / "cache-token.txt"

TILE_SIZE = 256
SMOKE_TILE_ZOOM_MIN = 5
SMOKE_TILE_ZOOM_MAX = 14
HTTP_TIMEOUT_SECONDS = 20
AQI_MATCH_RADIUS_MILES = 75.0
HEATMAP_SAMPLE_SIZE = 128
HEATMAP_SIGMA_MILES = 45.0
HEATMAP_RADIUS_MILES = 150.0
MAX_AIRNOW_POINTS = 10000

AQI_COLORS = [
    (50, "Good", (0, 228, 0)),
    (100, "Moderate", (255, 255, 0)),
    (150, "Unhealthy for Sensitive Groups", (255, 126, 0)),
    (200, "Unhealthy", (255, 0, 0)),
    (300, "Very Unhealthy", (143, 63, 151)),
    (5000, "Hazardous", (126, 0, 35)),
]
AQI_HEATMAP_STOPS = [
    (50.0, (255, 255, 0)),
    (100.0, (255, 255, 0)),
    (150.0, (255, 126, 0)),
    (200.0, (255, 0, 0)),
    (300.0, (143, 63, 151)),
    (500.0, (126, 0, 35)),
]
SMOKE_DENSITY_RGBA = {
    "light": (170, 170, 170, 0.45),
    "medium": (170, 135, 80, 0.55),
    "heavy": (105, 70, 45, 0.68),
    "unknown": (150, 150, 150, 0.42),
}
DISPLAY_MODES = {"hms_smoke_polygons", "aqi_polygon_color", "aqi_heatmap_overlay"}

_tile_stats_lock = threading.Lock()
_tile_stats = {
    "module": "smoke-airquality-tiles",
    "version": "v68",
    "tile_request_count": 0,
    "tile_render_count": 0,
    "tile_cache_hit_count": 0,
    "tile_blank_count": 0,
    "tile_exception_count": 0,
    "last_tile": {},
    "blank_reasons": {},
    "updated_at": "",
}


def ensure_dirs() -> None:
    for path in (SMOKE_DIR, SOURCE_DIR, TILE_CACHE_DIR):
        path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(SMOKE_DIR, 0o750)
    except Exception:
        pass


def int_value(value: Any, default: int = 0, minimum: int = 0, maximum: Optional[int] = None) -> int:
    try:
        parsed = int(float(str(value).strip()))
    except Exception:
        parsed = default
    parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def float_value(value: Any, default: float = 0.0, minimum: float = 0.0, maximum: Optional[float] = None) -> float:
    try:
        parsed = float(str(value).strip())
    except Exception:
        parsed = default
    parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def duration_seconds(cfg: Dict[str, str], prefix: str, kind: str, defaults: Tuple[str, ...]) -> int:
    days = int_value(cfg.get(f"{prefix}_{kind}_DAYS", defaults[0] if len(defaults) > 0 else "0"))
    hours = int_value(cfg.get(f"{prefix}_{kind}_HOURS", defaults[1] if len(defaults) > 1 else "0"))
    minutes = int_value(cfg.get(f"{prefix}_{kind}_MINUTES", defaults[2] if len(defaults) > 2 else "0"))
    seconds = 0
    if kind == "UPDATE":
        seconds = int_value(cfg.get(f"{prefix}_{kind}_SECONDS", defaults[3] if len(defaults) > 3 else "0"))
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def polygon_bbox_for_range(center_lat: float, center_lon: float, range_miles: float) -> Tuple[float, float, float, float]:
    lat_delta = max(0.01, float(range_miles) / 69.0)
    cos_lat = max(0.2, abs(math.cos(math.radians(center_lat))))
    lon_delta = max(0.01, float(range_miles) / (69.0 * cos_lat))
    xmin = max(-180.0, center_lon - lon_delta)
    xmax = min(180.0, center_lon + lon_delta)
    ymin = max(-90.0, center_lat - lat_delta)
    ymax = min(90.0, center_lat + lat_delta)
    return xmin, ymin, xmax, ymax


def tile_lonlat_bounds(z: int, x: int, y: int) -> Tuple[float, float, float, float]:
    n = 2 ** z
    lon_w = x / n * 360.0 - 180.0
    lon_e = (x + 1) / n * 360.0 - 180.0
    lat_n = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    lat_s = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return lon_w, lat_s, lon_e, lat_n


def lonlat_to_global_pixel(z: int, lon: float, lat: float) -> Tuple[float, float]:
    lat = max(-85.05112878, min(85.05112878, float(lat)))
    n = 2 ** z
    gx = ((float(lon) + 180.0) / 360.0) * n * TILE_SIZE
    sin_lat = math.sin(math.radians(lat))
    gy = (0.5 - math.log((1 + sin_lat) / (1 - sin_lat)) / (4 * math.pi)) * n * TILE_SIZE
    return gx, gy


def pixel_to_lonlat(z: int, global_x: float, global_y: float) -> Tuple[float, float]:
    n = 2 ** z
    lon = global_x / (TILE_SIZE * n) * 360.0 - 180.0
    y = 0.5 - (global_y / (TILE_SIZE * n))
    lat = 90.0 - 360.0 * math.atan(math.exp(-y * 2.0 * math.pi)) / math.pi
    return lon, lat


def bbox_intersects(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> bool:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    return not (ax2 < bx1 or bx2 < ax1 or ay2 < by1 or by2 < ay1)


def polygon_bbox(coords: List[Tuple[float, float]]) -> Tuple[float, float, float, float]:
    lons = [p[0] for p in coords]
    lats = [p[1] for p in coords]
    return min(lons), min(lats), max(lons), max(lats)


def http_get(url: str, max_bytes: int = 25_000_000) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "TAK-Gateway-Smoke-AirQuality/1.1"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
        return resp.read(max_bytes)


def tag_name(elem: ET.Element) -> str:
    return elem.tag.split("}")[-1].lower()


def text_clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()



def prop_any(props: Dict[str, Any], *names: str) -> str:
    if not props:
        return ""
    direct = []
    for name in names:
        direct.extend([name, name.lower(), name.upper(), name.title()])
    for key in direct:
        if key in props and props.get(key) not in (None, ""):
            return text_clean(props.get(key))
    wanted = {re.sub(r"[^a-z0-9]", "", n.lower()) for n in names}
    for key, value in props.items():
        norm = re.sub(r"[^a-z0-9]", "", str(key).lower())
        if norm in wanted and value not in (None, ""):
            return text_clean(value)
    return ""

def parse_coordinates(text: str) -> List[Tuple[float, float]]:
    coords: List[Tuple[float, float]] = []
    for token in re.split(r"\s+", str(text or "").strip()):
        if not token:
            continue
        parts = token.split(",")
        if len(parts) < 2:
            continue
        lon = parse_float(parts[0])
        lat = parse_float(parts[1])
        if lon is None or lat is None:
            continue
        if -180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0:
            coords.append((float(lon), float(lat)))
    if coords and coords[0] != coords[-1]:
        coords.append(coords[0])
    return coords


def placemark_properties(pm: ET.Element) -> Dict[str, str]:
    props: Dict[str, str] = {}
    for child in pm.iter():
        name = tag_name(child)
        if name == "name" and child.text:
            props.setdefault("name", text_clean(child.text))
        elif name == "description" and child.text:
            props.setdefault("description", text_clean(child.text))
        elif name == "simpledata":
            key = child.attrib.get("name", "field")
            props[key] = text_clean(child.text)
        elif name == "data":
            key = child.attrib.get("name", "field")
            for sub in child:
                if tag_name(sub) == "value":
                    props[key] = text_clean(sub.text)
    return props


def density_from_props(props: Dict[str, str]) -> str:
    text = " ".join(str(v).lower() for v in props.values())
    if "heavy" in text or "thick" in text or re.search(r"\b21\b", text):
        return "heavy"
    if "medium" in text or "moderate" in text or re.search(r"\b16\b", text):
        return "medium"
    if "light" in text or re.search(r"\b5\b", text):
        return "light"
    return "unknown"


def density_allowed(density: str, filter_value: str) -> bool:
    d = (density or "unknown").lower()
    f = (filter_value or "all").strip().lower()
    if f in ("heavy", "heavy_only", "heavy smoke only"):
        return d == "heavy"
    if f in ("medium_heavy", "medium/heavy", "medium-heavy"):
        return d in ("medium", "heavy")
    return d in ("light", "medium", "heavy", "unknown")



def parse_hms_datetime(value: Any) -> Optional[dt.datetime]:
    """Parse HMS/AirGIS time values into aware UTC datetimes when possible."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    # ArcGIS date fields are often epoch milliseconds.
    try:
        if re.fullmatch(r"-?\d+(?:\.0+)?", raw):
            num = float(raw)
            if num > 10_000_000_000:
                num = num / 1000.0
            if num > 0:
                return dt.datetime.fromtimestamp(num, dt.timezone.utc)
    except Exception:
        pass
    cleaned = text_clean(raw).replace("Z", "+00:00")
    cleaned = re.sub(r"\s*UTC\s*$", "", cleaned, flags=re.I)
    for fmt in (
        "%m/%d/%Y %H%M", "%m/%d/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H%M", "%Y/%m/%d %H:%M", "%Y%m%d%H%M", "%Y%m%d%H%M%S",
    ):
        try:
            return dt.datetime.strptime(cleaned, fmt).replace(tzinfo=dt.timezone.utc)
        except Exception:
            pass
    try:
        parsed = dt.datetime.fromisoformat(cleaned)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return None


def poly_report_time(poly: Dict[str, Any]) -> Optional[dt.datetime]:
    for key in ("end_utc", "start_utc"):
        val = poly.get(key)
        if val:
            parsed = parse_hms_datetime(val)
            if parsed:
                return parsed
    return None


def iso_z(value: Optional[dt.datetime]) -> str:
    if not value:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def smoke_source_attempt(source_type: str, url: str, polygons: Optional[List[Dict[str, Any]]] = None, error: str = "", **extra: Any) -> Dict[str, Any]:
    attempt: Dict[str, Any] = {
        "source_type": source_type,
        "url": url,
        "polygons": len(polygons or []),
        "ok": not bool(error),
    }
    if error:
        attempt["error"] = str(error)[:500]
    attempt.update(extra)
    return attempt

def parse_smoke_kml_bytes(raw: bytes, source_url: str, depth: int = 0) -> List[Dict[str, Any]]:
    """Parse NOAA HMS KML/KMZ bytes, following KML/KMZ NetworkLinks recursively.

    v67 parses every KML inside a KMZ instead of only the first KML. It also
    follows nested KML/KMZ links so NOAA's lightweight latest KML wrapper does
    not look falsely empty.
    """
    if raw[:2] == b"PK":
        polygons: List[Dict[str, Any]] = []
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = sorted([n for n in zf.namelist() if n.lower().endswith(".kml")])
            for name in names:
                try:
                    polygons.extend(parse_smoke_kml_bytes(zf.read(name), source_url + "#" + name, depth))
                except Exception:
                    continue
        return polygons
    text = raw.decode("utf-8", errors="replace")
    try:
        root = ET.fromstring(text)
    except Exception:
        return []
    polygons: List[Dict[str, Any]] = []
    for pm in root.iter():
        if tag_name(pm) != "placemark":
            continue
        props = placemark_properties(pm)
        density = density_from_props(props)
        start_raw = prop_any(props, "Start", "Start Time", "StartTime", "Start_Time")
        end_raw = prop_any(props, "End_", "End", "End Time", "EndTime", "End_Time")
        start_dt = parse_hms_datetime(start_raw)
        end_dt = parse_hms_datetime(end_raw)
        for poly in pm.iter():
            if tag_name(poly) != "polygon":
                continue
            coords_nodes = [n for n in poly.iter() if tag_name(n) == "coordinates" and n.text]
            if not coords_nodes:
                continue
            # First coordinates node in a Polygon is normally the outer ring.
            coords = parse_coordinates(coords_nodes[0].text or "")
            if len(coords) < 4:
                continue
            pid = "hms-smoke-" + hashlib.sha1((source_url + density + json.dumps(coords[:30])).encode("utf-8")).hexdigest()[:16]
            polygons.append({
                "id": pid,
                "density": density,
                "coordinates": coords,
                "bbox": polygon_bbox(coords),
                "satellite": prop_any(props, "Satellite"),
                "start": text_clean(start_raw),
                "end": text_clean(end_raw),
                "start_utc": iso_z(start_dt),
                "end_utc": iso_z(end_dt),
                "source_url": source_url,
                "source_type": "kml",
            })
    if polygons or depth >= 4:
        return polygons
    # NOAA latest KMLs are often NetworkLinks to KMZ/KML. Follow likely smoke hrefs.
    hrefs: List[str] = []
    for node in root.iter():
        if tag_name(node) == "href" and node.text:
            href = text_clean(node.text)
            if href:
                hrefs.append(urllib.parse.urljoin(source_url, href))
    for href in hrefs:
        if not (href.lower().split("?")[0].endswith(".kml") or href.lower().split("?")[0].endswith(".kmz")):
            continue
        try:
            nested = http_get(href)
            polygons.extend(parse_smoke_kml_bytes(nested, href, depth + 1))
        except Exception:
            continue
    return polygons


def parse_arcgis_smoke_features(data: Dict[str, Any], source_url: str) -> List[Dict[str, Any]]:
    polygons: List[Dict[str, Any]] = []
    for feat in data.get("features") or []:
        attrs = feat.get("attributes") or {}
        geom = feat.get("geometry") or {}
        rings = geom.get("rings") or []
        if not rings:
            continue
        density = density_from_props({str(k): str(v) for k, v in attrs.items()})
        start_raw = prop_any(attrs, "Start", "Start Time", "StartTime", "Start_Time")
        end_raw = prop_any(attrs, "End_", "End", "End Time", "EndTime", "End_Time")
        start_dt = parse_hms_datetime(start_raw)
        end_dt = parse_hms_datetime(end_raw)
        for ring in rings[:8]:
            coords: List[Tuple[float, float]] = []
            for pt in ring or []:
                if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                    continue
                lon = parse_float(pt[0]); lat = parse_float(pt[1])
                if lon is None or lat is None:
                    continue
                if -180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0:
                    coords.append((float(lon), float(lat)))
            if coords and coords[0] != coords[-1]:
                coords.append(coords[0])
            if len(coords) < 4:
                continue
            pid_seed = str(attrs.get("FID") or attrs.get("OBJECTID") or "") + density + json.dumps(coords[:30])
            polygons.append({
                "id": "hms-smoke-arcgis-" + hashlib.sha1(pid_seed.encode("utf-8")).hexdigest()[:16],
                "density": density,
                "coordinates": coords,
                "bbox": polygon_bbox(coords),
                "satellite": prop_any(attrs, "Satellite"),
                "start": text_clean(start_raw),
                "end": text_clean(end_raw),
                "start_utc": iso_z(start_dt),
                "end_utc": iso_z(end_dt),
                "source_url": source_url,
                "source_type": "arcgis_feature_service",
            })
    return polygons


def fetch_hms_smoke_polygons_arcgis(bbox: Tuple[float, float, float, float]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    xmin, ymin, xmax, ymax = bbox
    params = {
        "f": "json",
        "where": "1=1",
        "outFields": "FID,Satellite,Start,End_,Density,Shape__Area,Shape__Length",
        "returnGeometry": "true",
        "outSR": "4326",
        "inSR": "4326",
        "geometry": f"{xmin:.6f},{ymin:.6f},{xmax:.6f},{ymax:.6f}",
        "geometryType": "esriGeometryEnvelope",
        "spatialRel": "esriSpatialRelIntersects",
        "resultRecordCount": "2000",
    }
    url = HMS_ARCGIS_QUERY_URL + "?" + urllib.parse.urlencode(params)
    data = json.loads(http_get(url, max_bytes=25_000_000).decode("utf-8", errors="replace"))
    if data.get("error"):
        raise RuntimeError(json.dumps(data.get("error"))[:500])
    polygons = parse_arcgis_smoke_features(data, url)
    exceeded = bool(data.get("exceededTransferLimit"))
    return polygons, smoke_source_attempt("arcgis_feature_service", url, polygons, exceeded_transfer_limit=exceeded)


def fetch_hms_smoke_polygons_latest_kml() -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    raw = http_get(HMS_LATEST_SMOKE_KML_URL)
    polygons = parse_smoke_kml_bytes(raw, HMS_LATEST_SMOKE_KML_URL)
    return polygons, smoke_source_attempt("latest_kml_kmz", HMS_LATEST_SMOKE_KML_URL, polygons)


def hms_archive_url_for_date(day: dt.date) -> str:
    return f"{HMS_ARCHIVE_KML_BASE_URL}/{day:%Y}/{day:%m}/hms_smoke{day:%Y%m%d}.kml"


def filter_recent_archive_polygons(polygons: List[Dict[str, Any]], cutoff: dt.datetime, file_date: dt.date) -> Tuple[List[Dict[str, Any]], bool]:
    with_times: List[Dict[str, Any]] = []
    no_times: List[Dict[str, Any]] = []
    for poly in polygons:
        rpt = poly_report_time(poly)
        if rpt is None:
            no_times.append(poly)
        elif rpt >= cutoff:
            with_times.append(poly)
    if with_times:
        return with_times, True
    # If the archive file has no parseable report times, use file date as a fallback.
    if no_times and file_date >= cutoff.date():
        return no_times, False
    return [], bool(polygons and not no_times)


def fetch_hms_smoke_polygons_archive(lookback_hours: float) -> Tuple[List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]]]:
    now = dt.datetime.now(dt.timezone.utc)
    lookback_hours = max(1.0, float(lookback_hours or 24.0))
    cutoff = now - dt.timedelta(hours=lookback_hours)
    days_to_try = max(2, min(14, int(math.ceil(lookback_hours / 24.0)) + 3))
    attempts: List[Dict[str, Any]] = []
    best_polygons: List[Dict[str, Any]] = []
    best_attempt: Dict[str, Any] = smoke_source_attempt("archive_kml", "", [], error="No archive KML checked.")
    for offset in range(days_to_try):
        day = now.date() - dt.timedelta(days=offset)
        url = hms_archive_url_for_date(day)
        try:
            raw = http_get(url)
            polygons = parse_smoke_kml_bytes(raw, url)
            recent, used_report_times = filter_recent_archive_polygons(polygons, cutoff, day)
            latest_report = None
            for poly in recent or polygons:
                rpt = poly_report_time(poly)
                if rpt and (latest_report is None or rpt > latest_report):
                    latest_report = rpt
            attempt = smoke_source_attempt(
                "archive_kml", url, recent,
                archive_date=day.isoformat(),
                raw_polygons=len(polygons),
                recent_polygons=len(recent),
                lookback_hours=lookback_hours,
                cutoff_utc=iso_z(cutoff),
                latest_report_utc=iso_z(latest_report),
                used_report_times=used_report_times,
            )
            attempts.append(attempt)
            if recent:
                best_polygons = recent
                best_attempt = attempt
                break
        except Exception as exc:
            attempts.append(smoke_source_attempt("archive_kml", url, [], error=str(exc), archive_date=day.isoformat()))
    if best_polygons:
        latest_report = None
        oldest_report = None
        for poly in best_polygons:
            rpt = poly_report_time(poly)
            if rpt:
                latest_report = rpt if latest_report is None or rpt > latest_report else latest_report
                oldest_report = rpt if oldest_report is None or rpt < oldest_report else oldest_report
        if latest_report:
            best_attempt["fallback_age_hours"] = round(max(0.0, (now - latest_report).total_seconds() / 3600.0), 2)
        best_attempt["selected"] = True
        best_attempt["oldest_report_utc"] = iso_z(oldest_report)
        best_attempt["latest_report_utc"] = iso_z(latest_report)
    return best_polygons, best_attempt, attempts


def fetch_hms_smoke_polygons_resolved(bbox: Tuple[float, float, float, float], lookback_hours: float) -> Tuple[List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]]]:
    attempts: List[Dict[str, Any]] = []
    errors: List[str] = []
    # 1) Try the live ArcGIS Feature Service currently used by NOAA's web map.
    try:
        polygons, attempt = fetch_hms_smoke_polygons_arcgis(bbox)
        attempts.append(attempt)
        if polygons:
            attempt["selected"] = True
            return polygons, attempt, attempts
    except Exception as exc:
        errors.append(str(exc))
        attempts.append(smoke_source_attempt("arcgis_feature_service", HMS_ARCGIS_QUERY_URL, [], error=str(exc)))
    # 2) Try NOAA latest KML/KMZ, following NetworkLinks.
    try:
        polygons, attempt = fetch_hms_smoke_polygons_latest_kml()
        attempts.append(attempt)
        if polygons:
            attempt["selected"] = True
            return polygons, attempt, attempts
    except Exception as exc:
        errors.append(str(exc))
        attempts.append(smoke_source_attempt("latest_kml_kmz", HMS_LATEST_SMOKE_KML_URL, [], error=str(exc)))
    # 3) Fall back to the newest recent daily archive KML with actual polygons.
    try:
        polygons, selected_attempt, archive_attempts = fetch_hms_smoke_polygons_archive(lookback_hours)
        attempts.extend(archive_attempts)
        if polygons:
            return polygons, selected_attempt, attempts
    except Exception as exc:
        errors.append(str(exc))
        attempts.append(smoke_source_attempt("archive_kml", HMS_ARCHIVE_KML_BASE_URL, [], error=str(exc)))
    if errors and all(a.get("error") for a in attempts):
        raise RuntimeError("; ".join(errors)[:800])
    empty = smoke_source_attempt("none", "", [], live_sources_empty=True, lookback_hours=lookback_hours)
    return [], empty, attempts


def query_airnow_pm25(bbox: Tuple[float, float, float, float]) -> Tuple[List[Dict[str, Any]], str]:
    xmin, ymin, xmax, ymax = bbox
    params = {
        "f": "json",
        "where": "PM25_AQI_SORT >= 0",
        "outFields": "SiteName,StateName,Latitude,Longitude,PM25,PM25_AQI,PM25_AQI_SORT,PM25_AQI_LABEL,ValidTime,Status,MonitorType",
        "returnGeometry": "true",
        "outSR": "4326",
        "inSR": "4326",
        "geometry": f"{xmin:.6f},{ymin:.6f},{xmax:.6f},{ymax:.6f}",
        "geometryType": "esriGeometryEnvelope",
        "spatialRel": "esriSpatialRelIntersects",
        "resultRecordCount": str(MAX_AIRNOW_POINTS),
    }
    url = AIRNOW_PM25_LAYER_QUERY_URL + "?" + urllib.parse.urlencode(params)
    data = json.loads(http_get(url, max_bytes=12_000_000).decode("utf-8", errors="replace"))
    points: List[Dict[str, Any]] = []
    for feat in data.get("features") or []:
        attrs = feat.get("attributes") or {}
        geom = feat.get("geometry") or {}
        lon = parse_float(geom.get("x"))
        lat = parse_float(geom.get("y"))
        if lon is None or lat is None:
            lon = parse_float(attrs.get("Longitude"))
            lat = parse_float(attrs.get("Latitude"))
        aqi = parse_float(attrs.get("PM25_AQI_SORT"))
        if aqi is None or aqi < 0:
            aqi = parse_float(attrs.get("PM25_AQI"))
        if lon is None or lat is None or aqi is None or aqi < 0:
            continue
        points.append({
            "lat": float(lat),
            "lon": float(lon),
            "aqi": float(aqi),
            "label": str(attrs.get("PM25_AQI_LABEL") or ""),
            "site": str(attrs.get("SiteName") or ""),
            "state": str(attrs.get("StateName") or ""),
            "valid_time": attrs.get("ValidTime"),
            "status": str(attrs.get("Status") or ""),
            "monitor_type": str(attrs.get("MonitorType") or ""),
        })
    return points, url


def filter_polygons(polygons: List[Dict[str, Any]], bbox: Tuple[float, float, float, float], density_filter: str, max_polygons: int) -> List[Dict[str, Any]]:
    if SHAPELY_AVAILABLE:
        try:
            box = shapely_box(*bbox)
            kept = []
            for poly in polygons:
                if not density_allowed(poly.get("density", ""), density_filter):
                    continue
                try:
                    shp = ShapelyPolygon(poly.get("coordinates") or [])
                    if shp.is_valid and not shp.is_empty and shp.intersects(box):
                        kept.append(poly)
                except Exception:
                    if bbox_intersects(poly.get("bbox", (0,0,0,0)), bbox):
                        kept.append(poly)
            return kept[:max_polygons]
        except Exception:
            pass
    kept = [p for p in polygons if density_allowed(p.get("density", ""), density_filter) and bbox_intersects(p.get("bbox", (0,0,0,0)), bbox)]
    return kept[:max_polygons]


def cleanup_old_tile_caches(stale_seconds: int) -> None:
    try:
        cutoff = time.time() - max(3600, stale_seconds)
        for item in TILE_CACHE_DIR.iterdir():
            if item.is_dir() and item.stat().st_mtime < cutoff:
                import shutil
                shutil.rmtree(item, ignore_errors=True)
    except Exception:
        pass


def dataset_settings_hash(cfg: Dict[str, str], center_lat: float, center_lon: float) -> str:
    keys = [
        "EXTSRC_NOAA_HMS_SMOKE_RANGE_MILES",
        "EXTSRC_NOAA_HMS_SMOKE_DENSITY_FILTER",
        "EXTSRC_NOAA_HMS_SMOKE_MAX_FEATURES",
        "EXTSRC_NOAA_HMS_SMOKE_TILE_OPACITY",
        "EXTSRC_NOAA_HMS_SMOKE_DISPLAY_MODE",
        "EXTSRC_NOAA_HMS_SMOKE_ARCHIVE_LOOKBACK_HOURS",
    ]
    raw = {k: cfg.get(k, "") for k in keys}
    raw.update({"center_lat": round(center_lat, 4), "center_lon": round(center_lon, 4)})
    return hashlib.sha1(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def source_enabled(cfg: Dict[str, str]) -> bool:
    return bool_env(cfg.get("EXTERNAL_SOURCES_ENABLE", "false")) and bool_env(cfg.get("EXTSRC_NOAA_HMS_SMOKE_ENABLE", "false"))


def display_mode_from_cfg(cfg: Dict[str, str]) -> str:
    mode = str(cfg.get("EXTSRC_NOAA_HMS_SMOKE_DISPLAY_MODE", "aqi_heatmap_overlay") or "aqi_heatmap_overlay").strip().lower()
    if mode not in DISPLAY_MODES:
        return "aqi_heatmap_overlay"
    return mode


def refresh_dataset(cfg: Dict[str, str]) -> Dict[str, Any]:
    ensure_dirs()
    prefix = "EXTSRC_NOAA_HMS_SMOKE"
    update_seconds = max(300, duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "30", "0")) or 1800)
    stale_seconds = max(3600, duration_seconds(cfg, prefix, "STALE", ("0", "12", "0")) or 43200)
    if not source_enabled(cfg):
        dataset = {"state": "disabled", "message": "NOAA HMS Smoke source is disabled.", "polygons": [], "airnow_points": [], "updated_at": now_iso()}
        atomic_write_json(DATASET_FILE, dataset)
        atomic_write_json(STATUS_FILE, dataset)
        return dataset
    center_lat, center_lon, center_source = resolve_adsb_center(max_live_age_seconds=300)
    if center_lat is None or center_lon is None:
        dataset = {"state": "no-center", "message": "No EUD priority-chain or fallback center is available for NOAA HMS Smoke.", "polygons": [], "airnow_points": [], "updated_at": now_iso()}
        atomic_write_json(DATASET_FILE, dataset)
        atomic_write_json(STATUS_FILE, dataset)
        return dataset
    range_miles = float_value(cfg.get(f"{prefix}_RANGE_MILES", "400"), 400.0, 1.0, 1000.0)
    density_filter = str(cfg.get(f"{prefix}_DENSITY_FILTER", "all") or "all").strip().lower()
    max_polygons = int_value(cfg.get(f"{prefix}_MAX_FEATURES", "200"), 200, 1, 1000)
    bbox = polygon_bbox_for_range(center_lat, center_lon, range_miles)
    archive_lookback_hours = float_value(cfg.get(f"{prefix}_ARCHIVE_LOOKBACK_HOURS", "24"), 24.0, 1.0, 168.0)
    smoke_error = ""
    airnow_error = ""
    all_polygons: List[Dict[str, Any]] = []
    smoke_source: Dict[str, Any] = {}
    source_attempts: List[Dict[str, Any]] = []
    try:
        all_polygons, smoke_source, source_attempts = fetch_hms_smoke_polygons_resolved(bbox, archive_lookback_hours)
    except Exception as exc:
        smoke_error = str(exc)
    polygons = filter_polygons(all_polygons, bbox, density_filter, max_polygons) if all_polygons else []
    airnow_points: List[Dict[str, Any]] = []
    airnow_url = AIRNOW_PM25_LAYER_QUERY_URL
    try:
        airnow_points, airnow_url = query_airnow_pm25(bbox)
    except Exception as exc:
        airnow_error = str(exc)
    source_cache_key = hashlib.sha1(json.dumps(smoke_source, sort_keys=True).encode("utf-8", errors="ignore")).hexdigest()[:8] if smoke_source else "nosrc"
    dataset_key = dataset_settings_hash(cfg, center_lat, center_lon) + "-" + source_cache_key + "-v68-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M")
    state = "ready"
    if smoke_error:
        state = "smoke-fetch-error"
    elif not all_polygons:
        state = "source-empty"
    elif not polygons:
        state = "ok-no-smoke"
    elif airnow_error or not airnow_points:
        state = "smoke-only-no-aqi"
    selected_type = str(smoke_source.get("source_type") or "none")
    selected_count = int(smoke_source.get("polygons") or len(all_polygons or []))
    msg = f"NOAA HMS Smoke source: {selected_type}; source polygons: {selected_count}; polygons in range: {len(polygons)}; AirNow PM2.5 monitors in range: {len(airnow_points)}."
    if smoke_source.get("archive_date"):
        msg += f" Archive date: {smoke_source.get('archive_date')}."
    if smoke_source.get("fallback_age_hours") is not None:
        msg += f" Fallback age: {smoke_source.get('fallback_age_hours')} hours."
    if smoke_error:
        msg = f"NOAA HMS Smoke fetch failed: {smoke_error}"
    elif not all_polygons:
        msg = f"NOAA HMS live/latest/archive sources returned 0 smoke polygons inside the {archive_lookback_hours:g}-hour lookback window."
    elif airnow_error:
        msg += f" AirNow PM2.5 fetch failed: {airnow_error}"
    dataset = {
        "module": "smoke-airquality-overlay",
        "state": state,
        "message": msg,
        "updated_at": now_iso(),
        "expires_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=update_seconds)).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "stale_after": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=stale_seconds)).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "dataset_key": dataset_key,
        "center_lat": center_lat,
        "center_lon": center_lon,
        "center_source": center_source,
        "range_miles": range_miles,
        "density_filter": density_filter,
        "display_mode": display_mode_from_cfg(cfg),
        "tile_opacity": int_value(cfg.get(f"{prefix}_TILE_OPACITY", "40"), 40, 0, 100),
        "update_seconds": update_seconds,
        "stale_seconds": stale_seconds,
        "max_polygons": max_polygons,
        "archive_fallback_lookback_hours": archive_lookback_hours,
        "polygons_total_fetched": len(all_polygons),
        "polygons_in_range": len(polygons),
        "selected_source": smoke_source,
        "source_attempts": source_attempts,
        "polygons": polygons,
        "airnow_points": airnow_points,
        "airnow_points_in_range": len(airnow_points),
        "source_urls": {"noaa_hms_smoke": smoke_source.get("url") or HMS_LATEST_SMOKE_KML_URL, "airnow_pm25": airnow_url},
        "warnings": [
            "Smoke extent from NOAA HMS. Surface AQI estimated from public AirNow PM2.5 monitor points. Not an official AirNow contour product. No smoke altitude data."
        ],
    }
    atomic_write_json(DATASET_FILE, dataset)
    atomic_write_json(STATUS_FILE, {k: v for k, v in dataset.items() if k not in ("polygons", "airnow_points")})
    cleanup_old_tile_caches(stale_seconds)
    return dataset


def load_or_refresh_dataset(cfg: Dict[str, str]) -> Dict[str, Any]:
    ensure_dirs()
    prefix = "EXTSRC_NOAA_HMS_SMOKE"
    update_seconds = max(300, duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "30", "0")) or 1800)
    dataset = read_json(DATASET_FILE, {}) or {}
    try:
        age = time.time() - DATASET_FILE.stat().st_mtime
    except Exception:
        age = 999999
    if dataset and age <= update_seconds and dataset.get("state") not in ("disabled", "no-center"):
        return dataset
    return refresh_dataset(cfg)


def blank_png() -> bytes:
    if not PIL_AVAILABLE:
        return b""
    im = Image.new("RGBA", (TILE_SIZE, TILE_SIZE), (0, 0, 0, 0))
    out = io.BytesIO(); im.save(out, format="PNG"); return out.getvalue()


def png_has_nontransparent_alpha(raw: bytes) -> bool:
    if not raw or not PIL_AVAILABLE:
        return False
    try:
        im = Image.open(io.BytesIO(raw)).convert("RGBA")
        return im.getchannel("A").getextrema()[1] > 0
    except Exception:
        return False


def record_tile_result(z: int, x: int, y: int, reason: str, *, blank: bool = False, cache_hit: bool = False, rendered: bool = False, error: str = "") -> None:
    try:
        with _tile_stats_lock:
            _tile_stats["tile_request_count"] = int(_tile_stats.get("tile_request_count") or 0) + 1
            if cache_hit:
                _tile_stats["tile_cache_hit_count"] = int(_tile_stats.get("tile_cache_hit_count") or 0) + 1
            if rendered:
                _tile_stats["tile_render_count"] = int(_tile_stats.get("tile_render_count") or 0) + 1
            if blank:
                _tile_stats["tile_blank_count"] = int(_tile_stats.get("tile_blank_count") or 0) + 1
                br = dict(_tile_stats.get("blank_reasons") or {})
                br[reason] = int(br.get(reason) or 0) + 1
                _tile_stats["blank_reasons"] = br
            if error:
                _tile_stats["tile_exception_count"] = int(_tile_stats.get("tile_exception_count") or 0) + 1
            _tile_stats["last_tile"] = {"z": z, "x": x, "y": y, "reason": reason, "blank": bool(blank), "cache_hit": bool(cache_hit), "rendered": bool(rendered), "error": error, "updated_at": now_iso()}
            _tile_stats["updated_at"] = now_iso()
            snapshot = dict(_tile_stats)
        atomic_write_json(TILE_STATUS_FILE, snapshot)
    except Exception:
        pass


def smoke_airquality_tile_status() -> Dict[str, Any]:
    return read_json(TILE_STATUS_FILE, {}) or {}


def aqi_category(aqi: float) -> Tuple[str, Tuple[int, int, int]]:
    for maxv, label, rgb in AQI_COLORS:
        if aqi <= maxv:
            return label, rgb
    return "Hazardous", (126, 0, 35)


def opacity_alpha(opacity_percent: int) -> int:
    return int(255 * max(0, min(100, opacity_percent)) / 100.0)


def interpolate_rgb(a: Tuple[int, int, int], b: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, float(t)))
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t), int(a[2] + (b[2] - a[2]) * t))


def aqi_heatmap_rgb(aqi: float) -> Optional[Tuple[int, int, int]]:
    """Return AQI heatmap RGB for Yellow/Moderate and worse. Good/Green is transparent."""
    if aqi <= 50.0:
        return None
    previous_value, previous_rgb = AQI_HEATMAP_STOPS[0]
    for value, rgb in AQI_HEATMAP_STOPS[1:]:
        if aqi <= value:
            denom = max(1.0, value - previous_value)
            return interpolate_rgb(previous_rgb, rgb, (aqi - previous_value) / denom)
        previous_value, previous_rgb = value, rgb
    return AQI_HEATMAP_STOPS[-1][1]


def monitor_distance2_miles(lon: float, lat: float, monitor: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    aqi = parse_float(monitor.get("aqi"))
    if aqi is None:
        return None
    try:
        mlon = float(monitor.get("lon", 0.0))
        mlat = float(monitor.get("lat", 0.0))
    except Exception:
        return None
    cos_lat = max(0.15, math.cos(math.radians(lat)))
    dx = (lon - mlon) * 69.0 * cos_lat
    dy = (lat - mlat) * 69.0
    return dx * dx + dy * dy, float(aqi)


def estimate_aqi(lon: float, lat: float, monitors: List[Dict[str, Any]], radius_miles: float = AQI_MATCH_RADIUS_MILES) -> Optional[float]:
    """Legacy inverse-distance estimate retained for callers that need the old behavior."""
    if not monitors:
        return None
    weighted = 0.0
    weights = 0.0
    nearest_d2 = 999999.0
    nearest_aqi: Optional[float] = None
    r2 = radius_miles * radius_miles
    for m in monitors:
        info = monitor_distance2_miles(lon, lat, m)
        if info is None:
            continue
        d2, aqi = info
        if d2 < nearest_d2:
            nearest_d2 = d2
            nearest_aqi = float(aqi)
        if d2 <= r2:
            w = 1.0 / max(1.0, d2)
            weighted += float(aqi) * w
            weights += w
    if weights > 0:
        return weighted / weights
    if nearest_aqi is not None and nearest_d2 <= (radius_miles * 2.0) ** 2:
        return nearest_aqi
    return None


def estimate_aqi_gaussian(lon: float, lat: float, monitors: List[Dict[str, Any]], sigma_miles: float = HEATMAP_SIGMA_MILES, radius_miles: float = HEATMAP_RADIUS_MILES) -> Optional[float]:
    """Gaussian-kernel PM2.5 AQI surface estimate for the smoke heatmap renderer."""
    if not monitors:
        return None
    sigma2 = max(1.0, sigma_miles * sigma_miles)
    radius2 = max(sigma2, radius_miles * radius_miles)
    weighted = 0.0
    weights = 0.0
    for m in monitors:
        info = monitor_distance2_miles(lon, lat, m)
        if info is None:
            continue
        d2, aqi = info
        if d2 > radius2:
            continue
        weight = math.exp(-0.5 * d2 / sigma2)
        if weight <= 0.000001:
            continue
        weighted += float(aqi) * weight
        weights += weight
    if weights <= 0.0:
        return None
    return weighted / weights


def polygon_screen_points(poly: Dict[str, Any], z: int, x: int, y: int) -> List[Tuple[float, float]]:
    gx0 = x * TILE_SIZE
    gy0 = y * TILE_SIZE
    pts: List[Tuple[float, float]] = []
    for lon, lat in (poly.get("coordinates") or []):
        gx, gy = lonlat_to_global_pixel(z, lon, lat)
        pts.append((gx - gx0, gy - gy0))
    return pts


def polygon_representative_lonlat(poly: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    coords = poly.get("coordinates") or []
    if len(coords) < 4:
        return None
    if SHAPELY_AVAILABLE:
        try:
            shp = ShapelyPolygon(coords)
            if shp.is_valid and not shp.is_empty:
                rp = shp.representative_point()
                return float(rp.x), float(rp.y)
        except Exception:
            pass
    try:
        xmin, ymin, xmax, ymax = tuple(poly.get("bbox") or polygon_bbox(coords))
        return (float(xmin) + float(xmax)) / 2.0, (float(ymin) + float(ymax)) / 2.0
    except Exception:
        return None


def polygon_tile_representative_lonlat(poly: Dict[str, Any], tile_bbox: Tuple[float, float, float, float]) -> Optional[Tuple[float, float]]:
    """Representative lon/lat for the part of a smoke polygon that intersects this tile."""
    coords = poly.get("coordinates") or []
    if len(coords) < 4:
        return None
    xmin, ymin, xmax, ymax = tile_bbox
    if SHAPELY_AVAILABLE:
        try:
            shp = ShapelyPolygon(coords)
            clip = shp.intersection(shapely_box(xmin, ymin, xmax, ymax))
            if not clip.is_empty:
                rp = clip.representative_point()
                return float(rp.x), float(rp.y)
        except Exception:
            pass
    try:
        pxmin, pymin, pxmax, pymax = tuple(poly.get("bbox") or polygon_bbox(coords))
        ixmin = max(float(xmin), float(pxmin)); iymin = max(float(ymin), float(pymin))
        ixmax = min(float(xmax), float(pxmax)); iymax = min(float(ymax), float(pymax))
        if ixmin <= ixmax and iymin <= iymax:
            return (ixmin + ixmax) / 2.0, (iymin + iymax) / 2.0
    except Exception:
        pass
    return polygon_representative_lonlat(poly)


def aqi_for_polygon_tile(poly: Dict[str, Any], tile_bbox: Tuple[float, float, float, float], monitors: List[Dict[str, Any]]) -> Optional[float]:
    """Estimate one AQI value for a smoke polygon's current tile footprint."""
    coords = poly.get("coordinates") or []
    if len(coords) < 4 or not monitors:
        return None
    xmin, ymin, xmax, ymax = tile_bbox
    try:
        pxmin, pymin, pxmax, pymax = tuple(poly.get("bbox") or polygon_bbox(coords))
    except Exception:
        pxmin, pymin, pxmax, pymax = xmin, ymin, xmax, ymax
    candidates: List[float] = []
    shp = None
    if SHAPELY_AVAILABLE:
        try:
            shp = ShapelyPolygon(coords)
            if not shp.is_valid or shp.is_empty:
                shp = None
        except Exception:
            shp = None
    for m in monitors:
        lon = parse_float(m.get("lon")); lat = parse_float(m.get("lat")); aqi = parse_float(m.get("aqi"))
        if lon is None or lat is None or aqi is None:
            continue
        lon = float(lon); lat = float(lat)
        if not (xmin <= lon <= xmax and ymin <= lat <= ymax and float(pxmin) <= lon <= float(pxmax) and float(pymin) <= lat <= float(pymax)):
            continue
        if shp is not None:
            try:
                if not shp.covers(ShapelyPoint(lon, lat)):
                    continue
            except Exception:
                pass
        candidates.append(float(aqi))
    if candidates:
        return sum(candidates) / float(len(candidates))
    representative = polygon_tile_representative_lonlat(poly, tile_bbox)
    if representative is None:
        return None
    return estimate_aqi_gaussian(representative[0], representative[1], monitors)


def clipped_screen_polygons(poly: Dict[str, Any], z: int, x: int, y: int, tile_bbox: Tuple[float, float, float, float]) -> List[List[Tuple[float, float]]]:
    """Return screen-space rings for the portion of a polygon inside this tile.

    v68 clips smoke geometry to the tile bounds before drawing. This prevents
    square/rectangular missing tiles when a large smoke polygon covers a tile
    but all of its vertices are outside the 256x256 canvas.
    """
    coords = poly.get("coordinates") or []
    if len(coords) < 4:
        return []
    if SHAPELY_AVAILABLE:
        try:
            shp = ShapelyPolygon(coords)
            if not shp.is_valid:
                shp = shp.buffer(0)
            if shp.is_empty:
                return []
            clip = shp.intersection(shapely_box(*tile_bbox))
            if clip.is_empty:
                return []
            geoms = []
            gtype = getattr(clip, "geom_type", "")
            if gtype == "Polygon":
                geoms = [clip]
            elif gtype == "MultiPolygon":
                geoms = list(getattr(clip, "geoms", []) or [])
            else:
                # GeometryCollection: keep polygon parts only.
                geoms = [g for g in (getattr(clip, "geoms", []) or []) if getattr(g, "geom_type", "") == "Polygon"]
            rings: List[List[Tuple[float, float]]] = []
            for geom in geoms:
                exterior = list(getattr(geom, "exterior", None).coords) if getattr(geom, "exterior", None) is not None else []
                pts: List[Tuple[float, float]] = []
                gx0 = x * TILE_SIZE
                gy0 = y * TILE_SIZE
                for lon, lat in exterior:
                    gx, gy = lonlat_to_global_pixel(z, lon, lat)
                    pts.append((gx - gx0, gy - gy0))
                if len(pts) >= 3:
                    rings.append(pts)
            if rings:
                return rings
        except Exception:
            pass
    # Fallback to drawing the raw polygon when Shapely is unavailable.
    pts = polygon_screen_points(poly, z, x, y)
    return [pts] if len(pts) >= 3 else []


def render_smoke_mask(polygons: List[Dict[str, Any]], z: int, x: int, y: int) -> Tuple[Any, bool]:
    mask = Image.new("L", (TILE_SIZE, TILE_SIZE), 0)
    draw = ImageDraw.Draw(mask)
    tile_bbox = tile_lonlat_bounds(z, x, y)
    drawn = False
    for poly in polygons:
        coords = poly.get("coordinates") or []
        if len(coords) < 4:
            continue
        if not bbox_intersects(tuple(poly.get("bbox") or polygon_bbox(coords)), tile_bbox):
            continue
        for pts in clipped_screen_polygons(poly, z, x, y, tile_bbox):
            try:
                draw.polygon(pts, fill=255)
                drawn = True
            except Exception:
                pass
    if drawn:
        try:
            mask = mask.filter(ImageFilter.GaussianBlur(radius=0.6))
        except Exception:
            pass
    return mask, drawn


def filtered_monitors_for_tile(monitors: List[Dict[str, Any]], tile_bbox: Tuple[float, float, float, float]) -> List[Dict[str, Any]]:
    lon_w, lat_s, lon_e, lat_n = tile_bbox
    # Approximate four-degree buffer for Gaussian heatmap support around the tile.
    buf = 4.0
    nearby = [m for m in monitors if lon_w - buf <= float(m.get("lon", 999)) <= lon_e + buf and lat_s - buf <= float(m.get("lat", 999)) <= lat_n + buf]
    if nearby:
        return nearby
    return monitors[:300]


def render_hms_smoke_polygons_tile(dataset: Dict[str, Any], z: int, x: int, y: int, opacity_percent: int) -> bytes:
    if not PIL_AVAILABLE:
        return b""
    polygons = dataset.get("polygons") or []
    if not polygons:
        return blank_png()
    image = Image.new("RGBA", (TILE_SIZE, TILE_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image, "RGBA")
    tile_bbox = tile_lonlat_bounds(z, x, y)
    alpha_base = opacity_alpha(opacity_percent)
    drawn = False
    for poly in polygons:
        coords = poly.get("coordinates") or []
        if len(coords) < 4:
            continue
        if not bbox_intersects(tuple(poly.get("bbox") or polygon_bbox(coords)), tile_bbox):
            continue
        rgb_alpha = SMOKE_DENSITY_RGBA.get(str(poly.get("density") or "unknown").lower(), SMOKE_DENSITY_RGBA["unknown"])
        r, g, b, factor = rgb_alpha
        fill_alpha = int(alpha_base * float(factor))
        outline_alpha = min(255, int(alpha_base * 0.95))
        if fill_alpha > 0:
            for pts in clipped_screen_polygons(poly, z, x, y, tile_bbox):
                try:
                    draw.polygon(pts, fill=(r, g, b, fill_alpha), outline=(r, g, b, outline_alpha))
                    drawn = True
                except Exception:
                    pass
    if not drawn:
        return blank_png()
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def render_aqi_polygon_tile(dataset: Dict[str, Any], z: int, x: int, y: int, opacity_percent: int) -> bytes:
    if not PIL_AVAILABLE:
        return b""
    polygons = dataset.get("polygons") or []
    if not polygons:
        return blank_png()
    tile_bbox = tile_lonlat_bounds(z, x, y)
    monitors = dataset.get("airnow_points") or []
    if not monitors:
        return blank_png()
    image = Image.new("RGBA", (TILE_SIZE, TILE_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image, "RGBA")
    alpha = opacity_alpha(opacity_percent)
    drawn = False
    for poly in polygons:
        coords = poly.get("coordinates") or []
        if len(coords) < 4:
            continue
        if not bbox_intersects(tuple(poly.get("bbox") or polygon_bbox(coords)), tile_bbox):
            continue
        aqi = aqi_for_polygon_tile(poly, tile_bbox, monitors)
        if aqi is None:
            continue
        rgb = aqi_heatmap_rgb(float(aqi))
        if rgb is None:
            continue
        for pts in clipped_screen_polygons(poly, z, x, y, tile_bbox):
            try:
                draw.polygon(pts, fill=(rgb[0], rgb[1], rgb[2], alpha), outline=(rgb[0], rgb[1], rgb[2], min(255, int(alpha * 1.15))))
                drawn = True
            except Exception:
                pass
    if not drawn:
        return blank_png()
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def render_heatmap_tile(dataset: Dict[str, Any], z: int, x: int, y: int, opacity_percent: int) -> bytes:
    if not PIL_AVAILABLE:
        return b""
    polygons = dataset.get("polygons") or []
    if not polygons:
        return blank_png()
    mask, has_smoke = render_smoke_mask(polygons, z, x, y)
    if not has_smoke:
        return blank_png()
    monitors = filtered_monitors_for_tile(dataset.get("airnow_points") or [], tile_lonlat_bounds(z, x, y))
    if not monitors:
        return blank_png()
    low = HEATMAP_SAMPLE_SIZE
    alpha = opacity_alpha(opacity_percent)
    low_img = Image.new("RGBA", (low, low), (0, 0, 0, 0))
    low_pix = low_img.load()
    try:
        low_mask = mask.resize((low, low), Image.Resampling.NEAREST)
    except Exception:
        low_mask = mask.resize((low, low))
    low_mask_pix = low_mask.load()
    gx0 = x * TILE_SIZE
    gy0 = y * TILE_SIZE
    scale = TILE_SIZE / float(low)
    for py in range(low):
        for px in range(low):
            if low_mask_pix[px, py] <= 0:
                continue
            gx = gx0 + (px + 0.5) * scale
            gy = gy0 + (py + 0.5) * scale
            lon, lat = pixel_to_lonlat(z, gx, gy)
            aqi = estimate_aqi_gaussian(lon, lat, monitors)
            if aqi is None:
                continue
            rgb = aqi_heatmap_rgb(float(aqi))
            if rgb is None:
                continue
            low_pix[px, py] = (rgb[0], rgb[1], rgb[2], alpha)
    try:
        heat = low_img.resize((TILE_SIZE, TILE_SIZE), Image.Resampling.BILINEAR)
    except Exception:
        heat = low_img.resize((TILE_SIZE, TILE_SIZE))
    try:
        heat = heat.filter(ImageFilter.GaussianBlur(radius=0.8))
    except Exception:
        pass
    # Apply smoke mask as final alpha, preserving transparent outside smoke plumes.
    r, g, b, a = heat.split()
    a_pix = a.load(); m_pix = mask.load()
    nonempty = False
    for yy in range(TILE_SIZE):
        for xx in range(TILE_SIZE):
            av = int(a_pix[xx, yy] * (m_pix[xx, yy] / 255.0))
            a_pix[xx, yy] = av
            if av:
                nonempty = True
    if not nonempty:
        return blank_png()
    heat.putalpha(a)
    out = io.BytesIO()
    heat.save(out, format="PNG", optimize=True)
    return out.getvalue()


def render_overlay_tile(dataset: Dict[str, Any], z: int, x: int, y: int, opacity_percent: int, display_mode: str) -> bytes:
    if display_mode == "hms_smoke_polygons":
        return render_hms_smoke_polygons_tile(dataset, z, x, y, opacity_percent)
    if display_mode == "aqi_polygon_color":
        return render_aqi_polygon_tile(dataset, z, x, y, opacity_percent)
    return render_heatmap_tile(dataset, z, x, y, opacity_percent)


def tile_cache_path(dataset: Dict[str, Any], z: int, x: int, y: int, opacity: int, display_mode: str) -> Path:
    key = str(dataset.get("dataset_key") or "dataset") + f"-v68-{display_mode}-op{opacity}"
    return TILE_CACHE_DIR / key / str(z) / str(x) / f"{y}.png"


def scale_parent_overlay_tile(z: int, x: int, y: int) -> bytes:
    if z <= SMOKE_TILE_ZOOM_MAX:
        return blank_png()
    try:
        scale = 2 ** (z - SMOKE_TILE_ZOOM_MAX)
        parent_x = x // scale
        parent_y = y // scale
        local_x = x % scale
        local_y = y % scale
        parent_raw = smoke_airquality_tile(SMOKE_TILE_ZOOM_MAX, parent_x, parent_y)
        if not parent_raw:
            return blank_png()
        parent = Image.open(io.BytesIO(parent_raw)).convert("RGBA").resize((TILE_SIZE, TILE_SIZE))
        left = int(local_x * TILE_SIZE / scale)
        top = int(local_y * TILE_SIZE / scale)
        right = max(left + 1, int((local_x + 1) * TILE_SIZE / scale))
        bottom = max(top + 1, int((local_y + 1) * TILE_SIZE / scale))
        crop = parent.crop((left, top, min(TILE_SIZE, right), min(TILE_SIZE, bottom)))
        try:
            resample = Image.Resampling.NEAREST
        except Exception:
            resample = Image.NEAREST
        scaled = crop.resize((TILE_SIZE, TILE_SIZE), resample)
        out = io.BytesIO()
        scaled.save(out, format="PNG", optimize=True)
        return out.getvalue()
    except Exception as exc:
        record_tile_result(z, x, y, "parent-scale-exception", blank=True, error=str(exc))
        return blank_png()


def smoke_airquality_tile(z: int, x: int, y: int) -> bytes:
    if z < SMOKE_TILE_ZOOM_MIN or z > 22 or x < 0 or y < 0 or x >= 2 ** z or y >= 2 ** z:
        record_tile_result(z, x, y, "outside-smoke-zoom-range-or-invalid", blank=True)
        return blank_png()
    cfg = parse_env(EXTERNAL_ENV)
    if not source_enabled(cfg):
        record_tile_result(z, x, y, "source-disabled", blank=True)
        return blank_png()
    dataset = load_or_refresh_dataset(cfg)
    if dataset.get("state") in ("disabled", "no-center", "smoke-fetch-error"):
        record_tile_result(z, x, y, f"dataset-state-{dataset.get('state')}", blank=True)
        return blank_png()
    opacity = int_value(cfg.get("EXTSRC_NOAA_HMS_SMOKE_TILE_OPACITY", dataset.get("tile_opacity", 40)), 40, 0, 100)
    display_mode = display_mode_from_cfg(cfg)
    path = tile_cache_path(dataset, z, x, y, opacity, display_mode)
    try:
        if path.exists():
            raw = path.read_bytes()
            record_tile_result(z, x, y, "cache-hit", blank=not png_has_nontransparent_alpha(raw), cache_hit=True)
            return raw
    except Exception:
        pass
    try:
        if z > SMOKE_TILE_ZOOM_MAX:
            raw = scale_parent_overlay_tile(z, x, y)
        else:
            raw = render_overlay_tile(dataset, z, x, y, opacity, display_mode)
        has_alpha = png_has_nontransparent_alpha(raw)
        # v68 intentionally does not cache fully transparent overlay tiles.
        # This prevents stale square/rectangular holes after temporary source or render failures.
        if has_alpha:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
            except Exception:
                pass
        record_tile_result(z, x, y, "rendered" if has_alpha else "rendered-transparent", blank=not has_alpha, rendered=True)
        return raw
    except Exception as exc:
        record_tile_result(z, x, y, "render-exception", blank=True, error=str(exc))
        return blank_png()



def smoke_airquality_cache_token() -> str:
    ensure_dirs()
    try:
        token = CACHE_TOKEN_FILE.read_text(errors="replace").strip()
        if token:
            return re.sub(r"[^A-Za-z0-9_.-]", "", token)[:64] or "v68"
    except Exception:
        pass
    token = "v68-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S")
    try:
        CACHE_TOKEN_FILE.write_text(token + "\n")
    except Exception:
        pass
    return token


def bump_smoke_airquality_cache_token(reason: str = "manual") -> str:
    ensure_dirs()
    seed = f"{reason}-{time.time()}-{os.getpid()}"
    token = "v68-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]
    try:
        CACHE_TOKEN_FILE.write_text(token + "\n")
    except Exception:
        pass
    return token


def smoke_airquality_clear_cache(reason: str = "manual") -> Dict[str, Any]:
    ensure_dirs()
    removed: Dict[str, Any] = {"tile_cache_dirs": 0, "files": 0}
    try:
        if TILE_CACHE_DIR.exists():
            for item in list(TILE_CACHE_DIR.iterdir()):
                if item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                    removed["tile_cache_dirs"] += 1
                elif item.is_file():
                    item.unlink(missing_ok=True)
                    removed["files"] += 1
    except Exception as exc:
        removed["tile_cache_error"] = str(exc)
    for path in (DATASET_FILE, STATUS_FILE):
        try:
            if path.exists():
                path.unlink()
                removed["files"] += 1
        except Exception as exc:
            removed[str(path)] = str(exc)
    token = bump_smoke_airquality_cache_token(reason)
    status = {
        "module": "smoke-airquality-overlay",
        "state": "cache-cleared",
        "message": "NOAA HMS Smoke / AirNow cache cleared. The next tile request will fetch a fresh dataset.",
        "updated_at": now_iso(),
        "cache_token": token,
        "removed": removed,
    }
    try:
        atomic_write_json(STATUS_FILE, status)
    except Exception:
        pass
    return status


def smoke_airquality_status() -> Dict[str, Any]:
    ensure_dirs()
    return read_json(STATUS_FILE, {}) or {"state": "not-ready", "message": "Smoke/AirQuality overlay has not fetched data yet."}
