#!/usr/bin/env python3
"""TAK Gateway External Sources runtime.

v45 keeps the working NWS Weather Alerts and NIFC/WFIGS Fire Perimeters
adapters and corrects the live NASA FIRMS heat-detection marker rendering after v44. NWS and
NIFC use ATAK-compatible u-d-f closed-ring polygon rendering; FIRMS publishes
stable heat-detection point detections with confidence styling and operator
remarks.
"""
from __future__ import annotations

import base64
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import math
import os
import random
import re
import socket
import subprocess
import sys
import fcntl
import ssl
import struct
import time
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from typing import Dict, Any, Tuple, List, Optional, Iterable
from contextlib import contextmanager
from pathlib import Path

try:
    import shapely as shapely_module
    from shapely.geometry import Polygon as ShapelyPolygon
    from shapely.geometry import MultiPolygon as ShapelyMultiPolygon
    from shapely.geometry import GeometryCollection as ShapelyGeometryCollection
    from shapely.geometry import Point as ShapelyPoint
    from shapely.geometry import box as shapely_box
    from shapely.geometry import shape as shapely_shape
    from shapely.geometry import mapping as shapely_mapping
    from shapely.ops import unary_union as shapely_unary_union
    from shapely.ops import transform as shapely_transform
    from shapely.ops import triangulate as shapely_triangulate
    try:
        from shapely.validation import make_valid as shapely_make_valid
    except Exception:
        shapely_make_valid = None
    try:
        from shapely.prepared import prep as shapely_prepare
    except Exception:
        shapely_prepare = None
    shapely_coverage_is_valid = getattr(shapely_module, "coverage_is_valid", None)
    shapely_coverage_invalid_edges = getattr(shapely_module, "coverage_invalid_edges", None)
    SHAPELY_GEOS_VERSION = str(getattr(shapely_module, "geos_version_string", "") or "")
    SHAPELY_VERSION = str(getattr(shapely_module, "__version__", "") or "")
    SHAPELY_AVAILABLE = True
    SHAPELY_IMPORT_ERROR = ""
except Exception as exc:  # pragma: no cover - exercised on systems missing python3-shapely
    shapely_module = None
    ShapelyPolygon = None
    ShapelyMultiPolygon = None
    ShapelyGeometryCollection = None
    ShapelyPoint = None
    shapely_box = None
    shapely_shape = None
    shapely_mapping = None
    shapely_unary_union = None
    shapely_transform = None
    shapely_triangulate = None
    shapely_make_valid = None
    shapely_prepare = None
    shapely_coverage_is_valid = None
    shapely_coverage_invalid_edges = None
    SHAPELY_GEOS_VERSION = ""
    SHAPELY_VERSION = ""
    SHAPELY_AVAILABLE = False
    SHAPELY_IMPORT_ERROR = str(exc)

from tak_gateway_geos314 import GEOS_MERGE_MIN_INDEX, get_geos314_runtime
from tak_gateway_nws_raster_fabric import (
    NUMPY_AVAILABLE as NWS_NUMPY_AVAILABLE,
    NUMPY_IMPORT_ERROR as NWS_NUMPY_IMPORT_ERROR,
    build_shared_gaussian_fabric,
)

from tak_gateway_ais_fusion import (AisFusionState, SimpleAisWebSocket, POSITION_TYPES, STATIC_TYPES, event_epoch, valid_mmsi)
from tak_gateway_priority_chain import source_uses_priority

from tak_gateway_runtime_common import (
    ETC_DIR,
    STATE_DIR,
    LOG_DIR,
    CORE_ENV,
    ensure_runtime_dirs,
    parse_env,
    bool_env,
    atomic_write_json,
    read_json,
    now_iso,
    cot_stale_time,
    resolve_adsb_center,
    send_to_direct_feed,
    send_to_tak_server,
    parse_float,
    xml_attr,
    xml_text,
    read_ais_watchlist,
    normalize_ais_watchlist_entry,
)

EXTERNAL_ENV = ETC_DIR / "external-sources.env"
EXTERNAL_STATUS = STATE_DIR / "external-sources-status.json"
AIS_LIVE_STATE = STATE_DIR / "ais-vessel-live-state.json"
AIS_CONNECTION_STATE = STATE_DIR / "ais-connection-state.json"
AIS_VESSEL_CACHE_STATE = STATE_DIR / "ais-vessel-cache.json"
NWS_ZONE_CACHE_DIR = STATE_DIR / "nws-zone-cache"
LOG_FILE = LOG_DIR / "external-sources.log"

EXTERNAL_WORKER_DIR = STATE_DIR / "external-source-workers"
EXTERNAL_UID_LOCK_FILE = STATE_DIR / ".external-source-uids.lock"
GATEWAY_DATA_LOCK_FILE = STATE_DIR / ".gateway-data.lock"
WORKER_COORDINATOR_HEARTBEAT_SECONDS = 2.0
NIFC_FETCH_ATTEMPTS = 3
NIFC_SEND_ATTEMPTS = 3
NIFC_EMPTY_CONFIRM_ATTEMPTS = 3
NIFC_MAX_TRANSPORT_COMPONENTS_PER_INCIDENT = 64
NIFC_MAX_TRANSPORT_COMPONENTS_PER_CYCLE = 512
NIFC_MAX_TRANSPORT_VERTICES_PER_CYCLE = 60000
NIFC_LKG_FILE = STATE_DIR / "nifc-last-known-good.json"
NIFC_EMPTY_STATE_FILE = STATE_DIR / "nifc-empty-confirmation.json"
NIFC_SOURCE_TIMESTAMP_FIELDS = (
    ("poly_PolygonDateTime", "polygon-date-time"),
    ("poly_DateCurrent", "polygon-date-current"),
    ("attr_ModifiedOnDateTime_dt", "attribute-modified-fallback"),
)
NIFC_UNDATED_COVERAGE_MAX_RATIO = 0.25
NIFC_FUTURE_TIMESTAMP_TOLERANCE_SECONDS = 86400

_WORKER_MODE = False
_WORKER_SOURCE_ID = ""
_GATEWAY_DATA_PENDING_COTS: List[str] = []
_GATEWAY_DATA_PENDING_NIFC_FEATURES: Optional[List[Dict[str, Any]]] = None
_CYCLE_FETCH_SECONDS = 0.0
_CYCLE_PUBLICATION_SECONDS = 0.0

NWS_ACTIVE_ALERTS_URL = "https://api.weather.gov/alerts/active"
USGS_EARTHQUAKES_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
USGS_MAX_RADIUS_KM = 20001.6
NWS_USER_AGENT = "TAK-Gateway/i192 ExternalSources (local TAK Gateway public release)"
NWS_ACCEPT = "application/geo+json, application/ld+json;q=0.9, application/json;q=0.8"

NIFC_WFIGS_PERIMETERS_URL = "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/WFIGS_Interagency_Perimeters_Current/FeatureServer/0/query"
NIFC_RANGE_CAP_MILES = 1000.0
NIFC_GEOMETRY_PRECISION = 5
NIFC_ARCGIS_MAX_RECORD_COUNT = 2000
NIFC_NEARBY_LABEL_DISTANCE_METERS = 300.0
NIFC_MIN_COMPONENT_ACRES = 10.0
NIFC_SQ_METERS_PER_ACRE = 4046.8564224
NIFC_EARTH_RADIUS_METERS = 6371008.8
NIFC_OUT_FIELDS = ",".join([
    "OBJECTID", "GlobalID",
    "poly_IncidentName", "poly_GISAcres", "poly_PolygonDateTime", "poly_DateCurrent", "poly_IRWINID", "poly_Source",
    "attr_IrwinID", "attr_IncidentName", "attr_IncidentSize", "attr_PercentContained",
    "attr_FireDiscoveryDateTime", "attr_IncidentTypeCategory", "attr_POOState",
    "attr_ModifiedOnDateTime_dt", "attr_Source", "attr_UniqueFireIdentifier",
])

NIFC_FIRE_COLORS = {
    "WF": {"label": "Wildfire", "stroke_argb": "-65536", "fill_alpha": 64},
    "RX": {"label": "Prescribed Fire", "stroke_argb": "-23296", "fill_alpha": 56},
}

# 95 percent transparent means 5 percent opaque. Android/TAK ARGB alpha is
# 0-255, so 0.05 * 255 ~= 13.
NWS_ALERT_FILL_ALPHA = 13
NWS_OVERLAP_MERGE_THRESHOLD = 0.80

# i179 selectable-extent domain-separated source-coverage pipeline. Zone/county alerts are rebuilt
# from the NWS affectedZones fabric. A private GEOS 3.14.1 C runtime performs
# CoverageCleaner and coverage-aware simplification in local metric units before
# the final shared Gaussian raster display fabric is generated.
NWS_COVERAGE_SCOPE = "nws_external_source_only"
NWS_COVERAGE_CACHE_VERSION = "nws-coverage-v12"
# Pre-i179 cache content may contain a different raster-cell or polygon-extent profile, or unbounded
# full-zone geometry and must not be reused by the configurable-cell pipeline.
NWS_COVERAGE_CACHE_COMPATIBLE_VERSIONS = frozenset({NWS_COVERAGE_CACHE_VERSION})
NWS_COVERAGE_LAST_GOOD_FILE = STATE_DIR / "nws-coverage-last-good.json"
NWS_COVERAGE_LEGACY_CACHE_FILES = (
    STATE_DIR / "nws-coverage-last-good-i166.json",
    STATE_DIR / "nws-coverage-last-good-i165.json",
)
NWS_COVERAGE_MIN_FRAGMENT_AREA_SQ_METERS = 25_000.0
NWS_COVERAGE_FINAL_OVERLAP_TOLERANCE_SQ_METERS = 1.0
NWS_COVERAGE_INTERNAL_SIMPLIFY_METERS = 100.0
NWS_COVERAGE_SHARED_BORDER_MIN_METERS = 50.0
# Canonical NWS zones occasionally carry slightly non-identical copies of the
# same boundary. Treat long, near-coincident same-hazard edges as one boundary
# without bridging real gaps. The distance tolerance is intentionally no larger
# than the existing NWS coverage snap distance, and a substantial shared edge is
# required before any seam is closed.
NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS = 100.0
NWS_COVERAGE_NEAR_SHARED_BORDER_MIN_METERS = 500.0
NWS_COVERAGE_SNAP_METERS = 100.0
NWS_COVERAGE_GAP_MAX_METERS = 18_000.0

# i179 selectable-extent continuous-contour cartographic display fabric. The operator selects the
# final output-cell preset; TAK Gateway derives base-grid, supersampling, and
# Gaussian sigma so the physical smoothing distance remains about 750 meters.
NWS_RASTER_FABRIC_PRESETS: Dict[int, Dict[str, Any]] = {
    125: {"base_cell_meters": 500.0, "supersample": 4, "gaussian_sigma": 1.5, "label": "Highest Detail"},
    200: {"base_cell_meters": 600.0, "supersample": 3, "gaussian_sigma": 1.25, "label": "High Detail"},
    250: {"base_cell_meters": 500.0, "supersample": 2, "gaussian_sigma": 1.5, "label": "Balanced Detail"},
    300: {"base_cell_meters": 600.0, "supersample": 2, "gaussian_sigma": 1.25, "label": "Recommended"},
    500: {"base_cell_meters": 500.0, "supersample": 1, "gaussian_sigma": 1.5, "label": "Fastest"},
}
NWS_RASTER_FABRIC_DEFAULT_OUTPUT_CELL_METERS = 300
NWS_RASTER_FABRIC_BASE_CELL_METERS = 600.0
NWS_RASTER_FABRIC_SUPERSAMPLE = 2
NWS_RASTER_FABRIC_OUTPUT_CELL_METERS = 300.0
NWS_RASTER_FABRIC_GAUSSIAN_SIGMA = 1.25
NWS_RASTER_FABRIC_OCCUPANCY_THRESHOLD = 0.43
NWS_RASTER_FABRIC_GAP_CLOSE_ITERATIONS = 2
NWS_RASTER_FABRIC_HOLE_MAX_SQ_METERS = 100_000_000.0
NWS_RASTER_FABRIC_MIN_COMPONENT_SQ_METERS = 250_000.0
NWS_RASTER_FABRIC_MAX_FINE_CELLS = 45_000_000
# Clip selected NWS geometry to the configured EUD range plus the complete
# Gaussian influence halo before clustering. The exact output mask uses the
# same circle so the rectangular grid cannot publish beyond this boundary.
NWS_RASTER_FABRIC_RANGE_HALO_METERS = max(
    3000.0,
    NWS_RASTER_FABRIC_BASE_CELL_METERS
    * (math.ceil(3.0 * NWS_RASTER_FABRIC_GAUSSIAN_SIGMA) + 1.0),
)
NWS_RASTER_FABRIC_RANGE_MASK_RESOLUTION = 96

NWS_POLYGON_EXTENT_CLIP_RANGE = "clip-range"
NWS_POLYGON_EXTENT_FULL_ORIGINAL = "full-original"
NWS_POLYGON_EXTENT_MODES = frozenset({
    NWS_POLYGON_EXTENT_CLIP_RANGE,
    NWS_POLYGON_EXTENT_FULL_ORIGINAL,
})
# Full-shape mode can include very large forecast or marine zones. This limit is
# applied before allocating raster arrays; over-limit clusters use validated
# exclusive vector fallback without blocking other external sources.
NWS_RASTER_FABRIC_FULL_SHAPE_MAX_FINE_CELLS = 12_000_000


def normalize_nws_polygon_extent_mode(value: Any) -> str:
    mode = str(value or "").strip().lower()
    return mode if mode in NWS_POLYGON_EXTENT_MODES else NWS_POLYGON_EXTENT_CLIP_RANGE


def nws_coverage_pipeline_name(extent_mode: Any) -> str:
    mode = normalize_nws_polygon_extent_mode(extent_mode)
    prefix = "range-clipped" if mode == NWS_POLYGON_EXTENT_CLIP_RANGE else "full-original-shape"
    return f"{prefix}-domain-separated-clustered-shared-gaussian-raster-fabric-private-geos314"


def nws_raster_fabric_profile(value: Any = None) -> Dict[str, Any]:
    """Return a validated raster preset with a consistent physical blur scale."""
    try:
        output_cell = int(round(float(value)))
    except Exception:
        output_cell = NWS_RASTER_FABRIC_DEFAULT_OUTPUT_CELL_METERS
    if output_cell not in NWS_RASTER_FABRIC_PRESETS:
        output_cell = NWS_RASTER_FABRIC_DEFAULT_OUTPUT_CELL_METERS
    preset = dict(NWS_RASTER_FABRIC_PRESETS[output_cell])
    preset["output_cell_meters"] = float(output_cell)
    preset["output_cell_meters_int"] = int(output_cell)
    preset["relative_workload_percent"] = round((125.0 / float(output_cell)) ** 2 * 100.0, 1)
    preset["physical_sigma_meters"] = float(preset["base_cell_meters"]) * float(preset["gaussian_sigma"])
    preset["range_halo_meters"] = max(
        3000.0,
        float(preset["base_cell_meters"])
        * (math.ceil(3.0 * float(preset["gaussian_sigma"])) + 1.0),
    )
    return preset


def nws_raster_fabric_profile_from_result(result: Dict[str, Any]) -> Dict[str, Any]:
    return nws_raster_fabric_profile(
        result.get("coverage_raster_fabric_output_cell_meters")
        or NWS_RASTER_FABRIC_DEFAULT_OUTPUT_CELL_METERS
    )

# NWS marine UGC prefixes. Marine and terrestrial forecast-zone fabrics may
# touch at the shoreline but must never be cleaned or unioned as one coverage.
NWS_MARINE_UGC_PREFIXES = frozenset({
    "AM", "AN", "GM", "LC", "LE", "LH", "LM", "LO", "LS",
    "PH", "PK", "PM", "PZ",
})

# Events whose CAP geometry is normally a genuine storm/freeform warning
# polygon. Other alerts with affectedZones are rebuilt from the canonical NWS
# zone/county fabric even when the alert feed also includes generalized direct
# geometry.
NWS_STORM_POLYGON_EVENT_TERMS = (
    "tornado warning",
    "severe thunderstorm warning",
    "flash flood warning",
    "special marine warning",
    "snow squall warning",
    "extreme wind warning",
    "dust storm warning",
)

NASA_FIRMS_AREA_CSV_URL = "https://firms.modaps.eosdis.nasa.gov/api/area/csv"
NASA_FIRMS_RANGE_CAP_MILES = 1000.0
NASA_FIRMS_TRANSACTION_LIMIT_NOTE = "NASA FIRMS MAP_KEY usage is limited to 5000 transactions per 10-minute interval; larger requests may count as multiple transactions."
NASA_FIRMS_ALLOWED_SENSORS = ("VIIRS_NOAA20_NRT", "VIIRS_NOAA21_NRT", "VIIRS_SNPP_NRT", "MODIS_NRT")
NASA_FIRMS_DEFAULT_SENSOR = "VIIRS_NOAA20_NRT"
NASA_FIRMS_CONFIDENCE_ORDER = {"low": 0, "nominal": 1, "high": 2}
NASA_FIRMS_COLORS = {
    "low": {"label": "Low", "type": "b-m-p-s-m", "argb": "-8388480", "hex": "#800080"},
    "nominal": {"label": "Nominal", "type": "b-m-p-s-m", "argb": "-8388480", "hex": "#800080"},
    "high": {"label": "High", "type": "b-m-p-s-m", "argb": "-8388480", "hex": "#800080"},
}

NOAA_HMS_SMOKE_KML_URL = "https://www.ospo.noaa.gov/Products/land/hms/data/latest_smoke_final.kml"
AIRNOW_PM25_LAYER_URL = "https://services.arcgis.com/cJ9YHowT8TU7DUyn/arcgis/rest/services/Air%20Now%20Current%20Monitor%20Data%20Public/FeatureServer/0"

NHC_CURRENT_STORMS_URL = "https://www.nhc.noaa.gov/CurrentStorms.json"
NHC_STATUS_FILE = STATE_DIR / "nhc-tropical" / "status.json"
NHC_CACHE_DIR = STATE_DIR / "nhc-tropical" / "cache"
NHC_LIFECYCLE_CLEANUP_STATE = STATE_DIR / "nhc-tropical" / "lifecycle-cleanup-i160.json"
NHC_LIFECYCLE_CLEANUP_VERSION = "i160"
NHC_MAX_PRODUCT_URLS_PER_STORM = 8
NHC_MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
NHC_ALLOWED_BASIN_CODES = ("AL", "EP", "CP")
NHC_CLASS_COLORS = {
    "major hurricane": {"argb": "-65281", "hex": "#FF00FF", "label": "Major Hurricane"},
    "hurricane": {"argb": "-65536", "hex": "#FF0000", "label": "Hurricane"},
    "tropical storm": {"argb": "-23296", "hex": "#FFA500", "label": "Tropical Storm"},
    "tropical depression": {"argb": "-256", "hex": "#FFFF00", "label": "Tropical Depression"},
    "potential tropical cyclone": {"argb": "-16711681", "hex": "#00FFFF", "label": "Potential Tropical Cyclone"},
    "post-tropical cyclone": {"argb": "-8355712", "hex": "#808080", "label": "Post-Tropical Cyclone"},
    "default": {"argb": "-23296", "hex": "#FFA500", "label": "Tropical Cyclone"},
}
# NHC i150 rounded arrival-time swath styling. Official NHC advisory track and
# 34-kt radii are rendered as expanding circular-buffer bands with curved time
# contours, avoiding all trapezoid and straight-edged corridor geometry.
NHC_FORECAST_POINT_ARGB = "-65536"
NHC_FORECAST_POINT_HEX = "#FF0000"
# Muted blue-gray (#A7B7C6), signed ARGB.
NHC_CONE_STROKE_ARGB = "-5785658"
NHC_CONE_FILL_ALPHA = 51  # 80% transparent (20% opaque)
NHC_CONE_SEGMENT_ARGB = "-3026479"  # light blue-gray
NHC_WIND_RADII_COLORS = {
    34: {"label": "39 mph Tropical-Storm-Force Winds", "stroke_argb": "-11281435", "fill_alpha": 0},
    50: {"label": "58 mph Strong Tropical-Storm-Force Winds", "stroke_argb": "-106667", "fill_alpha": 0},
    64: {"label": "74 mph Hurricane-Force Winds", "stroke_argb": "-1340654", "fill_alpha": 0},
}
NHC_NM_TO_MILES = 1.150779448
NHC_KT_TO_MPH = 1.150779448
NHC_TOA_FILL_ALPHA = 51  # 80% transparent
NHC_TOA_STROKE_ALPHA = 230
NHC_TOA_FALLBACK_RGB = [
    0x1E3A8A,  # dark blue outer
    0x2563EB,  # medium blue
    0x38BDF8,  # light blue
    0xF4D03F,  # yellow
    0xF39C35,  # orange
    0xE64A35,  # red-orange
    0xC62828,  # red
    0x7F1D1D,  # dark red core
]

AISSTREAM_WS_URL = "wss://stream.aisstream.io/v0/stream"
AISSTREAM_HOST = "stream.aisstream.io"
AISSTREAM_PATH = "/v0/stream"
AIS_RANGE_CAP_MILES = 500.0
AIS_VESSEL_COT_TYPE_DEFAULT = "a-n-S-X-M"
AIS_RETRY_BASE_SECONDS = 60
AIS_RETRY_MAX_SECONDS = 1800

AIS_FILTER_ALIASES = {
    "": "all",
    "all": "all",
    "none": "none",
    "off": "none",
    "merchant": "merchant",
    "cargo": "cargo",
    "oil": "oil",
    "tanker": "oil",
    "oiltanker": "oil",
    "oil_tanker": "oil",
    "passenger": "passenger",
    "ferry": "ferry",
    "fishing": "fishing",
    "trawler": "trawler",
    "drifter": "drifter",
    "dredge": "dredge",
    "tug": "tug",
    "towing": "towing",
    "law": "law",
    "le": "law",
    "lawenforcement": "law",
    "law_enforcement": "law",
    "leisure": "leisure",
    "hovercraft": "hovercraft",
}
AIS_FILTER_ORDER = ("merchant", "cargo", "oil", "passenger", "ferry", "fishing", "trawler", "drifter", "dredge", "tug", "towing", "law", "leisure", "hovercraft")
AIS_FILTER_LABELS = {
    "all": "All",
    "none": "None",
    "merchant": "Merchant",
    "cargo": "Cargo",
    "oil": "Oil Tanker",
    "passenger": "Passenger",
    "ferry": "Ferry",
    "fishing": "Fishing",
    "trawler": "Trawler",
    "drifter": "Drifter",
    "dredge": "Dredge",
    "tug": "Tug",
    "towing": "Towing Vessel",
    "law": "Law Enforcement Vessel",
    "leisure": "Leisure Craft",
    "hovercraft": "Hovercraft",
}


def normalize_ais_filter(value: Any) -> str:
    text = str(value or "all").strip().lower().replace("-", "_").replace(" ", "_")
    return AIS_FILTER_ALIASES.get(text, "")


def normalize_ais_filter_values(value: Any) -> List[str]:
    """Return canonical AIS filter values. ["all"] means no filtering; [] means no vessel types selected."""
    if isinstance(value, (list, tuple, set)):
        raw_parts = []
        for item in value:
            raw_parts.extend(str(item or "").replace(";", ",").split(","))
    else:
        raw_parts = str(value if value is not None else "all").replace(";", ",").split(",")
    selected: List[str] = []
    explicit_none = False
    for part in raw_parts:
        canonical = normalize_ais_filter(part)
        if canonical == "all":
            return ["all"]
        if canonical == "none":
            explicit_none = True
            continue
        if canonical and canonical not in selected:
            selected.append(canonical)
    if selected:
        ordered = [key for key in AIS_FILTER_ORDER if key in selected]
        ordered.extend([key for key in selected if key not in ordered])
        return ordered
    if explicit_none:
        return []
    return ["all"]


def ais_filter_storage_value(value: Any) -> str:
    selected = normalize_ais_filter_values(value)
    if selected == ["all"]:
        return "all"
    if not selected:
        return "none"
    return ",".join(selected)


def ais_filter_label_text(value: Any) -> str:
    selected = normalize_ais_filter_values(value)
    if selected == ["all"]:
        return "All"
    if not selected:
        return "None"
    labels = [AIS_FILTER_LABELS.get(key, key) for key in selected]
    return ", ".join(labels)


def ais_filter_options_text() -> str:
    return "all, none, merchant, cargo, oil/tanker/oiltanker, passenger, ferry, fishing, trawler, drifter, dredge, tug, towing, law/le/lawenforcement, leisure, hovercraft"
AIS_VESSEL_SYMBOL_DEFAULT = "neutral-merchant-vessel"
AISSTREAM_FILTER_MESSAGE_TYPES = ["PositionReport", "StandardClassBPositionReport", "ExtendedClassBPositionReport", "ShipStaticData", "StaticDataReport"]
OPENWATERS_WS_HOST = "ais.openwaters.io"
OPENWATERS_WS_PATH = "/v1/stream"
OPENWATERS_WS_URL = "wss://ais.openwaters.io/v1/stream"
# AIS vessels use neutral sea-surface MIL-STD role symbols. Merchant is the
# default when AIS static/voyage data is missing or not more specific.
# Do not add Spot Map usericon or color overrides here; ATAK should render
# the ship/vessel icon from the CoT type.


SOURCE_DEFS = [
    {
        "id": "usgs_earthquakes",
        "name": "USGS Earthquakes",
        "prefix": "EXTSRC_USGS_EARTHQUAKES",
        "kind": "point",
        "planned": "Live USGS GeoJSON earthquake point adapter with magnitude-sized/severity point markers",
        "defaults": {
            "range_miles": "250",
            "update": ("0", "0", "5", "0"),
            "stale": ("1", "0", "0"),
            "max_features": "100",
            "extra": {"minimum_magnitude": "2.5", "timeframe_hours": "24"},
        },
    },
    {
        "id": "nws_alerts",
        "name": "NWS Weather Alerts",
        "prefix": "EXTSRC_NWS_ALERTS",
        "kind": "polygon",
        "planned": "Live NWS active alert adapter with canonical affected-zone geometry, storm-polygon preservation, severity ownership, private GEOS 3.14 CoverageCleaner shared seams, strict geometry validation, and ATAK-renderable center-labeled closed-ring polygons",
        "defaults": {
            "range_miles": "100",
            "update": ("0", "0", "5", "0"),
            "stale": ("0", "2", "0"),
            "max_features": "100",
            "extra": {"minimum_severity": "Advisory"},
        },
    },
    {
        "id": "nifc_fire_perimeters",
        "name": "NIFC Fire Perimeters",
        "prefix": "EXTSRC_NIFC_FIRE_PERIMETERS",
        "kind": "polygon",
        "planned": "Live NIFC/WFIGS Current Interagency Fire Perimeters adapter with fire-color outline/fill, prescribed-fire toggle, 1000 mile range cap, manual center override, and Shapely geometry simplification when available",
        "defaults": {
            "range_miles": "200",
            "update": ("0", "0", "15", "0"),
            "stale": ("1", "0", "0"),
            "max_features": "100",
            "extra": {"include_prescribed": "false", "center_latlon": "", "max_polygon_vertices": "500"},
        },
    },
    {
        "id": "nasa_firms",
        "name": "NASA FIRMS Heat Detections",
        "prefix": "EXTSRC_NASA_FIRMS",
        "kind": "point",
        "planned": "Live NASA FIRMS heat-detection point adapter with simplified sensor dropdown, confidence filtering, 1000 mile range cap, exact lookback-hours filtering, purple ATAK Spot Map palette dot markers matching the USGS-style point rendering, and FRP remarks in MW",
        "defaults": {
            "range_miles": "100",
            "update": ("0", "0", "15", "0"),
            "stale": ("1", "0", "0"),
            "max_features": "500",
            "extra": {"lookback_hours": "24", "sensor": NASA_FIRMS_DEFAULT_SENSOR, "confidence": "nominal"},
        },
    },
    {
        "id": "ais_vessels",
        "name": "AIS Vessels",
        "prefix": "EXTSRC_AIS_VESSELS",
        "kind": "point",
        "planned": "Combined AISstream.io and Open Waters AIScast live WebSocket AIS fusion, MMSI deduplication, persistent vessel state and selectable Continuous/Timed modes.",
        "defaults": {
            "range_miles": "100",
            "update": ("0", "0", "5", "0"),
            "stale": ("0", "0", "10"),
            "max_features": "100",
            "extra": {"collection_window_seconds": "45", "minimum_speed_kn": "0", "filter": "all"},
        },
    },
    {
        "id": "nhc_tropical",
        "name": "NOAA NHC Tropical Cyclones",
        "prefix": "EXTSRC_NHC",
        "kind": "point-line-polygon",
        "planned": "Live NOAA National Hurricane Center tropical cyclone adapter using CurrentStorms.json plus linked KML/KMZ products for storm centers, forecast points, cone of uncertainty polygons, and optional wind radii polygons.",
        "defaults": {
            "range_miles": "1500",
            "update": ("0", "0", "10", "0"),
            "stale": ("0", "12", "0"),
            "max_features": "500",
            "extra": {
                "max_storms": "10",
                "basin_atlantic": "true",
                "basin_eastern_pacific": "true",
                "basin_central_pacific": "true",
                "product_center": "true",
                "product_track": "true",
                "product_cone": "true",
                "product_wind_radii": "true",
                "test_mode": "false",
            },
        },
    },
]

NWS_EVENT_RANKS = {
    "statement": 0,
    "advisory": 1,
    "watch": 2,
    "warning": 3,
    "emergency": 4,
}

NWS_CAP_SEVERITY_RANKS = {
    "unknown": 0,
    "minor": 1,
    "moderate": 2,
    "severe": 3,
    "extreme": 4,
}

NWS_RANK_LABELS = {
    0: "Statement",
    1: "Advisory",
    2: "Watch",
    3: "Warning",
    4: "Emergency",
}

NWS_RANK_COLORS = {
    0: {"name": "statement-gray", "hex": "#B0B0B0", "argb": "-5197648"},
    1: {"name": "advisory-yellow", "hex": "#FFFF00", "argb": "-256"},
    2: {"name": "watch-orange", "hex": "#FFA500", "argb": "-23296"},
    3: {"name": "warning-red", "hex": "#FF0000", "argb": "-65536"},
    4: {"name": "emergency-magenta", "hex": "#FF00FF", "argb": "-65281"},
}

_RUNTIME_STATE: Dict[str, Dict[str, Any]] = {}
_NEXT_FETCH: Dict[str, float] = {}
_FORCED_FETCH_REASON: Dict[str, str] = {}
NWS_REBUILD_REQUEST_FILE = STATE_DIR / "nws-raster-rebuild-request.json"
EXTERNAL_UID_REGISTRY = STATE_DIR / "external-sources-active-uids.json"
EXTERNAL_LEGACY_CLEANUP_STATE = STATE_DIR / "external-sources-legacy-cleanup.json"
EXTERNAL_LEGACY_CLEANUP_VERSION = "v111"
_LEGACY_CLEANUP_RAN = False
NWS_PRE_V45_CLEANUP_STATE = STATE_DIR / "nws-pre-v45-retirement-i176.json"
# Compatibility alias retained for tests/integrations that patch the former
# state path directly. The V45 cleanup implementation reads this alias.
NWS_PRE_V44_CLEANUP_STATE = NWS_PRE_V45_CLEANUP_STATE
NWS_V39_UID_PREFIX = "TAKGATE-NWS-V39-POLY-"
NWS_V40_UID_PREFIX = "TAKGATE-NWS-V40-POLY-"
NWS_V41_UID_PREFIX = "TAKGATE-NWS-V41-POLY-"
NWS_V42_UID_PREFIX = "TAKGATE-NWS-V42-POLY-"
NWS_V43_UID_PREFIX = "TAKGATE-NWS-V43-POLY-"
NWS_V44_UID_PREFIX = "TAKGATE-NWS-V44-POLY-"
NWS_KNOWN_INVALID_V39_UIDS = {
    "TAKGATE-NWS-V39-POLY-53612E55DDD3D4D8",
    "TAKGATE-NWS-V39-POLY-8F422DA0AD2F53C4",
}

# i157 read-only Gateway Data snapshot consumed by TAK Map over the existing
# account-less Replay mTLS certificate. This file contains only normalized CoT
# fields already accepted for publication, never complete upstream payloads.
GATEWAY_DATA_SNAPSHOT_FILE = STATE_DIR / "external-sources-snapshot-v1.json"
GATEWAY_DATA_API_VERSION = "gateway-data-v1"
GATEWAY_DATA_DELETE_HISTORY_MAX = 5000
_GATEWAY_DATA_STATE: Optional[Dict[str, Any]] = None
_GATEWAY_DATA_DIRTY = False
_GATEWAY_DATA_INVALID_REMOVED = 0
_GATEWAY_DATA_INVALID_REJECTED = 0
GATEWAY_DATA_SOURCES = {
    "usgs_earthquakes": {"label": "USGS Earthquakes", "env": "EXTSRC_USGS_EARTHQUAKES_ENABLE"},
    "nws_alerts": {"label": "NWS Weather Alerts", "env": "EXTSRC_NWS_ALERTS_ENABLE"},
    "nifc_fire_perimeters": {"label": "NIFC Fire Perimeters", "env": "EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE"},
    "nasa_firms": {"label": "NASA FIRMS", "env": "EXTSRC_NASA_FIRMS_ENABLE"},
    "nhc_tropical": {"label": "NOAA NHC", "env": "EXTSRC_NHC_ENABLE"},
    "ais_vessels": {"label": "AIS", "env": "EXTSRC_AIS_VESSELS_ENABLE"},
}


def uid_component(value: Any, fallback: str = "UNKNOWN", max_len: int = 80) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value or "").strip()).strip("-")
    return (text or fallback)[:max_len]


def extract_cot_uid(cot: str) -> str:
    m = re.search(r'\buid="([^"]+)"', str(cot or ""))
    return m.group(1) if m else ""


@contextmanager
def interprocess_file_lock(path: Any):
    """Serialize short read/modify/write sections across source workers."""
    lock_path = path
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def source_worker_status_path(source_id: str):
    return EXTERNAL_WORKER_DIR / f"{source_id}.json"


def _source_worker_runtime(payload: Dict[str, Any]) -> Dict[str, Any]:
    completed = payload.get("last_completed") if isinstance(payload.get("last_completed"), dict) else {}
    runtime = dict(completed)
    refreshing = bool(payload.get("refreshing"))
    if refreshing:
        runtime["refreshing"] = True
        runtime["refresh_state"] = str(payload.get("refresh_state") or "fetching")
        runtime["refresh_message"] = str(payload.get("refresh_message") or "Refresh in progress.")
        runtime["refresh_started_at"] = str(payload.get("refresh_started_at") or "")
        runtime["refresh_updated_at"] = str(payload.get("refresh_updated_at") or "")
        runtime["refresh_progress"] = dict(payload.get("refresh_progress") or {}) if isinstance(payload.get("refresh_progress"), dict) else {}
        runtime["worker_pid"] = int(payload.get("worker_pid") or 0)
        runtime["queue_delay_seconds"] = float(payload.get("queue_delay_seconds") or 0.0)
        if not completed:
            runtime["state"] = runtime["refresh_state"]
            runtime["message"] = runtime["refresh_message"]
            runtime.setdefault("last_fetch", runtime["refresh_started_at"] or now_iso())
            runtime["adapter_live"] = True
    else:
        runtime["refreshing"] = False
    attempt = payload.get("last_attempt") if isinstance(payload.get("last_attempt"), dict) else {}
    if attempt:
        runtime["last_attempt_state"] = str(attempt.get("state") or "")
        runtime["last_attempt_completed_at"] = str(attempt.get("fetch_completed_at") or attempt.get("cycle_completed_at") or "")
        runtime["last_attempt_error"] = str(attempt.get("last_error") or "")
    runtime["next_due_at"] = str(payload.get("next_due_at") or "")
    if payload.get("last_refresh_error"):
        runtime["last_refresh_error"] = str(payload.get("last_refresh_error") or "")
        runtime["refresh_failed_at"] = str(payload.get("refresh_failed_at") or "")
        if completed:
            runtime["last_completed_state"] = str(completed.get("state") or "")
            runtime["state"] = "degraded"
            runtime["message"] = "Last completed results retained; the most recent refresh failed: " + safe_short_text(payload.get("last_refresh_error"), 220)
    return runtime


def load_source_worker_runtime() -> None:
    EXTERNAL_WORKER_DIR.mkdir(parents=True, exist_ok=True)
    for source_id in ("usgs_earthquakes", "nws_alerts", "nifc_fire_perimeters", "nasa_firms", "ais_vessels", "nhc_tropical"):
        payload = read_json(source_worker_status_path(source_id), {})
        if isinstance(payload, dict) and payload:
            _RUNTIME_STATE[source_id] = _source_worker_runtime(payload)


def publish_source_progress(source_id: str, result: Dict[str, Any], cfg: Optional[Dict[str, str]] = None) -> None:
    """Publish in-progress state without replacing the last completed result."""
    if not _WORKER_MODE:
        _RUNTIME_STATE[source_id] = dict(result)
        if cfg is not None:
            try:
                atomic_write_json(EXTERNAL_STATUS, build_status(cfg))
            except Exception:
                pass
        return
    path = source_worker_status_path(source_id)
    payload = read_json(path, {})
    if not isinstance(payload, dict):
        payload = {}
    payload.update({
        "source_id": source_id,
        "refreshing": True,
        "refresh_state": str(result.get("state") or "processing"),
        "refresh_message": str(result.get("message") or "Refresh in progress."),
        "refresh_progress": dict(result),
        "refresh_updated_at": now_iso(),
        "worker_pid": os.getpid(),
    })
    atomic_write_json(path, payload)

def external_uid_registry_load() -> Dict[str, Any]:
    data = read_json(EXTERNAL_UID_REGISTRY, {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", 1)
    data.setdefault("sources", {})
    if not isinstance(data.get("sources"), dict):
        data["sources"] = {}
    return data


def external_uid_registry_save(data: Dict[str, Any]) -> None:
    try:
        data["updated_at"] = now_iso()
        atomic_write_json(EXTERNAL_UID_REGISTRY, data)
    except Exception as exc:
        log(f"External UID registry write error: {exc}")


def build_external_delete_cot(uid: str, reason: str = "external-source-lifecycle") -> str:
    now = dt.datetime.now(dt.timezone.utc)
    past = now - dt.timedelta(seconds=30)
    t = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    stale = past.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="t-x-d-d" how="h-g-i-g-o" time="{t}" start="{stale}" stale="{stale}">'
        f'<point lat="0.0" lon="0.0" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail><remarks>TAK Gateway automated external-source cleanup: {xml_text(reason)}</remarks>'
        f'<takgateway_external_cleanup reason="{xml_attr(reason)}"/></detail></event>'
    )


def send_external_delete(uid: str, cfg: Dict[str, str], reason: str = "external-source-lifecycle") -> Tuple[bool, str]:
    uid = str(uid or "").strip()
    if not uid:
        return False, "blank uid"
    return send_external_cot(build_external_delete_cot(uid, reason), cfg)


def register_external_uid(records: List[Dict[str, Any]], logical_id: Any, uid: Any, *extra_uids: Any) -> None:
    logical = uid_component(logical_id or uid, "OBJECT", 120)
    uids: List[str] = []
    for item in (uid,) + extra_uids:
        text = str(item or "").strip()
        if text and text not in uids:
            uids.append(text)
    if not uids:
        return
    records.append({"logical_id": logical, "uids": uids})


def update_external_uid_registry(source_id: str, current_records: List[Dict[str, Any]], cfg: Dict[str, str], result: Dict[str, Any]) -> None:
    with interprocess_file_lock(EXTERNAL_UID_LOCK_FILE):
        registry = external_uid_registry_load()
        sources = registry.setdefault("sources", {})
        previous = sources.get(source_id, {}) if isinstance(sources.get(source_id), dict) else {}
        now_text = now_iso()
        current: Dict[str, Dict[str, Any]] = {}
        for rec in current_records:
            logical = uid_component(rec.get("logical_id"), "OBJECT", 120)
            uids: List[str] = []
            for uid in rec.get("uids") or []:
                text = str(uid or "").strip()
                if text and text not in uids:
                    uids.append(text)
            if logical and uids:
                current[logical] = {"uids": uids, "last_seen": now_text}
        deleted = 0
        delete_errors = 0
        obsolete_uids_seen = 0
        deleted_uids: set[str] = set()
        for logical, prev in previous.items():
            prev_uids = list((prev or {}).get("uids") or []) if isinstance(prev, dict) else []
            cur_uids = list((current.get(logical) or {}).get("uids") or [])
            if logical not in current:
                obsolete = prev_uids
            else:
                obsolete = [u for u in prev_uids if u not in cur_uids]
            for uid in obsolete:
                uid = str(uid or "").strip()
                if not uid or uid in deleted_uids:
                    continue
                obsolete_uids_seen += 1
                ok, msg = send_external_delete(uid, cfg, "external-source-replaced-or-expired")
                if ok:
                    deleted += 1
                    deleted_uids.add(uid)
                else:
                    delete_errors += 1
                    retained = current.setdefault(logical, {"uids": [], "last_seen": str((prev or {}).get("last_seen") or now_text)})
                    if uid not in retained["uids"]:
                        retained["uids"].append(uid)
                    log(f"External UID cleanup send error source={source_id} uid={uid}: {msg}; retained for retry")
        sources[source_id] = current
        external_uid_registry_save(registry)
    result["active_logical_objects"] = len(current)
    result["active_uid_count"] = sum(len(v.get("uids") or []) for v in current.values())
    result["registry_cleanup_obsolete_uids"] = obsolete_uids_seen
    result["registry_cleanup_logical_objects_removed"] = len(set(previous) - set(current))
    result["registry_cleanup_deletes_sent"] = deleted
    result["registry_cleanup_delete_errors"] = delete_errors


def preserve_external_uid_registry(source_id: str, result: Dict[str, Any], reason: str) -> None:
    """Retain the prior registry after an incomplete or suspicious cycle."""
    with interprocess_file_lock(EXTERNAL_UID_LOCK_FILE):
        registry = external_uid_registry_load()
        previous = ((registry.get("sources") or {}).get(source_id) or {}) if isinstance(registry, dict) else {}
    result["active_logical_objects"] = len(previous) if isinstance(previous, dict) else 0
    result["active_uid_count"] = sum(len((value or {}).get("uids") or []) for value in previous.values()) if isinstance(previous, dict) else 0
    result["registry_cleanup_obsolete_uids"] = 0
    result["registry_cleanup_logical_objects_removed"] = 0
    result["registry_cleanup_deletes_sent"] = 0
    result["registry_cleanup_delete_errors"] = 0
    result["registry_cleanup_skipped"] = True
    result["registry_cleanup_skip_reason"] = reason


def replay_external_uids_for_legacy_cleanup(max_uids: int = 800, max_files: int = 200) -> List[str]:
    base = STATE_DIR / "replay"
    if not base.exists():
        return []
    files = sorted(base.rglob("*.jsonl.gz"), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)[:max_files]
    uids: List[str] = []
    for path in files:
        try:
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if "takgateway_external" not in line:
                        continue
                    m = re.search(r'"uid"\s*:\s*"([^"]+)"', line)
                    if not m:
                        m = re.search(r'\buid=\"([^\"]+)\"', line)
                    uid = m.group(1) if m else ""
                    if uid and uid.startswith(("TAKGATE-", "TAK-GATEWAY-")) and uid not in uids:
                        uids.append(uid)
                        if len(uids) >= max_uids:
                            return uids
        except Exception as exc:
            log(f"External legacy cleanup replay scan error for {path}: {exc}")
    return uids


def maybe_run_legacy_external_cleanup(cfg: Dict[str, str]) -> None:
    global _LEGACY_CLEANUP_RAN
    if _LEGACY_CLEANUP_RAN:
        return
    _LEGACY_CLEANUP_RAN = True
    state = read_json(EXTERNAL_LEGACY_CLEANUP_STATE, {})
    if isinstance(state, dict) and state.get("version") == EXTERNAL_LEGACY_CLEANUP_VERSION and state.get("completed"):
        return
    uids = replay_external_uids_for_legacy_cleanup()
    sent = 0
    errors = 0
    for uid in uids:
        ok, msg = send_external_delete(uid, cfg, "v111-legacy-external-source-cleanup")
        if ok:
            sent += 1
        else:
            errors += 1
            log(f"External legacy cleanup send error uid={uid}: {msg}")
    atomic_write_json(EXTERNAL_LEGACY_CLEANUP_STATE, {
        "version": EXTERNAL_LEGACY_CLEANUP_VERSION,
        "completed": True,
        "updated_at": now_iso(),
        "uids_seen": len(uids),
        "deletes_sent": sent,
        "delete_errors": errors,
    })
    if uids:
        log(f"External legacy cleanup v111 scanned replay and sent deletes={sent} errors={errors} uids={len(uids)}")



def collect_nws_pre_v45_cleanup_uids() -> List[str]:
    """Collect superseded V39-V44 NWS objects before V45 publication."""
    uids: set[str] = set(NWS_KNOWN_INVALID_V39_UIDS)
    prefixes = (NWS_V39_UID_PREFIX, NWS_V40_UID_PREFIX, NWS_V41_UID_PREFIX, NWS_V42_UID_PREFIX, NWS_V43_UID_PREFIX, NWS_V44_UID_PREFIX)
    registry = external_uid_registry_load()
    previous = ((registry.get("sources") or {}).get("nws_alerts") or {})
    if isinstance(previous, dict):
        for record in previous.values():
            record_uids = (record or {}).get("uids") or [] if isinstance(record, dict) else []
            for uid in record_uids:
                text = str(uid or "").strip()
                if text.startswith(prefixes):
                    uids.add(text)
    snapshot = read_json(GATEWAY_DATA_SNAPSHOT_FILE, {})
    objects = snapshot.get("objects") if isinstance(snapshot, dict) else {}
    if isinstance(objects, dict):
        for uid in objects:
            text = str(uid or "").strip()
            if text.startswith(prefixes):
                uids.add(text)
    return sorted(uids)


def maybe_run_nws_pre_v45_cleanup(cfg: Dict[str, str]) -> Dict[str, Any]:
    state = read_json(NWS_PRE_V44_CLEANUP_STATE, {})
    if isinstance(state, dict) and state.get("completed"):
        return state
    uids = collect_nws_pre_v45_cleanup_uids()
    sent = 0
    errors = 0
    error_messages: List[str] = []
    for uid in uids:
        ok, msg = send_external_delete(uid, cfg, "i176-retire-nws-v39-v40-v41-v42-v43-v44-geometry")
        if ok:
            sent += 1
        else:
            errors += 1
            if len(error_messages) < 5:
                error_messages.append(safe_short_text(msg, 180))
            log(f"NWS pre-V45 retirement delete error uid={uid}: {msg}")
    payload = {
        "version": "i176",
        "completed": errors == 0,
        "updated_at": now_iso(),
        "uids_seen": len(uids),
        "deletes_sent": sent,
        "delete_errors": errors,
        "errors": error_messages,
    }
    atomic_write_json(NWS_PRE_V44_CLEANUP_STATE, payload)
    log(f"NWS pre-V45 retirement i176 uids={len(uids)} deletes={sent} errors={errors}")
    return payload



# Backward-compatible aliases for integrations that imported earlier helper names.
def collect_nws_pre_v44_cleanup_uids() -> List[str]:
    return collect_nws_pre_v45_cleanup_uids()


def collect_nws_pre_v43_cleanup_uids() -> List[str]:
    return collect_nws_pre_v45_cleanup_uids()


def collect_nws_pre_v42_cleanup_uids() -> List[str]:
    return collect_nws_pre_v45_cleanup_uids()


def maybe_run_nws_pre_v44_cleanup(cfg: Dict[str, str]) -> Dict[str, Any]:
    return maybe_run_nws_pre_v45_cleanup(cfg)


def maybe_run_nws_pre_v42_cleanup(cfg: Dict[str, str]) -> Dict[str, Any]:
    return maybe_run_nws_pre_v45_cleanup(cfg)


def collect_nws_pre_v41_cleanup_uids() -> List[str]:
    return collect_nws_pre_v43_cleanup_uids()


def maybe_run_nws_pre_v41_cleanup(cfg: Dict[str, str]) -> Dict[str, Any]:
    return maybe_run_nws_pre_v44_cleanup(cfg)

def log(message: str) -> None:
    ensure_runtime_dirs()
    line = f"{now_iso()} {message}\n"
    try:
        with LOG_FILE.open("a") as f:
            f.write(line)
    except Exception:
        pass


def int_value(value: Any, default: int = 0, minimum: int = 0) -> int:
    try:
        parsed = int(float(str(value).strip()))
    except Exception:
        parsed = default
    return max(minimum, parsed)


def float_value(value: Any, default: float = 0.0, minimum: float = 0.0) -> float:
    try:
        parsed = float(str(value).strip())
    except Exception:
        parsed = default
    return max(minimum, parsed)



def parse_latlon_text(value: Any) -> Tuple[Optional[float], Optional[float], str]:
    text = str(value or "").strip()
    if not text:
        return None, None, "blank"
    parts = [p.strip() for p in re.split(r"[,\s]+", text) if p.strip()]
    if len(parts) != 2:
        return None, None, "Manual center must be formatted as latitude,longitude"
    lat = parse_float(parts[0])
    lon = parse_float(parts[1])
    if lat is None or lon is None:
        return None, None, "Manual center latitude/longitude must be numeric"
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None, "Manual center latitude must be -90..90 and longitude -180..180"
    return lat, lon, "ok"


def arcgis_epoch_ms_to_iso(value: Any) -> str:
    if value in (None, ""):
        return ""
    try:
        raw = float(value)
        # ArcGIS date fields are milliseconds since Unix epoch.
        if raw > 10_000_000_000:
            raw = raw / 1000.0
        return dt.datetime.fromtimestamp(raw, tz=dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except Exception:
        return str(value).strip()


def _nifc_parse_source_datetime(value: Any) -> Optional[dt.datetime]:
    if value in (None, ""):
        return None
    if isinstance(value, dt.datetime):
        parsed = value
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        raw = float(text)
        if not math.isfinite(raw):
            return None
        if abs(raw) > 10_000_000_000:
            raw /= 1000.0
        return dt.datetime.fromtimestamp(raw, tz=dt.timezone.utc)
    except Exception:
        return parse_iso_time(text)


def _nifc_iso_millis(value: dt.datetime) -> str:
    parsed = value if value.tzinfo is not None else value.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def nifc_source_freshness(
    props: Dict[str, Any],
    now: Optional[dt.datetime] = None,
) -> Tuple[Optional[dt.datetime], str, str]:
    """Return the authoritative perimeter update time, field, and parse status.

    Fire discovery time is deliberately excluded. It describes when an incident
    began, not when the currently published perimeter geometry was updated.
    """
    now_utc = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    saw_value = False
    for field, label in NIFC_SOURCE_TIMESTAMP_FIELDS:
        value = props.get(field)
        if value in (None, ""):
            continue
        saw_value = True
        parsed = _nifc_parse_source_datetime(value)
        if parsed is None:
            continue
        if parsed > now_utc + dt.timedelta(seconds=NIFC_FUTURE_TIMESTAMP_TOLERANCE_SECONDS):
            continue
        return parsed, field, label
    return None, "", "invalid" if saw_value else "missing"


def fire_updated_epoch(props: Dict[str, Any]) -> float:
    parsed, _field, _status = nifc_source_freshness(props)
    return parsed.timestamp() if parsed is not None else 0.0


def filter_nifc_features_by_source_expiry(
    features: List[Dict[str, Any]],
    stale_seconds: int,
    result: Dict[str, Any],
    *,
    now: Optional[dt.datetime] = None,
) -> Tuple[List[Dict[str, Any]], bool]:
    """Apply absolute source-time expiry before geometry or incident assembly."""
    now_utc = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    stale_delta = dt.timedelta(seconds=max(1, int(stale_seconds)))
    current: List[Dict[str, Any]] = []
    expired_incidents: set[str] = set()
    field_counts: Dict[str, int] = {}
    dated_updates: List[dt.datetime] = []
    dated_expiries: List[dt.datetime] = []
    missing = 0
    invalid = 0
    expired = 0
    fallback = 0

    for feature in features:
        props = feature.get("properties") if isinstance(feature, dict) and isinstance(feature.get("properties"), dict) else {}
        source_time, field, status = nifc_source_freshness(props, now_utc)
        if source_time is None:
            if status == "invalid":
                invalid += 1
            else:
                missing += 1
            continue
        field_counts[field] = field_counts.get(field, 0) + 1
        if field != NIFC_SOURCE_TIMESTAMP_FIELDS[0][0]:
            fallback += 1
        expiry = source_time + stale_delta
        dated_updates.append(source_time)
        dated_expiries.append(expiry)
        if expiry <= now_utc:
            expired += 1
            expired_incidents.add(nifc_incident_key(props))
            continue
        current.append(feature)

    total = len(features)
    undated = missing + invalid
    dated = total - undated
    ratio = (undated / total) if total else 0.0
    suspicious = bool(total and (dated == 0 or ratio > NIFC_UNDATED_COVERAGE_MAX_RATIO))
    result.update({
        "source_timestamp_policy": "poly_PolygonDateTime > poly_DateCurrent > attr_ModifiedOnDateTime_dt",
        "source_stale_seconds": int(stale_seconds),
        "source_records_dated": dated,
        "source_records_current": len(current),
        "source_records_expired": expired,
        "source_records_missing_timestamp": missing,
        "source_records_invalid_timestamp": invalid,
        "source_records_undated": undated,
        "source_timestamp_coverage_ratio": round((dated / total) if total else 1.0, 6),
        "source_timestamp_coverage_suspicious": suspicious,
        "source_timestamp_fallback_count": fallback,
        "source_timestamp_field_counts": field_counts,
        "expired_incident_candidates": len(expired_incidents),
        "oldest_source_update": _nifc_iso_millis(min(dated_updates)) if dated_updates else "",
        "newest_source_update": _nifc_iso_millis(max(dated_updates)) if dated_updates else "",
        "earliest_source_expiry": _nifc_iso_millis(min(dated_expiries)) if dated_expiries else "",
        "latest_source_expiry": _nifc_iso_millis(max(dated_expiries)) if dated_expiries else "",
    })
    return current, suspicious


def polygon_bbox_for_range(center_lat: float, center_lon: float, range_miles: float) -> str:
    lat_delta = max(0.01, float(range_miles) / 69.0)
    cos_lat = max(0.2, abs(math.cos(math.radians(center_lat))))
    lon_delta = max(0.01, float(range_miles) / (69.0 * cos_lat))
    xmin = max(-180.0, center_lon - lon_delta)
    xmax = min(180.0, center_lon + lon_delta)
    ymin = max(-90.0, center_lat - lat_delta)
    ymax = min(90.0, center_lat + lat_delta)
    return f"{xmin:.6f},{ymin:.6f},{xmax:.6f},{ymax:.6f}"


def duration_seconds(cfg: Dict[str, str], prefix: str, kind: str, defaults: Tuple[str, ...]) -> int:
    days = int_value(cfg.get(f"{prefix}_{kind}_DAYS", defaults[0] if len(defaults) > 0 else "0"))
    hours = int_value(cfg.get(f"{prefix}_{kind}_HOURS", defaults[1] if len(defaults) > 1 else "0"))
    minutes = int_value(cfg.get(f"{prefix}_{kind}_MINUTES", defaults[2] if len(defaults) > 2 else "0"))
    seconds = 0
    if kind == "UPDATE":
        seconds = int_value(cfg.get(f"{prefix}_{kind}_SECONDS", defaults[3] if len(defaults) > 3 else "0"))
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def source_summary(cfg: Dict[str, str], src: Dict[str, Any]) -> Dict[str, Any]:
    prefix = src["prefix"]
    defaults = src["defaults"]
    enabled = bool_env(cfg.get(f"{prefix}_ENABLE", "false"))
    update_seconds = duration_seconds(cfg, prefix, "UPDATE", defaults["update"])
    stale_seconds = duration_seconds(cfg, prefix, "STALE", defaults["stale"])
    runtime = dict(_RUNTIME_STATE.get(src["id"], {}))
    adapter_live = src["id"] in ("usgs_earthquakes", "nws_alerts", "nifc_fire_perimeters", "nasa_firms", "nhc_tropical", "ais_vessels")
    state = "configured-disabled" if not enabled else "configured-waiting-for-adapter"
    message = "Configured in web GUI. Live adapter not enabled in this package."
    if enabled and adapter_live:
        state = runtime.get("state") or "enabled-waiting-for-first-fetch"
        message = runtime.get("message") or f"{src['name']} live adapter enabled; waiting for first fetch."
    summary: Dict[str, Any] = {
        "id": src["id"],
        "name": src["name"],
        "enabled": enabled,
        "adapter_live": adapter_live,
        "kind": src["kind"],
        "range_miles": str(cfg.get(f"{prefix}_RANGE_MILES", defaults["range_miles"])).strip() or defaults["range_miles"],
        "update_seconds": update_seconds,
        "stale_seconds": stale_seconds,
        "max_features": str(cfg.get(f"{prefix}_MAX_FEATURES", defaults["max_features"])).strip() or defaults["max_features"],
        "state": state,
        "message": message,
        "planned": src["planned"],
    }
    if runtime:
        for key, val in runtime.items():
            if key not in ("state", "message"):
                summary[key] = val
    if src["id"] == "usgs_earthquakes":
        summary["minimum_magnitude"] = str(cfg.get(f"{prefix}_MIN_MAGNITUDE", defaults["extra"]["minimum_magnitude"])).strip()
        summary["timeframe_hours"] = str(cfg.get(f"{prefix}_TIMEFRAME_HOURS", defaults["extra"]["timeframe_hours"])).strip()
    elif src["id"] == "nws_alerts":
        minimum = str(cfg.get(f"{prefix}_MIN_SEVERITY", defaults["extra"]["minimum_severity"])).strip()
        summary["minimum_severity"] = minimum
        summary["severity_threshold_behavior"] = "Advisory<Watch<Warning<Emergency event wording; also recognizes NWS CAP Minor/Moderate/Severe/Extreme"
        summary["api_url"] = NWS_ACTIVE_ALERTS_URL
        private_status = get_geos314_runtime().status()
        summary.update(nws_private_geos_status_fields(private_status))
        if private_status.get("error"):
            summary["coverage_private_geos_error"] = safe_short_text(private_status.get("error"), 240)
    elif src["id"] == "nasa_firms":
        requested_range = float_value(cfg.get(f"{prefix}_RANGE_MILES", defaults["range_miles"]), float(defaults["range_miles"]), 0.0)
        used_range = min(requested_range, NASA_FIRMS_RANGE_CAP_MILES) if requested_range > 0 else 0.0
        summary["lookback_hours"] = str(cfg.get(f"{prefix}_LOOKBACK_HOURS", defaults["extra"]["lookback_hours"])).strip()
        summary["sensor"] = normalize_firms_sensor(cfg.get(f"{prefix}_SENSOR", defaults["extra"]["sensor"]))
        summary["sensor_options"] = list(NASA_FIRMS_ALLOWED_SENSORS)
        summary["confidence"] = normalize_firms_confidence_filter(cfg.get(f"{prefix}_CONFIDENCE", defaults["extra"]["confidence"]))
        summary["confidence_options"] = ["low", "nominal", "high"]
        summary["map_key_configured"] = bool(str(cfg.get(f"{prefix}_MAP_KEY", "")).strip())
        summary["api_url"] = NASA_FIRMS_AREA_CSV_URL
        summary["range_cap_miles"] = int(NASA_FIRMS_RANGE_CAP_MILES)
        summary["range_miles_used"] = used_range
        summary["range_capped"] = bool(requested_range > NASA_FIRMS_RANGE_CAP_MILES)
        summary["transaction_limit_note"] = NASA_FIRMS_TRANSACTION_LIMIT_NOTE
        summary["frp_units"] = "MW"
    elif src["id"] == "nifc_fire_perimeters":
        requested_range = float_value(cfg.get(f"{prefix}_RANGE_MILES", defaults["range_miles"]), float(defaults["range_miles"]), 0.0)
        used_range = min(requested_range, NIFC_RANGE_CAP_MILES) if requested_range > 0 else 0.0
        summary["style"] = "wildfire red/orange outline plus translucent fill; prescribed fire orange/yellow when enabled"
        summary["api_url"] = NIFC_WFIGS_PERIMETERS_URL
        summary["geometry_precision"] = NIFC_GEOMETRY_PRECISION
        summary["range_cap_miles"] = int(NIFC_RANGE_CAP_MILES)
        summary["range_miles_used"] = used_range
        summary["range_capped"] = bool(requested_range > NIFC_RANGE_CAP_MILES)
        summary["include_prescribed"] = bool_env(cfg.get(f"{prefix}_INCLUDE_PRESCRIBED", defaults["extra"].get("include_prescribed", "false")))
        summary["manual_center_latlon"] = str(cfg.get(f"{prefix}_CENTER_LATLON", defaults["extra"].get("center_latlon", ""))).strip()
        summary["max_polygon_vertices"] = str(cfg.get(f"{prefix}_MAX_POLYGON_VERTICES", defaults["extra"].get("max_polygon_vertices", "500"))).strip()
        summary["wfigs_record_max_note"] = f"WFIGS/ArcGIS layer max record count is {NIFC_ARCGIS_MAX_RECORD_COUNT}; keep range reasonable to stay under the service limit."
        summary["shapely_available"] = bool(SHAPELY_AVAILABLE)
        if not SHAPELY_AVAILABLE:
            summary["shapely_warning"] = "Shapely is unavailable; NIFC geometry validation/adaptive simplification is limited, so complex or invalid fire perimeters may be skipped."
    elif src["id"] == "ais_vessels":
        requested_range = float_value(cfg.get(f"{prefix}_RANGE_MILES", defaults["range_miles"]), float(defaults["range_miles"]), 0.0)
        used_range = min(requested_range, AIS_RANGE_CAP_MILES) if requested_range > 0 else 0.0
        summary["api_url"] = AISSTREAM_WS_URL
        summary["api_key_configured"] = bool(str(cfg.get(f"{prefix}_API_KEY", "")).strip())
        summary["range_cap_miles"] = int(AIS_RANGE_CAP_MILES)
        summary["range_miles_used"] = used_range
        summary["range_capped"] = bool(requested_range > AIS_RANGE_CAP_MILES)
        summary["collection_window_seconds"] = str(cfg.get(f"{prefix}_COLLECTION_WINDOW_SECONDS", defaults["extra"].get("collection_window_seconds", "45"))).strip()
        summary["minimum_speed_kn"] = str(cfg.get(f"{prefix}_MIN_SPEED_KN", defaults["extra"].get("minimum_speed_kn", "0"))).strip()
        summary["active_filter"] = ais_filter_storage_value(cfg.get(f"{prefix}_FILTER", defaults["extra"].get("filter", "all")))
        summary["active_filter_label"] = ais_filter_label_text(cfg.get(f"{prefix}_FILTER", defaults["extra"].get("filter", "all")))
        summary["watchlist_count"] = len(read_ais_watchlist())
        summary["icon_rotation"] = "fixed-upright"
        summary["civil_icon_asset"] = "ais-civil.png"
        summary["law_icon_asset"] = "ais-law.png"
    elif src["id"] == "nhc_tropical":
        summary["api_url"] = NHC_CURRENT_STORMS_URL
        summary["basins"] = {
            "atlantic": bool_env(cfg.get(f"{prefix}_BASIN_ATLANTIC", defaults["extra"].get("basin_atlantic", "true"))),
            "eastern_pacific": bool_env(cfg.get(f"{prefix}_BASIN_EASTERN_PACIFIC", defaults["extra"].get("basin_eastern_pacific", "true"))),
            "central_pacific": bool_env(cfg.get(f"{prefix}_BASIN_CENTRAL_PACIFIC", defaults["extra"].get("basin_central_pacific", "true"))),
        }
        summary["products"] = {
            "center": bool_env(cfg.get(f"{prefix}_PRODUCT_CENTER", defaults["extra"].get("product_center", "true"))),
            "track": bool_env(cfg.get(f"{prefix}_PRODUCT_TRACK", defaults["extra"].get("product_track", "true"))),
            "cone": bool_env(cfg.get(f"{prefix}_PRODUCT_CONE", defaults["extra"].get("product_cone", "true"))),
            "wind_radii": bool_env(cfg.get(f"{prefix}_PRODUCT_WIND_RADII", defaults["extra"].get("product_wind_radii", "true"))),
        }
        summary["test_mode"] = bool_env(cfg.get(f"{prefix}_TEST_MODE", defaults["extra"].get("test_mode", "false")))
        summary["max_storms"] = str(cfg.get(f"{prefix}_MAX_STORMS", defaults["extra"].get("max_storms", "10"))).strip()
        summary["product_note"] = "v81 publishes storm center points using normal TAK fallback styling, red forecast points, no forecast track line, light purple cone polygons, optional official wind-radii polygons with the 39 mph polygon in yellow for ocean contrast, mph-only user-facing wind-speed labels, and an optional clearly marked NHC Simulation Mode. Watches/warnings, wind probabilities, and storm surge are deferred."
    return summary


def build_status(cfg: Dict[str, str]) -> Dict[str, Any]:
    enabled = bool_env(cfg.get("EXTERNAL_SOURCES_ENABLE", "false"))
    output = str(cfg.get("EXTERNAL_SOURCES_OUTPUT", "direct-feed")).strip() or "direct-feed"
    sources = [source_summary(cfg, src) for src in SOURCE_DEFS]
    enabled_sources = [s["id"] for s in sources if s["enabled"]]
    live_sources = [s["id"] for s in sources if s["enabled"] and s.get("adapter_live")]
    overlay_sources = []
    zero_update = [s["id"] for s in sources if int(s["update_seconds"]) <= 0]

    state = "disabled"
    message = "External Sources are disabled."
    if enabled and live_sources:
        live_states = [str(_RUNTIME_STATE.get(sid, {}).get("state", "enabled")) for sid in live_sources]
        if any(s == "error" for s in live_states):
            state = "degraded"
            message = "One or more live external hazard adapters reported an error."
        elif any(s == "publishing" for s in live_states):
            state = "publishing"
            message = "Live external hazard adapters are fetching and publishing."
        elif any(s in ("ok-no-alerts", "ok-no-perimeters", "ok-no-detections", "ok-no-earthquakes", "ok-no-active-storms", "ok-no-storms-in-range", "ok-no-publishable-products", "ok-no-products", "ok-no-vessels") for s in live_states):
            state = "ok-no-results"
            message = "Live external source adapters are running; no matching source features are currently in range."
        else:
            state = "enabled"
            message = "Live external hazard adapters are enabled."
    elif enabled and enabled_sources:
        state = "configured-waiting-for-adapters"
        message = "External Sources are enabled, but selected sources do not have live adapters in this package."
    elif enabled:
        state = "enabled-no-sources"
        message = "External Sources are globally enabled, but all individual sources are Off."
    if zero_update:
        message += f" Warning: update interval is zero for: {', '.join(zero_update)}."

    return {
        "module": "external-hazard-sources",
        "version": "v89",
        "updated_at": now_iso(),
        "state": state,
        "message": message,
        "enabled": enabled,
        "output": output,
        "center_source": cfg.get("EXTERNAL_SOURCES_CENTER_SOURCE", "eud-priority-chain"),
        "config_path": str(EXTERNAL_ENV),
        "enabled_sources": enabled_sources,
        "live_sources": live_sources,
        "overlay_sources": overlay_sources,
        "source_count": len(sources),
        "enabled_source_count": len(enabled_sources),
        "live_source_count": len(live_sources),
        "sources": sources,
        "live_fetching_enabled": bool(enabled and live_sources),
        "live_publishing_enabled": bool(enabled and live_sources),
        "shapely_available": bool(SHAPELY_AVAILABLE),
        "shapely_import_error": SHAPELY_IMPORT_ERROR,
    }


def write_status_once() -> Dict[str, Any]:
    ensure_runtime_dirs()
    cfg = parse_env(EXTERNAL_ENV)
    status = build_status(cfg)
    atomic_write_json(EXTERNAL_STATUS, status)
    return status


def parse_iso_time(value: Any) -> Optional[dt.datetime]:
    if not value:
        return None
    try:
        text = str(value).strip().replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return None


def first_text(mapping: Dict[str, Any], *keys: str) -> str:
    for key in keys:
        val = mapping.get(key)
        if val is None:
            continue
        s = str(val).strip()
        if s:
            return s
    return ""


def safe_short_text(value: Any, max_len: int = 900) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def stable_uid(prefix: str, value: Any) -> str:
    base = str(value or "").strip()
    if not base:
        base = now_iso()
    digest = hashlib.sha1(base.encode("utf-8", errors="replace")).hexdigest()[:16].upper()
    return f"TAKGATE-{prefix}-{digest}"


def http_get_json(url: str, timeout: float = 20.0, user_agent: str = NWS_USER_AGENT, accept: str = NWS_ACCEPT) -> Dict[str, Any]:
    global _CYCLE_FETCH_SECONDS
    started = time.monotonic()
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": user_agent,
                "Accept": accept,
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec - configured public HTTPS API
            raw = resp.read(25 * 1024 * 1024)
        return json.loads(raw.decode("utf-8", errors="replace"))
    finally:
        _CYCLE_FETCH_SECONDS += max(0.0, time.monotonic() - started)


def http_get_text(url: str, timeout: float = 30.0, user_agent: str = NWS_USER_AGENT, accept: str = "text/csv, text/plain;q=0.9, */*;q=0.8") -> str:
    global _CYCLE_FETCH_SECONDS
    started = time.monotonic()
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": user_agent,
                "Accept": accept,
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec - configured public HTTPS API
            raw = resp.read(25 * 1024 * 1024)
        return raw.decode("utf-8", errors="replace")
    finally:
        _CYCLE_FETCH_SECONDS += max(0.0, time.monotonic() - started)



def fetch_usgs_earthquakes(center_lat: float, center_lon: float, range_miles: float, min_magnitude: float, timeframe_hours: float, limit: int) -> Tuple[Dict[str, Any], str]:
    start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=max(1.0, timeframe_hours))
    radius_km = min(max(1.0, float(range_miles) * 1.609344), USGS_MAX_RADIUS_KM)
    params = {
        "format": "geojson",
        "eventtype": "earthquake",
        "orderby": "time",
        "starttime": start.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "latitude": f"{center_lat:.6f}",
        "longitude": f"{center_lon:.6f}",
        "maxradiuskm": f"{radius_km:.3f}",
        "minmagnitude": f"{min_magnitude:g}",
        "limit": str(max(1, int(limit))),
    }
    url = USGS_EARTHQUAKES_URL + "?" + urllib.parse.urlencode(params)
    return http_get_json(url, timeout=25.0, accept="application/geo+json, application/json;q=0.9"), url


def usgs_feature_mag(feature: Dict[str, Any]) -> Optional[float]:
    try:
        props = feature.get("properties") or {}
        val = props.get("mag")
        return None if val in (None, "") else float(val)
    except Exception:
        return None


def usgs_feature_time(feature: Dict[str, Any]) -> str:
    props = feature.get("properties") or {}
    val = props.get("time")
    if val in (None, ""):
        return ""
    try:
        raw = float(val) / 1000.0
        return dt.datetime.fromtimestamp(raw, tz=dt.timezone.utc).isoformat(timespec="minutes").replace("+00:00", "Z")
    except Exception:
        return str(val).strip()


def usgs_feature_updated_epoch(feature: Dict[str, Any]) -> float:
    props = feature.get("properties") or {}
    val = props.get("updated") or props.get("time")
    try:
        raw = float(val) / 1000.0
        return raw
    except Exception:
        return time.time()


def usgs_feature_lat_lon_depth(feature: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    try:
        coords = ((feature.get("geometry") or {}).get("coordinates") or [])
        lon = float(coords[0])
        lat = float(coords[1])
        depth_km = float(coords[2]) if len(coords) > 2 and coords[2] not in (None, "") else None
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return None, None, depth_km
        return lat, lon, depth_km
    except Exception:
        return None, None, None


def usgs_magnitude_style(mag: Optional[float]) -> Dict[str, str]:
    if mag is None:
        return {"label": "Unknown", "type": "b-m-p-s-m", "argb": "-8355712", "hex": "#808080"}
    if mag >= 6.0:
        return {"label": "Major", "type": "b-m-p-s-m", "argb": "-65536", "hex": "#FF0000"}
    if mag >= 5.0:
        return {"label": "Strong", "type": "b-m-p-s-m", "argb": "-23296", "hex": "#FFA500"}
    if mag >= 4.0:
        return {"label": "Moderate", "type": "b-m-p-s-m", "argb": "-256", "hex": "#FFFF00"}
    if mag >= 3.0:
        return {"label": "Light", "type": "b-m-p-s-m", "argb": "-16711936", "hex": "#00FF00"}
    return {"label": "Minor", "type": "b-m-p-s-m", "argb": "-16744448", "hex": "#008000"}


def usgs_earthquake_uid(feature: Dict[str, Any]) -> str:
    fid = str(feature.get("id") or "").strip()
    props = feature.get("properties") or {}
    code = str(props.get("code") or "").strip()
    net = str(props.get("net") or "").strip()
    logical = fid or f"{net}-{code}"
    if logical.strip("-"):
        return f"TAKGATE-USGS-EQ-{uid_component(logical, 'UNKNOWN', 80)}"
    return stable_uid("USGS-EQ", f"{net}:{code}:{props.get('time')}:{props.get('place')}")


def usgs_earthquake_legacy_uids(feature: Dict[str, Any]) -> List[str]:
    fid = str(feature.get("id") or "").strip()
    props = feature.get("properties") or {}
    code = str(props.get("code") or "").strip()
    net = str(props.get("net") or "").strip()
    vals = []
    if fid:
        vals.append(stable_uid("USGS-EQ", fid))
    vals.append(stable_uid("USGS-EQ", f"{net}:{code}:{props.get('time')}:{props.get('place')}"))
    current = usgs_earthquake_uid(feature)
    return [u for i, u in enumerate(vals) if u and u != current and u not in vals[:i]]


def usgs_earthquake_logical_id(feature: Dict[str, Any]) -> str:
    props = feature.get("properties") or {}
    return str(feature.get("id") or props.get("code") or usgs_earthquake_uid(feature)).strip()


def usgs_earthquake_remarks(feature: Dict[str, Any], distance_miles: Optional[float], depth_km: Optional[float]) -> str:
    props = feature.get("properties") or {}
    mag = usgs_feature_mag(feature)
    place = safe_short_text(props.get("place") or "Unknown location", 160)
    event_time = usgs_feature_time(feature)
    url = str(props.get("url") or "").strip()
    status = str(props.get("status") or "").strip()
    felt = props.get("felt")
    alert = str(props.get("alert") or "").strip()
    lines = [
        "USGS Earthquake",
        f"Magnitude: {mag:.1f}" if mag is not None else "Magnitude: Unknown",
        f"Location: {place}",
        f"Time: {event_time}" if event_time else "",
        f"Depth: {depth_km:.1f} km" if depth_km is not None else "",
        f"Distance: {distance_miles:.1f} mi" if distance_miles is not None else "",
        f"Felt reports: {felt}" if felt not in (None, "") else "",
        f"Alert: {alert}" if alert else "",
        f"Status: {status}" if status else "",
        "Source: USGS Earthquake Hazards Program",
        url,
    ]
    return "\n".join([line for line in lines if line])


def usgs_earthquake_to_cot(feature: Dict[str, Any], stale_seconds: int, distance_miles: Optional[float]) -> Optional[str]:
    lat, lon, depth_km = usgs_feature_lat_lon_depth(feature)
    if lat is None or lon is None:
        return None
    props = feature.get("properties") or {}
    mag = usgs_feature_mag(feature)
    style = usgs_magnitude_style(mag)
    uid = usgs_earthquake_uid(feature)
    t, stale = cot_stale_time(max(300, stale_seconds))
    mag_text = f"M{mag:.1f}" if mag is not None else "M?"
    place = safe_short_text(props.get("place") or "Earthquake", 42)
    callsign = safe_short_text(f"USGS {mag_text} {place}", 64)
    remarks = usgs_earthquake_remarks(feature, distance_miles, depth_km)
    updated = usgs_feature_time(feature)
    cot = (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="{xml_attr(style["type"])}" how="m-g" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'<contact callsign="{xml_attr(callsign)}"/>'
        f'<remarks>{xml_text(remarks)}</remarks>'
        f'<status readiness="true"/>'
        f'<color argb="{xml_attr(style["argb"])}" value="{xml_attr(style["hex"])}"/>'
        f'<usericon iconsetpath="COT_MAPPING_SPOTMAP/b-m-p-s-m/{xml_attr(style["argb"])}"/>'
        f'<archive value="false"/>'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="usgs_earthquakes" adapter="usgs-fdsn-event-geojson" '
        f'magnitude="{xml_attr("" if mag is None else f"{mag:.1f}")}" '
        f'event_id="{xml_attr(feature.get("id") or "")}" updated="{xml_attr(updated)}"/>'
        f'</detail></event>'
    )
    return cot


def process_usgs_earthquakes(cfg: Dict[str, str]) -> Dict[str, Any]:
    prefix = "EXTSRC_USGS_EARTHQUAKES"
    center_lat, center_lon, center_source = resolve_adsb_center(source_id="usgs")
    update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "5", "0"))
    stale_seconds = duration_seconds(cfg, prefix, "STALE", ("1", "0", "0")) or 86400
    range_miles = float_value(cfg.get(f"{prefix}_RANGE_MILES", "250"), 250.0, 1.0)
    min_magnitude = float_value(cfg.get(f"{prefix}_MIN_MAGNITUDE", "2.5"), 2.5, 0.0)
    timeframe_hours = float_value(cfg.get(f"{prefix}_TIMEFRAME_HOURS", "24"), 24.0, 1.0)
    max_features = int_value(cfg.get(f"{prefix}_MAX_FEATURES", "100"), 100, 1)

    result: Dict[str, Any] = {
        "id": "usgs_earthquakes",
        "name": "USGS Earthquakes",
        "adapter_live": True,
        "api_url": USGS_EARTHQUAKES_URL,
        "last_fetch": now_iso(),
        "last_error": "",
        "center_source_used": center_source,
        "center_lat": center_lat,
        "center_lon": center_lon,
        "range_miles_requested": range_miles,
        "range_miles_used": range_miles,
        "minimum_magnitude_used": min_magnitude,
        "timeframe_hours_used": timeframe_hours,
        "max_features_used": max_features,
        "features_received": 0,
        "features_in_range": 0,
        "features_published": 0,
        "skipped_bad_coordinates": 0,
        "skipped_outside_range": 0,
        "send_errors": 0,
        "next_update_seconds": max(60, update_seconds or 300),
    }
    if center_lat is None or center_lon is None:
        result.update({
            "state": "no-center",
            "message": "USGS Earthquakes waiting for EUD/Priority Chain center before fetching.",
        })
        return result

    data, query_url = fetch_usgs_earthquakes(center_lat, center_lon, range_miles, min_magnitude, timeframe_hours, max_features)
    result["usgs_query_url"] = query_url
    features = data.get("features") if isinstance(data, dict) else []
    if not isinstance(features, list):
        features = []
    result["features_received"] = len(features)
    metadata = data.get("metadata") if isinstance(data, dict) else {}
    if isinstance(metadata, dict):
        result["usgs_status"] = metadata.get("status")
        result["usgs_title"] = metadata.get("title")
        result["usgs_count"] = metadata.get("count")

    published = 0
    send_errors: List[str] = []
    live_state_items: List[Dict[str, Any]] = []
    current_records: List[Dict[str, Any]] = []
    seen_logical: set[str] = set()
    result["duplicates_suppressed"] = 0
    result["legacy_uid_deletes_sent"] = 0
    in_range = 0
    for feature in features:
        if published >= max_features:
            break
        if not isinstance(feature, dict):
            continue
        lat, lon, _depth = usgs_feature_lat_lon_depth(feature)
        if lat is None or lon is None:
            result["skipped_bad_coordinates"] += 1
            continue
        dist = haversine_miles(center_lat, center_lon, lat, lon)
        if range_miles > 0 and dist > range_miles:
            result["skipped_outside_range"] += 1
            continue
        in_range += 1
        logical_id = usgs_earthquake_logical_id(feature)
        if logical_id in seen_logical:
            result["duplicates_suppressed"] += 1
            continue
        seen_logical.add(logical_id)
        cot = usgs_earthquake_to_cot(feature, stale_seconds, dist)
        if not cot:
            continue
        ok, msg = send_external_cot(cot, cfg)
        if ok:
            published += 1
            uid = usgs_earthquake_uid(feature)
            legacy_uids = usgs_earthquake_legacy_uids(feature)
            register_external_uid(current_records, logical_id, uid)
            for legacy_uid in legacy_uids:
                del_ok, del_msg = send_external_delete(legacy_uid, cfg, "usgs-canonical-uid-replacement")
                if del_ok:
                    result["legacy_uid_deletes_sent"] += 1
        else:
            send_errors.append(msg)
    result["features_in_range"] = in_range
    update_external_uid_registry("usgs_earthquakes", current_records, cfg, result)
    result["features_published"] = published
    result["send_errors"] = len(send_errors)
    if send_errors:
        result["last_error"] = "; ".join(send_errors[:3])
        result["state"] = "error" if published == 0 else "degraded"
        result["message"] = f"USGS fetched {len(features)} earthquake(s); published {published}, {len(send_errors)} send error(s)."
    elif published > 0:
        result["state"] = "publishing"
        result["message"] = f"USGS fetched {len(features)} earthquake(s); {published} matching earthquake event(s) published."
        result["last_success"] = now_iso()
    else:
        result["state"] = "ok-no-earthquakes"
        result["message"] = f"USGS fetched {len(features)} earthquake(s); no events matched magnitude/timeframe/range settings."
        result["last_success"] = now_iso()
    return result

def fetch_nws_active_alerts() -> Dict[str, Any]:
    # Do not add cache-busting parameters; NWS explicitly designs the API to be cache friendly.
    return http_get_json(NWS_ACTIVE_ALERTS_URL)


def safe_cache_name(value: str) -> str:
    digest = hashlib.sha1(str(value or "").encode("utf-8", errors="replace")).hexdigest()
    return f"{digest}.json"


def is_nws_zone_url(url: Any) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
        return parsed.scheme == "https" and parsed.netloc == "api.weather.gov" and parsed.path.startswith("/zones/")
    except Exception:
        return False


def zone_cache_path(url: str) -> Any:
    return NWS_ZONE_CACHE_DIR / safe_cache_name(url)


def load_cached_zone(url: str, ttl_seconds: int) -> Tuple[Optional[Dict[str, Any]], bool]:
    path = zone_cache_path(url)
    if ttl_seconds <= 0 or not path.exists():
        return None, False
    try:
        envelope = read_json(path, {})
        fetched_at = parse_iso_time(envelope.get("fetched_at"))
        if not fetched_at:
            return None, False
        age = (dt.datetime.now(dt.timezone.utc) - fetched_at).total_seconds()
        if age > ttl_seconds:
            return None, False
        data = envelope.get("data")
        if isinstance(data, dict):
            return data, True
    except Exception:
        return None, False
    return None, False


def save_cached_zone(url: str, data: Dict[str, Any]) -> None:
    try:
        NWS_ZONE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_json(zone_cache_path(url), {
            "url": url,
            "fetched_at": now_iso(),
            "data": data,
        })
    except Exception as exc:
        log(f"NWS zone cache write error for {url}: {exc}")


def get_nws_zone_feature(url: str, result: Dict[str, Any], memory_cache: Dict[str, Dict[str, Any]], ttl_seconds: int, max_network_fetches: int) -> Optional[Dict[str, Any]]:
    if not is_nws_zone_url(url):
        result["zone_urls_invalid"] += 1
        return None
    if url in memory_cache:
        result["zone_geometry_memory_hits"] += 1
        return memory_cache[url]
    cached, hit = load_cached_zone(url, ttl_seconds)
    if hit and isinstance(cached, dict):
        result["zone_geometry_cache_hits"] += 1
        memory_cache[url] = cached
        return cached
    if max_network_fetches >= 0 and int(result.get("zone_geometry_fetches", 0)) >= max_network_fetches:
        result["zone_geometry_fetch_limited"] += 1
        return None
    try:
        result["zone_geometry_fetches"] += 1
        data = http_get_json(url, timeout=20.0)
        if isinstance(data, dict):
            save_cached_zone(url, data)
            memory_cache[url] = data
            return data
        result["zone_geometry_fetch_errors"] += 1
        return None
    except Exception as exc:
        result["zone_geometry_fetch_errors"] += 1
        log(f"NWS zone fetch error for {url}: {exc}")
        return None


def extract_zone_geometry(zone_feature: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(zone_feature, dict):
        return None
    geometry = zone_feature.get("geometry")
    if isinstance(geometry, dict) and geometry.get("type") in ("Polygon", "MultiPolygon", "LineString", "MultiLineString", "Point", "MultiPoint", "GeometryCollection"):
        return geometry
    # Be tolerant if a future endpoint returns a FeatureCollection for a zone.
    if zone_feature.get("type") == "FeatureCollection":
        for child in zone_feature.get("features") or []:
            if isinstance(child, dict):
                geometry = child.get("geometry")
                if isinstance(geometry, dict):
                    return geometry
    return None


def zone_metadata(zone_url: str, zone_feature: Optional[Dict[str, Any]], geometry: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    props = zone_feature.get("properties") if isinstance(zone_feature, dict) and isinstance(zone_feature.get("properties"), dict) else {}
    return {
        "zone_url": zone_url,
        "zone_id": first_text(props, "id") or zone_url.rstrip("/").split("/")[-1],
        "zone_name": first_text(props, "name"),
        "zone_type": first_text(props, "type") or zone_url.rstrip("/").split("/")[-2],
        "zone_geometry_type": str((geometry or {}).get("type") or ""),
    }


def nws_zone_coverage_domain(zone_info: Optional[Dict[str, Any]], feature: Optional[Dict[str, Any]] = None) -> str:
    """Classify one NWS geometry into a non-crossing coverage domain.

    Marine forecast zones and terrestrial/coastal-land zones may share the
    shoreline, but cleaning or unioning them together corrupts alert ownership.
    """
    info = zone_info if isinstance(zone_info, dict) else {}
    explicit = str(info.get("coverage_domain") or "").strip().lower()
    if explicit:
        return explicit
    zone_id = str(info.get("zone_id") or "").strip().upper()
    zone_type = str(info.get("zone_type") or "").strip().lower()
    zone_name = str(info.get("zone_name") or "").strip().lower()
    if len(zone_id) >= 2 and zone_id[:2] in NWS_MARINE_UGC_PREFIXES:
        return "marine"
    if zone_type in {"marine", "offshore", "coastal-waters"}:
        return "marine"
    marine_terms = (
        "coastal waters", "offshore waters", "outer waters", "inner waters",
        "waters from", "open waters", "lake waters", "channel from",
        "strait", "sound", "bay waters",
    )
    if any(term in zone_name for term in marine_terms):
        return "marine"
    provenance = str(info.get("geometry_provenance") or "").strip().lower()
    if provenance == "storm-polygon":
        return "storm"
    if zone_type == "storm":
        return "storm"
    if provenance.startswith("direct") or zone_type == "direct":
        return "direct"
    return "terrestrial"


def nws_feature_member_ids(feature: Dict[str, Any]) -> Tuple[str, ...]:
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    values: set[str] = set()
    embedded = props.get("_takgateway_nws_member_ids")
    if isinstance(embedded, (list, tuple, set)):
        values.update(str(value).strip() for value in embedded if str(value).strip())
    # Combined features use a synthetic TAKGATE-NWS-CLUSTER id. That id is an
    # implementation identity, not an active NWS product, and must never leak
    # into per-part alert membership or CoT metadata.
    if not values:
        alert_id = nws_alert_id(feature)
        if alert_id:
            values.add(alert_id)
    return tuple(sorted(values))


def nws_membership_key(feature: Dict[str, Any]) -> str:
    return "|".join(nws_feature_member_ids(feature))


def nws_candidate_domain(item: Tuple[Any, ...]) -> str:
    return nws_zone_coverage_domain(item[5] if len(item) > 5 else None, item[4] if len(item) > 4 else None)


def nws_candidate_geometry_key(item: Tuple[Any, ...]) -> str:
    ring = ring_without_closure(item[3] if len(item) > 3 else [])
    payload = [[round(float(lat), 7), round(float(lon), 7)] for lat, lon in ring]
    return hashlib.sha1(json.dumps(payload, separators=(",", ":")).encode("utf-8")).hexdigest()


def nws_precombine_exact_zone_membership(
    candidates: List[Tuple[int, str, float, List[Tuple[float, float]], Dict[str, Any], Optional[Dict[str, Any]], int]],
    result: Dict[str, Any],
) -> List[Tuple[int, str, float, List[Tuple[float, float]], Dict[str, Any], Optional[Dict[str, Any]], int]]:
    """Combine duplicate alert records for the same exact NWS zone part.

    This is the safe place to form multi-product labels: every combined alert
    applies to the complete same source-zone geometry. Connected neighboring
    zones are not combined here.
    """
    grouped: Dict[Tuple[str, str, str], List[Any]] = {}
    passthrough: List[Any] = []
    for item in candidates:
        info = item[5] if isinstance(item[5], dict) else {}
        domain = nws_candidate_domain(item)
        zone_id = str(info.get("zone_id") or "").strip()
        provenance = str(info.get("geometry_provenance") or "").strip()
        if provenance != "ugc-zone-fabric" or not zone_id:
            updated_info = dict(info)
            updated_info["coverage_domain"] = domain
            passthrough.append((item[0], item[1], item[2], item[3], item[4], updated_info, item[6]))
            continue
        key = (domain, zone_id, nws_candidate_geometry_key(item))
        grouped.setdefault(key, []).append(item)

    output: List[Any] = list(passthrough)
    combined_groups = 0
    combined_records = 0
    for (domain, zone_id, _geometry_key), items in sorted(grouped.items(), key=lambda row: row[0]):
        features = [item[4] for item in items]
        feature = features[0] if len(items) == 1 else nws_combined_feature(features, cluster_kind="exact-zone-membership")
        if len(items) > 1:
            combined_groups += 1
            combined_records += len(items) - 1
        rank = max(int(item[0]) for item in items)
        sent = max(str(item[1] or "") for item in items)
        distance = min(float(item[2] or 0.0) for item in items)
        base_info = dict(items[0][5] or {})
        legacy_uids: List[str] = []
        for item in items:
            for uid in candidate_legacy_uids(item[4], item[5], item[6]):
                if uid not in legacy_uids:
                    legacy_uids.append(uid)
        member_ids = list(nws_feature_member_ids(feature))
        base_info.update({
            "coverage_domain": domain,
            "exact_zone_membership": True,
            "member_alert_count": len(member_ids),
            "member_alert_ids": ",".join(member_ids),
            "legacy_uids": legacy_uids,
        })
        output.append((rank, sent, distance, items[0][3], feature, base_info, 0))
    result["coverage_exact_zone_membership_groups"] = combined_groups
    result["coverage_exact_zone_membership_records_absorbed"] = combined_records
    return output


def iter_alert_zone_geometries(props: Dict[str, Any], result: Dict[str, Any], memory_cache: Dict[str, Dict[str, Any]], ttl_seconds: int, max_network_fetches: int) -> Iterable[Tuple[Dict[str, Any], Dict[str, Any]]]:
    zones = props.get("affectedZones") or []
    if not isinstance(zones, list):
        zones = []
    seen: set = set()
    for raw_url in zones:
        zurl = str(raw_url or "").strip()
        if not zurl:
            continue
        result["zone_urls_seen"] += 1
        if zurl in seen:
            result["zone_urls_duplicate_in_alert"] += 1
            continue
        seen.add(zurl)
        result.setdefault("zone_urls_unique_seen", {})[zurl] = True
        zone = get_nws_zone_feature(zurl, result, memory_cache, ttl_seconds, max_network_fetches)
        geometry = extract_zone_geometry(zone)
        if not geometry:
            result["zone_geometry_missing"] += 1
            continue
        result["zone_geometry_resolved"] += 1
        yield geometry, zone_metadata(zurl, zone, geometry)


def normalize_threshold(value: str) -> int:
    text = str(value or "advisory").strip().lower()
    if text in NWS_EVENT_RANKS:
        return NWS_EVENT_RANKS[text]
    if text in NWS_CAP_SEVERITY_RANKS:
        return NWS_CAP_SEVERITY_RANKS[text]
    aliases = {
        "warn": 3,
        "warnings": 3,
        "watches": 2,
        "advisories": 1,
        "all": 0,
        "any": 0,
    }
    return aliases.get(text, 1)


def nws_alert_rank(props: Dict[str, Any]) -> Tuple[int, str]:
    event = first_text(props, "event", "headline")
    blob = f"{event} {first_text(props, 'headline')} {first_text(props, 'description')}".lower()
    event_rank = -1
    event_label = ""
    for word, rank in NWS_EVENT_RANKS.items():
        if word in blob:
            if rank > event_rank:
                event_rank = rank
                event_label = NWS_RANK_LABELS.get(rank, word.title())
    cap_text = first_text(props, "severity").lower()
    cap_rank = NWS_CAP_SEVERITY_RANKS.get(cap_text, 0)
    rank = max(event_rank, cap_rank)
    if rank < 0:
        rank = cap_rank
    label = event_label or NWS_RANK_LABELS.get(rank, first_text(props, "severity") or "Alert")
    return rank, label


def iter_geojson_points(geometry: Optional[Dict[str, Any]]) -> Iterable[Tuple[float, float]]:
    if not isinstance(geometry, dict):
        return
    gtype = str(geometry.get("type") or "")
    coords = geometry.get("coordinates")

    def emit(obj: Any) -> Iterable[Tuple[float, float]]:
        if isinstance(obj, (list, tuple)) and len(obj) >= 2 and isinstance(obj[0], (int, float)) and isinstance(obj[1], (int, float)):
            lon = float(obj[0])
            lat = float(obj[1])
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                yield lat, lon
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                yield from emit(item)

    if gtype in ("Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon", "GeometryCollection"):
        if gtype == "GeometryCollection":
            for child in geometry.get("geometries") or []:
                yield from iter_geojson_points(child)
        else:
            yield from emit(coords)


def exterior_rings(geometry: Optional[Dict[str, Any]]) -> List[List[Tuple[float, float]]]:
    if not isinstance(geometry, dict):
        return []
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    raw_rings: List[Any] = []
    try:
        if gtype == "Polygon" and coords:
            raw_rings = [coords[0]] if coords and coords[0] else []
        elif gtype == "MultiPolygon" and coords:
            raw_rings = [poly[0] for poly in coords if poly and poly[0]]
    except Exception:
        raw_rings = []
    rings: List[List[Tuple[float, float]]] = []
    for ring in raw_rings:
        output: List[Tuple[float, float]] = []
        for pair in ring or []:
            try:
                lon = float(pair[0])
                lat = float(pair[1])
                if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                    output.append((lat, lon))
            except Exception:
                continue
        if len(output) >= 3:
            rings.append(output)
    return rings


def first_exterior_ring(geometry: Optional[Dict[str, Any]]) -> List[Tuple[float, float]]:
    rings = exterior_rings(geometry)
    return rings[0] if rings else []


def point_in_ring(lat: float, lon: float, ring: List[Tuple[float, float]]) -> bool:
    if len(ring) < 3:
        return False
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        yi, xi = ring[i]  # stored as lat, lon; x is lon, y is lat
        yj, xj = ring[j]
        if ((yi > lat) != (yj > lat)):
            x_intersect = (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi
            if lon < x_intersect:
                inside = not inside
        j = i
    return inside


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_miles = 3958.7613
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1 - a)))
    return radius_miles * c



def signed_argb_with_alpha(argb_value: Any, alpha: int = 80) -> str:
    """Return a signed Android/TAK ARGB integer with a replacement alpha byte."""
    try:
        base = int(str(argb_value).strip())
    except Exception:
        base = -256
    if base < 0:
        base = base & 0xFFFFFFFF
    alpha = max(0, min(255, int(alpha)))
    value = ((alpha & 0xFF) << 24) | (base & 0x00FFFFFF)
    if value > 0x7FFFFFFF:
        value -= 0x100000000
    return str(value)


def ring_without_closure(ring: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    pts = list(ring or [])
    if len(pts) >= 2:
        first = pts[0]
        last = pts[-1]
        if abs(first[0] - last[0]) < 1e-9 and abs(first[1] - last[1]) < 1e-9:
            pts = pts[:-1]
    return pts


def simplify_ring_for_cot(ring: List[Tuple[float, float]], max_vertices: int = 120) -> Tuple[List[Tuple[float, float]], int]:
    """Downsample very detailed public-zone boundaries so CoT remains lightweight."""
    pts = ring_without_closure(ring)
    original = len(pts)
    if original <= max(3, max_vertices):
        return pts, original
    keep = max(3, int(max_vertices))
    simplified: List[Tuple[float, float]] = []
    used = set()
    for i in range(keep):
        idx = int(round(i * (original - 1) / float(keep - 1)))
        if idx in used:
            continue
        used.add(idx)
        simplified.append(pts[idx])
    if len(simplified) < 3:
        simplified = pts[:3]
    return simplified, original


def ring_representative_point(ring: List[Tuple[float, float]]) -> Optional[Tuple[float, float]]:
    pts = ring_without_closure(ring)
    if not pts:
        return None
    min_lat = min(p[0] for p in pts)
    max_lat = max(p[0] for p in pts)
    min_lon = min(p[1] for p in pts)
    max_lon = max(p[1] for p in pts)
    return (min_lat + max_lat) / 2.0, (min_lon + max_lon) / 2.0


def ring_matches_range(ring: List[Tuple[float, float]], center_lat: float, center_lon: float, range_miles: float) -> Tuple[bool, Optional[float], str]:
    pts = ring_without_closure(ring)
    if len(pts) < 3:
        return False, None, "ring-too-small"
    if point_in_ring(center_lat, center_lon, pts):
        return True, 0.0, "center-inside-polygon"
    rep = ring_representative_point(pts)
    if rep:
        rep_dist = haversine_miles(center_lat, center_lon, rep[0], rep[1])
        if rep_dist <= range_miles:
            return True, rep_dist, "representative-point"
    nearest = None
    for plat, plon in pts:
        dist = haversine_miles(center_lat, center_lon, plat, plon)
        if nearest is None or dist < nearest:
            nearest = dist
        if dist <= range_miles:
            return True, dist, "geometry-vertex"
    return False, nearest, "outside-range"


def matching_polygon_rings(geometry: Optional[Dict[str, Any]], center_lat: float, center_lon: float, range_miles: float) -> List[Tuple[List[Tuple[float, float]], Optional[float], str]]:
    matches: List[Tuple[List[Tuple[float, float]], Optional[float], str]] = []
    for ring in exterior_rings(geometry):
        ok, distance, reason = ring_matches_range(ring, center_lat, center_lon, range_miles)
        if ok:
            pts = ring_without_closure(ring)
            if len(pts) >= 3:
                matches.append((pts, distance, reason))
    return matches



def nws_alert_id(feature: Dict[str, Any]) -> str:
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    return first_text(props, "id", "@id") or str(feature.get("id") or "").strip() or first_text(props, "headline", "event")


def normalized_key_text(value: Any, max_len: int = 160) -> str:
    text = re.sub(r"\s+", " ", str(value or "").strip().lower())
    return text[:max_len]



def shapely_polygon_from_ring(ring: List[Tuple[float, float]]):
    if not SHAPELY_AVAILABLE or ShapelyPolygon is None:
        return None
    pts = ring_without_closure(ring)
    if len(pts) < 3:
        return None
    lonlat = [(lon, lat) for lat, lon in pts]
    try:
        poly = ShapelyPolygon(lonlat)
        if poly.is_empty:
            return None
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty:
            return None
        return poly
    except Exception:
        return None


def rings_from_shapely_geometry(geom: Any) -> List[List[Tuple[float, float]]]:
    rings: List[List[Tuple[float, float]]] = []
    if not SHAPELY_AVAILABLE or geom is None:
        return rings
    try:
        if geom.is_empty:
            return rings
        if ShapelyPolygon is not None and isinstance(geom, ShapelyPolygon):
            coords = list(geom.exterior.coords)
            ring: List[Tuple[float, float]] = []
            for lon, lat, *_rest in coords:
                latf = float(lat)
                lonf = float(lon)
                if -90.0 <= latf <= 90.0 and -180.0 <= lonf <= 180.0:
                    ring.append((latf, lonf))
            if len(ring_without_closure(ring)) >= 3:
                rings.append(ring_without_closure(ring))
        elif ShapelyMultiPolygon is not None and isinstance(geom, ShapelyMultiPolygon):
            parts = list(geom.geoms)
            parts.sort(key=lambda g: getattr(g, "area", 0.0), reverse=True)
            for part in parts:
                rings.extend(rings_from_shapely_geometry(part))
        elif ShapelyGeometryCollection is not None and isinstance(geom, ShapelyGeometryCollection):
            parts = [g for g in geom.geoms if not getattr(g, "is_empty", True)]
            parts.sort(key=lambda g: getattr(g, "area", 0.0), reverse=True)
            for part in parts:
                rings.extend(rings_from_shapely_geometry(part))
    except Exception:
        return rings
    return rings



def merged_zone_info(member_zone_infos: List[Optional[Dict[str, Any]]], group_key: str, part_index: int, part_count: int, source_count: int, legacy_uids: List[str]) -> Dict[str, Any]:
    ids: List[str] = []
    names: List[str] = []
    types: List[str] = []
    for zi in member_zone_infos:
        if not isinstance(zi, dict):
            continue
        zid = str(zi.get("zone_id") or "").strip()
        zname = str(zi.get("zone_name") or "").strip()
        ztype = str(zi.get("zone_type") or "").strip()
        if zid and zid not in ids:
            ids.append(zid)
        if zname and zname not in names:
            names.append(zname)
        if ztype and ztype not in types:
            types.append(ztype)
    digest = hashlib.sha1(group_key.encode("utf-8", errors="replace")).hexdigest()[:10].upper()
    return {
        "zone_id": f"merged-{digest}-p{part_index + 1}",
        "zone_name": f"merged {source_count} zone polygon(s)" if source_count != 1 else "merged zone polygon",
        "zone_type": "merged",
        "zone_geometry_type": "MergedPolygon" if part_count == 1 else "MergedMultiPolygon",
        "merged": True,
        "merged_source_polygons": source_count,
        "merged_part_index": part_index,
        "merged_part_count": part_count,
        "merged_zone_ids": ",".join(ids[:40]),
        "merged_zone_names": ", ".join(names[:20]),
        "merged_zone_types": ",".join(types[:10]),
        "legacy_uids": legacy_uids,
    }


def candidate_legacy_uids(feature: Dict[str, Any], zone_info: Optional[Dict[str, Any]], shape_index: int) -> List[str]:
    alert_id = nws_alert_id(feature)
    zone_id = str((zone_info or {}).get("zone_id") or "direct")
    return [
        stable_uid("NWS-V35", alert_id),
        stable_uid("NWS-V36-POLY", f"{alert_id}:{zone_id}:{shape_index}"),
        stable_uid("NWS-V37-POLY", f"{alert_id}:{zone_id}:{shape_index}"),
        stable_uid("NWS-V38-POLY", f"{alert_id}:{zone_id}:{shape_index}"),
        stable_uid("NWS-V39-POLY", f"{alert_id}:{zone_id}:{shape_index}"),
        stable_uid("NWS-V40-POLY", f"{alert_id}:{zone_id}:{shape_index}"),
        stable_uid("NWS-V41-POLY", f"{alert_id}:{zone_id}:{shape_index}"),
        stable_uid("NWS-V42-POLY", f"{alert_id}:{zone_id}:{shape_index}"),
        stable_uid("NWS-V43-POLY", f"{alert_id}:{zone_id}:{shape_index}"),
        stable_uid("NWS-V44-POLY", f"{alert_id}:{zone_id}:{shape_index}"),
    ]



def nws_unique_text(values: Iterable[Any], max_items: int = 40) -> List[str]:
    output: List[str] = []
    seen: set[str] = set()
    for value in values:
        value_text = re.sub(r"\s+", " ", str(value or "").strip())
        if not value_text:
            continue
        key = value_text.casefold()
        if key in seen:
            continue
        seen.add(key)
        output.append(value_text)
        if len(output) >= max_items:
            break
    return output


def nws_feature_member_summary(feature: Dict[str, Any]) -> Dict[str, Any]:
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    rank, rank_label = nws_alert_rank(props)
    return {
        "id": nws_alert_id(feature),
        "event": first_text(props, "event") or "NWS Alert",
        "headline": first_text(props, "headline"),
        "severity": first_text(props, "severity") or "Unknown",
        "rank": rank,
        "rank_label": rank_label,
        "urgency": first_text(props, "urgency") or "Unknown",
        "certainty": first_text(props, "certainty") or "Unknown",
        "area": first_text(props, "areaDesc"),
        "sent": first_text(props, "sent"),
        "effective": first_text(props, "effective", "onset"),
        "expires": first_text(props, "expires", "ends"),
        "description": safe_short_text(first_text(props, "description"), 900),
        "instruction": safe_short_text(first_text(props, "instruction"), 600),
        "sender": first_text(props, "senderName", "sender"),
    }


def nws_combined_feature(features: List[Dict[str, Any]], cluster_kind: str = "overlap") -> Dict[str, Any]:
    members_by_id: Dict[str, Dict[str, Any]] = {}
    for feature in features:
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        embedded = props.get("_takgateway_nws_members")
        if isinstance(embedded, list):
            for member in embedded:
                if isinstance(member, dict) and str(member.get("id") or "").strip():
                    members_by_id[str(member["id"])] = dict(member)
        else:
            member = nws_feature_member_summary(feature)
            if member["id"]:
                members_by_id[str(member["id"])] = member
    members = [members_by_id[key] for key in sorted(members_by_id)]
    if not members:
        members = [nws_feature_member_summary(features[0])] if features else []
    ordered_members = sorted(
        members,
        key=lambda m: (
            -int(m.get("rank") or 0),
            str(m.get("event") or "").casefold(),
            str(m.get("id") or ""),
        ),
    )
    dominant = ordered_members[0]
    member_ids = sorted(str(m.get("id") or "") for m in members if str(m.get("id") or ""))
    cluster_basis = "|".join(member_ids)
    cluster_digest = hashlib.sha1(cluster_basis.encode("utf-8", errors="replace")).hexdigest()[:16].upper()
    # Stable severity-first display ordering. Equal-rank hazards are ordered by
    # normalized event name, so labels do not oscillate between refreshes.
    events = nws_unique_text(m.get("event") for m in ordered_members)
    headlines = nws_unique_text(m.get("headline") for m in members)
    areas = nws_unique_text(m.get("area") for m in members)
    severities = nws_unique_text(m.get("severity") for m in members)
    urgencies = nws_unique_text(m.get("urgency") for m in members)
    certainties = nws_unique_text(m.get("certainty") for m in members)
    sent_values = sorted([str(m.get("sent") or "") for m in members if str(m.get("sent") or "")])
    effective_values = sorted([str(m.get("effective") or "") for m in members if str(m.get("effective") or "")])
    expires_values = sorted([str(m.get("expires") or "") for m in members if str(m.get("expires") or "")])
    props = {
        "id": f"TAKGATE-NWS-CLUSTER-{cluster_digest}",
        "event": " + ".join(events) if events else "NWS Alerts",
        "headline": " | ".join(headlines),
        "severity": str(dominant.get("severity") or "Unknown"),
        "urgency": " / ".join(urgencies) if urgencies else "Unknown",
        "certainty": " / ".join(certainties) if certainties else "Unknown",
        "areaDesc": "; ".join(areas),
        "sent": sent_values[-1] if sent_values else "",
        "effective": effective_values[0] if effective_values else "",
        "expires": expires_values[-1] if expires_values else "",
        "description": "\n\n".join(nws_unique_text((m.get("description") for m in members), max_items=20)),
        "instruction": "\n\n".join(nws_unique_text((m.get("instruction") for m in members), max_items=20)),
        "_takgateway_nws_members": ordered_members,
        "_takgateway_nws_member_ids": member_ids,
        "_takgateway_nws_cluster_id": cluster_digest,
        "_takgateway_nws_cluster_kind": cluster_kind,
        "_takgateway_nws_dominant_rank": int(dominant.get("rank") or 0),
        "_takgateway_nws_dominant_rank_label": str(dominant.get("rank_label") or "Alert"),
        "_takgateway_nws_dominant_event": str(dominant.get("event") or "NWS Alert"),
        "_takgateway_nws_severities": severities,
    }
    return {"id": props["id"], "properties": props}


def nws_geometry_provenance(feature: Dict[str, Any]) -> str:
    """Classify one NWS alert for the NWS-only canonical coverage pipeline."""
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    geometry = feature.get("geometry") if isinstance(feature.get("geometry"), dict) else None
    zones = props.get("affectedZones") if isinstance(props.get("affectedZones"), list) else []
    event = normalized_key_text(first_text(props, "event", "headline"), 160)
    if geometry and any(term in event for term in NWS_STORM_POLYGON_EVENT_TERMS):
        return "storm-polygon"
    if zones:
        return "ugc-zone-fabric"
    if geometry:
        return "direct-polygon"
    return "no-geometry"


def nws_cap_severity_rank(feature: Dict[str, Any]) -> int:
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    severity = first_text(props, "severity").lower()
    if severity in NWS_CAP_SEVERITY_RANKS:
        return int(NWS_CAP_SEVERITY_RANKS[severity])
    return int(nws_alert_rank(props)[0])


def nws_urgency_rank(feature: Dict[str, Any]) -> int:
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    return {"unknown": 0, "past": 1, "future": 2, "expected": 3, "immediate": 4}.get(first_text(props, "urgency").lower(), 0)


def nws_certainty_rank(feature: Dict[str, Any]) -> int:
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    return {"unknown": 0, "unlikely": 1, "possible": 2, "likely": 3, "observed": 4}.get(first_text(props, "certainty").lower(), 0)


def nws_coverage_priority(item: Tuple[int, str, float, List[Tuple[float, float]], Dict[str, Any], Optional[Dict[str, Any]], int]) -> Tuple[int, int, int, int, str, str]:
    feature = item[4]
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    return (
        nws_cap_severity_rank(feature),
        int(item[0]),
        nws_urgency_rank(feature),
        nws_certainty_rank(feature),
        normalized_key_text(first_text(props, "event"), 120),
        nws_alert_id(feature),
    )


def _nws_transform_values(value: Any, fn) -> Any:
    try:
        if isinstance(value, (str, bytes)):
            raise TypeError
        return [fn(float(v)) for v in value]
    except TypeError:
        return fn(float(value))


def nws_metric_transformers(polygons: List[Any]):
    """Return lightweight local lon/lat <-> meter transforms for NWS only."""
    centroids = []
    for polygon in polygons:
        try:
            if polygon is not None and not polygon.is_empty:
                centroids.append(polygon.centroid)
        except Exception:
            continue
    if centroids:
        lon0 = sum(float(point.x) for point in centroids) / len(centroids)
        lat0 = sum(float(point.y) for point in centroids) / len(centroids)
    else:
        lon0 = 0.0
        lat0 = 0.0
    meters_per_degree_lat = 111_132.0
    meters_per_degree_lon = max(1.0, 111_320.0 * math.cos(math.radians(lat0)))

    def forward(x, y, z=None):
        xx = _nws_transform_values(x, lambda value: (value - lon0) * meters_per_degree_lon)
        yy = _nws_transform_values(y, lambda value: (value - lat0) * meters_per_degree_lat)
        return (xx, yy) if z is None else (xx, yy, z)

    def reverse(x, y, z=None):
        xx = _nws_transform_values(x, lambda value: value / meters_per_degree_lon + lon0)
        yy = _nws_transform_values(y, lambda value: value / meters_per_degree_lat + lat0)
        return (xx, yy) if z is None else (xx, yy, z)

    return forward, reverse


def nws_operational_range_mask_metric(
    forward,
    center_lat: float,
    center_lon: float,
    range_miles: float,
    halo_meters: float = NWS_RASTER_FABRIC_RANGE_HALO_METERS,
):
    """Return the circular range-plus-halo mask in publication metric units."""
    if ShapelyPoint is None or shapely_transform is None:
        return None
    try:
        center = shapely_transform(
            forward,
            ShapelyPoint(float(center_lon), float(center_lat)),
        )
        radius_meters = max(0.0, float(range_miles)) * 1609.344 + max(
            0.0, float(halo_meters)
        )
        if radius_meters <= 0.0:
            return None
        return nws_valid_polygon(
            center.buffer(
                radius_meters,
                resolution=NWS_RASTER_FABRIC_RANGE_MASK_RESOLUTION,
            )
        )
    except Exception:
        return None


def nws_valid_polygon(geometry: Any) -> Any:
    if geometry is None:
        return None
    try:
        if geometry.is_empty:
            return None
        if not geometry.is_valid:
            geometry = geometry.buffer(0)
        if geometry.is_empty:
            return None
        return geometry
    except Exception:
        return None


def nws_polygon_parts(geometry: Any, minimum_area: float = NWS_COVERAGE_MIN_FRAGMENT_AREA_SQ_METERS) -> List[Any]:
    output: List[Any] = []
    geometry = nws_valid_polygon(geometry)
    if geometry is None:
        return output
    try:
        if ShapelyPolygon is not None and isinstance(geometry, ShapelyPolygon):
            if float(geometry.area) >= minimum_area:
                output.append(geometry)
        elif ShapelyMultiPolygon is not None and isinstance(geometry, ShapelyMultiPolygon):
            output.extend(part for part in geometry.geoms if float(part.area) >= minimum_area)
        elif ShapelyGeometryCollection is not None and isinstance(geometry, ShapelyGeometryCollection):
            for child in geometry.geoms:
                output.extend(nws_polygon_parts(child, minimum_area))
    except Exception:
        return []
    output.sort(key=lambda part: (-float(part.area), part.wkt[:160]))
    return output


def nws_geometry_polygon_parts_all(geometry: Any, minimum_area: float = 0.01) -> List[Any]:
    output: List[Any] = []
    geometry = nws_valid_polygon(geometry)
    if geometry is None:
        return output
    try:
        if ShapelyPolygon is not None and isinstance(geometry, ShapelyPolygon):
            if float(geometry.area) >= minimum_area:
                output.append(geometry)
        elif ShapelyMultiPolygon is not None and isinstance(geometry, ShapelyMultiPolygon):
            for child in geometry.geoms:
                output.extend(nws_geometry_polygon_parts_all(child, minimum_area))
        elif ShapelyGeometryCollection is not None and isinstance(geometry, ShapelyGeometryCollection):
            for child in geometry.geoms:
                output.extend(nws_geometry_polygon_parts_all(child, minimum_area))
    except Exception:
        return []
    output.sort(key=lambda part: (-float(part.area), part.wkt[:200]))
    return output


def nws_polygon_hole_count(geometry: Any) -> int:
    count = 0
    for polygon in nws_geometry_polygon_parts_all(geometry):
        try:
            count += len(polygon.interiors)
        except Exception:
            pass
    return count


def nws_merge_hole_free_parts(parts: List[Any]) -> List[Any]:
    working = [part for part in parts if part is not None and not getattr(part, "is_empty", True)]
    working.sort(key=lambda part: (-float(part.area), part.wkt[:200]))
    changed = True
    while changed and len(working) > 1:
        changed = False
        for left in range(len(working)):
            if changed:
                break
            for right in range(left + 1, len(working)):
                a, b = working[left], working[right]
                try:
                    if not a.touches(b):
                        continue
                    merged = nws_valid_polygon(shapely_unary_union([a, b]))
                    if not isinstance(merged, ShapelyPolygon) or len(merged.interiors) != 0:
                        continue
                    expected = float(a.area) + float(b.area)
                    if abs(float(merged.area) - expected) > max(0.01, expected * 1e-9):
                        continue
                except Exception:
                    continue
                working[left] = merged
                del working[right]
                working.sort(key=lambda part: (-float(part.area), part.wkt[:200]))
                changed = True
                break
    return working


def nws_hole_free_polygon_parts(geometry: Any, result: Dict[str, Any]) -> List[Any]:
    """Convert NWS owner geometry to simple single-ring CoT polygon parts."""
    result.setdefault("coverage_hole_count", 0)
    result.setdefault("coverage_hole_geometries_decomposed", 0)
    result.setdefault("coverage_hole_decomposition_parts", 0)
    output: List[Any] = []
    for polygon in nws_geometry_polygon_parts_all(geometry):
        holes = len(polygon.interiors)
        if holes == 0:
            output.append(polygon)
            continue
        result["coverage_hole_count"] += holes
        result["coverage_hole_geometries_decomposed"] += 1
        if shapely_triangulate is None:
            return []
        clipped_parts: List[Any] = []
        try:
            triangles = shapely_triangulate(polygon)
        except Exception:
            return []
        for triangle in triangles:
            try:
                clipped = nws_valid_polygon(triangle.intersection(polygon))
            except Exception:
                clipped = None
            for part in nws_geometry_polygon_parts_all(clipped):
                if len(part.interiors) == 0:
                    clipped_parts.append(part)
        if not clipped_parts:
            return []
        merged_parts = nws_merge_hole_free_parts(clipped_parts)
        output.extend(merged_parts)
        result["coverage_hole_decomposition_parts"] += len(merged_parts)
    output.sort(key=lambda part: (-float(part.area), part.wkt[:200]))
    return output


def nws_pair_metrics(geometries: List[Any]) -> Dict[str, Any]:
    overlap_area = 0.0
    crossing_pairs = 0
    for left in range(len(geometries)):
        for right in range(left + 1, len(geometries)):
            a, b = geometries[left], geometries[right]
            try:
                overlap_area += max(0.0, float(a.intersection(b).area))
                if a.boundary.crosses(b.boundary) and not a.touches(b):
                    crossing_pairs += 1
            except Exception:
                crossing_pairs += 1
    return {"overlap_area": overlap_area, "crossing_pairs": crossing_pairs}


def nws_validate_coverage_geometries(geometries: List[Any], result: Dict[str, Any], prefix: str) -> bool:
    invalid = 0
    for geometry in geometries:
        try:
            if geometry is None or geometry.is_empty or not geometry.is_valid:
                invalid += 1
        except Exception:
            invalid += 1
    metrics = nws_pair_metrics(geometries)
    shapely_coverage_valid = None
    if shapely_coverage_is_valid is not None and geometries:
        try:
            shapely_coverage_valid = bool(shapely_coverage_is_valid(geometries, gap_width=0.0))
        except Exception:
            shapely_coverage_valid = None
    private_coverage_valid = None
    if geometries:
        try:
            runtime = get_geos314_runtime()
            if runtime.available and callable(getattr(runtime, "validate", None)):
                private_coverage_valid = bool(runtime.validate(geometries, gap_width=0.0))
        except Exception as exc:
            result[f"{prefix}_private_geos_validation_error"] = safe_short_text(str(exc), 240)
            private_coverage_valid = None
    coverage_valid = private_coverage_valid if private_coverage_valid is not None else shapely_coverage_valid
    union_holes = 0
    if geometries and shapely_unary_union is not None:
        try:
            union_holes = nws_polygon_hole_count(shapely_unary_union(geometries))
        except Exception:
            union_holes = 0
    result[f"{prefix}_pairwise_overlap_sq_meters"] = metrics["overlap_area"]
    result[f"{prefix}_crossing_pairs"] = metrics["crossing_pairs"]
    result[f"{prefix}_invalid_geometries"] = invalid
    result[f"{prefix}_coverage_valid"] = coverage_valid
    result[f"{prefix}_private_geos_coverage_valid"] = private_coverage_valid
    result[f"{prefix}_shapely_coverage_valid"] = shapely_coverage_valid
    result[f"{prefix}_unexplained_internal_gaps"] = union_holes
    return bool(
        invalid == 0
        and metrics["crossing_pairs"] == 0
        and metrics["overlap_area"] <= NWS_COVERAGE_FINAL_OVERLAP_TOLERANCE_SQ_METERS
        and coverage_valid is not False
        and union_holes == 0
    )


def nws_round_ring_for_cot(ring: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    rounded: List[Tuple[float, float]] = []
    for lat, lon in ring_without_closure(ring):
        point = (round(float(lat), 7), round(float(lon), 7))
        if not rounded or point != rounded[-1]:
            rounded.append(point)
    if len(rounded) >= 2 and rounded[0] == rounded[-1]:
        rounded.pop()
    return rounded


def nws_last_good_cache_paths() -> List[Path]:
    return [NWS_COVERAGE_LAST_GOOD_FILE, *NWS_COVERAGE_LEGACY_CACHE_FILES]


def nws_write_last_good_candidates(candidates: List[Any], result: Dict[str, Any]) -> None:
    payload = {
        "version": NWS_COVERAGE_CACHE_VERSION,
        "created_at": now_iso(),
        "scope": NWS_COVERAGE_SCOPE,
        "raster_output_cell_meters": float(
            result.get("coverage_raster_fabric_output_cell_meters")
            or NWS_RASTER_FABRIC_OUTPUT_CELL_METERS
        ),
        "raster_base_cell_meters": float(
            result.get("coverage_raster_fabric_base_cell_meters")
            or NWS_RASTER_FABRIC_BASE_CELL_METERS
        ),
        "raster_supersample": int(
            result.get("coverage_raster_fabric_supersample")
            or NWS_RASTER_FABRIC_SUPERSAMPLE
        ),
        "raster_vectorization_mode": str(
            result.get("coverage_raster_fabric_vectorization_mode")
            or "gaussian-marching-squares-exclusive"
        ),
        "polygon_extent_mode": normalize_nws_polygon_extent_mode(
            result.get("coverage_polygon_extent_mode")
        ),
        "candidates": [
            {
                "rank": int(item[0]),
                "sent": str(item[1] or ""),
                "distance": float(item[2] or 0.0),
                "ring": [[float(lat), float(lon)] for lat, lon in item[3]],
                "feature": item[4],
                "zone_info": item[5],
                "shape_index": int(item[6]),
            }
            for item in candidates
        ],
    }
    try:
        atomic_write_json(NWS_COVERAGE_LAST_GOOD_FILE, payload)
        for legacy_path in NWS_COVERAGE_LEGACY_CACHE_FILES:
            try:
                legacy_path.unlink(missing_ok=True)
            except Exception:
                pass
        result["coverage_last_good_cache_written"] = True
        result["coverage_last_good_cache_path"] = str(NWS_COVERAGE_LAST_GOOD_FILE)
    except Exception as exc:
        result["coverage_last_good_cache_written"] = False
        result["coverage_last_good_cache_error"] = safe_short_text(str(exc), 240)


def nws_load_last_good_candidates(result: Dict[str, Any]) -> List[Any]:
    payload: Dict[str, Any] = {}
    source_path: Optional[Path] = None
    for candidate_path in nws_last_good_cache_paths():
        try:
            candidate_payload = read_json(candidate_path, {})
        except Exception:
            candidate_payload = {}
        if not isinstance(candidate_payload, dict):
            continue
        if candidate_payload.get("version") not in NWS_COVERAGE_CACHE_COMPATIBLE_VERSIONS:
            continue
        desired_cell = float(
            result.get("coverage_raster_fabric_output_cell_meters")
            or NWS_RASTER_FABRIC_OUTPUT_CELL_METERS
        )
        try:
            cached_cell = float(candidate_payload.get("raster_output_cell_meters"))
        except Exception:
            cached_cell = 0.0
        if abs(cached_cell - desired_cell) > 0.01:
            result["coverage_last_good_cache_profile_mismatch"] = True
            result["coverage_last_good_cache_cell_meters"] = cached_cell
            result["coverage_requested_cell_meters"] = desired_cell
            continue
        desired_extent = normalize_nws_polygon_extent_mode(
            result.get("coverage_polygon_extent_mode")
        )
        cached_extent = normalize_nws_polygon_extent_mode(
            candidate_payload.get("polygon_extent_mode")
        )
        if cached_extent != desired_extent:
            result["coverage_last_good_cache_extent_mismatch"] = True
            result["coverage_last_good_cache_polygon_extent_mode"] = cached_extent
            result["coverage_requested_polygon_extent_mode"] = desired_extent
            continue
        payload = candidate_payload
        source_path = candidate_path
        break
    if not payload or source_path is None:
        return []
    result["coverage_last_good_cache_path"] = str(NWS_COVERAGE_LAST_GOOD_FILE)
    if (
        source_path != NWS_COVERAGE_LAST_GOOD_FILE
        or payload.get("version") != NWS_COVERAGE_CACHE_VERSION
    ):
        try:
            migrated = dict(payload)
            migrated["version"] = NWS_COVERAGE_CACHE_VERSION
            migrated["migrated_at"] = now_iso()
            migrated["migrated_from"] = (
                source_path.name
                if source_path != NWS_COVERAGE_LAST_GOOD_FILE
                else str(payload.get("version") or "legacy-cache-version")
            )
            atomic_write_json(NWS_COVERAGE_LAST_GOOD_FILE, migrated)
            if source_path != NWS_COVERAGE_LAST_GOOD_FILE:
                source_path.unlink(missing_ok=True)
            payload = migrated
            result["coverage_last_good_cache_migrated"] = True
            result["coverage_last_good_cache_migrated_from"] = str(migrated["migrated_from"])
        except Exception as exc:
            result["coverage_last_good_cache_migration_error"] = safe_short_text(str(exc), 240)
    cached = payload.get("candidates")
    if not isinstance(cached, list):
        return []
    now = dt.datetime.now(dt.timezone.utc)
    output = []
    for row in cached:
        if not isinstance(row, dict):
            continue
        feature = row.get("feature") if isinstance(row.get("feature"), dict) else {}
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        expires = parse_iso_time(first_text(props, "expires", "ends"))
        if expires is not None and expires <= now:
            continue
        ring = []
        for point in row.get("ring") or []:
            try:
                ring.append((float(point[0]), float(point[1])))
            except Exception:
                continue
        if len(ring_without_closure(ring)) < 3:
            continue
        output.append((
            int(row.get("rank") or 0), str(row.get("sent") or ""),
            float(row.get("distance") or 0.0), ring_without_closure(ring), feature,
            row.get("zone_info") if isinstance(row.get("zone_info"), dict) else None,
            int(row.get("shape_index") or 0),
        ))
    if output:
        result["coverage_last_good_cache_used"] = True
        result["coverage_last_good_cache_candidates"] = len(output)
        result["coverage_last_good_cache_created_at"] = str(payload.get("created_at") or "")
    return output


def nws_merge_zone_info_for_coverage(record: Dict[str, Any], part_index: int, part_count: int) -> Dict[str, Any]:
    items = record.get("items") or [record["item"]]
    zone_infos = [item[5] for item in items]
    legacy_uids = list(record.get("legacy_uids") or [])
    cluster_id = str(record.get("cluster_id") or hashlib.sha1("|".join(sorted(nws_alert_id(item[4]) for item in items)).encode()).hexdigest()[:16].upper())
    info = merged_zone_info(zone_infos, f"coverage:{record.get('kind') or 'canonical'}:{cluster_id}", part_index, part_count, len(items), legacy_uids)
    feature = record["item"][4]
    member_ids = list(nws_feature_member_ids(feature))
    info.update({
        "canonical_coverage": True,
        "canonical_coverage_exact_ring": True,
        "coverage_scope": NWS_COVERAGE_SCOPE,
        "coverage_pipeline": nws_coverage_pipeline_name(record.get("polygon_extent_mode")),
        "coverage_domain": str(record.get("domain") or nws_zone_coverage_domain(info, feature)),
        "geometry_provenance": ",".join(sorted(nws_unique_text((item[5] or {}).get("geometry_provenance") for item in items))),
        "merged": bool(record.get("display_merge") or len(items) > 1),
        "merged_source_polygons": int(record.get("merged_source_polygons") or len(items)),
        "same_severity_union": bool(record.get("same_severity_union")),
        "same_hazard_union": bool(record.get("same_hazard_union")),
        "same_hazard_dissolve": bool(record.get("same_hazard_dissolve")),
        "shared_boundary_tolerance_merged": bool(record.get("shared_boundary_tolerance_merged")),
        "shared_boundary_tolerance_meters": record.get("shared_boundary_tolerance_meters") if record.get("shared_boundary_tolerance_merged") else "",
        "overlap_merged": bool(record.get("overlap_merged")),
        "overlap_threshold": record.get("overlap_threshold") if record.get("overlap_merged") else "",
        "exact_membership_union": bool(record.get("exact_membership_union")),
        # The raster display geometry is intentionally generalized; exact alert
        # membership remains available in the contributing metadata, not in the
        # cartographic boundary itself.
        "exact_product_membership": not bool(record.get("raster_fabric")) and not bool(record.get("overlap_merged")),
        "member_alert_count": len(member_ids),
        "member_alert_ids": ",".join(member_ids),
        "coverage_cleaned": bool(record.get("coverage_cleaned")),
        "coverage_simplified": bool(record.get("coverage_simplified")),
        "raster_fabric": bool(record.get("raster_fabric")),
        "raster_fabric_sigma": record.get("raster_fabric_sigma") if record.get("raster_fabric") else "",
        "raster_fabric_base_cell_meters": record.get("raster_fabric_base_cell_meters") if record.get("raster_fabric") else "",
        "raster_fabric_output_cell_meters": record.get("raster_fabric_output_cell_meters") if record.get("raster_fabric") else "",
        "polygon_extent_mode": normalize_nws_polygon_extent_mode(
            record.get("polygon_extent_mode")
        ),
        "range_clipped": bool(record.get("range_clipped")),
        "range_miles": record.get("range_miles"),
        "range_halo_meters": record.get("range_halo_meters") if record.get("range_clipped") else "",
        "full_shape_safety_fallback": bool(record.get("raster_cluster_fallback"))
        and normalize_nws_polygon_extent_mode(record.get("polygon_extent_mode"))
        == NWS_POLYGON_EXTENT_FULL_ORIGINAL,
    })
    return info


def nws_exact_membership_union_records(records: List[Dict[str, Any]], result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Union neighboring parts only when domain and alert membership match."""
    if len(records) < 2:
        return records
    parent = list(range(len(records)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def join(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for left in range(len(records)):
        for right in range(left + 1, len(records)):
            a_record = records[left]
            b_record = records[right]
            if str(a_record.get("domain") or "") != str(b_record.get("domain") or ""):
                continue
            if nws_membership_key(a_record["item"][4]) != nws_membership_key(b_record["item"][4]):
                continue
            a, b = a_record["geometry"], b_record["geometry"]
            try:
                overlap = float(a.intersection(b).area)
                shared = float(a.boundary.intersection(b.boundary).length)
            except Exception:
                continue
            if overlap > NWS_COVERAGE_FINAL_OVERLAP_TOLERANCE_SQ_METERS or shared >= NWS_COVERAGE_SHARED_BORDER_MIN_METERS:
                join(left, right)

    groups: Dict[int, List[int]] = {}
    for index in range(len(records)):
        groups.setdefault(find(index), []).append(index)

    output: List[Dict[str, Any]] = []
    for indices in sorted(groups.values(), key=lambda values: tuple(values)):
        members = [records[index] for index in indices]
        geometry = nws_valid_polygon(shapely_unary_union([member["geometry"] for member in members]))
        if geometry is None:
            continue
        items = [item for member in members for item in member.get("items", [member["item"]])]
        item = members[0]["item"]
        if len(members) > 1:
            # Membership is identical by construction. Recombining deduplicates
            # member summaries while preserving the same exact product set.
            feature = nws_combined_feature([member["item"][4] for member in members], cluster_kind="exact-membership-union")
            rank = max(member["item"][0] for member in members)
            sent = max(str(member["item"][1] or "") for member in members)
            distance = min(float(member["item"][2] or 0.0) for member in members)
            item = (rank, sent, distance, [], feature, None, 0)
            result["coverage_exact_membership_groups_merged"] = int(result.get("coverage_exact_membership_groups_merged", 0)) + 1
            result["coverage_exact_membership_polygons_absorbed"] = int(result.get("coverage_exact_membership_polygons_absorbed", 0)) + len(members) - 1
        legacy_uids: List[str] = []
        for member in members:
            for uid in member.get("legacy_uids", []):
                if uid not in legacy_uids:
                    legacy_uids.append(uid)
        shared_boundary_tolerance_merged = any(bool(member.get("shared_boundary_tolerance_merged")) for member in members)
        output.append({
            "item": item,
            "items": items,
            "geometry": geometry,
            "legacy_uids": legacy_uids,
            "cluster_id": str(((item[4].get("properties") or {}).get("_takgateway_nws_cluster_id") or "")),
            "kind": "exact-membership-union" if len(members) > 1 else members[0].get("kind", "canonical"),
            "domain": str(members[0].get("domain") or "terrestrial"),
            "exact_membership_union": len(members) > 1,
            "display_merge": any(bool(member.get("display_merge")) for member in members),
            "same_hazard_union": any(bool(member.get("same_hazard_union")) for member in members),
            "same_hazard_dissolve": any(bool(member.get("same_hazard_dissolve")) for member in members),
            "same_severity_union": any(bool(member.get("same_severity_union")) for member in members),
            "shared_boundary_tolerance_merged": shared_boundary_tolerance_merged,
            "shared_boundary_tolerance_meters": NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS if shared_boundary_tolerance_merged else None,
            "overlap_merged": any(bool(member.get("overlap_merged")) for member in members),
            "overlap_threshold": NWS_OVERLAP_MERGE_THRESHOLD if any(bool(member.get("overlap_merged")) for member in members) else None,
            "merged_source_polygons": sum(int(member.get("merged_source_polygons") or len(member.get("items", [member["item"]]))) for member in members),
        })
    return output



def nws_record_for_membership_geometry(
    source_records: List[Dict[str, Any]],
    geometry: Any,
    domain: str,
    cluster_kind: str,
) -> Optional[Dict[str, Any]]:
    """Create one coverage record whose metadata exactly matches its sources."""
    geometry = nws_valid_polygon(geometry)
    if geometry is None:
        return None
    source_records = [record for record in source_records if isinstance(record, dict)]
    if not source_records:
        return None
    features = [record["item"][4] for record in source_records]
    feature = features[0] if len(source_records) == 1 else nws_combined_feature(features, cluster_kind=cluster_kind)
    rank = max(int(record["item"][0]) for record in source_records)
    sent = max(str(record["item"][1] or "") for record in source_records)
    distance = min(float(record["item"][2] or 0.0) for record in source_records)
    items: List[Any] = []
    legacy_uids: List[str] = []
    for record in source_records:
        for item in record.get("items", [record["item"]]):
            if item not in items:
                items.append(item)
        for uid in record.get("legacy_uids", []):
            if uid not in legacy_uids:
                legacy_uids.append(uid)
    membership_key = nws_membership_key(feature)
    cluster_basis = f"{domain}|{membership_key}"
    cluster_id = hashlib.sha1(cluster_basis.encode("utf-8", errors="replace")).hexdigest()[:16].upper()
    overlap_merged = any(bool(record.get("overlap_merged")) for record in source_records)
    same_hazard_union = any(bool(record.get("same_hazard_union")) for record in source_records)
    same_hazard_dissolve = any(bool(record.get("same_hazard_dissolve")) for record in source_records)
    shared_boundary_tolerance_merged = any(bool(record.get("shared_boundary_tolerance_merged")) for record in source_records)
    display_merge = any(bool(record.get("display_merge")) for record in source_records)
    merged_source_polygons = sum(
        int(record.get("merged_source_polygons") or len(record.get("items", [record["item"]])))
        for record in source_records
    )
    return {
        "item": (rank, sent, distance, [], feature, None, 0),
        "items": items,
        "geometry": geometry,
        "legacy_uids": legacy_uids,
        "cluster_id": cluster_id,
        "kind": cluster_kind,
        "domain": domain,
        "membership_partition": True,
        "display_merge": display_merge,
        "same_hazard_union": same_hazard_union,
        "same_hazard_dissolve": same_hazard_dissolve,
        "same_severity_union": same_hazard_union,
        "shared_boundary_tolerance_merged": shared_boundary_tolerance_merged,
        "shared_boundary_tolerance_meters": NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS if shared_boundary_tolerance_merged else None,
        "overlap_merged": overlap_merged,
        "overlap_threshold": NWS_OVERLAP_MERGE_THRESHOLD if overlap_merged else None,
        "merged_source_polygons": merged_source_polygons,
    }


def nws_feature_display_signature(feature: Dict[str, Any]) -> Tuple[Tuple[str, ...], int, int]:
    """Return stable hazard names plus CAP/product severity for display merging."""
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    embedded = props.get("_takgateway_nws_members")
    members: List[Dict[str, Any]] = []
    if isinstance(embedded, list):
        members = [dict(member) for member in embedded if isinstance(member, dict)]
    if not members:
        members = [nws_feature_member_summary(feature)]
    ordered = sorted(
        members,
        key=lambda member: (
            -int(member.get("rank") or 0),
            str(member.get("event") or "").casefold(),
            str(member.get("id") or ""),
        ),
    )
    events: List[str] = []
    seen: set[str] = set()
    for member in ordered:
        event = re.sub(r"\s+", " ", str(member.get("event") or "NWS Alert").strip())
        key = event.casefold()
        if key and key not in seen:
            seen.add(key)
            events.append(key)
    dominant_product_rank = max((int(member.get("rank") or 0) for member in members), default=0)
    cap_rank = nws_cap_severity_rank(feature)
    return tuple(events), int(cap_rank), int(dominant_product_rank)


def nws_shared_boundary_metrics(a: Any, b: Any) -> Tuple[float, float, float]:
    """Return exact shared edge, polygon gap, and near-coincident edge length.

    Geometries are already in the local metric CRS. The near-edge metric is
    deliberately symmetric: both boundaries must run alongside each other for
    a substantial distance inside the configured tolerance.
    """
    try:
        exact_shared = max(0.0, float(a.boundary.intersection(b.boundary).length))
        gap = max(0.0, float(a.distance(b)))
    except Exception:
        return 0.0, float("inf"), 0.0
    if gap > NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS:
        return exact_shared, gap, 0.0
    try:
        tolerance = float(NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS)
        a_near_b = float(a.boundary.intersection(b.boundary.buffer(tolerance)).length)
        b_near_a = float(b.boundary.intersection(a.boundary.buffer(tolerance)).length)
        near_shared = max(0.0, min(a_near_b, b_near_a))
    except Exception:
        near_shared = 0.0
    return exact_shared, gap, near_shared


def nws_union_with_shared_boundary_tolerance(geometries: List[Any], close_tolerant_seams: bool) -> Any:
    """Union source geometry and optionally close only sub-snap boundary seams.

    The baseline union is always preserved in full. Morphological closing is
    applied only to a same-hazard component that passed the symmetric long-edge
    proximity test, and only at half the configured maximum gap. This removes a
    tiny false seam while retaining the entirety of every source polygon.
    """
    valid = [nws_valid_polygon(geometry) for geometry in geometries]
    valid = [geometry for geometry in valid if geometry is not None]
    if not valid:
        return None
    baseline = nws_valid_polygon(shapely_unary_union(valid))
    if baseline is None or not close_tolerant_seams or len(valid) < 2:
        return baseline
    radius = float(NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS) / 2.0
    if radius <= 0.0:
        return baseline
    try:
        expanded = shapely_unary_union([
            geometry.buffer(radius, resolution=1, join_style=2)
            for geometry in valid
        ])
        closed = expanded.buffer(-radius, resolution=1, join_style=2)
        # Union the closed seam back with the exact originals so no source area
        # can be trimmed by the negative buffer.
        candidate = nws_valid_polygon(shapely_unary_union([baseline, closed]))
        return candidate if candidate is not None else baseline
    except Exception:
        return baseline


def nws_same_hazard_dissolve_key(record: Dict[str, Any]) -> Tuple[str, Tuple[str, ...], int]:
    """Return the visual dissolve key without alert-instance identity.

    Different NWS alert IDs and affected-zone IDs must not prevent adjacent
    polygons for the same hazard and CAP severity from dissolving. Coverage
    domain remains part of the key so marine and terrestrial geometry can
    never be joined across the shoreline.
    """
    feature = record["item"][4]
    events, cap_rank, _product_rank = nws_feature_display_signature(feature)
    return (str(record.get("domain") or "terrestrial"), tuple(events), int(cap_rank))


def nws_dissolve_same_hazard_records(
    records: List[Dict[str, Any]],
    result: Dict[str, Any],
    *,
    stage: str,
) -> List[Dict[str, Any]]:
    """Dissolve connected same-hazard coverage before membership overlay.

    This is deliberately alert-ID agnostic. All touching/overlapping source
    zones with the same normalized hazard, CAP severity, and coverage domain
    become one connected display component. Long near-coincident boundaries
    may also join under the existing bounded topology tolerance. Disconnected
    components stay separate, and all contributing alert/zone provenance is
    retained as metadata on each dissolved component.
    """
    if len(records) < 2:
        return records

    grouped: Dict[Tuple[str, Tuple[str, ...], int], List[Dict[str, Any]]] = {}
    for record in records:
        grouped.setdefault(nws_same_hazard_dissolve_key(record), []).append(record)

    output: List[Dict[str, Any]] = []
    dissolved_groups = 0
    absorbed = 0
    tolerant_groups = 0

    for group_key, group_records in sorted(grouped.items(), key=lambda row: row[0]):
        if len(group_records) < 2:
            output.extend(group_records)
            continue

        parent = list(range(len(group_records)))
        tolerant_pairs: set[Tuple[int, int]] = set()

        def find(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def join(left: int, right: int) -> None:
            left_root, right_root = find(left), find(right)
            if left_root != right_root:
                parent[right_root] = left_root

        for left in range(len(group_records)):
            for right in range(left + 1, len(group_records)):
                a = nws_valid_polygon(group_records[left].get("geometry"))
                b = nws_valid_polygon(group_records[right].get("geometry"))
                if a is None or b is None:
                    continue
                try:
                    intersection_area = max(0.0, float(a.intersection(b).area))
                    exact_shared, gap, near_shared = nws_shared_boundary_metrics(a, b)
                except Exception:
                    continue
                exact_connected = bool(
                    intersection_area > NWS_COVERAGE_FINAL_OVERLAP_TOLERANCE_SQ_METERS
                    or exact_shared >= NWS_COVERAGE_SHARED_BORDER_MIN_METERS
                )
                tolerant_connected = bool(
                    not exact_connected
                    and gap <= NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS
                    and near_shared >= NWS_COVERAGE_NEAR_SHARED_BORDER_MIN_METERS
                )
                if exact_connected or tolerant_connected:
                    join(left, right)
                    if tolerant_connected:
                        tolerant_pairs.add((left, right))

        components: Dict[int, List[int]] = {}
        for index in range(len(group_records)):
            components.setdefault(find(index), []).append(index)

        for indices in sorted(components.values(), key=lambda values: tuple(values)):
            members = [group_records[index] for index in indices]
            if len(members) < 2:
                output.extend(members)
                continue

            tolerant = any(
                left in indices and right in indices
                for left, right in tolerant_pairs
            )
            unioned = nws_union_with_shared_boundary_tolerance(
                [member.get("geometry") for member in members],
                close_tolerant_seams=tolerant,
            )
            parts = nws_geometry_polygon_parts_all(unioned)
            if not parts:
                output.extend(members)
                continue

            for part in parts:
                contributing: List[Dict[str, Any]] = []
                for member in members:
                    geometry = nws_valid_polygon(member.get("geometry"))
                    if geometry is None:
                        continue
                    try:
                        if float(part.intersection(geometry).area) > 0.01 or part.boundary.intersects(geometry.boundary):
                            contributing.append(member)
                    except Exception:
                        continue
                if not contributing:
                    contributing = members

                features = [member["item"][4] for member in contributing]
                feature = nws_combined_feature(features, cluster_kind=f"same-hazard-dissolve-{stage}")
                rank = max(int(member["item"][0]) for member in contributing)
                sent = max(str(member["item"][1] or "") for member in contributing)
                distance = min(float(member["item"][2] or 0.0) for member in contributing)
                items: List[Any] = []
                legacy_uids: List[str] = []
                for member in contributing:
                    for item in member.get("items", [member["item"]]):
                        if item not in items:
                            items.append(item)
                    for uid in member.get("legacy_uids", []):
                        if uid not in legacy_uids:
                            legacy_uids.append(uid)

                output.append({
                    "item": (rank, sent, distance, [], feature, None, 0),
                    "items": items,
                    "geometry": part,
                    "legacy_uids": legacy_uids,
                    "cluster_id": str(((feature.get("properties") or {}).get("_takgateway_nws_cluster_id") or "")),
                    "kind": f"same-hazard-dissolve-{stage}",
                    "domain": group_key[0],
                    "display_merge": True,
                    "same_hazard_dissolve": True,
                    "same_hazard_union": True,
                    "same_severity_union": True,
                    "shared_boundary_tolerance_merged": tolerant,
                    "shared_boundary_tolerance_meters": NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS if tolerant else None,
                    "overlap_merged": any(bool(member.get("overlap_merged")) for member in contributing),
                    "overlap_threshold": NWS_OVERLAP_MERGE_THRESHOLD if any(bool(member.get("overlap_merged")) for member in contributing) else None,
                    "merged_source_polygons": sum(
                        int(member.get("merged_source_polygons") or len(member.get("items", [member["item"]])))
                        for member in contributing
                    ),
                })

            dissolved_groups += 1
            absorbed += len(members) - len(parts)
            tolerant_groups += int(tolerant)

    prefix = f"coverage_same_hazard_dissolve_{stage}"
    result[f"{prefix}_groups"] = int(result.get(f"{prefix}_groups", 0)) + dissolved_groups
    result[f"{prefix}_polygons_absorbed"] = int(result.get(f"{prefix}_polygons_absorbed", 0)) + max(0, absorbed)
    result[f"{prefix}_tolerant_boundary_groups"] = int(result.get(f"{prefix}_tolerant_boundary_groups", 0)) + tolerant_groups
    result[f"{prefix}_alert_identity_agnostic"] = True
    return output


def nws_display_merge_records(
    records: List[Dict[str, Any]],
    result: Dict[str, Any],
    *,
    stage: str,
    allow_overlap_merge: bool,
) -> List[Dict[str, Any]]:
    """Merge NWS records for display without ever crossing coverage domains.

    Rules:
      * same hazard signature + same severity may merge when overlapping,
        sharing an exact edge, or carrying a long near-coincident edge inside
        the bounded topology tolerance;
      * different hazards may merge only when intersection covers >=80% of the
        smaller polygon;
      * every merge uses the full geometry union and the dominant hazard style.
    """
    if len(records) < 2:
        return records
    parent = list(range(len(records)))
    reasons: Dict[Tuple[int, int], str] = {}

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def join(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for left in range(len(records)):
        for right in range(left + 1, len(records)):
            a_record, b_record = records[left], records[right]
            if str(a_record.get("domain") or "") != str(b_record.get("domain") or ""):
                continue
            a = nws_valid_polygon(a_record.get("geometry"))
            b = nws_valid_polygon(b_record.get("geometry"))
            if a is None or b is None:
                continue
            try:
                intersection_area = float(a.intersection(b).area)
                smaller_area = min(float(a.area), float(b.area))
                intersects = bool(a.intersects(b))
                shared, boundary_gap, near_shared = nws_shared_boundary_metrics(a, b)
            except Exception:
                continue
            same_signature = (
                nws_feature_display_signature(a_record["item"][4])
                == nws_feature_display_signature(b_record["item"][4])
            )
            tolerant_common_boundary = bool(
                same_signature
                and not intersects
                and boundary_gap <= NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS
                and near_shared >= NWS_COVERAGE_NEAR_SHARED_BORDER_MIN_METERS
            )
            same_hazard_touch = same_signature and (
                intersects
                or intersection_area > NWS_COVERAGE_FINAL_OVERLAP_TOLERANCE_SQ_METERS
                or shared >= NWS_COVERAGE_SHARED_BORDER_MIN_METERS
                or tolerant_common_boundary
            )
            overlap_ratio = intersection_area / smaller_area if smaller_area > 0.0 else 0.0
            high_overlap = bool(
                allow_overlap_merge
                and overlap_ratio + 1.0e-12 >= NWS_OVERLAP_MERGE_THRESHOLD
            )
            if same_hazard_touch or high_overlap:
                join(left, right)
                if tolerant_common_boundary:
                    reasons[(left, right)] = "same-hazard-tolerant-boundary"
                else:
                    reasons[(left, right)] = "same-hazard" if same_hazard_touch else "80-percent-overlap"

    groups: Dict[int, List[int]] = {}
    for index in range(len(records)):
        groups.setdefault(find(index), []).append(index)

    output: List[Dict[str, Any]] = []
    merged_groups = 0
    absorbed = 0
    overlap_groups = 0
    same_hazard_groups = 0
    tolerant_boundary_groups = 0
    for indices in sorted(groups.values(), key=lambda values: tuple(values)):
        members = [records[index] for index in indices]
        if len(members) == 1:
            output.append(members[0])
            continue
        component_reasons = {
            reason
            for (left, right), reason in reasons.items()
            if left in indices and right in indices
        }
        tolerant_boundary_merged = "same-hazard-tolerant-boundary" in component_reasons
        geometry = nws_union_with_shared_boundary_tolerance(
            [member["geometry"] for member in members],
            close_tolerant_seams=tolerant_boundary_merged,
        )
        if geometry is None:
            output.extend(members)
            continue
        features = [member["item"][4] for member in members]
        feature = nws_combined_feature(features, cluster_kind=f"display-merge-{stage}")
        rank = max(int(member["item"][0]) for member in members)
        sent = max(str(member["item"][1] or "") for member in members)
        distance = min(float(member["item"][2] or 0.0) for member in members)
        items: List[Any] = []
        legacy_uids: List[str] = []
        for member in members:
            for item in member.get("items", [member["item"]]):
                if item not in items:
                    items.append(item)
            for uid in member.get("legacy_uids", []):
                if uid not in legacy_uids:
                    legacy_uids.append(uid)
        overlap_merged = "80-percent-overlap" in component_reasons
        same_hazard_merged = "same-hazard" in component_reasons
        output.append({
            "item": (rank, sent, distance, [], feature, None, 0),
            "items": items,
            "geometry": geometry,
            "legacy_uids": legacy_uids,
            "cluster_id": str(((feature.get("properties") or {}).get("_takgateway_nws_cluster_id") or "")),
            "kind": f"display-merge-{stage}",
            "domain": str(members[0].get("domain") or "terrestrial"),
            "display_merge": True,
            "same_hazard_union": same_hazard_merged or tolerant_boundary_merged or any(bool(member.get("same_hazard_union")) for member in members),
            "same_hazard_dissolve": any(bool(member.get("same_hazard_dissolve")) for member in members),
            "same_severity_union": same_hazard_merged or tolerant_boundary_merged or any(bool(member.get("same_severity_union")) for member in members),
            "shared_boundary_tolerance_merged": tolerant_boundary_merged,
            "shared_boundary_tolerance_meters": NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS if tolerant_boundary_merged else None,
            "overlap_merged": overlap_merged,
            "overlap_threshold": NWS_OVERLAP_MERGE_THRESHOLD if overlap_merged else None,
            "merged_source_polygons": sum(len(member.get("items", [member["item"]])) for member in members),
        })
        merged_groups += 1
        absorbed += len(members) - 1
        overlap_groups += int(overlap_merged)
        same_hazard_groups += int(same_hazard_merged or tolerant_boundary_merged)
        tolerant_boundary_groups += int(tolerant_boundary_merged)

    prefix = f"coverage_display_merge_{stage}"
    result[f"{prefix}_groups"] = int(result.get(f"{prefix}_groups", 0)) + merged_groups
    result[f"{prefix}_polygons_absorbed"] = int(result.get(f"{prefix}_polygons_absorbed", 0)) + absorbed
    result[f"{prefix}_overlap_groups"] = int(result.get(f"{prefix}_overlap_groups", 0)) + overlap_groups
    result[f"{prefix}_same_hazard_groups"] = int(result.get(f"{prefix}_same_hazard_groups", 0)) + same_hazard_groups
    result[f"{prefix}_tolerant_boundary_groups"] = int(result.get(f"{prefix}_tolerant_boundary_groups", 0)) + tolerant_boundary_groups
    result[f"{prefix}_boundary_tolerance_meters"] = NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS
    result[f"{prefix}_near_shared_border_min_meters"] = NWS_COVERAGE_NEAR_SHARED_BORDER_MIN_METERS
    return output


def nws_partition_records_by_membership(
    records: List[Dict[str, Any]],
    result: Dict[str, Any],
    domain: str,
) -> Optional[List[Dict[str, Any]]]:
    """Partition overlapping source polygons into exact alert-membership cells.

    i168 attached the complete alert list of a connected component to every
    polygon in that component. This overlay keeps every geographic part tied
    only to the alerts whose source geometry actually covers that part.
    """
    if not records:
        return []
    ordered = sorted(
        (dict(record) for record in records),
        key=lambda record: (
            nws_membership_key(record["item"][4]),
            str(record.get("cluster_id") or ""),
            -float(getattr(record.get("geometry"), "area", 0.0) or 0.0),
        ),
    )
    try:
        source_union = nws_valid_polygon(shapely_unary_union([record["geometry"] for record in ordered]))
        source_union_area = float(source_union.area) if source_union is not None else 0.0
        partitions: List[Dict[str, Any]] = []
        split_parts = 0
        overlap_parts = 0

        for source in ordered:
            source_geometry = nws_valid_polygon(source["geometry"])
            if source_geometry is None:
                raise ValueError("membership source geometry is empty")
            if not partitions:
                for part in nws_geometry_polygon_parts_all(source_geometry, minimum_area=1.0):
                    created = nws_record_for_membership_geometry([source], part, domain, "membership-partition")
                    if created is not None:
                        partitions.append(created)
                continue

            coverage_before = nws_valid_polygon(shapely_unary_union([record["geometry"] for record in partitions]))
            next_partitions: List[Dict[str, Any]] = []
            for existing in partitions:
                existing_geometry = existing["geometry"]
                intersection = nws_valid_polygon(existing_geometry.intersection(source_geometry))
                intersection_parts = nws_geometry_polygon_parts_all(intersection, minimum_area=1.0) if intersection is not None else []
                if not intersection_parts:
                    next_partitions.append(existing)
                    continue

                existing_only = nws_valid_polygon(existing_geometry.difference(source_geometry))
                existing_only_parts = nws_geometry_polygon_parts_all(existing_only, minimum_area=1.0) if existing_only is not None else []
                split_parts += max(0, len(existing_only_parts) + len(intersection_parts) - 1)
                for part in existing_only_parts:
                    created = nws_record_for_membership_geometry([existing], part, domain, "membership-partition")
                    if created is not None:
                        next_partitions.append(created)
                for part in intersection_parts:
                    created = nws_record_for_membership_geometry([existing, source], part, domain, "membership-overlap")
                    if created is not None:
                        next_partitions.append(created)
                        overlap_parts += 1

            new_only = source_geometry if coverage_before is None else nws_valid_polygon(source_geometry.difference(coverage_before))
            if new_only is not None:
                for part in nws_geometry_polygon_parts_all(new_only, minimum_area=1.0):
                    created = nws_record_for_membership_geometry([source], part, domain, "membership-partition")
                    if created is not None:
                        next_partitions.append(created)
            partitions = next_partitions

        if not partitions:
            raise ValueError("membership overlay returned no polygons")
        partition_union = nws_valid_polygon(shapely_unary_union([record["geometry"] for record in partitions]))
        partition_union_area = float(partition_union.area) if partition_union is not None else 0.0
        area_delta = abs(partition_union_area - source_union_area)
        tolerance = max(1.0, source_union_area * 1.0e-8)
        if area_delta > tolerance:
            raise ValueError(
                f"membership overlay changed union area by {area_delta:.3f} square meters"
            )
        result.setdefault("coverage_membership_partition_domains", {})[domain] = {
            "input_polygons": len(records),
            "output_polygons": len(partitions),
            "overlap_parts": overlap_parts,
            "split_parts": split_parts,
            "input_union_area_sq_meters": source_union_area,
            "output_union_area_sq_meters": partition_union_area,
            "area_delta_sq_meters": area_delta,
        }
        result["coverage_membership_partition_applied"] = True
        result["coverage_membership_partition_parts"] = int(result.get("coverage_membership_partition_parts", 0)) + len(partitions)
        result["coverage_membership_overlap_parts"] = int(result.get("coverage_membership_overlap_parts", 0)) + overlap_parts
        return partitions
    except Exception as exc:
        result.setdefault("coverage_membership_partition_domains", {})[domain] = {
            "input_polygons": len(records),
            "output_polygons": 0,
            "error": safe_short_text(str(exc), 240),
        }
        result["coverage_membership_partition_error"] = safe_short_text(str(exc), 240)
        return None


def nws_validate_records_by_domain(records: List[Dict[str, Any]], result: Dict[str, Any], prefix: str) -> bool:
    grouped: Dict[str, List[Any]] = {}
    for record in records:
        grouped.setdefault(str(record.get("domain") or "terrestrial"), []).append(record["geometry"])
    ok = True
    domains: Dict[str, Any] = {}
    for domain, geometries in sorted(grouped.items()):
        domain_prefix = f"{prefix}_{re.sub(r'[^a-z0-9]+', '_', domain.lower()).strip('_')}"
        domain_ok = nws_validate_coverage_geometries(geometries, result, domain_prefix)
        domains[domain] = {"polygons": len(geometries), "valid": bool(domain_ok)}
        ok = ok and domain_ok
    result[f"{prefix}_domains"] = domains
    return ok


def nws_validate_raster_publication_records(
    records: List[Dict[str, Any]],
    result: Dict[str, Any],
    prefix: str,
) -> bool:
    # i178 NWS exclusive-owner raster publication validator
    #
    # Keep the generic GEOS CoverageValid result as a diagnostic. For a shared
    # raster owner-grid, publication safety is instead established by exclusive
    # cell ownership plus valid, noncrossing, nonoverlapping vector output.
    # Strict CoT ring validation remains a later mandatory gate.
    generic_ok = nws_validate_records_by_domain(records, result, prefix)
    if generic_ok:
        result[f"{prefix}_raster_owner_grid_override"] = False
        return True

    domain_rows = result.get(f"{prefix}_domains") or {}
    domain_checks: Dict[str, Any] = {}
    domains_ok = bool(domain_rows)

    for domain in sorted(domain_rows):
        domain_key = re.sub(
            r"[^a-z0-9]+",
            "_",
            str(domain).lower(),
        ).strip("_")
        domain_prefix = f"{prefix}_{domain_key}"

        invalid = int(
            result.get(f"{domain_prefix}_invalid_geometries") or 0
        )
        crossings = int(
            result.get(f"{domain_prefix}_crossing_pairs") or 0
        )
        overlap = float(
            result.get(
                f"{domain_prefix}_pairwise_overlap_sq_meters"
            ) or 0.0
        )

        row_ok = bool(
            invalid == 0
            and crossings == 0
            and overlap
            <= NWS_COVERAGE_FINAL_OVERLAP_TOLERANCE_SQ_METERS
        )
        domain_checks[domain] = {
            "valid": row_ok,
            "invalid_geometries": invalid,
            "crossing_pairs": crossings,
            "pairwise_overlap_sq_meters": overlap,
            "generic_private_geos_coverage_valid": result.get(
                f"{domain_prefix}_private_geos_coverage_valid"
            ),
            "generic_unexplained_internal_gaps": result.get(
                f"{domain_prefix}_unexplained_internal_gaps"
            ),
        }
        domains_ok = domains_ok and row_ok

    raster_overlap = float(
        result.get(
            "coverage_raster_fabric_same_domain_overlap_sq_meters"
        ) or 0.0
    )
    unassigned = int(
        result.get(
            "coverage_raster_fabric_unassigned_occupied_cells"
        ) or 0
    )
    missing_sources = int(
        result.get(
            "coverage_raster_fabric_source_records_missing"
        ) or 0
    )
    raster_error = str(
        result.get("coverage_raster_fabric_error") or ""
    ).strip()

    raster_ok = bool(
        records
        and bool(result.get("coverage_raster_fabric_applied"))
        and not raster_error
        and unassigned == 0
        and missing_sources == 0
        and raster_overlap
        <= NWS_COVERAGE_FINAL_OVERLAP_TOLERANCE_SQ_METERS
        and domains_ok
    )

    result[f"{prefix}_raster_owner_grid_override"] = raster_ok
    result[f"{prefix}_raster_owner_grid_checks"] = {
        "records": len(records),
        "raster_fabric_applied": bool(
            result.get("coverage_raster_fabric_applied")
        ),
        "raster_error": raster_error,
        "unassigned_occupied_cells": unassigned,
        "missing_source_records": missing_sources,
        "same_domain_overlap_sq_meters": raster_overlap,
        "domains": domain_checks,
    }

    if raster_ok:
        result[
            "coverage_raster_fabric_final_validation_mode"
        ] = "exclusive-owner-grid"
        result[
            "coverage_raster_fabric_generic_geos_coverage_diagnostic_only"
        ] = True

    return raster_ok


def nws_private_geos_status_fields(status: Dict[str, Any]) -> Dict[str, Any]:
    """Return unambiguous private-vs-system geometry capability fields."""
    return {
        "coverage_clean_backend": str(status.get("backend") or "private-geos-c-api"),
        "coverage_capability_source": str(
            status.get("capability_source") or "private-library-version-and-symbol-probe"
        ),
        "coverage_private_geos_available": bool(status.get("available")),
        "coverage_private_geos_version": str(status.get("version") or ""),
        "coverage_geos_version": str(status.get("version_number") or ""),
        "coverage_private_geos_library": str(status.get("library_path") or ""),
        "coverage_clean_supported": bool(status.get("coverage_cleaner")),
        "coverage_validate_supported": bool(status.get("coverage_validator")),
        "coverage_simplify_supported": bool(status.get("coverage_simplifier")),
        "shapely_geos_version": SHAPELY_GEOS_VERSION,
    }


def nws_private_geos_runtime(result: Dict[str, Any]):
    runtime = get_geos314_runtime()
    status = runtime.status()
    result.update(nws_private_geos_status_fields(status))
    if status.get("error"):
        result["coverage_private_geos_error"] = safe_short_text(status.get("error"), 240)
    return runtime


def nws_try_coverage_clean(records: List[Dict[str, Any]], result: Dict[str, Any], domain: str = "terrestrial") -> Optional[List[Dict[str, Any]]]:
    result.setdefault("coverage_clean_applied", False)
    runtime = nws_private_geos_runtime(result)
    if len(records) < 2:
        return records
    if not runtime.available:
        result["coverage_clean_error"] = safe_short_text(runtime.error or "private GEOS 3.14 runtime unavailable", 240)
        return None

    ordered = [dict(record) for record in sorted(records, key=lambda record: nws_coverage_priority(record["item"]), reverse=True)]
    original_geometries = [record["geometry"] for record in ordered]
    try:
        original_union = nws_valid_polygon(shapely_unary_union(original_geometries))
        input_area_sum = sum(float(geometry.area) for geometry in original_geometries)
        input_union_area = float(original_union.area) if original_union is not None else 0.0
        result["coverage_clean_overlap_area_removed_sq_meters"] = float(result.get("coverage_clean_overlap_area_removed_sq_meters", 0.0)) + max(0.0, input_area_sum - input_union_area)
        cleaned = runtime.clean(
            original_geometries,
            snapping_distance=NWS_COVERAGE_SNAP_METERS,
            gap_maximum_width=NWS_COVERAGE_GAP_MAX_METERS,
            overlap_merge_strategy=GEOS_MERGE_MIN_INDEX,
        )
        if len(cleaned) != len(ordered):
            raise ValueError("CoverageCleaner changed geometry count")
        candidate: List[Dict[str, Any]] = []
        collapsed: List[Dict[str, Any]] = []
        for record, geometry in zip(ordered, cleaned):
            geometry = nws_valid_polygon(geometry)
            if geometry is None:
                collapsed.append(record)
                continue
            updated = dict(record)
            updated["geometry"] = geometry
            updated["coverage_cleaned"] = True
            candidate.append(updated)
        if not candidate:
            raise ValueError("CoverageCleaner collapsed every NWS polygon")

        # A collapsed record represents an entire exact-membership region.
        # Absorbing its alert list into an unrelated visible polygon is the
        # i168 defect that placed beach/marine products inland. Exact duplicate
        # zones are precombined before cleaning, so any remaining collapse is a
        # semantic failure and the domain must fall back unchanged.
        if collapsed:
            result["coverage_membership_collapse_blocked"] = int(result.get("coverage_membership_collapse_blocked", 0)) + len(collapsed)
            result.setdefault("coverage_clean_collapsed_partitions", {})[domain] = len(collapsed)
            result.setdefault("coverage_clean_surviving_partitions", {})[domain] = len(candidate)
            raise ValueError(f"CoverageCleaner collapsed {len(collapsed)} {domain} membership partition(s)")

        cleaned_union = nws_valid_polygon(shapely_unary_union([record["geometry"] for record in candidate]))
        result["coverage_clean_input_union_area_sq_meters"] = float(result.get("coverage_clean_input_union_area_sq_meters", 0.0)) + input_union_area
        result["coverage_clean_output_union_area_sq_meters"] = float(result.get("coverage_clean_output_union_area_sq_meters", 0.0)) + (float(cleaned_union.area) if cleaned_union is not None else 0.0)
        if not nws_validate_coverage_geometries(
            [record["geometry"] for record in candidate], result, f"coverage_cleaner_check_{re.sub(r'[^a-z0-9]+', '_', domain.lower()).strip('_')}"
        ):
            raise ValueError("CoverageCleaner output failed coverage validation")
        result["coverage_clean_applied"] = True
        result.setdefault("coverage_clean_domains", {})[domain] = {
            "input_polygons": len(records),
            "output_polygons": len(candidate),
            "input_union_area_sq_meters": input_union_area,
            "output_union_area_sq_meters": float(cleaned_union.area) if cleaned_union is not None else 0.0,
            "applied": True,
        }
        result["coverage_clean_overlap_strategy"] = "minimum-input-index"
        result["coverage_clean_priority_order"] = "cap-severity,event-rank,urgency,certainty,event,alert-id"
        result["coverage_clean_snapping_distance_meters"] = NWS_COVERAGE_SNAP_METERS
        result["coverage_clean_gap_maximum_width_meters"] = NWS_COVERAGE_GAP_MAX_METERS
        return candidate
    except Exception as exc:
        result["coverage_clean_error"] = safe_short_text(str(exc), 240)
        result.setdefault("coverage_clean_domains", {})[domain] = {
            "input_polygons": len(records),
            "output_polygons": 0,
            "applied": False,
            "error": safe_short_text(str(exc), 240),
        }
        return None


def nws_apply_coverage_simplification(records: List[Dict[str, Any]], result: Dict[str, Any], domain: str = "terrestrial") -> List[Dict[str, Any]]:
    result.setdefault("coverage_simplify_applied", False)
    if len(records) < 2:
        return records
    runtime = nws_private_geos_runtime(result)
    if not runtime.available:
        return records
    geometries = [record["geometry"] for record in records]
    try:
        simplified = runtime.simplify(
            geometries,
            tolerance=NWS_COVERAGE_INTERNAL_SIMPLIFY_METERS,
            preserve_boundary=True,
        )
        if len(simplified) != len(records):
            raise ValueError("coverage simplifier changed geometry count")
        candidate: List[Dict[str, Any]] = []
        for record, geometry in zip(records, simplified):
            geometry = nws_valid_polygon(geometry)
            if geometry is None:
                raise ValueError("coverage simplifier returned empty geometry")
            updated = dict(record)
            updated["geometry"] = geometry
            updated["coverage_simplified"] = True
            candidate.append(updated)
        if not nws_validate_coverage_geometries(
            [record["geometry"] for record in candidate], result, f"coverage_simplified_check_{re.sub(r'[^a-z0-9]+', '_', domain.lower()).strip('_')}"
        ):
            raise ValueError("coverage simplifier output failed validation")
        result["coverage_simplify_applied"] = True
        result.setdefault("coverage_simplify_domains", {})[domain] = {
            "input_polygons": len(records),
            "output_polygons": len(candidate),
            "applied": True,
        }
        result["coverage_internal_simplify_tolerance_meters"] = NWS_COVERAGE_INTERNAL_SIMPLIFY_METERS
        result["coverage_exterior_boundary_preserved"] = True
        return candidate
    except Exception as exc:
        result["coverage_simplify_error"] = safe_short_text(str(exc), 240)
        result.setdefault("coverage_simplify_domains", {})[domain] = {
            "input_polygons": len(records),
            "output_polygons": len(records),
            "applied": False,
            "error": safe_short_text(str(exc), 240),
        }
        return records



def nws_apply_shared_gaussian_raster_fabric(
    records: List[Dict[str, Any]],
    result: Dict[str, Any],
    *,
    metric_to_wgs84=None,
    wgs84_to_metric=None,
    processing_mask_geometry=None,
) -> Optional[List[Dict[str, Any]]]:
    """Generalize final NWS display geometry on one shared raster fabric.

    Exact alert/zone membership remains in the source records and is rebuilt
    into each output component's combined feature and zone metadata.  Display
    ownership is intentionally reduced to domain + CAP severity + dominant
    product rank, so connected same-severity hazards share one clean boundary
    and one combined label.  Terrestrial and marine classifications are
    smoothed together but assigned exclusively before vectorization.
    """
    profile = nws_raster_fabric_profile_from_result(result)
    base_cell_meters = float(profile["base_cell_meters"])
    supersample = int(profile["supersample"])
    output_cell_meters = float(profile["output_cell_meters"])
    gaussian_sigma = float(profile["gaussian_sigma"])
    result["coverage_raster_fabric_enabled"] = bool(NWS_NUMPY_AVAILABLE)
    result["coverage_raster_fabric_numpy_available"] = bool(NWS_NUMPY_AVAILABLE)
    result["coverage_raster_fabric_numpy_import_error"] = NWS_NUMPY_IMPORT_ERROR
    result["coverage_raster_fabric_base_cell_meters"] = base_cell_meters
    result["coverage_raster_fabric_supersample"] = supersample
    result["coverage_raster_fabric_output_cell_meters"] = output_cell_meters
    result["coverage_raster_fabric_gaussian_sigma"] = gaussian_sigma
    result["coverage_raster_fabric_profile_label"] = str(profile["label"])
    result["coverage_raster_fabric_relative_workload_percent"] = float(profile["relative_workload_percent"])
    result["coverage_raster_fabric_physical_sigma_meters"] = float(profile["physical_sigma_meters"])
    result["coverage_raster_fabric_occupancy_threshold"] = NWS_RASTER_FABRIC_OCCUPANCY_THRESHOLD
    result["coverage_raster_fabric_domain_separation"] = True
    result["coverage_raster_fabric_shared_classification"] = True
    if not records:
        result["coverage_raster_fabric_applied"] = False
        return []
    if not NWS_NUMPY_AVAILABLE:
        result["coverage_raster_fabric_applied"] = False
        result["coverage_raster_fabric_error"] = "python3-numpy is unavailable"
        return None

    fabric_inputs: List[Dict[str, Any]] = []
    for record in records:
        events, cap_rank, product_rank = nws_feature_display_signature(record["item"][4])
        # Hazard names deliberately do not participate in the class key.  Same
        # severity/style neighbors merge into one display component; the event
        # list is reconstructed from all contributing records below.
        class_key = (int(cap_rank), int(product_rank))
        fabric_inputs.append({
            "geometry": record.get("geometry"),
            "domain": str(record.get("domain") or "terrestrial"),
            "class_key": class_key,
            "priority": (int(product_rank), int(cap_rank)),
        })

    extent_mode = normalize_nws_polygon_extent_mode(
        result.get("coverage_polygon_extent_mode")
    )
    fine_cell_limit = (
        NWS_RASTER_FABRIC_FULL_SHAPE_MAX_FINE_CELLS
        if extent_mode == NWS_POLYGON_EXTENT_FULL_ORIGINAL
        else NWS_RASTER_FABRIC_MAX_FINE_CELLS
    )
    result["coverage_raster_fabric_safety_limit_fine_cells"] = int(fine_cell_limit)
    components, stats = build_shared_gaussian_fabric(
        fabric_inputs,
        base_cell_meters=base_cell_meters,
        supersample=supersample,
        gaussian_sigma=gaussian_sigma,
        occupancy_threshold=NWS_RASTER_FABRIC_OCCUPANCY_THRESHOLD,
        gap_close_iterations=NWS_RASTER_FABRIC_GAP_CLOSE_ITERATIONS,
        hole_max_sq_meters=NWS_RASTER_FABRIC_HOLE_MAX_SQ_METERS,
        minimum_component_sq_meters=NWS_RASTER_FABRIC_MIN_COMPONENT_SQ_METERS,
        maximum_fine_cells=fine_cell_limit,
        maximum_total_fine_cells=fine_cell_limit,
        metric_to_wgs84=metric_to_wgs84,
        wgs84_to_metric=wgs84_to_metric,
        processing_mask_geometry=processing_mask_geometry,
    )
    for key, value in stats.items():
        result[f"coverage_raster_fabric_{key}"] = value
    cluster_details = stats.get("cluster_details") if isinstance(stats.get("cluster_details"), list) else []
    safety_fallback_details = [
        detail for detail in cluster_details
        if isinstance(detail, dict)
        and "safety limit" in str(detail.get("error") or "").lower()
    ]
    result["coverage_full_shape_safety_fallback"] = bool(
        extent_mode == NWS_POLYGON_EXTENT_FULL_ORIGINAL
        and safety_fallback_details
    )
    result["coverage_full_shape_safety_fallback_clusters"] = len(safety_fallback_details)
    if safety_fallback_details:
        result["coverage_full_shape_safety_fallback_details"] = safety_fallback_details[:20]
    if components is None:
        result["coverage_raster_fabric_applied"] = False
        return None

    # i178 NWS raster-fabric absorbed-source metadata preservation
    #
    # Gaussian smoothing can legitimately absorb a small/sliver membership
    # partition so that its original geometry no longer intersects a final
    # vector component. The final display geometry remains valid, but the prior publication gate
    # treated that metadata-only condition as a fatal fabric failure.
    #
    # Repair provenance before output feature construction:
    #   1. retain all raster-attributed source indices;
    #   2. attach a missing source to all same-domain components it intersects;
    #   3. otherwise attach it to the nearest same-class component;
    #   4. otherwise attach it to the nearest same-domain component.
    #
    # This preserves absorbed alert/zone details in popup metadata while
    # keeping the approved shared smoothed boundary.
    attributed_before_repair = {
        int(index)
        for component in components
        for index in component.get("source_indices") or []
        if 0 <= int(index) < len(records)
    }
    missing_before_repair = sorted(
        set(range(len(records))) - attributed_before_repair
    )
    reassigned_sources: List[int] = []
    reassignment_details: List[Dict[str, Any]] = []

    for source_index in missing_before_repair:
        source_input = fabric_inputs[source_index]
        source_geometry = source_input.get("geometry")
        if source_geometry is None or getattr(source_geometry, "is_empty", True):
            continue
        if not getattr(source_geometry, "is_valid", False):
            try:
                source_geometry = source_geometry.buffer(0)
            except Exception:
                continue
        if source_geometry is None or getattr(source_geometry, "is_empty", True):
            continue

        source_domain = str(
            source_input.get("domain") or "terrestrial"
        )
        source_class_key = tuple(
            source_input.get("class_key") or ()
        )

        domain_candidates: List[int] = []
        same_class_candidates: List[int] = []
        intersecting_candidates: List[Tuple[int, float]] = []

        for component_index, component in enumerate(components):
            if str(component.get("domain") or "terrestrial") != source_domain:
                continue

            component_geometry = component.get("geometry")
            if component_geometry is None or getattr(
                component_geometry, "is_empty", True
            ):
                continue
            if not getattr(component_geometry, "is_valid", False):
                try:
                    component_geometry = component_geometry.buffer(0)
                except Exception:
                    continue
            if component_geometry is None or getattr(
                component_geometry, "is_empty", True
            ):
                continue

            domain_candidates.append(component_index)
            if tuple(component.get("class_key") or ()) == source_class_key:
                same_class_candidates.append(component_index)

            try:
                overlap_area = float(
                    component_geometry.intersection(source_geometry).area
                )
            except Exception:
                overlap_area = 0.0
            if overlap_area > 1.0:
                intersecting_candidates.append(
                    (component_index, overlap_area)
                )

        chosen_indices: List[int] = []
        reason = ""

        if intersecting_candidates:
            chosen_indices = [
                component_index
                for component_index, _area in sorted(
                    intersecting_candidates,
                    key=lambda row: (-row[1], row[0]),
                )
            ]
            reason = "same-domain-intersection"
        else:
            candidates = (
                same_class_candidates
                if same_class_candidates
                else domain_candidates
            )
            if candidates:
                ranked: List[Tuple[float, int]] = []
                for component_index in candidates:
                    component_geometry = components[
                        component_index
                    ].get("geometry")
                    try:
                        distance = float(
                            component_geometry.distance(source_geometry)
                        )
                    except Exception:
                        distance = float("inf")
                    ranked.append((distance, component_index))
                ranked.sort(key=lambda row: (row[0], row[1]))
                chosen_indices = [ranked[0][1]]
                reason = (
                    "nearest-same-class"
                    if same_class_candidates
                    else "nearest-same-domain"
                )

        if not chosen_indices:
            continue

        for component_index in chosen_indices:
            existing = {
                int(index)
                for index in components[
                    component_index
                ].get("source_indices") or []
                if 0 <= int(index) < len(records)
            }
            existing.add(source_index)
            components[component_index]["source_indices"] = sorted(existing)

        reassigned_sources.append(source_index)
        reassignment_details.append({
            "source_index": source_index,
            "component_indices": chosen_indices,
            "reason": reason,
            "domain": source_domain,
            "class_key": list(source_class_key),
        })

    result[
        "coverage_raster_fabric_metadata_repair_applied"
    ] = bool(reassigned_sources)
    result[
        "coverage_raster_fabric_metadata_reassigned_source_records"
    ] = len(reassigned_sources)
    result[
        "coverage_raster_fabric_metadata_reassigned_source_indices"
    ] = reassigned_sources[:40]
    if reassignment_details:
        result[
            "coverage_raster_fabric_metadata_reassignment_details"
        ] = reassignment_details[:40]

    output: List[Dict[str, Any]] = []
    retained_source_indices: set[int] = set()
    for component in components:
        source_indices = [
            int(index) for index in component.get("source_indices") or []
            if 0 <= int(index) < len(records)
        ]
        source_indices = sorted(set(source_indices))
        if not source_indices:
            continue
        retained_source_indices.update(source_indices)
        members = [records[index] for index in source_indices]
        geometry = nws_valid_polygon(component.get("geometry"))
        if geometry is None:
            continue

        features = [member["item"][4] for member in members]
        feature = nws_combined_feature(features, cluster_kind="shared-gaussian-raster-fabric")
        props = feature.setdefault("properties", {})
        component_fabric_applied = bool(component.get("fabric_applied", True))
        props["_takgateway_nws_raster_fabric"] = component_fabric_applied
        props["_takgateway_nws_raster_fabric_sigma"] = gaussian_sigma if component_fabric_applied else ""
        props["_takgateway_nws_raster_fabric_base_cell_meters"] = base_cell_meters if component_fabric_applied else ""
        props["_takgateway_nws_raster_fabric_output_cell_meters"] = output_cell_meters if component_fabric_applied else ""
        props["_takgateway_nws_raster_vectorization_mode"] = (
            result.get("coverage_raster_fabric_vectorization_mode")
            if component_fabric_applied else ""
        )
        props["_takgateway_nws_raster_contour_resolution_meters"] = (
            result.get("coverage_raster_fabric_contour_resolution_meters")
            if component_fabric_applied else ""
        )
        props["_takgateway_nws_polygon_extent_mode"] = normalize_nws_polygon_extent_mode(
            result.get("coverage_polygon_extent_mode")
        )
        props["_takgateway_nws_range_clipped"] = bool(result.get("coverage_range_clip_applied"))
        props["_takgateway_nws_range_miles"] = result.get("coverage_range_clip_range_miles") or ""
        props["_takgateway_nws_range_halo_meters"] = result.get("coverage_range_clip_halo_meters") or ""
        props["_takgateway_nws_full_shape_safety_fallback"] = bool(
            result.get("coverage_full_shape_safety_fallback")
        )
        if component.get("cluster_fallback_reason"):
            props["_takgateway_nws_raster_cluster_fallback_reason"] = safe_short_text(component.get("cluster_fallback_reason"), 240)

        # Retain the alert-to-zone mapping that the generalized display boundary
        # intentionally hides.  The popup notes can therefore explain which
        # original areas contributed each hazard without using those internal
        # source boundaries as visual merge barriers.
        fabric_parts: List[Dict[str, Any]] = []
        fabric_part_keys: set[Tuple[str, str, str]] = set()
        for member in members:
            for source_item in member.get("items", [member["item"]]):
                source_feature = source_item[4] if len(source_item) > 4 and isinstance(source_item[4], dict) else {}
                source_props = source_feature.get("properties") if isinstance(source_feature.get("properties"), dict) else {}
                source_zone = source_item[5] if len(source_item) > 5 and isinstance(source_item[5], dict) else {}
                alert_id = nws_alert_id(source_feature)
                event_name = first_text(source_props, "event") or "NWS Alert"
                zone_id = str(source_zone.get("zone_id") or "direct").strip()
                part_key = (alert_id, event_name.casefold(), zone_id)
                if part_key in fabric_part_keys:
                    continue
                fabric_part_keys.add(part_key)
                fabric_parts.append({
                    "alert_id": alert_id,
                    "event": event_name,
                    "severity": first_text(source_props, "severity") or "Unknown",
                    "zone_id": zone_id,
                    "zone_name": str(source_zone.get("zone_name") or "").strip(),
                    "zone_type": str(source_zone.get("zone_type") or "").strip(),
                    "coverage_domain": str(member.get("domain") or source_zone.get("coverage_domain") or "terrestrial"),
                    "effective": first_text(source_props, "effective", "onset"),
                    "expires": first_text(source_props, "expires", "ends"),
                })
                if len(fabric_parts) >= 120:
                    break
            if len(fabric_parts) >= 120:
                break
        props["_takgateway_nws_fabric_parts"] = fabric_parts

        rank = max(int(member["item"][0]) for member in members)
        sent = max(str(member["item"][1] or "") for member in members)
        distance = min(float(member["item"][2] or 0.0) for member in members)
        items: List[Any] = []
        legacy_uids: List[str] = []
        for member in members:
            for item in member.get("items", [member["item"]]):
                if item not in items:
                    items.append(item)
            for uid in member.get("legacy_uids", []):
                if uid not in legacy_uids:
                    legacy_uids.append(uid)

        domain = str(component.get("domain") or members[0].get("domain") or "terrestrial")
        class_key = tuple(component.get("class_key") or ())
        geometry_digest = hashlib.sha1(bytes(geometry.wkb)).hexdigest()[:16].upper()
        cluster_basis = f"{domain}|{class_key}|{geometry_digest}"
        cluster_id = hashlib.sha1(cluster_basis.encode("utf-8", errors="replace")).hexdigest()[:16].upper()
        props["_takgateway_nws_cluster_id"] = cluster_id

        output.append({
            "item": (rank, sent, distance, [], feature, None, 0),
            "items": items,
            "geometry": geometry,
            "legacy_uids": legacy_uids,
            "cluster_id": cluster_id,
            "kind": "shared-gaussian-raster-fabric" if component_fabric_applied else "cluster-vector-fallback",
            "domain": domain,
            "display_merge": True,
            "same_severity_union": True,
            "same_hazard_union": any(bool(member.get("same_hazard_union")) for member in members),
            "same_hazard_dissolve": any(bool(member.get("same_hazard_dissolve")) for member in members),
            "shared_boundary_tolerance_merged": any(bool(member.get("shared_boundary_tolerance_merged")) for member in members),
            "shared_boundary_tolerance_meters": NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS,
            "overlap_merged": any(bool(member.get("overlap_merged")) for member in members),
            "overlap_threshold": NWS_OVERLAP_MERGE_THRESHOLD if any(bool(member.get("overlap_merged")) for member in members) else None,
            "exact_membership_union": any(bool(member.get("exact_membership_union")) for member in members),
            "membership_partition": any(bool(member.get("membership_partition")) for member in members),
            "coverage_cleaned": any(bool(member.get("coverage_cleaned")) for member in members),
            "coverage_simplified": any(bool(member.get("coverage_simplified")) for member in members),
            "raster_fabric": component_fabric_applied,
            "raster_fabric_sigma": gaussian_sigma if component_fabric_applied else None,
            "raster_fabric_base_cell_meters": base_cell_meters if component_fabric_applied else None,
            "raster_fabric_output_cell_meters": output_cell_meters if component_fabric_applied else None,
            "raster_vectorization_mode": (
                result.get("coverage_raster_fabric_vectorization_mode")
                if component_fabric_applied else None
            ),
            "raster_contour_resolution_meters": (
                result.get("coverage_raster_fabric_contour_resolution_meters")
                if component_fabric_applied else None
            ),
            "polygon_extent_mode": normalize_nws_polygon_extent_mode(
                result.get("coverage_polygon_extent_mode")
            ),
            "range_clipped": bool(result.get("coverage_range_clip_applied")),
            "range_miles": result.get("coverage_range_clip_range_miles"),
            "range_halo_meters": result.get("coverage_range_clip_halo_meters"),
            "raster_cluster_index": int(component.get("cluster_index") or 0),
            "raster_cluster_fallback": bool(component.get("cluster_fallback")),
            "merged_source_polygons": sum(
                int(member.get("merged_source_polygons") or len(member.get("items", [member["item"]])))
                for member in members
            ),
        })

    if not output:
        result["coverage_raster_fabric_applied"] = False
        result["coverage_raster_fabric_error"] = "shared raster fabric returned no output components"
        return None

    # Every source alert/zone record must remain represented in at least one
    # display component's metadata.  A missing source is a publication blocker.
    missing_sources = sorted(set(range(len(records))) - retained_source_indices)
    result["coverage_raster_fabric_source_records_retained"] = len(retained_source_indices)
    result["coverage_raster_fabric_source_records_missing"] = len(missing_sources)
    if missing_sources:
        result["coverage_raster_fabric_missing_source_indices"] = missing_sources[:40]
        result["coverage_raster_fabric_applied"] = False
        result["coverage_raster_fabric_error"] = "one or more source records were not retained in output metadata"
        return None

    fabric_output_count = sum(1 for record in output if bool(record.get("raster_fabric")))
    fallback_output_count = len(output) - fabric_output_count
    result["coverage_raster_fabric_applied"] = fabric_output_count > 0
    result["coverage_raster_fabric_partial_fallback"] = fallback_output_count > 0
    result["coverage_raster_fabric_fabric_output_records"] = fabric_output_count
    result["coverage_raster_fabric_cluster_fallback_output_records"] = fallback_output_count
    result["coverage_raster_fabric_input_records"] = len(records)
    result["coverage_raster_fabric_output_records"] = len(output)
    result["coverage_raster_fabric_polygons_absorbed"] = max(0, len(records) - len(output))
    if fabric_output_count <= 0:
        result["coverage_raster_fabric_error"] = "no spatial cluster completed shared raster publication"
        return None
    return output

def nws_strict_ring_validation(ring: Any, *, require_closed: bool = False) -> Tuple[bool, str]:
    if not isinstance(ring, (list, tuple)):
        return False, "ring is not a list"
    raw = list(ring)
    if require_closed and (len(raw) < 4 or raw[0] != raw[-1]):
        return False, "ring is not closed"
    points = ring_without_closure(raw)
    if len(points) < 3:
        return False, "ring has fewer than three vertices"
    normalized: List[Tuple[float, float]] = []
    for index, point in enumerate(points):
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            return False, f"vertex {index} is not one lat/lon pair"
        try:
            lat = float(point[0])
            lon = float(point[1])
        except (TypeError, ValueError):
            return False, f"vertex {index} is nonnumeric"
        if not math.isfinite(lat) or not math.isfinite(lon):
            return False, f"vertex {index} is nonfinite"
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            return False, f"vertex {index} is out of range"
        normalized.append((lat, lon))
    if len(set(normalized)) < 3:
        return False, "ring has fewer than three unique vertices"
    return True, ""


def nws_validated_source_candidates(candidates: List[Any], result: Dict[str, Any]) -> List[Any]:
    output = []
    invalid = 0
    extent_mode = normalize_nws_polygon_extent_mode(
        result.get("coverage_polygon_extent_mode")
    )
    for item in candidates:
        valid, _reason = nws_strict_ring_validation(item[3])
        if valid and shapely_polygon_from_ring(item[3]) is not None:
            zone_info = dict(item[5] or {})
            zone_info.update({
                "polygon_extent_mode": extent_mode,
                "coverage_pipeline": nws_coverage_pipeline_name(extent_mode),
                "range_clipped": False,
                "range_miles": result.get("coverage_range_clip_range_miles")
                or result.get("range_miles_used")
                or "",
                "full_shape_safety_fallback": bool(
                    result.get("coverage_full_shape_safety_fallback")
                ),
            })
            output.append((
                item[0], item[1], item[2], item[3], item[4], zone_info, item[6]
            ))
        else:
            invalid += 1
    result["coverage_source_fallback_invalid_candidates"] = invalid
    result.setdefault("coverage_fallback_mode", "validated-source-geometry")
    result["coverage_invariants_passed"] = False
    return output


def nws_reconcile_hybrid_coverage(
    candidates: List[Tuple[int, str, float, List[Tuple[float, float]], Dict[str, Any], Optional[Dict[str, Any]], int]],
    result: Dict[str, Any],
) -> List[Tuple[int, str, float, List[Tuple[float, float]], Dict[str, Any], Optional[Dict[str, Any]], int]]:
    """Build domain-separated NWS coverage with exact per-part membership."""
    extent_mode = normalize_nws_polygon_extent_mode(
        result.get("coverage_polygon_extent_mode")
    )
    clip_to_range = extent_mode == NWS_POLYGON_EXTENT_CLIP_RANGE
    result["coverage_polygon_extent_mode"] = extent_mode
    result["coverage_polygon_extent_label"] = (
        "Clip to Range" if clip_to_range else "Full Original Shape"
    )
    result["coverage_full_original_shape"] = not clip_to_range
    result["coverage_full_shape_safety_limit_fine_cells"] = int(
        NWS_RASTER_FABRIC_FULL_SHAPE_MAX_FINE_CELLS
    )
    result["coverage_pipeline_enabled"] = bool(SHAPELY_AVAILABLE)
    result["coverage_scope"] = NWS_COVERAGE_SCOPE
    result["coverage_pipeline"] = nws_coverage_pipeline_name(extent_mode)
    result["coverage_shapely_version"] = SHAPELY_VERSION
    result["coverage_system_geos_version"] = SHAPELY_GEOS_VERSION
    result.setdefault("coverage_same_severity_groups_merged", 0)
    result.setdefault("coverage_same_severity_polygons_absorbed", 0)
    result.setdefault("coverage_exact_membership_groups_merged", 0)
    result.setdefault("coverage_exact_membership_polygons_absorbed", 0)
    result.setdefault("coverage_fully_covered_alerts_absorbed", 0)
    result.setdefault("coverage_publish_blocked", False)
    result.setdefault("coverage_clean_applied", False)
    result.setdefault("coverage_simplify_applied", False)
    result.setdefault("coverage_membership_collapse_blocked", 0)
    if not candidates or not SHAPELY_AVAILABLE or shapely_transform is None or shapely_unary_union is None:
        return nws_validated_source_candidates(candidates, result)

    candidates = nws_precombine_exact_zone_membership(candidates, result)
    lonlat_polygons = [shapely_polygon_from_ring(item[3]) for item in candidates]
    valid_pairs = [(item, polygon) for item, polygon in zip(candidates, lonlat_polygons) if polygon is not None]
    if not valid_pairs:
        return nws_validated_source_candidates(candidates, result)

    forward, reverse = nws_metric_transformers([pair[1] for pair in valid_pairs])
    profile = nws_raster_fabric_profile_from_result(result)
    range_halo_meters = float(profile["range_halo_meters"])
    center_lat = result.get("center_lat")
    center_lon = result.get("center_lon")
    range_miles = float(result.get("range_miles_used") or 0.0)
    range_mask_metric = None
    if (
        clip_to_range
        and center_lat is not None
        and center_lon is not None
        and range_miles > 0.0
    ):
        range_mask_metric = nws_operational_range_mask_metric(
            forward,
            float(center_lat),
            float(center_lon),
            range_miles,
            range_halo_meters,
        )
    result["coverage_range_clip_enabled"] = bool(clip_to_range)
    result["coverage_range_clip_range_miles"] = range_miles
    result["coverage_range_clip_halo_meters"] = range_halo_meters
    result["coverage_range_clip_radius_meters"] = (
        range_miles * 1609.344 + range_halo_meters
        if range_miles > 0.0 else 0.0
    )
    result["coverage_range_clip_circle_resolution"] = NWS_RASTER_FABRIC_RANGE_MASK_RESOLUTION

    records: List[Dict[str, Any]] = []
    original_area = 0.0
    clipped_area = 0.0
    clipped_records = 0
    dropped_records = 0
    for item, polygon in valid_pairs:
        try:
            metric_original = nws_valid_polygon(shapely_transform(forward, polygon))
        except Exception:
            metric_original = None
        if metric_original is None:
            continue
        original_record_area = float(metric_original.area)
        original_area += original_record_area
        metric = metric_original
        if range_mask_metric is not None:
            try:
                metric = nws_valid_polygon(metric_original.intersection(range_mask_metric))
            except Exception:
                metric = None
            if metric is None:
                dropped_records += 1
                continue
            if abs(float(metric.area) - original_record_area) > 1.0:
                clipped_records += 1
        clipped_area += float(metric.area)
        domain = nws_candidate_domain(item)
        records.append({
            "item": item,
            "items": [item],
            "geometry": metric,
            "legacy_uids": list((item[5] or {}).get("legacy_uids") or candidate_legacy_uids(item[4], item[5], item[6])),
            "cluster_id": str(((item[4].get("properties") or {}).get("_takgateway_nws_cluster_id") or "")),
            "kind": str((item[5] or {}).get("geometry_provenance") or "canonical"),
            "domain": domain,
            "polygon_extent_mode": extent_mode,
            "range_clipped": range_mask_metric is not None,
            "range_miles": range_miles,
            "range_halo_meters": range_halo_meters,
            "original_geometry_area_sq_meters": original_record_area,
            "clipped_geometry_area_sq_meters": float(metric.area),
        })
    removed_area = max(0.0, original_area - clipped_area)
    result["coverage_range_clip_applied"] = bool(range_mask_metric is not None)
    result["coverage_range_clip_input_records"] = len(valid_pairs)
    result["coverage_range_clip_output_records"] = len(records)
    result["coverage_range_clip_records_clipped"] = clipped_records
    result["coverage_range_clip_records_dropped"] = dropped_records
    result["coverage_range_clip_original_area_sq_meters"] = original_area
    result["coverage_range_clip_output_area_sq_meters"] = clipped_area
    result["coverage_range_clip_removed_area_sq_meters"] = removed_area
    result["coverage_range_clip_area_reduction_percent"] = (
        100.0 * removed_area / original_area if original_area > 0.0 else 0.0
    )
    if not records:
        return nws_validated_source_candidates(candidates, result)

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for record in records:
        grouped.setdefault(str(record.get("domain") or "terrestrial"), []).append(record)
    result["coverage_domains"] = sorted(grouped)
    result["coverage_domain_input_counts"] = {domain: len(rows) for domain, rows in sorted(grouped.items())}

    processed: List[Dict[str, Any]] = []
    for domain, domain_records in sorted(grouped.items()):
        # Dissolve same-hazard/same-severity source zones before alert
        # membership overlay. Alert IDs and affected-zone IDs are preserved as
        # provenance but never block visual union. Cross-hazard 80% overlap
        # merging runs only after this dissolve. Domain grouping above
        # guarantees marine and terrestrial polygons can never merge.
        domain_records = nws_dissolve_same_hazard_records(
            domain_records,
            result,
            stage="source",
        )
        domain_records = nws_display_merge_records(
            domain_records,
            result,
            stage="source",
            allow_overlap_merge=True,
        )
        partitioned = nws_partition_records_by_membership(domain_records, result, domain=domain)
        if partitioned is None:
            cached = nws_load_last_good_candidates(result)
            if cached:
                result["coverage_fallback_mode"] = "last-known-good"
                return cached
            result["coverage_fallback_mode"] = f"validated-source-geometry-membership-{domain}"
            return nws_validated_source_candidates(candidates, result)
        # CoverageCleaner remains valuable as a topology diagnostic, but it is
        # no longer a publication gate.  A small exact-membership partition may
        # legitimately be absorbed by GEOS cleanup; the shared raster fabric
        # already resolves overlap, closes narrow gaps, and assigns every output
        # cell exclusively.  Always preserve the validated membership partitions
        # as the authoritative raster/provenance input.
        cleaned_diagnostic = nws_try_coverage_clean(partitioned, result, domain=domain)
        if cleaned_diagnostic is None:
            result["coverage_clean_bypassed_for_raster"] = True
            result.setdefault("coverage_clean_bypass_domains", {})[domain] = {
                "reason": safe_short_text(result.get("coverage_clean_error") or "CoverageCleaner unavailable", 240),
                "membership_partitions_retained": len(partitioned),
            }
        else:
            result.setdefault("coverage_clean_diagnostic_domains", {})[domain] = {
                "input_polygons": len(partitioned),
                "cleaned_polygons": len(cleaned_diagnostic),
                "used_as_raster_gate": False,
            }

        domain_records = nws_exact_membership_union_records(partitioned, result)
        # Simplification is optional and already falls back to its input on any
        # error. It may reduce rasterization cost but cannot discard provenance.
        domain_records = nws_apply_coverage_simplification(domain_records, result, domain=domain)
        prefabric_ok = nws_validate_records_by_domain(
            domain_records, result, f"coverage_vector_prefabric_{domain}"
        )
        if not prefabric_ok:
            # The final shared owner grid is the authoritative overlap/gap
            # resolver. Record the pre-fabric warning without publishing old
            # source geometry or aborting the raster stage.
            result["coverage_prefabric_validation_warning"] = True
            result.setdefault("coverage_prefabric_warning_domains", {})[domain] = {
                "records_forwarded_to_raster": len(domain_records),
                "reason": "pre-fabric coverage validation failed; shared raster ownership will resolve it",
            }
        processed.extend(domain_records)

    prefabric_records = processed
    records = nws_apply_shared_gaussian_raster_fabric(
        prefabric_records,
        result,
        metric_to_wgs84=reverse,
        wgs84_to_metric=forward,
        processing_mask_geometry=range_mask_metric,
    )
    if records is None:
        cached = nws_load_last_good_candidates(result)
        if cached:
            result["coverage_fallback_mode"] = "last-known-good"
            return cached
        result["coverage_fallback_mode"] = "validated-source-geometry-raster-fabric-unavailable"
        return nws_validated_source_candidates(candidates, result)

    result["coverage_domain_output_counts"] = {
        domain: sum(1 for record in records if str(record.get("domain") or "terrestrial") == domain)
        for domain in sorted(grouped)
    }
    vector_ok = nws_validate_raster_publication_records(
        records,
        result,
        "coverage_vector_final_raster_fabric",
    )
    if not vector_ok or not records:
        result["coverage_publish_blocked"] = True
        result["coverage_invariant_failure_stage"] = "domain-separated-private-geos-coverage"
        cached = nws_load_last_good_candidates(result)
        if cached:
            result["coverage_publish_blocked"] = False
            result["coverage_fallback_mode"] = "last-known-good"
            return cached
        return nws_validated_source_candidates(candidates, result)

    serialized_entries: List[Dict[str, Any]] = []
    failed_reason = ""
    for owner_index, record in enumerate(records):
        parts = nws_hole_free_polygon_parts(record["geometry"], result)
        if not parts:
            failed_reason = "hole-safe decomposition returned no polygon parts"
            break
        for metric_part in parts:
            try:
                lonlat = nws_valid_polygon(shapely_transform(reverse, metric_part))
            except Exception:
                lonlat = None
            rings = rings_from_shapely_geometry(lonlat)
            if len(rings) != 1:
                failed_reason = f"expected one Polygon ring after decomposition, received {len(rings)}"
                break
            ring = nws_round_ring_for_cot(rings[0])
            valid_ring, ring_error = nws_strict_ring_validation(ring)
            if not valid_ring:
                failed_reason = ring_error
                break
            roundtrip = shapely_polygon_from_ring(ring)
            try:
                roundtrip_metric = nws_valid_polygon(shapely_transform(forward, roundtrip)) if roundtrip is not None else None
            except Exception:
                roundtrip_metric = None
            if roundtrip_metric is None:
                failed_reason = "serialized ring failed Shapely round-trip validation"
                break
            serialized_entries.append({
                "owner_index": owner_index,
                "record": record,
                "ring": ring,
                "metric_geometry": roundtrip_metric,
                "domain": str(record.get("domain") or "terrestrial"),
            })
        if failed_reason:
            break

    serialized_ok = not failed_reason and bool(serialized_entries)
    if serialized_ok:
        serialized_records = [
            {"geometry": entry["metric_geometry"], "domain": entry["domain"]}
            for entry in serialized_entries
        ]
        serialized_ok = nws_validate_raster_publication_records(
            serialized_records,
            result,
            "coverage_serialized_final",
        )
    if not serialized_ok:
        result["coverage_publish_blocked"] = True
        result["coverage_invariant_failure_stage"] = "strict-serialized-cot-rings"
        if failed_reason:
            result["coverage_serialization_error"] = safe_short_text(failed_reason, 240)
        cached = nws_load_last_good_candidates(result)
        if cached:
            result["coverage_publish_blocked"] = False
            result["coverage_fallback_mode"] = "last-known-good"
            return cached
        return nws_validated_source_candidates(candidates, result)

    grouped_entries: Dict[int, List[Dict[str, Any]]] = {}
    for entry in serialized_entries:
        grouped_entries.setdefault(entry["owner_index"], []).append(entry)
    output = []
    for owner_index in sorted(grouped_entries):
        entries = grouped_entries[owner_index]
        entries.sort(key=lambda entry: (-float(entry["metric_geometry"].area), entry["metric_geometry"].wkt[:160]))
        record = records[owner_index]
        item = record["item"]
        for part_index, entry in enumerate(entries):
            zone_info = nws_merge_zone_info_for_coverage(record, part_index, len(entries))
            output.append((item[0], item[1], item[2], entry["ring"], item[4], zone_info, part_index))

    result["coverage_invariants_passed"] = True
    result["coverage_publish_blocked"] = False
    result["coverage_polygons_after_reconciliation"] = len(output)
    result["coverage_exact_ring_outputs"] = len(output)
    nws_write_last_good_candidates(output, result)
    return output

def merge_nws_polygon_candidates(
    candidates: List[Tuple[int, str, float, List[Tuple[float, float]], Dict[str, Any], Optional[Dict[str, Any]], int]],
    result: Dict[str, Any],
    merge_enabled: bool,
    merge_across_alerts: bool,
) -> List[Tuple[int, str, float, List[Tuple[float, float]], Dict[str, Any], Optional[Dict[str, Any]], int]]:
    """Build domain-separated NWS coverage with controlled display merging.

    Same hazard/severity neighbors merge within a domain. Different hazards may
    merge only when at least 80 percent of the smaller polygon is overlapped;
    the result is the full union and uses the more severe hazard styling.
    """
    result["polygon_merge_enabled"] = bool(merge_enabled)
    result["polygon_merge_across_alerts"] = bool(merge_across_alerts)
    result["shapely_available"] = bool(SHAPELY_AVAILABLE)
    if SHAPELY_IMPORT_ERROR:
        result["shapely_import_error"] = SHAPELY_IMPORT_ERROR
    result["polygons_before_merge"] = len(candidates)
    result.setdefault("polygon_merge_fallback_unmerged", 0)

    if not merge_enabled or not candidates:
        result["polygons_after_merge"] = len(candidates)
        result["polygons_merged_removed"] = 0
        return candidates
    if not SHAPELY_AVAILABLE or shapely_unary_union is None:
        result["polygons_after_merge"] = len(candidates)
        result["polygons_merged_removed"] = 0
        result["polygon_merge_fallback_unmerged"] = len(candidates)
        return candidates

    result["overlap_component_clustering_disabled"] = False
    result["overlap_merge_threshold"] = NWS_OVERLAP_MERGE_THRESHOLD
    result["shared_boundary_tolerance_meters"] = NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS
    result["near_shared_border_min_meters"] = NWS_COVERAGE_NEAR_SHARED_BORDER_MIN_METERS
    result["display_merge_domain_separation"] = True
    reconciled = nws_reconcile_hybrid_coverage(candidates, result)
    result["polygons_after_merge"] = len(reconciled)
    result["polygons_merged_removed"] = max(0, len(candidates) - len(reconciled))
    return reconciled


def build_delete_cot(uid: str) -> str:
    now = dt.datetime.now(dt.timezone.utc)
    past = now - dt.timedelta(seconds=30)
    t = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    stale = past.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="t-x-d-d" how="h-g-i-g-o" time="{t}" start="{stale}" stale="{stale}">'
        f'<point lat="0.0" lon="0.0" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail><remarks>TAK Gateway v43 replacing legacy NWS point/icon/zone-part markers with merged polygon shape.</remarks></detail></event>'
    )

def representative_point(geometry: Optional[Dict[str, Any]]) -> Optional[Tuple[float, float]]:
    pts = list(iter_geojson_points(geometry))
    if not pts:
        return None
    # Use bbox center when possible; it stays inside the overall affected extent and is stable.
    min_lat = min(p[0] for p in pts)
    max_lat = max(p[0] for p in pts)
    min_lon = min(p[1] for p in pts)
    max_lon = max(p[1] for p in pts)
    return (min_lat + max_lat) / 2.0, (min_lon + max_lon) / 2.0


def geometry_matches_range(geometry: Optional[Dict[str, Any]], center_lat: float, center_lon: float, range_miles: float) -> Tuple[bool, Optional[float], Optional[Tuple[float, float]], str]:
    rep = representative_point(geometry)
    if rep is None:
        return False, None, None, "no-geometry"
    for ring in exterior_rings(geometry):
        if point_in_ring(center_lat, center_lon, ring):
            return True, 0.0, rep, "center-inside-polygon"
    rep_dist = haversine_miles(center_lat, center_lon, rep[0], rep[1])
    if rep_dist <= range_miles:
        return True, rep_dist, rep, "representative-point"
    nearest = None
    for plat, plon in iter_geojson_points(geometry):
        dist = haversine_miles(center_lat, center_lon, plat, plon)
        if nearest is None or dist < nearest:
            nearest = dist
        if dist <= range_miles:
            return True, dist, rep, "geometry-vertex"
    return False, nearest, rep, "outside-range"


def nws_alert_remarks(props: Dict[str, Any], rank_label: str, distance_miles: Optional[float], zone_info: Optional[Dict[str, Any]] = None) -> str:
    members = props.get("_takgateway_nws_members") if isinstance(props.get("_takgateway_nws_members"), list) else []
    zone_info = zone_info or {}
    lines: List[str] = []
    if len(members) > 1:
        lines.extend([
            f"Merged NWS Weather Alerts: {len(members)}",
            f"Displayed severity/color: {props.get('_takgateway_nws_dominant_rank_label') or rank_label} - {props.get('_takgateway_nws_dominant_event') or first_text(props, 'event') or 'NWS Alert'}",
            f"Overlap merge threshold: {float(zone_info.get('overlap_threshold') or NWS_OVERLAP_MERGE_THRESHOLD) * 100:.0f}% same-area coverage" if zone_info.get("overlap_merged") else (f"Merged near-coincident shared boundary within {float(zone_info.get('shared_boundary_tolerance_meters') or NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS):.0f} m tolerance" if zone_info.get("shared_boundary_tolerance_merged") else "Merged adjacent/related alert polygons"),
        ])
        if zone_info.get("canonical_coverage"):
            lines.append(
                "Coverage: canonical NWS boundaries with one-owner shared seams"
                + ("; same-severity group union" if zone_info.get("same_severity_union") else "")
                + ("; GEOS coverage cleaning" if zone_info.get("coverage_cleaned") else "")
                + ("; coverage-aware simplification" if zone_info.get("coverage_simplified") else "")
                + (f"; shared Gaussian raster display fabric sigma {float(zone_info.get('raster_fabric_sigma') or NWS_RASTER_FABRIC_GAUSSIAN_SIGMA):.1f}" if zone_info.get("raster_fabric") else "")
            )
        fabric_parts = props.get("_takgateway_nws_fabric_parts") if isinstance(props.get("_takgateway_nws_fabric_parts"), list) else []
        if fabric_parts:
            lines.append("Underlying display areas (internal boundaries omitted):")
            for part in fabric_parts[:60]:
                if not isinstance(part, dict):
                    continue
                event = str(part.get("event") or "NWS Alert")
                zone_id = str(part.get("zone_id") or "direct")
                zone_name = str(part.get("zone_name") or "").strip()
                alert_id = str(part.get("alert_id") or "Unknown")
                zone_text = f"{zone_id} ({zone_name})" if zone_name else zone_id
                lines.append(f"- {event}: {zone_text}; alert {alert_id}")
        if distance_miles is not None:
            lines.append(f"Distance from center: {distance_miles:.1f} mi")
        for index, member in enumerate(members, 1):
            event = str(member.get("event") or "NWS Alert")
            lines.append(f"\nAlert {index}: {event}")
            lines.append(f"Alert ID: {member.get('id') or 'Unknown'}")
            lines.append(f"Severity: {member.get('severity') or 'Unknown'} ({member.get('rank_label') or 'Alert'})")
            lines.append(f"Urgency/Certainty: {member.get('urgency') or 'Unknown'}/{member.get('certainty') or 'Unknown'}")
            if member.get("area"):
                lines.append(f"Area: {member.get('area')}")
            if member.get("sent"):
                lines.append(f"Sent: {member.get('sent')}")
            if member.get("effective"):
                lines.append(f"Effective: {member.get('effective')}")
            if member.get("expires"):
                lines.append(f"Expires: {member.get('expires')}")
            if member.get("headline"):
                lines.append(f"Headline: {member.get('headline')}")
            if member.get("description"):
                lines.append(f"Description: {member.get('description')}")
            if member.get("instruction"):
                lines.append(f"Instruction: {member.get('instruction')}")
        lines.append("\nSource: National Weather Service api.weather.gov")
        return safe_short_text("\n".join(lines), 12000)

    event = first_text(props, "event") or "NWS Alert"
    headline = first_text(props, "headline")
    severity = first_text(props, "severity") or "Unknown"
    urgency = first_text(props, "urgency") or "Unknown"
    certainty = first_text(props, "certainty") or "Unknown"
    area = first_text(props, "areaDesc")
    sent = first_text(props, "sent")
    effective = first_text(props, "effective")
    expires = first_text(props, "expires", "ends")
    description = safe_short_text(first_text(props, "description"), 700)
    instruction = safe_short_text(first_text(props, "instruction"), 450)
    zone_line = ""
    if zone_info:
        zid = zone_info.get("zone_id") or ""
        zname = zone_info.get("zone_name") or ""
        ztype = zone_info.get("zone_type") or ""
        zgeom = zone_info.get("zone_geometry_type") or ""
        zone_bits = [x for x in (zid, zname, ztype, zgeom) if x]
        if zone_info.get("merged"):
            zone_line = "Merged affected zones: " + " / ".join(zone_bits)
            if zone_info.get("merged_source_polygons"):
                zone_line += f" ({zone_info.get('merged_source_polygons')} source polygon(s))"
            if zone_info.get("merged_zone_ids"):
                zone_line += f"\nMerged zone IDs: {safe_short_text(zone_info.get('merged_zone_ids'), 500)}"
        else:
            zone_line = "Resolved affected zone: " + " / ".join(zone_bits)
    lines = [
        f"NWS Weather Alert: {event}",
        f"TAK Gateway threshold class: {rank_label}",
        f"CAP severity: {severity}",
        f"Urgency/Certainty: {urgency}/{certainty}",
    ]
    if area: lines.append(f"Area: {area}")
    if sent: lines.append(f"Sent: {sent}")
    if effective: lines.append(f"Effective: {effective}")
    if expires: lines.append(f"Expires: {expires}")
    if headline: lines.append(f"Headline: {headline}")
    if distance_miles is not None: lines.append(f"Distance from center: {distance_miles:.1f} mi")
    if zone_line: lines.append(zone_line)
    if description: lines.append(f"Description: {description}")
    if instruction: lines.append(f"Instruction: {instruction}")
    lines.append("Source: National Weather Service api.weather.gov")
    return "\n".join(lines)

def nws_alert_polygon_to_cot(
    feature: Dict[str, Any],
    stale_seconds: int,
    distance_miles: Optional[float],
    ring: List[Tuple[float, float]],
    zone_info: Optional[Dict[str, Any]] = None,
    shape_index: int = 0,
    max_vertices: int = 120,
) -> Optional[Tuple[str, str, List[str], int, int]]:
    """Build ATAK-renderable polygon CoT for one NWS alert ring.

    v36 used u-d-f and link points, but included 3-part lat,lon,hae vertex
    strings and extra non-vertex links. ATAK accepted the object but rendered it
    as an icon/point. v37 introduced the simpler drawing format ATAK expects for freeform
    shapes. v43 keeps that format and may receive a Shapely-dissolved ring
    representing several adjacent NWS zone polygons.
    """
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    alert_id = first_text(props, "id", "@id") or feature.get("id") or first_text(props, "headline", "event")
    zone_id = str((zone_info or {}).get("zone_id") or "direct")
    uid = stable_uid("NWS-V45-POLY", f"{alert_id}:{zone_id}:{shape_index}")
    legacy_uids = candidate_legacy_uids(feature, zone_info, shape_index)
    for extra_uid in (zone_info or {}).get("legacy_uids", []) if isinstance(zone_info, dict) else []:
        if extra_uid not in legacy_uids:
            legacy_uids.append(extra_uid)
    rank, rank_label = nws_alert_rank(props)
    if props.get("_takgateway_nws_dominant_rank") is not None:
        rank = int(props.get("_takgateway_nws_dominant_rank") or 0)
        rank_label = str(props.get("_takgateway_nws_dominant_rank_label") or NWS_RANK_LABELS.get(rank, rank_label))
    color = NWS_RANK_COLORS.get(rank, NWS_RANK_COLORS[1])
    fill_argb = signed_argb_with_alpha(color["argb"], NWS_ALERT_FILL_ALPHA)
    event = first_text(props, "event") or "NWS Alert"
    area = first_text(props, "areaDesc")
    member_events = nws_unique_text(m.get("event") for m in props.get("_takgateway_nws_members", []) if isinstance(m, dict))
    member_alert_ids = list(nws_feature_member_ids(feature))
    callsign_event = " + ".join(member_events) if len(member_events) > 1 else event
    callsign = safe_short_text(f"NWS {callsign_event}", 64)
    remarks = nws_alert_remarks(props, rank_label, distance_miles, zone_info)
    coverage_exact_ring = bool((zone_info or {}).get("canonical_coverage_exact_ring"))
    if coverage_exact_ring:
        # i166 shared seams have already been cleaned/simplified as one coverage,
        # hole-decomposed, rounded, and validated. Independent downsampling here
        # would move the two sides of a common edge differently.
        simplified = ring_without_closure(ring)
        original_count = len(simplified)
    else:
        simplified, original_count = simplify_ring_for_cot(ring, max_vertices=max_vertices)
    valid_ring, _ring_error = nws_strict_ring_validation(simplified)
    if not valid_ring:
        return None

    # ATAK freeform polygons must be a closed ring. Keep the status vertex count
    # honest by reporting the number of link-point vertices actually sent.
    closed_ring = list(simplified)
    if closed_ring[0] != closed_ring[-1]:
        closed_ring.append(closed_ring[0])
    valid_closed_ring, _closed_error = nws_strict_ring_validation(closed_ring, require_closed=True)
    if not valid_closed_ring:
        return None

    rep = ring_representative_point(simplified) or simplified[0]
    lat, lon = rep
    t, stale = cot_stale_time(max(60, stale_seconds))
    expires_dt = parse_iso_time(first_text(props, "expires", "ends"))
    if expires_dt:
        try:
            now_dt = dt.datetime.now(dt.timezone.utc)
            if expires_dt > now_dt + dt.timedelta(seconds=30):
                stale = expires_dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        except Exception:
            pass

    # Important ATAK compatibility detail: vertex links are lat,lon only. A
    # lat,lon,hae string can be accepted as a link but rendered as a point/icon
    # rather than a drawing polygon on some ATAK builds.
    links = "".join(f'<link point="{plat:.7f},{plon:.7f}"/>' for plat, plon in closed_ring)
    cot = (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="u-d-f" how="h-g-i-g-o" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'<contact callsign="{xml_attr(callsign)}"/>'
        f'<remarks>{xml_text(remarks)}</remarks>'
        f'<strokeColor value="{xml_attr(color["argb"])}"/>'
        f'<strokeWeight value="2.0"/>'
        f'<strokeStyle value="solid"/>'
        f'<fillColor value="{xml_attr(fill_argb)}"/>'
        f'<labels_on value="false"/>'
        f'<archive value="false"/>'
        f'{links}'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="nws_alerts" adapter="nws-shared-gaussian-raster-fabric-renderer" '
        f'render="atak_closed_link_polygon_center_label_canonical_coverage" alert_id="{xml_attr(alert_id)}" event="{xml_attr(event)}" area="{xml_attr(area)}" '
        f'rank="{rank}" rank_label="{xml_attr(rank_label)}" color="{xml_attr(color["name"])}" '
        f'zone_id="{xml_attr((zone_info or {}).get("zone_id", ""))}" '
        f'zone_type="{xml_attr((zone_info or {}).get("zone_type", ""))}" '
        f'zone_geometry_type="{xml_attr((zone_info or {}).get("zone_geometry_type", "direct"))}" '
        f'merged="{xml_attr(str(bool((zone_info or {}).get("merged", False))).lower())}" '
        f'merged_source_polygons="{xml_attr((zone_info or {}).get("merged_source_polygons", ""))}" '
        f'merged_part_index="{xml_attr((zone_info or {}).get("merged_part_index", ""))}" '
        f'merged_part_count="{xml_attr((zone_info or {}).get("merged_part_count", ""))}" '
        f'overlap_merged="{xml_attr(str(bool((zone_info or {}).get("overlap_merged", False))).lower())}" '
        f'overlap_threshold="{xml_attr((zone_info or {}).get("overlap_threshold", ""))}" '
        f'shared_boundary_tolerance_merged="{xml_attr(str(bool((zone_info or {}).get("shared_boundary_tolerance_merged", False))).lower())}" '
        f'shared_boundary_tolerance_meters="{xml_attr((zone_info or {}).get("shared_boundary_tolerance_meters", ""))}" '
        f'canonical_coverage="{xml_attr(str(bool((zone_info or {}).get("canonical_coverage", False))).lower())}" '
        f'canonical_coverage_exact_ring="{xml_attr(str(bool((zone_info or {}).get("canonical_coverage_exact_ring", False))).lower())}" '
        f'coverage_scope="{xml_attr((zone_info or {}).get("coverage_scope", ""))}" '
        f'coverage_domain="{xml_attr((zone_info or {}).get("coverage_domain", ""))}" '
        f'exact_product_membership="{xml_attr(str(bool((zone_info or {}).get("exact_product_membership", False))).lower())}" '
        f'exact_membership_union="{xml_attr(str(bool((zone_info or {}).get("exact_membership_union", False))).lower())}" '
        f'coverage_pipeline="{xml_attr((zone_info or {}).get("coverage_pipeline", ""))}" '
        f'polygon_extent_mode="{xml_attr((zone_info or {}).get("polygon_extent_mode", ""))}" '
        f'range_clipped="{xml_attr(str(bool((zone_info or {}).get("range_clipped", False))).lower())}" '
        f'range_miles="{xml_attr((zone_info or {}).get("range_miles", ""))}" '
        f'range_halo_meters="{xml_attr((zone_info or {}).get("range_halo_meters", ""))}" '
        f'full_shape_safety_fallback="{xml_attr(str(bool((zone_info or {}).get("full_shape_safety_fallback", False))).lower())}" '
        f'geometry_provenance="{xml_attr((zone_info or {}).get("geometry_provenance", ""))}" '
        f'same_severity_union="{xml_attr(str(bool((zone_info or {}).get("same_severity_union", False))).lower())}" '
        f'same_hazard_dissolve="{xml_attr(str(bool((zone_info or {}).get("same_hazard_dissolve", False))).lower())}" '
        f'coverage_cleaned="{xml_attr(str(bool((zone_info or {}).get("coverage_cleaned", False))).lower())}" '
        f'coverage_simplified="{xml_attr(str(bool((zone_info or {}).get("coverage_simplified", False))).lower())}" '
        f'raster_fabric="{xml_attr(str(bool((zone_info or {}).get("raster_fabric", False))).lower())}" '
        f'raster_fabric_sigma="{xml_attr((zone_info or {}).get("raster_fabric_sigma", ""))}" '
        f'raster_fabric_base_cell_meters="{xml_attr((zone_info or {}).get("raster_fabric_base_cell_meters", ""))}" '
        f'raster_fabric_output_cell_meters="{xml_attr((zone_info or {}).get("raster_fabric_output_cell_meters", ""))}" '
        f'hole_safe_decomposition="true" '
        f'cluster_id="{xml_attr((zone_info or {}).get("cluster_id", props.get("_takgateway_nws_cluster_id", "")))}" '
        f'member_alert_count="{xml_attr(len(member_alert_ids))}" '
        f'member_alert_ids="{xml_attr(",".join(member_alert_ids))}" '
        f'shape_index="{shape_index}" vertices="{len(closed_ring)}" original_vertices="{original_count}" fill_argb="{xml_attr(fill_argb)}"/>'
        f'</detail></event>'
    )
    return cot, uid, legacy_uids, len(closed_ring), original_count


def _gateway_data_coordinate_pair(value: Any) -> Tuple[bool, str, Optional[Tuple[float, float]]]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return False, "coordinate is not exactly [longitude, latitude]", None
    if isinstance(value[0], (list, tuple, dict)) or isinstance(value[1], (list, tuple, dict)):
        return False, "coordinate contains an extra nesting level", None
    try:
        lon = float(value[0])
        lat = float(value[1])
    except (TypeError, ValueError):
        return False, "coordinate is nonnumeric", None
    if not math.isfinite(lon) or not math.isfinite(lat):
        return False, "coordinate is nonfinite", None
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        return False, "coordinate is out of range", None
    return True, "", (lon, lat)


def _gateway_data_validate_geometry(geometry: Any) -> Tuple[bool, str]:
    if not isinstance(geometry, dict):
        return False, "geometry is not an object"
    geometry_type = str(geometry.get("type") or "").strip()
    coordinates = geometry.get("coordinates")
    if geometry_type == "Point":
        valid, reason, _ = _gateway_data_coordinate_pair(coordinates)
        return valid, reason
    if geometry_type == "LineString":
        if not isinstance(coordinates, (list, tuple)) or len(coordinates) < 2:
            return False, "LineString requires at least two coordinate pairs"
        for index, pair in enumerate(coordinates):
            valid, reason, _ = _gateway_data_coordinate_pair(pair)
            if not valid:
                return False, f"LineString coordinate {index}: {reason}"
        return True, ""
    if geometry_type == "Polygon":
        if not isinstance(coordinates, (list, tuple)) or not coordinates:
            return False, "Polygon requires at least one ring"
        for ring_index, ring in enumerate(coordinates):
            if not isinstance(ring, (list, tuple)) or len(ring) < 4:
                return False, f"Polygon ring {ring_index} has fewer than four positions"
            normalized: List[Tuple[float, float]] = []
            for point_index, pair in enumerate(ring):
                valid, reason, point = _gateway_data_coordinate_pair(pair)
                if not valid or point is None:
                    return False, f"Polygon ring {ring_index} coordinate {point_index}: {reason}"
                normalized.append(point)
            if normalized[0] != normalized[-1]:
                return False, f"Polygon ring {ring_index} is not closed"
            if len(set(normalized[:-1])) < 3:
                return False, f"Polygon ring {ring_index} has fewer than three unique vertices"
        return True, ""
    if geometry_type == "MultiPolygon":
        if not isinstance(coordinates, (list, tuple)) or not coordinates:
            return False, "MultiPolygon requires at least one polygon"
        for polygon_index, polygon in enumerate(coordinates):
            if not isinstance(polygon, (list, tuple)) or not polygon:
                return False, f"MultiPolygon polygon {polygon_index} requires at least one ring"
            valid, reason = _gateway_data_validate_geometry({"type": "Polygon", "coordinates": polygon})
            if not valid:
                return False, f"MultiPolygon polygon {polygon_index}: {reason}"
        return True, ""
    return False, f"unsupported geometry type: {geometry_type or 'missing'}"


def _gateway_data_validate_feature(feature: Any) -> Tuple[bool, str]:
    if not isinstance(feature, dict) or str(feature.get("type") or "") != "Feature":
        return False, "object is not a GeoJSON Feature"
    uid = str(feature.get("id") or ((feature.get("properties") or {}).get("uid") if isinstance(feature.get("properties"), dict) else "") or "").strip()
    if not uid:
        return False, "feature UID is missing"
    return _gateway_data_validate_geometry(feature.get("geometry"))


def _gateway_data_sanitize_state(state: Dict[str, Any]) -> int:
    global _GATEWAY_DATA_DIRTY, _GATEWAY_DATA_INVALID_REMOVED
    objects = state.setdefault("objects", {})
    if not isinstance(objects, dict):
        state["objects"] = {}
        _GATEWAY_DATA_DIRTY = True
        return 0
    deleted = state.setdefault("deleted", [])
    removed = 0
    for uid, feature in list(objects.items()):
        valid, reason = _gateway_data_validate_feature(feature)
        if valid:
            continue
        objects.pop(uid, None)
        revision = _gateway_data_next_revision(state)
        deleted.append({
            "uid": str(uid),
            "revision": revision,
            "deleted_at": now_iso(),
            "reason": "invalid-geometry-repaired",
            "detail": safe_short_text(reason, 180),
        })
        removed += 1
        _GATEWAY_DATA_DIRTY = True
        log(f"Gateway Data removed invalid persisted object {uid}: {reason}")
    if removed:
        _GATEWAY_DATA_INVALID_REMOVED += removed
    state["geometry_validation"] = {
        "schema": "strict-geojson-v1",
        "invalid_objects_removed": int(_GATEWAY_DATA_INVALID_REMOVED),
        "invalid_objects_rejected": int(_GATEWAY_DATA_INVALID_REJECTED),
        "last_checked_at": now_iso(),
    }
    return removed


def _gateway_data_retire_uid_prefixes(
    state: Dict[str, Any],
    prefixes: Iterable[str],
    source_id: str = "",
    reason: str = "superseded-generation",
) -> int:
    """Remove superseded objects and record durable Gateway Data tombstones."""
    global _GATEWAY_DATA_DIRTY
    objects = state.setdefault("objects", {})
    if not isinstance(objects, dict):
        return 0
    deleted = state.setdefault("deleted", [])
    prefix_values = tuple(str(value or "") for value in prefixes if str(value or ""))
    removed = 0
    for uid, feature in list(objects.items()):
        text = str(uid or "").strip()
        if not text.startswith(prefix_values):
            continue
        properties = feature.get("properties") if isinstance(feature, dict) and isinstance(feature.get("properties"), dict) else {}
        if source_id and str(properties.get("source") or "") != source_id:
            continue
        objects.pop(uid, None)
        revision = _gateway_data_next_revision(state)
        deleted.append({
            "uid": text,
            "revision": revision,
            "deleted_at": now_iso(),
            "reason": reason,
        })
        removed += 1
        _GATEWAY_DATA_DIRTY = True
    return removed


def _gateway_data_default_state() -> Dict[str, Any]:
    return {
        "api_version": GATEWAY_DATA_API_VERSION,
        "revision": 0,
        "generated_at": now_iso(),
        "history_floor_revision": 0,
        "objects": {},
        "deleted": [],
        "sources": {},
    }


def _gateway_data_state() -> Dict[str, Any]:
    global _GATEWAY_DATA_STATE
    if isinstance(_GATEWAY_DATA_STATE, dict):
        _gateway_data_sanitize_state(_GATEWAY_DATA_STATE)
        return _GATEWAY_DATA_STATE
    data = read_json(GATEWAY_DATA_SNAPSHOT_FILE, {})
    if not isinstance(data, dict) or not isinstance(data.get("objects"), dict):
        data = _gateway_data_default_state()
    data.setdefault("api_version", GATEWAY_DATA_API_VERSION)
    data.setdefault("revision", 0)
    data.setdefault("history_floor_revision", 0)
    data.setdefault("deleted", [])
    data.setdefault("sources", {})
    _GATEWAY_DATA_STATE = data
    _gateway_data_sanitize_state(data)
    return data


def _gateway_data_argb_hex(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith("#"):
        return text.upper()
    try:
        number = int(float(text)) & 0xFFFFFFFF
        return "#%02X%02X%02X" % ((number >> 16) & 255, (number >> 8) & 255, number & 255)
    except Exception:
        return ""


def _gateway_data_text(node: Optional[ET.Element]) -> str:
    if node is None:
        return ""
    return "".join(node.itertext()).strip()


def _gateway_data_parse_links(detail: Optional[ET.Element]) -> List[List[float]]:
    coords: List[List[float]] = []
    if detail is None:
        return coords
    for link in detail.findall("link"):
        raw = str(link.get("point") or "").strip()
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) < 2:
            continue
        try:
            lat, lon = float(parts[0]), float(parts[1])
        except Exception:
            continue
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            coords.append([round(lon, 7), round(lat, 7)])
    return coords


def _gateway_data_normalize_cot(cot: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    try:
        event = ET.fromstring(str(cot or ""))
    except Exception:
        return "ignore", None
    uid = str(event.get("uid") or "").strip()
    if not uid:
        return "ignore", None
    cot_type = str(event.get("type") or "").strip()
    detail = event.find("detail")
    if cot_type == "t-x-d-d" or (detail is not None and detail.find("takgateway_external_cleanup") is not None):
        return "delete", {"uid": uid}
    ext = detail.find("takgateway_external") if detail is not None else None
    source_extension = detail.find("takgateway_source_extension") if detail is not None else None
    if ext is None and source_extension is None:
        return "ignore", None
    if ext is not None:
        source = str(ext.get("source") or "").strip()
        if source not in GATEWAY_DATA_SOURCES:
            return "ignore", None
    else:
        extension_id = str(source_extension.get("source_id") or "").strip()
        if not extension_id:
            return "ignore", None
        source = "source_extension:" + extension_id
        ext = source_extension
    if source == "nifc_fire_perimeters" and str(ext.get("gateway_data_component") or "").strip().lower() == "true":
        # Direct Feed/ATAK receives deterministic polygon children, while
        # Gateway Data receives one incident-level Polygon/MultiPolygon object.
        return "ignore", None
    point = event.find("point")
    try:
        lat = float(point.get("lat")) if point is not None else None
        lon = float(point.get("lon")) if point is not None else None
    except Exception:
        lat = lon = None
    links = _gateway_data_parse_links(detail)
    product = str(ext.get("product") or "").strip()
    line_products = {"arrival-time-contour", "forecast-track", "track-line"}
    if links:
        closed = len(links) >= 4 and links[0] == links[-1]
        if product in line_products or not closed:
            geometry = {"type": "LineString", "coordinates": links}
        else:
            geometry = {"type": "Polygon", "coordinates": [links]}
    elif lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
        geometry = {"type": "Point", "coordinates": [round(lon, 7), round(lat, 7)]}
    else:
        return "ignore", None

    contact = detail.find("contact") if detail is not None else None
    remarks = detail.find("remarks") if detail is not None else None
    track = detail.find("track") if detail is not None else None
    stroke = detail.find("strokeColor") if detail is not None else None
    fill = detail.find("fillColor") if detail is not None else None
    color = detail.find("color") if detail is not None else None
    title = str(contact.get("callsign") or "").strip() if contact is not None else ""
    metadata = {str(k): str(v) for k, v in ext.attrib.items() if str(v).strip()}
    style = {
        "stroke": _gateway_data_argb_hex(stroke.get("value") if stroke is not None else (color.get("value") if color is not None else "")),
        "fill": _gateway_data_argb_hex(fill.get("value") if fill is not None else ""),
        "stroke_weight": float(stroke_w.get("value") or 3.0) if (stroke_w := (detail.find("strokeWeight") if detail is not None else None)) is not None else 3.0,
    }
    label_visible = str(metadata.get("label_visible", "true")).strip().lower() != "false"
    props: Dict[str, Any] = {
        "uid": uid,
        "source": source,
        "title": (title or uid) if label_visible else "",
        "label_visible": label_visible,
        "remarks": _gateway_data_text(remarks),
        "cot_type": cot_type,
        "event_time": str(event.get("time") or ""),
        "start_at": str(event.get("start") or ""),
        "stale_at": str(event.get("stale") or ""),
        "metadata": metadata,
    }
    if track is not None:
        if str(track.get("course") or "").strip(): props["course"] = str(track.get("course"))
        if str(track.get("speed") or "").strip(): props["speed"] = str(track.get("speed"))
    feature = {
        "type": "Feature",
        "id": uid,
        "geometry": geometry,
        "properties": props,
        "style": style,
    }
    valid, reason = _gateway_data_validate_feature(feature)
    if not valid:
        global _GATEWAY_DATA_INVALID_REJECTED
        _GATEWAY_DATA_INVALID_REJECTED += 1
        log(f"Gateway Data rejected invalid object {uid}: {reason}")
        return "ignore", None
    return "upsert", feature


def _gateway_data_next_revision(state: Dict[str, Any]) -> int:
    state["revision"] = int(state.get("revision") or 0) + 1
    return int(state["revision"])


def _gateway_data_ingest_cot(cot: str) -> None:
    global _GATEWAY_DATA_DIRTY
    action, payload = _gateway_data_normalize_cot(cot)
    if not payload:
        return
    state = _gateway_data_state()
    objects = state.setdefault("objects", {})
    deleted = state.setdefault("deleted", [])
    uid = str(payload.get("uid") or payload.get("id") or "").strip()
    if action == "delete":
        old = objects.pop(uid, None)
        if old is not None:
            rev = _gateway_data_next_revision(state)
            deleted.append({"uid": uid, "revision": rev, "deleted_at": now_iso()})
            _GATEWAY_DATA_DIRTY = True
        return
    if action != "upsert" or not uid:
        return
    candidate = dict(payload)
    old = objects.get(uid)
    comparable_old = dict(old or {}); comparable_old.pop("revision", None)
    if comparable_old == candidate:
        return
    candidate["revision"] = _gateway_data_next_revision(state)
    objects[uid] = candidate
    _GATEWAY_DATA_DIRTY = True


def _gateway_data_prune_stale(state: Dict[str, Any]) -> None:
    global _GATEWAY_DATA_DIRTY
    now = dt.datetime.now(dt.timezone.utc)
    objects = state.setdefault("objects", {})
    deleted = state.setdefault("deleted", [])
    for uid, feature in list(objects.items()):
        stale_text = str(((feature or {}).get("properties") or {}).get("stale_at") or "").strip()
        stale_dt = parse_iso_time(stale_text)
        if stale_dt and stale_dt <= now:
            objects.pop(uid, None)
            rev = _gateway_data_next_revision(state)
            deleted.append({"uid": uid, "revision": rev, "deleted_at": now_iso(), "reason": "stale"})
            _GATEWAY_DATA_DIRTY = True


def _gateway_data_source_counts(objects: Dict[str, Any], source: str) -> Tuple[int, int]:
    component_count = 0
    logical_ids: set[str] = set()
    for feature in objects.values():
        props = (feature or {}).get("properties") or {}
        if str(props.get("source") or "") != source:
            continue
        component_count += 1
        metadata = props.get("metadata") or {}
        if source == "nhc_tropical":
            storm_id = str(metadata.get("storm_id") or "").strip()
            if storm_id:
                logical_ids.add(storm_id)
    if source == "nhc_tropical":
        logical_count = len(logical_ids)
    else:
        logical_count = component_count
    return component_count, logical_count


SOURCE_EXTENSION_DEFINITION_DIR = ETC_DIR / "source-extensions" / "definitions"
SOURCE_EXTENSION_STATUS_DIR = STATE_DIR / "source-extensions" / "status"
SOURCE_EXTENSION_SOURCE_PREFIX = "source_extension:"
SOURCE_EXTENSION_REGISTRY_VERSION = "source-extension-registry-v1-i192"


def _gateway_data_object_geometry_types(objects: Dict[str, Any], source: str) -> List[str]:
    geometry_types: set[str] = set()
    for feature in objects.values():
        props = (feature or {}).get("properties") or {}
        if str(props.get("source") or "") != source:
            continue
        geometry = (feature or {}).get("geometry") or {}
        geometry_type = str(geometry.get("type") or "").strip()
        if geometry_type:
            geometry_types.add(geometry_type)
    return sorted(geometry_types)


def _gateway_data_source_extension_rows(objects: Dict[str, Any]) -> Dict[str, Any]:
    """Build the dynamic Gateway Data source registry from installed extensions.

    Definitions and runtime status are read directly from their persistent JSON
    stores to avoid importing the Source Extension runtime back into this module
    while a Source Extension publication is already calling gateway_data_flush().
    """
    rows: Dict[str, Any] = {}
    if not SOURCE_EXTENSION_DEFINITION_DIR.is_dir():
        return rows
    for path in sorted(SOURCE_EXTENSION_DEFINITION_DIR.glob("*.json")):
        try:
            definition = read_json(path, {})
            if not isinstance(definition, dict):
                continue
            extension_id = str(definition.get("id") or path.stem).strip().lower()
            if not extension_id or not bool(definition.get("enabled")):
                continue
            publication = definition.get("publication") if isinstance(definition.get("publication"), dict) else {}
            if not bool(publication.get("gateway_data_tak_map")):
                continue
            source = SOURCE_EXTENSION_SOURCE_PREFIX + extension_id
            status = read_json(SOURCE_EXTENSION_STATUS_DIR / f"{extension_id}.json", {})
            if not isinstance(status, dict):
                status = {}
            component_count, logical_count = _gateway_data_source_counts(objects, source)
            geometry_types = sorted({
                str(value).strip()
                for value in (status.get("geometry_types") or [])
                if str(value).strip()
            })
            if not geometry_types:
                geometry_types = _gateway_data_object_geometry_types(objects, source)
            rows[source] = {
                "id": source,
                "source_key": source,
                "source_kind": "source_extension",
                "dynamic": True,
                "source_extension": True,
                "source_extension_registry_version": SOURCE_EXTENSION_REGISTRY_VERSION,
                "extension_id": extension_id,
                "extension_version": str(definition.get("version") or ""),
                "label": str(definition.get("name") or extension_id),
                "enabled": True,
                "gateway_data_targeted": True,
                "state": str(status.get("state") or "enabled"),
                "message": str(status.get("message") or ""),
                "last_success": str(status.get("last_success") or ""),
                "last_attempt": str(status.get("last_attempt") or ""),
                "completed_at": str(status.get("completed_at") or ""),
                "count": component_count,
                "logical_count": logical_count,
                "count_semantics": "objects",
                "geometry_types": geometry_types,
            }
        except Exception as exc:
            log(f"Gateway Data ignored invalid Source Extension registry row {path.name}: {exc}")
    return rows


def queue_gateway_data_nifc_snapshot(features: List[Dict[str, Any]]) -> None:
    global _GATEWAY_DATA_PENDING_NIFC_FEATURES
    _GATEWAY_DATA_PENDING_NIFC_FEATURES = [dict(feature) for feature in features if isinstance(feature, dict)]


def _gateway_data_apply_pending_nifc_snapshot(state: Dict[str, Any]) -> None:
    global _GATEWAY_DATA_PENDING_NIFC_FEATURES, _GATEWAY_DATA_DIRTY
    pending = _GATEWAY_DATA_PENDING_NIFC_FEATURES
    if pending is None:
        return
    objects = state.setdefault("objects", {})
    deleted = state.setdefault("deleted", [])
    current_ids = {str(feature.get("id") or "").strip() for feature in pending if str(feature.get("id") or "").strip()}
    for uid, feature in list(objects.items()):
        props = (feature or {}).get("properties") if isinstance(feature, dict) else {}
        if not isinstance(props, dict) or str(props.get("source") or "") != "nifc_fire_perimeters":
            continue
        if str(uid) in current_ids:
            continue
        objects.pop(uid, None)
        revision = _gateway_data_next_revision(state)
        deleted.append({"uid": str(uid), "revision": revision, "deleted_at": now_iso(), "reason": "nifc-complete-snapshot-replaced"})
        _GATEWAY_DATA_DIRTY = True
    for feature in pending:
        valid, reason = _gateway_data_validate_feature(feature)
        uid = str(feature.get("id") or "").strip()
        if not valid or not uid:
            log(f"Gateway Data rejected NIFC incident object {uid or '<missing>'}: {reason}")
            continue
        old = objects.get(uid)
        candidate = dict(feature)
        comparable_old = dict(old or {})
        comparable_old.pop("revision", None)
        if comparable_old == candidate:
            continue
        candidate["revision"] = _gateway_data_next_revision(state)
        objects[uid] = candidate
        _GATEWAY_DATA_DIRTY = True
    _GATEWAY_DATA_PENDING_NIFC_FEATURES = None


def commit_worker_gateway_data(cfg: Dict[str, str], runtime_status: Optional[Dict[str, Any]] = None) -> None:
    """Merge one worker's CoTs into the latest persisted snapshot under a lock."""
    global _GATEWAY_DATA_STATE, _GATEWAY_DATA_PENDING_COTS, _GATEWAY_DATA_DIRTY
    with interprocess_file_lock(GATEWAY_DATA_LOCK_FILE):
        _GATEWAY_DATA_STATE = None
        state = _gateway_data_state()
        for cot in list(_GATEWAY_DATA_PENDING_COTS):
            _gateway_data_ingest_cot(cot)
        _GATEWAY_DATA_PENDING_COTS = []
        _gateway_data_apply_pending_nifc_snapshot(state)
        gateway_data_flush(cfg, runtime_status, force=True)
        _GATEWAY_DATA_STATE = None
        _GATEWAY_DATA_DIRTY = False


def gateway_data_flush(cfg: Dict[str, str], runtime_status: Optional[Dict[str, Any]] = None, force: bool = False) -> None:
    global _GATEWAY_DATA_DIRTY
    state = _gateway_data_state()
    _gateway_data_apply_pending_nifc_snapshot(state)
    _gateway_data_prune_stale(state)
    _gateway_data_sanitize_state(state)
    objects = state.setdefault("objects", {})
    source_rows: Dict[str, Any] = {}
    status_sources = {}
    if isinstance(runtime_status, dict):
        for row in runtime_status.get("sources") or []:
            if isinstance(row, dict):
                key = str(row.get("id") or row.get("source") or "").strip()
                if key: status_sources[key] = row
    for source, meta in GATEWAY_DATA_SOURCES.items():
        row = status_sources.get(source) or _RUNTIME_STATE.get(source) or {}
        component_count, logical_count = _gateway_data_source_counts(objects, source)
        source_rows[source] = {
            "id": source,
            "source_key": source,
            "source_kind": "built_in",
            "dynamic": False,
            "label": meta["label"],
            "enabled": bool_env(cfg.get(meta["env"], "false")),
            "state": str(row.get("state") or ("enabled" if bool_env(cfg.get(meta["env"], "false")) else "disabled")),
            "message": str(row.get("message") or ""),
            "last_success": str(row.get("last_success") or row.get("last_fetch") or ""),
            "count": component_count,
            "logical_count": logical_count,
            "count_semantics": "storms" if source == "nhc_tropical" else "objects",
            "geometry_types": _gateway_data_object_geometry_types(objects, source),
        }
    source_rows.update(_gateway_data_source_extension_rows(objects))
    state["sources"] = source_rows
    state["source_registry"] = {
        "dynamic_source_discovery": True,
        "dynamic_source_prefix": SOURCE_EXTENSION_SOURCE_PREFIX,
        "source_extension_registry_version": SOURCE_EXTENSION_REGISTRY_VERSION,
        "built_in_count": len(GATEWAY_DATA_SOURCES),
        "dynamic_count": sum(1 for row in source_rows.values() if isinstance(row, dict) and row.get("dynamic")),
    }
    state["api_version"] = GATEWAY_DATA_API_VERSION
    state["geometry_validation"] = {
        "schema": "strict-geojson-v1",
        "invalid_objects_removed": int(_GATEWAY_DATA_INVALID_REMOVED),
        "invalid_objects_rejected": int(_GATEWAY_DATA_INVALID_REJECTED),
        "last_checked_at": now_iso(),
    }
    state["generated_at"] = now_iso()
    deleted = state.setdefault("deleted", [])
    if len(deleted) > GATEWAY_DATA_DELETE_HISTORY_MAX:
        removed = deleted[:-GATEWAY_DATA_DELETE_HISTORY_MAX]
        state["deleted"] = deleted[-GATEWAY_DATA_DELETE_HISTORY_MAX:]
        if removed:
            state["history_floor_revision"] = max(int(state.get("history_floor_revision") or 0), max(int(x.get("revision") or 0) for x in removed))
    if force or _GATEWAY_DATA_DIRTY or not GATEWAY_DATA_SNAPSHOT_FILE.exists():
        atomic_write_json(GATEWAY_DATA_SNAPSHOT_FILE, state)
        _GATEWAY_DATA_DIRTY = False


def send_external_cot(cot: str, cfg: Dict[str, str]) -> Tuple[bool, str]:
    global _CYCLE_PUBLICATION_SECONDS, _GATEWAY_DATA_PENDING_COTS
    started = time.monotonic()
    try:
        output = str(cfg.get("EXTERNAL_SOURCES_OUTPUT", "direct-feed")).strip().lower() or "direct-feed"
        if output in ("disabled", "off", "none"):
            return False, "external source output is disabled"
        if output in ("direct-feed", "direct", "feed"):
            result = send_to_direct_feed(cot)
        elif output in ("tak-server", "server", "ots"):
            core = parse_env(CORE_ENV)
            result = send_to_tak_server(cot, core)
        elif output in ("failover-direct-feed", "failover", "server-then-direct"):
            core = parse_env(CORE_ENV)
            ok, msg = send_to_tak_server(cot, core)
            if ok:
                result = (ok, msg)
            else:
                ok2, msg2 = send_to_direct_feed(cot)
                result = (True, f"direct-feed fallback after server error: {msg}") if ok2 else (False, f"server error: {msg}; direct-feed fallback error: {msg2}")
        else:
            return False, f"unsupported external source output: {output}"
        if result[0]:
            try:
                if _WORKER_MODE:
                    _GATEWAY_DATA_PENDING_COTS.append(cot)
                else:
                    _gateway_data_ingest_cot(cot)
            except Exception as exc:
                log(f"Gateway Data snapshot ingest error: {exc}")
        return result
    finally:
        _CYCLE_PUBLICATION_SECONDS += max(0.0, time.monotonic() - started)


def send_external_cot_with_retries(cot: str, cfg: Dict[str, str], attempts: int = 3, source_label: str = "external source") -> Tuple[bool, str, int]:
    attempts = max(1, int(attempts))
    errors: List[str] = []
    for attempt in range(1, attempts + 1):
        ok, msg = send_external_cot(cot, cfg)
        if ok:
            return True, msg, attempt
        errors.append(str(msg or "send failed"))
        if attempt < attempts:
            time.sleep(min(2.0, 0.35 * (2 ** (attempt - 1))))
    return False, f"{source_label} send failed after {attempts} attempts: " + "; ".join(errors[-3:]), attempts


def process_nws_alerts(cfg: Dict[str, str]) -> Dict[str, Any]:
    prefix = "EXTSRC_NWS_ALERTS"
    center_lat, center_lon, center_source = resolve_adsb_center(source_id="nws")
    update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "5", "0"))
    stale_seconds = duration_seconds(cfg, prefix, "STALE", ("0", "2", "0"))
    range_miles = float_value(cfg.get(f"{prefix}_RANGE_MILES", "100"), 100.0, 1.0)
    threshold_text = str(cfg.get(f"{prefix}_MIN_SEVERITY", "Advisory")).strip() or "Advisory"
    threshold_rank = normalize_threshold(threshold_text)
    max_features = int_value(cfg.get(f"{prefix}_MAX_FEATURES", "100"), 100, 1)
    zone_cache_ttl_seconds = int_value(cfg.get(f"{prefix}_ZONE_CACHE_TTL_SECONDS", "604800"), 604800, 0)
    zone_max_fetches = int_value(cfg.get(f"{prefix}_ZONE_MAX_FETCHES", "200"), 200, 0)
    max_polygon_vertices = int_value(cfg.get(f"{prefix}_MAX_POLYGON_VERTICES", "120"), 120, 12)
    merge_polygons = bool_env(cfg.get(f"{prefix}_MERGE_POLYGONS", "true"))
    merge_across_alerts = bool_env(cfg.get(f"{prefix}_MERGE_ACROSS_ALERTS", "true"))
    raster_profile = nws_raster_fabric_profile(
        cfg.get(f"{prefix}_RASTER_CELL_METERS", str(NWS_RASTER_FABRIC_DEFAULT_OUTPUT_CELL_METERS))
    )
    polygon_extent_mode = normalize_nws_polygon_extent_mode(
        cfg.get(f"{prefix}_POLYGON_EXTENT_MODE", NWS_POLYGON_EXTENT_CLIP_RANGE)
    )
    polygon_extent_label = (
        "Clip to Range"
        if polygon_extent_mode == NWS_POLYGON_EXTENT_CLIP_RANGE
        else "Full Original Shape"
    )
    private_geos_status = get_geos314_runtime().status()

    result: Dict[str, Any] = {
        "state": "fetching",
        "message": "Fetching active NWS alerts.",
        "last_fetch": now_iso(),
        "next_update_seconds": max(30, update_seconds or 300),
        "center_source_used": center_source,
        "range_miles_used": range_miles,
        "minimum_severity_used": threshold_text,
        "minimum_rank_used": threshold_rank,
        "max_features_used": max_features,
        "max_polygon_vertices_used": max_polygon_vertices,
        "polygon_label_mode": "center-only",
        "fill_transparency_percent": 90,
        "fill_alpha_used": NWS_ALERT_FILL_ALPHA,
        "nws_polygon_merge_dependency": "python3-shapely",
        "nws_raster_fabric_dependency": "python3-numpy",
        "nws_raster_fabric_numpy_available": bool(NWS_NUMPY_AVAILABLE),
        "nws_raster_fabric_numpy_import_error": NWS_NUMPY_IMPORT_ERROR,
        "polygon_render_format": "atak-u-d-f-closed-latlon-link-ring-shared-gaussian-raster-fabric",
        "api_url": NWS_ACTIVE_ALERTS_URL,
        "features_received": 0,
        "features_after_severity": 0,
        "features_with_direct_geometry": 0,
        "features_with_polygon_geometry": 0,
        "features_with_zone_refs": 0,
        "features_resolved_from_zones": 0,
        "features_using_canonical_zone_fabric": 0,
        "features_using_storm_polygons": 0,
        "features_using_direct_fallback": 0,
        "features_in_range": 0,
        "features_published": 0,
        "polygons_candidates": 0,
        "polygons_before_merge": 0,
        "polygons_after_merge": 0,
        "polygons_merged_removed": 0,
        "polygon_merge_fallback_unmerged": 0,
        "polygon_merge_enabled": merge_polygons,
        "polygon_merge_across_alerts": merge_across_alerts,
        "overlap_merge_threshold": NWS_OVERLAP_MERGE_THRESHOLD,
        "shared_boundary_tolerance_meters": NWS_COVERAGE_SHARED_BORDER_TOLERANCE_METERS,
        "near_shared_border_min_meters": NWS_COVERAGE_NEAR_SHARED_BORDER_MIN_METERS,
        "overlap_clusters_seen": 0,
        "overlap_clusters_merged": 0,
        "overlap_polygons_absorbed": 0,
        "overlap_cross_hazard_clusters": 0,
        "coverage_pipeline_enabled": bool(SHAPELY_AVAILABLE),
        "coverage_scope": NWS_COVERAGE_SCOPE,
        "coverage_pipeline": nws_coverage_pipeline_name(polygon_extent_mode),
        "coverage_polygon_extent_mode": polygon_extent_mode,
        "coverage_polygon_extent_label": polygon_extent_label,
        "coverage_full_original_shape": polygon_extent_mode == NWS_POLYGON_EXTENT_FULL_ORIGINAL,
        "coverage_full_shape_safety_limit_fine_cells": int(NWS_RASTER_FABRIC_FULL_SHAPE_MAX_FINE_CELLS),
        "coverage_same_severity_groups_merged": 0,
        "coverage_same_severity_polygons_absorbed": 0,
        "coverage_same_hazard_dissolve_source_groups": 0,
        "coverage_same_hazard_dissolve_source_polygons_absorbed": 0,
        "coverage_same_hazard_dissolve_source_tolerant_boundary_groups": 0,
        "coverage_same_hazard_dissolve_source_alert_identity_agnostic": True,
        "coverage_exact_membership_groups_merged": 0,
        "coverage_exact_membership_polygons_absorbed": 0,
        "coverage_membership_partition_applied": False,
        "coverage_membership_partition_parts": 0,
        "coverage_membership_overlap_parts": 0,
        "coverage_domain_separation": True,
        "coverage_membership_mode": "exact-source-membership-generalized-display-fabric",
        "coverage_raster_fabric_enabled": bool(NWS_NUMPY_AVAILABLE),
        "coverage_raster_fabric_applied": False,
        "coverage_raster_fabric_base_cell_meters": float(raster_profile["base_cell_meters"]),
        "coverage_raster_fabric_supersample": int(raster_profile["supersample"]),
        "coverage_raster_fabric_output_cell_meters": float(raster_profile["output_cell_meters"]),
        "coverage_raster_fabric_profile_label": str(raster_profile["label"]),
        "coverage_raster_fabric_relative_workload_percent": float(raster_profile["relative_workload_percent"]),
        "coverage_raster_fabric_physical_sigma_meters": float(raster_profile["physical_sigma_meters"]),
        "coverage_raster_fabric_gaussian_sigma": float(raster_profile["gaussian_sigma"]),
        "coverage_raster_fabric_occupancy_threshold": NWS_RASTER_FABRIC_OCCUPANCY_THRESHOLD,
        "coverage_raster_fabric_domain_separation": True,
        "coverage_raster_fabric_cluster_processing": True,
        "coverage_raster_fabric_clusters_total": 0,
        "coverage_raster_fabric_clusters_fabric_applied": 0,
        "coverage_raster_fabric_clusters_vector_fallback": 0,
        "coverage_range_clip_enabled": polygon_extent_mode == NWS_POLYGON_EXTENT_CLIP_RANGE,
        "coverage_range_clip_applied": False,
        "coverage_range_clip_halo_meters": float(raster_profile["range_halo_meters"]),
        "coverage_range_clip_circle_resolution": NWS_RASTER_FABRIC_RANGE_MASK_RESOLUTION,
        "coverage_clean_bypassed_for_raster": False,
        "coverage_fully_covered_alerts_absorbed": 0,
        "coverage_publish_blocked": False,
        "coverage_clean_backend": "private-geos-c-api",
        "coverage_capability_source": str(private_geos_status.get("capability_source") or "private-library-version-and-symbol-probe"),
        "coverage_private_geos_available": bool(private_geos_status.get("available")),
        "coverage_private_geos_version": str(private_geos_status.get("version") or ""),
        "coverage_geos_version": str(private_geos_status.get("version_number") or ""),
        "coverage_private_geos_library": str(private_geos_status.get("library_path") or ""),
        "coverage_clean_supported": bool(private_geos_status.get("coverage_cleaner")),
        "coverage_validate_supported": bool(private_geos_status.get("coverage_validator")),
        "coverage_simplify_supported": bool(private_geos_status.get("coverage_simplifier")),
        "shapely_available": bool(SHAPELY_AVAILABLE),
        "shapely_version": SHAPELY_VERSION,
        "shapely_geos_version": SHAPELY_GEOS_VERSION,
        "geos_version": SHAPELY_GEOS_VERSION,
        "polygons_published": 0,
        "polygon_vertices_published": 0,
        "polygon_original_vertices_total": 0,
        "legacy_marker_deletes_sent": 0,
        "send_errors": 0,
        "skipped_no_geometry": 0,
        "skipped_no_polygon_geometry": 0,
        "skipped_no_zone_geometry": 0,
        "skipped_outside_range": 0,
        "skipped_below_threshold": 0,
        "zone_cache_ttl_seconds": zone_cache_ttl_seconds,
        "zone_max_fetches_per_cycle": zone_max_fetches,
        "zone_urls_seen": 0,
        "zone_urls_invalid": 0,
        "zone_urls_duplicate_in_alert": 0,
        "zone_geometry_memory_hits": 0,
        "zone_geometry_cache_hits": 0,
        "zone_geometry_fetches": 0,
        "zone_geometry_fetch_limited": 0,
        "zone_geometry_fetch_errors": 0,
        "zone_geometry_missing": 0,
        "zone_geometry_resolved": 0,
        "zone_urls_unique_seen": {},
        "labels_published": 0,
        "last_success": "",
        "last_error": "",
    }
    if center_lat is None or center_lon is None:
        result.update({
            "state": "no-center",
            "message": "No EUD priority-chain or fallback center is available yet; NWS alerts were not fetched.",
        })
        return result
    result["center_lat"] = center_lat
    result["center_lon"] = center_lon

    data = fetch_nws_active_alerts()
    features = data.get("features") if isinstance(data, dict) else []
    if not isinstance(features, list):
        features = []
    result["features_received"] = len(features)
    result["state"] = "building"
    extent_build_text = (
        "range-clipped"
        if polygon_extent_mode == NWS_POLYGON_EXTENT_CLIP_RANGE
        else "full-original-shape"
    )
    result["message"] = (
        f"NWS fetch complete ({len(features)} active alerts); "
        f"building {extent_build_text} raster coverage at "
        f"{int(raster_profile['output_cell_meters_int'])} m cells."
    )
    try:
        publish_source_progress("nws_alerts", dict(result), cfg)
    except Exception:
        pass

    # Candidate tuple: rank, sent, distance, ring, feature, zone_info, shape_index
    candidates: List[Tuple[int, str, float, List[Tuple[float, float]], Dict[str, Any], Optional[Dict[str, Any]], int]] = []
    zone_memory_cache: Dict[str, Dict[str, Any]] = {}

    for feature in features:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        rank, rank_label = nws_alert_rank(props)
        if rank < threshold_rank:
            result["skipped_below_threshold"] += 1
            continue
        result["features_after_severity"] += 1

        sent = first_text(props, "sent", "effective", "onset")
        geometry = feature.get("geometry") if isinstance(feature.get("geometry"), dict) else None
        provenance = nws_geometry_provenance(feature)

        if provenance == "ugc-zone-fabric":
            result["features_with_zone_refs"] += 1
            any_zone_geometry = False
            matched_zone = False
            shape_index = 0
            for zone_geometry, zone_info in iter_alert_zone_geometries(props, result, zone_memory_cache, zone_cache_ttl_seconds, zone_max_fetches):
                any_zone_geometry = True
                zone_info = dict(zone_info or {})
                zone_info.update({
                    "geometry_provenance": "ugc-zone-fabric",
                    "canonical_boundary_fabric": True,
                })
                zone_info["coverage_domain"] = nws_zone_coverage_domain(zone_info, feature)
                ring_matches = matching_polygon_rings(zone_geometry, center_lat, center_lon, range_miles)
                if ring_matches:
                    matched_zone = True
                    result["features_resolved_from_zones"] += 1
                    for ring, distance, _reason in ring_matches:
                        result["features_in_range"] += 1
                        candidates.append((rank, sent, float(distance or 0.0), ring, feature, zone_info, shape_index))
                        shape_index += 1
            if matched_zone:
                result["features_using_canonical_zone_fabric"] += 1
                continue
            if not any_zone_geometry:
                result["skipped_no_zone_geometry"] += 1
            # Preserve availability if a zone endpoint is temporarily missing:
            # use the alert geometry as a clearly marked direct fallback.
            if geometry:
                ring_matches = matching_polygon_rings(geometry, center_lat, center_lon, range_miles)
                if ring_matches:
                    result["features_with_direct_geometry"] += 1
                    result["features_with_polygon_geometry"] += 1
                    result["features_using_direct_fallback"] += 1
                    for idx, (ring, distance, _reason) in enumerate(ring_matches):
                        result["features_in_range"] += 1
                        candidates.append((rank, sent, float(distance or 0.0), ring, feature, {
                            "zone_id": "direct-fallback",
                            "zone_name": "NWS direct geometry fallback",
                            "zone_type": "direct",
                            "zone_geometry_type": str(geometry.get("type") or ""),
                            "geometry_provenance": "direct-fallback",
                            "canonical_boundary_fabric": False,
                            "coverage_domain": "direct",
                        }, idx))
                    continue
            if any_zone_geometry:
                result["skipped_outside_range"] += 1
            else:
                result["skipped_no_geometry"] += 1
            continue

        if geometry:
            result["features_with_direct_geometry"] += 1
            ring_matches = matching_polygon_rings(geometry, center_lat, center_lon, range_miles)
            if ring_matches:
                result["features_with_polygon_geometry"] += 1
                if provenance == "storm-polygon":
                    result["features_using_storm_polygons"] += 1
                else:
                    result["features_using_direct_fallback"] += 1
                for idx, (ring, distance, _reason) in enumerate(ring_matches):
                    result["features_in_range"] += 1
                    candidates.append((rank, sent, float(distance or 0.0), ring, feature, {
                        "zone_id": "storm-direct" if provenance == "storm-polygon" else "direct",
                        "zone_name": "NWS storm polygon" if provenance == "storm-polygon" else "NWS direct polygon",
                        "zone_type": "storm" if provenance == "storm-polygon" else "direct",
                        "zone_geometry_type": str(geometry.get("type") or ""),
                        "geometry_provenance": provenance,
                        "canonical_boundary_fabric": False,
                        "coverage_domain": "storm" if provenance == "storm-polygon" else "direct",
                    }, idx))
            else:
                if exterior_rings(geometry):
                    result["skipped_outside_range"] += 1
                else:
                    result["skipped_no_polygon_geometry"] += 1
            continue

        result["skipped_no_geometry"] += 1

    unique_map = result.pop("zone_urls_unique_seen", {})
    result["zone_urls_unique"] = len(unique_map) if isinstance(unique_map, dict) else 0
    result["polygons_candidates"] = len(candidates)
    candidates = merge_nws_polygon_candidates(candidates, result, merge_polygons, merge_across_alerts)

    candidates.sort(key=lambda item: (item[0], item[1], -item[2]), reverse=True)
    published = 0
    send_errors: List[str] = []
    live_state_items: List[Dict[str, Any]] = []
    current_records: List[Dict[str, Any]] = []
    seen_uids: set[str] = set()
    result["duplicates_suppressed"] = 0
    deleted_legacy_uids = set()
    coverage_complete_set = bool(candidates) and all(bool((item[5] or {}).get("canonical_coverage_exact_ring")) for item in candidates)
    publish_candidates = candidates if coverage_complete_set else candidates[:max_features]
    result["coverage_complete_set_publish"] = coverage_complete_set
    result["coverage_publish_candidate_count"] = len(publish_candidates)
    for rank, _sent, distance, ring, feature, zone_info, shape_index in publish_candidates:
        built = nws_alert_polygon_to_cot(feature, stale_seconds, distance, ring, zone_info, shape_index, max_polygon_vertices)
        if not built:
            continue
        cot, uid, legacy_uids, vertex_count, original_count = built
        if uid in seen_uids:
            result["duplicates_suppressed"] += 1
            continue
        seen_uids.add(uid)
        ok, msg = send_external_cot(cot, cfg)
        if ok:
            published += 1
            logical_id = f"{nws_alert_id(feature)}:{str((zone_info or {}).get('zone_id') or 'direct')}:{shape_index}"
            register_external_uid(current_records, logical_id, uid)
            result["polygon_vertices_published"] += vertex_count
            result["polygon_original_vertices_total"] += original_count
            result["labels_published"] = int(result.get("labels_published") or 0) + 1
            for legacy_uid in legacy_uids:
                if legacy_uid and legacy_uid not in deleted_legacy_uids:
                    # Remove v35 representative point markers and v36 icon-rendered shape UIDs.
                    del_ok, del_msg = send_external_cot(build_delete_cot(legacy_uid), cfg)
                    if del_ok:
                        result["legacy_marker_deletes_sent"] += 1
                        deleted_legacy_uids.add(legacy_uid)
        else:
            send_errors.append(msg)
            log(f"NWS polygon send error: {msg}")
    raster_status_parts: List[str] = [
        f"cell size {int(float(result.get('coverage_raster_fabric_output_cell_meters') or raster_profile['output_cell_meters']))} m",
        f"relative raster load {float(result.get('coverage_raster_fabric_relative_workload_percent') or raster_profile['relative_workload_percent']):.1f}%",
        f"polygon extent {polygon_extent_label.lower()}",
    ]
    if result.get("coverage_range_clip_applied"):
        raster_status_parts.append(
            f"range clip {float(result.get('coverage_range_clip_area_reduction_percent') or 0.0):.1f}% area reduction"
        )
    if result.get("coverage_full_shape_safety_fallback"):
        raster_status_parts.append(
            f"full-shape safety fallback {int(result.get('coverage_full_shape_safety_fallback_clusters') or 0)} cluster(s)"
        )
    total_fine_cells = int(result.get("coverage_raster_fabric_total_fine_cells") or 0)
    masked_fine_cells = int(result.get("coverage_raster_fabric_total_fine_cells_masked") or 0)
    if total_fine_cells > 0:
        raster_status_parts.append(
            f"fine cells {total_fine_cells:,} allocated/{masked_fine_cells:,} masked"
        )
    vectorization_mode = str(result.get("coverage_raster_fabric_vectorization_mode") or "").strip()
    if vectorization_mode:
        raster_status_parts.append(f"vectorization {vectorization_mode}")
    raster_seconds = float(result.get("coverage_raster_fabric_processing_seconds") or 0.0)
    if raster_seconds > 0.0:
        raster_status_parts.append(f"raster build {raster_seconds:.1f}s")
    raster_status_suffix = (
        "; " + "; ".join(raster_status_parts)
        if raster_status_parts else ""
    )

    coverage_blocked_without_cache = bool(result.get("coverage_publish_blocked")) and not bool(result.get("coverage_last_good_cache_used"))
    if coverage_blocked_without_cache:
        # Preserve the current NWS set. A failed coverage build must never trigger deletes.
        result["registry_cleanup_skipped_for_coverage_failure"] = True
    else:
        update_external_uid_registry("nws_alerts", current_records, cfg, result)
    result["features_published"] = published
    result["polygons_published"] = published
    result["send_errors"] = len(send_errors)
    if coverage_blocked_without_cache:
        result["last_error"] = "NWS coverage invariants failed; current last-known-good objects were retained and no deletes were sent."
        result["state"] = "degraded"
        result["message"] = f"NWS fetched {len(features)} active alerts, but the canonical coverage set failed final validation at {result.get('coverage_invariant_failure_stage') or 'unknown stage'}. Existing NWS objects were retained{raster_status_suffix}."
    elif send_errors:
        result["last_error"] = "; ".join(send_errors[:3])
        result["state"] = "error" if published == 0 and candidates else "degraded"
        result["message"] = f"NWS fetched {len(features)} active alerts; {published} polygon(s) published, {len(send_errors)} send errors. Canonical zone alerts: {result.get('features_using_canonical_zone_fabric', 0)}; storm polygons: {result.get('features_using_storm_polygons', 0)}; coverage domains: {len(result.get('coverage_domains') or [])}; membership partitions: {result.get('coverage_membership_partition_parts', 0)}; exact-membership unions: {result.get('coverage_exact_membership_groups_merged', 0)}; CoverageCleaner: {str(bool(result.get('coverage_clean_applied'))).lower()}; raster fabric: {str(bool(result.get('coverage_raster_fabric_applied'))).lower()}; raster clusters: {result.get('coverage_raster_fabric_clusters_fabric_applied', 0)}/{result.get('coverage_raster_fabric_clusters_total', 0)}{raster_status_suffix}."
    elif published > 0:
        result["state"] = "publishing"
        result["message"] = f"NWS fetched {len(features)} active alerts; {published} matching alert polygon(s) published. Canonical zone alerts: {result.get('features_using_canonical_zone_fabric', 0)}; storm polygons: {result.get('features_using_storm_polygons', 0)}; coverage domains: {len(result.get('coverage_domains') or [])}; membership partitions: {result.get('coverage_membership_partition_parts', 0)}; exact-membership unions: {result.get('coverage_exact_membership_groups_merged', 0)}; CoverageCleaner: {str(bool(result.get('coverage_clean_applied'))).lower()}; raster fabric: {str(bool(result.get('coverage_raster_fabric_applied'))).lower()}; raster clusters: {result.get('coverage_raster_fabric_clusters_fabric_applied', 0)}/{result.get('coverage_raster_fabric_clusters_total', 0)}{raster_status_suffix}."
        result["last_success"] = now_iso()
    else:
        result["state"] = "ok-no-alerts"
        result["message"] = f"NWS fetched {len(features)} active alerts; no polygon geometry matched threshold/range. Canonical zone alerts considered: {result.get('features_using_canonical_zone_fabric', 0)}; storm polygons considered: {result.get('features_using_storm_polygons', 0)}."
        result["last_success"] = now_iso()
    return result

def resolve_nifc_center(cfg: Dict[str, str]) -> Tuple[Optional[float], Optional[float], str, Dict[str, Any]]:
    manual = str(cfg.get("EXTSRC_NIFC_FIRE_PERIMETERS_CENTER_LATLON", "")).strip()
    meta: Dict[str, Any] = {"manual_center_latlon": manual}

    # The Priority Chain card is authoritative for whether NIFC follows the
    # dynamic callsign center.  Preserve the existing NIFC manual-center
    # capability when the NIFC checkbox is cleared.
    if source_uses_priority("nifc"):
        meta["priority_chain_selected"] = True
        lat, lon, source = resolve_adsb_center(source_id="nifc")
        return lat, lon, source, meta

    meta["priority_chain_selected"] = False
    lat, lon, err = parse_latlon_text(manual)
    if manual and lat is not None and lon is not None:
        meta["manual_center_valid"] = True
        return lat, lon, "manual-nifc", meta
    if manual:
        meta["manual_center_invalid"] = True
        meta["manual_center_error"] = err
    lat, lon, source = resolve_adsb_center(source_id="nifc")
    return lat, lon, source, meta


class NIFCTransientFetchError(RuntimeError):
    pass


class NIFCRateLimitError(NIFCTransientFetchError):
    def __init__(self, message: str, retry_after: float = 0.0):
        super().__init__(message)
        self.retry_after = max(0.0, float(retry_after or 0.0))


def _nifc_retry_after_seconds(headers: Any) -> float:
    value = ""
    try:
        value = str(headers.get("Retry-After") or "").strip()
    except Exception:
        value = ""
    if not value:
        return 0.0
    try:
        return max(0.0, min(120.0, float(value)))
    except Exception:
        return 0.0


def _nifc_http_get_json(url: str, timeout: float, accept: str = "application/json") -> Dict[str, Any]:
    global _CYCLE_FETCH_SECONDS
    started = time.monotonic()
    req = urllib.request.Request(url, headers={"User-Agent": NWS_USER_AGENT, "Accept": accept}, method="GET")
    try:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec - fixed public WFIGS HTTPS endpoint
                raw = resp.read(25 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            retry_after = _nifc_retry_after_seconds(exc.headers)
            try:
                body = exc.read(4096).decode("utf-8", errors="replace")
            except Exception:
                body = ""
            if int(getattr(exc, "code", 0) or 0) == 429:
                raise NIFCRateLimitError(
                    f"WFIGS HTTP 429 Too Many Requests{': ' + safe_short_text(body, 180) if body else ''}",
                    retry_after,
                ) from exc
            raise NIFCTransientFetchError(f"WFIGS HTTP {getattr(exc, 'code', '')}: {safe_short_text(body or exc, 220)}") from exc
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            error = data.get("error") or {}
            code = int(error.get("code") or 0)
            message = f"WFIGS ArcGIS error {code or ''}: {error.get('message') or error}"
            if code == 429:
                raise NIFCRateLimitError(message, 0.0)
            raise NIFCTransientFetchError(message)
        return data
    finally:
        _CYCLE_FETCH_SECONDS += max(0.0, time.monotonic() - started)


def _nifc_query_params(center_lat: float, center_lon: float, range_miles: float, include_prescribed: bool) -> Tuple[Dict[str, str], str]:
    where = "attr_IncidentTypeCategory in ('WF','RX')" if include_prescribed else "attr_IncidentTypeCategory = 'WF'"
    bbox = polygon_bbox_for_range(center_lat, center_lon, range_miles)
    params = {
        "f": "geojson",
        "where": where,
        "outFields": NIFC_OUT_FIELDS,
        "returnGeometry": "true",
        "geometry": bbox,
        "geometryType": "esriGeometryEnvelope",
        "inSR": "4326",
        "outSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "geometryPrecision": str(NIFC_GEOMETRY_PRECISION),
        "resultRecordCount": str(NIFC_ARCGIS_MAX_RECORD_COUNT),
        "returnExceededLimitFeatures": "true",
    }
    return params, bbox


def _validate_nifc_arcgis_response(data: Any) -> List[Dict[str, Any]]:
    if not isinstance(data, dict):
        raise NIFCTransientFetchError("WFIGS returned a non-object response")
    if isinstance(data.get("error"), dict):
        error = data.get("error") or {}
        raise NIFCTransientFetchError(
            f"WFIGS ArcGIS error {error.get('code') or ''}: {error.get('message') or error}"
        )
    if bool(data.get("exceededTransferLimit")):
        raise NIFCTransientFetchError("WFIGS response exceeded the transfer limit and is incomplete")
    features = data.get("features")
    if not isinstance(features, list):
        raise NIFCTransientFetchError("WFIGS response did not contain a feature list")
    for index, feature in enumerate(features):
        if not isinstance(feature, dict):
            raise NIFCTransientFetchError(f"WFIGS feature {index} is not an object")
        geometry = feature.get("geometry")
        if geometry is not None and not isinstance(geometry, dict):
            raise NIFCTransientFetchError(f"WFIGS feature {index} has malformed geometry")
    return features


def _fetch_nifc_count(params: Dict[str, str]) -> int:
    count_params = dict(params)
    count_params.update({"f": "json", "returnGeometry": "false", "returnCountOnly": "true"})
    count_params.pop("outFields", None)
    count_params.pop("geometryPrecision", None)
    count_params.pop("resultRecordCount", None)
    count_params.pop("returnExceededLimitFeatures", None)
    url = NIFC_WFIGS_PERIMETERS_URL + "?" + urllib.parse.urlencode(count_params, quote_via=urllib.parse.quote)
    data = _nifc_http_get_json(url, timeout=30.0, accept="application/json")
    if not isinstance(data, dict) or isinstance(data.get("error"), dict):
        raise NIFCTransientFetchError("WFIGS count verification failed")
    try:
        return max(0, int(data.get("count")))
    except Exception as exc:
        raise NIFCTransientFetchError("WFIGS count verification returned no valid count") from exc


def fetch_nifc_fire_perimeters(center_lat: float, center_lon: float, range_miles: float, include_prescribed: bool) -> Tuple[Dict[str, Any], str, str]:
    params, bbox = _nifc_query_params(center_lat, center_lon, range_miles, include_prescribed)
    url = NIFC_WFIGS_PERIMETERS_URL + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    errors: List[str] = []
    confirmed_empty = 0
    for attempt in range(1, NIFC_FETCH_ATTEMPTS + 1):
        try:
            data = _nifc_http_get_json(url, timeout=45.0, accept="application/geo+json, application/json;q=0.8")
            features = _validate_nifc_arcgis_response(data)
            if features:
                return data, url, bbox
            count = _fetch_nifc_count(params)
            if count != 0:
                raise NIFCTransientFetchError(f"WFIGS geometry query was empty while count verification reported {count} record(s)")
            confirmed_empty += 1
            if confirmed_empty >= NIFC_EMPTY_CONFIRM_ATTEMPTS:
                return data, url, bbox
            errors.append("empty response awaiting independent confirmation")
        except Exception as exc:
            errors.append(str(exc))
            retry_after = float(getattr(exc, "retry_after", 0.0) or 0.0)
        else:
            retry_after = 0.0
        if attempt < NIFC_FETCH_ATTEMPTS:
            base = retry_after if retry_after > 0 else min(30.0, 5.0 * (2 ** (attempt - 1)))
            if any("429" in error for error in errors[-1:]):
                base = max(base, min(30.0, 10.0 * attempt))
            time.sleep(max(1.0, min(120.0, base * random.uniform(0.85, 1.15))))
    raise NIFCTransientFetchError("WFIGS fetch failed validation after retries: " + "; ".join(errors[-4:]))


def nifc_incident_name(props: Dict[str, Any]) -> str:
    return first_text(props, "poly_IncidentName", "attr_IncidentName", "attr_UniqueFireIdentifier") or "NIFC Fire Perimeter"


def _nifc_id_value(value: Any) -> str:
    return re.sub(r"[^a-z0-9_.-]+", "-", str(value or "").strip().strip("{}").lower()).strip("-")[:140]


def nifc_authoritative_ids(props: Dict[str, Any]) -> List[Tuple[int, str]]:
    output: List[Tuple[int, str]] = []
    for priority, key, prefix in (
        (0, "attr_IrwinID", "irwin"),
        (1, "poly_IRWINID", "irwin"),
        (2, "attr_UniqueFireIdentifier", "ufi"),
    ):
        value = _nifc_id_value(props.get(key))
        if value:
            token = f"{prefix}:{value}"
            if token not in [item[1] for item in output]:
                output.append((priority, token))
    return output


def nifc_fallback_signature(props: Dict[str, Any]) -> str:
    name = normalized_key_text(nifc_incident_name(props), 100)
    state = normalized_key_text(first_text(props, "attr_POOState"), 20)
    category = normalized_key_text(first_text(props, "attr_IncidentTypeCategory"), 10)
    discovered = arcgis_epoch_ms_to_iso(props.get("attr_FireDiscoveryDateTime"))[:10]
    return f"{name}|{state}|{category}|{discovered}"


def nifc_incident_key(props: Dict[str, Any]) -> str:
    ids = nifc_authoritative_ids(props)
    if ids:
        return sorted(ids, key=lambda item: (item[0], item[1]))[0][1]
    signature = nifc_fallback_signature(props)
    if signature.split("|", 1)[0] and signature.split("|", 1)[0] != "nifc fire perimeter":
        return "fallback:" + hashlib.sha1(signature.encode("utf-8", "replace")).hexdigest()[:24]
    feature_id = first_text(props, "GlobalID", "OBJECTID")
    return "feature:" + hashlib.sha1(feature_id.encode("utf-8", "replace")).hexdigest()[:24]


def nifc_source_id(props: Dict[str, Any], incident_key: str = "") -> str:
    key = incident_key or nifc_incident_key(props)
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", key)[:100]


def nifc_incident_uid(incident_key: str) -> str:
    digest = hashlib.sha1(incident_key.encode("utf-8", errors="replace")).hexdigest()[:18].upper()
    return f"TAK-GATEWAY-NIFC-INCIDENT-{digest}"


def nifc_uid(props: Dict[str, Any], part_index: int = 0, incident_key: str = "") -> str:
    key = incident_key or nifc_incident_key(props)
    digest = hashlib.sha1(key.encode("utf-8", errors="replace")).hexdigest()[:18].upper()
    return f"TAK-GATEWAY-NIFC-FIRE-PERIMETER-{digest}-P{part_index + 1}"


def nifc_acres(props: Dict[str, Any]) -> float:
    for key in ("poly_GISAcres", "attr_IncidentSize", "poly_Acres_AutoCalc", "attr_CalculatedAcres"):
        val = parse_float(props.get(key))
        if val is not None:
            return max(0.0, float(val))
    return 0.0


def nifc_type_code(props: Dict[str, Any]) -> str:
    code = first_text(props, "attr_IncidentTypeCategory").upper()
    return code if code in ("WF", "RX") else "WF"


def simplify_nifc_ring_for_cot(ring: List[Tuple[float, float]], max_vertices: int, result: Dict[str, Any]) -> Tuple[List[Tuple[float, float]], int, bool, str]:
    pts = ring_without_closure(ring)
    original = len(pts)
    if original <= max(3, max_vertices):
        return pts, original, False, "original"
    result["polygons_over_vertex_limit"] += 1
    if not SHAPELY_AVAILABLE:
        result["skipped_too_many_vertices"] += 1
        return [], original, False, "shapely-unavailable-too-many-vertices"
    poly = shapely_polygon_from_ring(pts)
    if poly is None:
        result["skipped_invalid_geometry"] += 1
        return [], original, False, "invalid-geometry"
    tolerances = [0.00005, 0.0001, 0.0002, 0.0005, 0.001, 0.002, 0.005, 0.01]
    best: List[Tuple[float, float]] = []
    best_count = original
    for tol in tolerances:
        try:
            simp = poly.simplify(tol, preserve_topology=True)
            if not simp.is_valid:
                simp = simp.buffer(0)
            rings = rings_from_shapely_geometry(simp)
            if not rings:
                continue
            candidate = ring_without_closure(rings[0])
            ccount = len(candidate)
            if ccount >= 3 and ccount < best_count:
                best = candidate
                best_count = ccount
            if 3 <= ccount <= max(3, max_vertices):
                result["polygons_simplified"] += 1
                result["polygon_vertices_removed_by_simplify"] += max(0, original - ccount)
                return candidate, original, True, f"simplified-{tol}"
        except Exception as exc:
            log(f"NIFC simplify error at tolerance {tol}: {exc}")
    if best and len(best) <= max(3, max_vertices):
        result["polygons_simplified"] += 1
        result["polygon_vertices_removed_by_simplify"] += max(0, original - len(best))
        return best, original, True, "simplified-best"
    result["skipped_too_many_vertices"] += 1
    return [], original, False, "unable-to-simplify-under-limit"


def _nifc_metric_geometry(geom: Any, center_lat: float, center_lon: float) -> Any:
    if not SHAPELY_AVAILABLE or geom is None or shapely_transform is None:
        return None
    cos_lat = max(0.1, abs(math.cos(math.radians(center_lat))))
    def forward(x: float, y: float, z: Optional[float] = None):
        mx = (x - center_lon) * 111320.0 * cos_lat
        my = (y - center_lat) * 110540.0
        return (mx, my) if z is None else (mx, my, z)
    try:
        return shapely_transform(forward, geom)
    except Exception:
        return None


def _nifc_polygon_components(geom: Any) -> List[Any]:
    if not SHAPELY_AVAILABLE or geom is None or getattr(geom, "is_empty", True):
        return []
    if ShapelyPolygon is not None and isinstance(geom, ShapelyPolygon):
        return [geom]
    if ShapelyMultiPolygon is not None and isinstance(geom, ShapelyMultiPolygon):
        return [g for g in geom.geoms if not g.is_empty]
    if ShapelyGeometryCollection is not None and isinstance(geom, ShapelyGeometryCollection):
        output: List[Any] = []
        for part in geom.geoms:
            output.extend(_nifc_polygon_components(part))
        return output
    return []


def _repair_nifc_geometry(geometry: Dict[str, Any]) -> Any:
    if not SHAPELY_AVAILABLE or shapely_shape is None or not isinstance(geometry, dict):
        return None
    try:
        geom = shapely_shape(geometry)
        if geom is None or geom.is_empty:
            return None
        if not geom.is_valid:
            if shapely_make_valid is not None:
                geom = shapely_make_valid(geom)
            else:
                geom = geom.buffer(0)
        parts = _nifc_polygon_components(geom)
        if not parts:
            return None
        merged = shapely_unary_union(parts) if shapely_unary_union is not None else parts[0]
        if not merged.is_valid:
            merged = shapely_make_valid(merged) if shapely_make_valid is not None else merged.buffer(0)
        return merged
    except Exception:
        return None


def _nifc_geometry_in_range(geom: Any, center_lat: float, center_lon: float, range_miles: float) -> Tuple[List[Any], Optional[float]]:
    output: List[Any] = []
    nearest: Optional[float] = None
    origin = ShapelyPoint(0.0, 0.0) if ShapelyPoint is not None else None
    for component in _nifc_polygon_components(geom):
        metric = _nifc_metric_geometry(component, center_lat, center_lon)
        if metric is None or origin is None:
            continue
        try:
            distance_m = float(metric.distance(origin))
        except Exception:
            continue
        distance_miles = distance_m / 1609.344
        nearest = distance_miles if nearest is None else min(nearest, distance_miles)
        if distance_miles <= range_miles:
            output.append(component)
    return output, nearest


def _nifc_geometry_distance_meters(a: Any, b: Any, center_lat: float, center_lon: float) -> float:
    ma = _nifc_metric_geometry(a, center_lat, center_lon)
    mb = _nifc_metric_geometry(b, center_lat, center_lon)
    if ma is None or mb is None:
        return float("inf")
    try:
        return float(ma.distance(mb))
    except Exception:
        return float("inf")


def _nifc_ring_area_sq_meters(coords: Iterable[Tuple[float, float]]) -> float:
    """Approximate geodesic ring area on a sphere from lon/lat coordinates."""
    points = [(float(x), float(y)) for x, y, *_rest in coords]
    if len(points) < 3:
        return 0.0
    if points[0] != points[-1]:
        points.append(points[0])
    total = 0.0
    for (lon1, lat1), (lon2, lat2) in zip(points, points[1:]):
        lon1r = math.radians(lon1)
        lon2r = math.radians(lon2)
        lat1r = math.radians(lat1)
        lat2r = math.radians(lat2)
        delta = lon2r - lon1r
        if delta > math.pi:
            delta -= 2.0 * math.pi
        elif delta < -math.pi:
            delta += 2.0 * math.pi
        total += delta * (2.0 + math.sin(lat1r) + math.sin(lat2r))
    return abs(total) * (NIFC_EARTH_RADIUS_METERS ** 2) / 2.0


def nifc_polygon_area_acres(polygon: Any) -> float:
    if ShapelyPolygon is None or not isinstance(polygon, ShapelyPolygon) or polygon.is_empty:
        return 0.0
    exterior = _nifc_ring_area_sq_meters(polygon.exterior.coords)
    holes = sum(_nifc_ring_area_sq_meters(ring.coords) for ring in polygon.interiors)
    return max(0.0, exterior - holes) / NIFC_SQ_METERS_PER_ACRE


def _nifc_fill_all_holes(geometry: Any, result: Dict[str, Any]) -> Any:
    """Return Polygon/MultiPolygon geometry with every interior ring filled."""
    if not SHAPELY_AVAILABLE or geometry is None or ShapelyPolygon is None:
        return None
    current = geometry
    removed = 0
    # Union can occasionally create a new enclosed ring, so repeat a bounded
    # shell-only normalization until no interior rings remain.
    for _pass in range(3):
        shells: List[Any] = []
        holes_this_pass = 0
        for polygon in _nifc_polygon_components(current):
            holes_this_pass += len(polygon.interiors)
            try:
                shell = ShapelyPolygon(list(polygon.exterior.coords))
                if not shell.is_valid:
                    shell = shapely_make_valid(shell) if shapely_make_valid is not None else shell.buffer(0)
                shells.extend(_nifc_polygon_components(shell))
            except Exception:
                continue
        removed += holes_this_pass
        if not shells:
            return None
        current = shapely_unary_union(shells) if shapely_unary_union is not None else shells[0]
        if not current.is_valid:
            current = shapely_make_valid(current) if shapely_make_valid is not None else current.buffer(0)
        if sum(len(poly.interiors) for poly in _nifc_polygon_components(current)) == 0:
            break
    result["interior_holes_removed"] = int(result.get("interior_holes_removed", 0)) + removed
    return current


def _nifc_filter_small_components(geometry: Any, result: Dict[str, Any], min_acres: float = NIFC_MIN_COMPONENT_ACRES) -> Tuple[Any, List[float]]:
    kept: List[Any] = []
    kept_acres: List[float] = []
    filtered_count = 0
    filtered_acres = 0.0
    for polygon in _nifc_polygon_components(geometry):
        acres = nifc_polygon_area_acres(polygon)
        if acres + 1e-9 < float(min_acres):
            filtered_count += 1
            filtered_acres += acres
            continue
        kept.append(polygon)
        kept_acres.append(acres)
    result["sub_10_acre_components_filtered"] = int(result.get("sub_10_acre_components_filtered", 0)) + filtered_count
    result["sub_10_acre_area_filtered_acres"] = round(float(result.get("sub_10_acre_area_filtered_acres", 0.0)) + filtered_acres, 3)
    if not kept:
        return None, []
    merged = shapely_unary_union(kept) if shapely_unary_union is not None else kept[0]
    merged = _nifc_fill_all_holes(merged, result)
    components = _nifc_polygon_components(merged)
    components.sort(key=lambda geom: (-nifc_polygon_area_acres(geom), round(geom.centroid.y, 7), round(geom.centroid.x, 7)))
    return merged, [nifc_polygon_area_acres(component) for component in components]


def nifc_hole_free_transport_parts(geometry: Any, result: Dict[str, Any]) -> List[Any]:
    """Build a bounded ATAK transport view without triangulating interior holes.

    NIFC incident geometry is normalized to solid, hole-free burned-area
    polygons before Gateway Data or Direct Feed publication. This helper keeps
    the bounded transport path defensive if legacy/test geometry still contains
    an interior ring.
    """
    result.setdefault("transport_holes_decomposed", 0)
    result.setdefault("transport_holes_omitted", 0)
    result.setdefault("transport_hole_free_parts", 0)
    output: List[Any] = []
    for polygon in _nifc_polygon_components(geometry):
        holes = len(polygon.interiors)
        part = polygon
        if holes:
            result["transport_holes_decomposed"] += holes
            result["transport_holes_omitted"] += holes
            try:
                part = ShapelyPolygon(list(polygon.exterior.coords))
                if not part.is_valid:
                    part = shapely_make_valid(part) if shapely_make_valid is not None else part.buffer(0)
            except Exception:
                return []
        components = _nifc_polygon_components(part)
        if not components:
            return []
        output.extend(components)
    output = [part for part in output if not part.is_empty and float(part.area) > 0.0]
    output.sort(key=lambda part: (-float(part.area), part.wkt[:240]))
    result["transport_hole_free_parts"] += len(output)
    return output


def build_nifc_grouped_incidents(features: List[Dict[str, Any]], center_lat: float, center_lon: float, range_miles: float, include_prescribed: bool, result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return one repaired/dissolved Polygon or MultiPolygon per incident."""
    for counter in (
        "skipped_prescribed", "skipped_non_wildfire", "features_after_type_filter", "skipped_no_geometry",
        "skipped_invalid_geometry", "skipped_outside_range", "features_in_range", "source_polygon_parts_received",
        "interior_rings_preserved", "interior_holes_removed", "source_features_selected_with_full_geometry", "incidents_grouped", "identity_fallback_merges", "dissolved_polygon_components",
        "overlap_or_containment_parts_removed", "incident_multipolygons", "incident_interior_rings",
        "transport_child_components", "transport_holes_decomposed", "transport_hole_free_parts",
        "labels_planned", "nearby_labels_suppressed", "distant_components_same_incident",
        "sub_10_acre_components_filtered", "incidents_omitted_under_10_acres", "same_name_label_groups", "duplicate_labels_suppressed",
    ):
        result.setdefault(counter, 0)
    if not SHAPELY_AVAILABLE or shapely_unary_union is None:
        return []
    records: List[Dict[str, Any]] = []
    for feature in features:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        code = nifc_type_code(props)
        if code == "RX" and not include_prescribed:
            result["skipped_prescribed"] += 1
            continue
        if code not in ("WF", "RX"):
            result["skipped_non_wildfire"] += 1
            continue
        result["features_after_type_filter"] += 1
        geometry = feature.get("geometry") if isinstance(feature.get("geometry"), dict) else None
        if not geometry:
            result["skipped_no_geometry"] += 1
            continue
        repaired = _repair_nifc_geometry(geometry)
        if repaired is None:
            result["skipped_invalid_geometry"] += 1
            continue
        source_parts = _nifc_polygon_components(repaired)
        in_range, nearest = _nifc_geometry_in_range(repaired, center_lat, center_lon, range_miles)
        if not in_range:
            result["skipped_outside_range"] += 1
            continue
        # Range is a feature-selection boundary, not a geometry clip. Once any
        # component of a WFIGS feature intersects the configured radius, retain
        # the complete repaired Polygon/MultiPolygon. Interior holes and tiny
        # components are normalized after same-incident dissolve.
        selected = repaired
        result["features_in_range"] += 1
        result["source_features_selected_with_full_geometry"] += 1
        result["source_polygon_parts_received"] += len(source_parts)
        result["interior_rings_preserved"] += 0
        source_updated_at, source_timestamp_field, _source_timestamp_status = nifc_source_freshness(props)
        records.append({
            "feature": feature,
            "props": props,
            "geometry": selected,
            "source_updated_at": source_updated_at,
            "source_timestamp_field": source_timestamp_field,
            "auth_ids": set(token for _priority, token in nifc_authoritative_ids(props)),
            "auth_ranked": nifc_authoritative_ids(props),
            "fallback": nifc_fallback_signature(props),
            "distance": float(nearest or 0.0),
            "source_parts": len(source_parts),
        })
    n = len(records)
    parent = list(range(n))
    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
    for i in range(n):
        for j in range(i + 1, n):
            shared_authoritative = bool(records[i]["auth_ids"] & records[j]["auth_ids"])
            cautious_name_match = (
                records[i]["fallback"] == records[j]["fallback"]
                and normalized_key_text(nifc_incident_name(records[i]["props"])) != "nifc fire perimeter"
                and _nifc_geometry_distance_meters(records[i]["geometry"], records[j]["geometry"], center_lat, center_lon) <= 16093.44
            )
            if shared_authoritative or cautious_name_match:
                union(i, j)
    grouped: Dict[int, List[Dict[str, Any]]] = {}
    for index, record in enumerate(records):
        grouped.setdefault(find(index), []).append(record)
    output: List[Dict[str, Any]] = []
    result["incidents_grouped"] = len(grouped)
    result["identity_fallback_merges"] = 0
    for members in grouped.values():
        all_ranked = [item for member in members for item in member["auth_ranked"]]
        if all_ranked:
            incident_key = sorted(all_ranked, key=lambda item: (item[0], item[1]))[0][1]
        else:
            incident_key = "fallback:" + hashlib.sha1(members[0]["fallback"].encode("utf-8", "replace")).hexdigest()[:24]
        distinct_auth_sets = {tuple(sorted(member["auth_ids"])) for member in members if member["auth_ids"]}
        if len(distinct_auth_sets) > 1:
            result["identity_fallback_merges"] += 1
        try:
            dissolved = shapely_unary_union([member["geometry"] for member in members])
            if not dissolved.is_valid:
                dissolved = shapely_make_valid(dissolved) if shapely_make_valid is not None else dissolved.buffer(0)
        except Exception:
            result["skipped_invalid_geometry"] += len(members)
            continue
        dissolved = _nifc_fill_all_holes(dissolved, result)
        if dissolved is None:
            result["skipped_invalid_geometry"] += len(members)
            continue
        dissolved, component_acres = _nifc_filter_small_components(dissolved, result, NIFC_MIN_COMPONENT_ACRES)
        if dissolved is None:
            result["incidents_omitted_under_10_acres"] += 1
            continue
        components = _nifc_polygon_components(dissolved)
        components.sort(key=lambda geom: (-nifc_polygon_area_acres(geom), round(geom.centroid.y, 7), round(geom.centroid.x, 7)))
        component_acres = [nifc_polygon_area_acres(component) for component in components]
        if not components:
            continue
        best_record = max(members, key=lambda member: (fire_updated_epoch(member["props"]), nifc_acres(member["props"])))
        props = dict(best_record["props"])
        source_parts = sum(int(member["source_parts"]) for member in members)
        result["dissolved_polygon_components"] += len(components)
        result["overlap_or_containment_parts_removed"] += max(0, source_parts - len(components))
        result["incident_multipolygons"] += 1 if len(components) > 1 else 0
        result["incident_interior_rings"] += 0
        transport_components = nifc_hole_free_transport_parts(dissolved, result)
        if not transport_components:
            result["skipped_invalid_geometry"] += len(members)
            continue
        representative = components[0].representative_point()
        transport_components.sort(key=lambda geom: (
            0 if (geom.contains(representative) or geom.touches(representative)) else 1,
            -float(getattr(geom, "area", 0.0) or 0.0),
            geom.wkt[:240],
        ))
        result["transport_child_components"] += len(transport_components)
        result["nearby_labels_suppressed"] += max(0, len(transport_components) - 1)
        metric_components = [_nifc_metric_geometry(component, center_lat, center_lon) for component in components]
        distant = 0
        for component in metric_components[1:]:
            try:
                if component is not None and metric_components[0] is not None and component.distance(metric_components[0]) > NIFC_NEARBY_LABEL_DISTANCE_METERS:
                    distant += 1
            except Exception:
                pass
        result["distant_components_same_incident"] += distant
        output.append({
            "incident_key": incident_key,
            "incident_uid": nifc_incident_uid(incident_key),
            "feature": {"type": "Feature", "properties": props, "geometry": None},
            "geometry": dissolved,
            "components": components,
            "transport_components": transport_components,
            "representative": (float(representative.y), float(representative.x)),
            "distance": min(member["distance"] for member in members),
            "merged_source_features": len(members),
            "merged_source_polygon_parts": source_parts,
            "component_acres": component_acres,
            "largest_component_acres": max(component_acres) if component_acres else 0.0,
            "total_geometry_acres": sum(component_acres),
            "source_updated_at": best_record.get("source_updated_at"),
            "source_timestamp_field": best_record.get("source_timestamp_field") or "",
            "label_visible": True,
            "label_group_key": normalized_key_text(nifc_incident_name(props), 100),
        })
    # Same normalized NIFC fire name gets exactly one visible label, attached to
    # the incident containing the largest remaining polygon component.
    by_name: Dict[str, List[Dict[str, Any]]] = {}
    for incident in output:
        key = incident.get("label_group_key") or incident["incident_key"]
        by_name.setdefault(key, []).append(incident)
    result["same_name_label_groups"] = len(by_name)
    result["duplicate_labels_suppressed"] = 0
    for group in by_name.values():
        main = max(group, key=lambda item: (
            float(item.get("largest_component_acres") or 0.0),
            float(item.get("total_geometry_acres") or 0.0),
            fire_updated_epoch(item["feature"]["properties"]),
            item["incident_key"],
        ))
        for incident in group:
            incident["label_visible"] = incident is main
        result["duplicate_labels_suppressed"] += max(0, len(group) - 1)
    result["labels_planned"] = sum(1 for incident in output if incident.get("label_visible"))
    output.sort(key=lambda item: (float(item["distance"]), -nifc_acres(item["feature"]["properties"]), item["incident_key"]))
    return output


def build_nifc_grouped_candidates(features: List[Dict[str, Any]], center_lat: float, center_lon: float, range_miles: float, include_prescribed: bool, result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Compatibility view: flatten incident MultiPolygons into transport children."""
    rows: List[Dict[str, Any]] = []
    for incident in build_nifc_grouped_incidents(features, center_lat, center_lon, range_miles, include_prescribed, result):
        components = incident.get("transport_components") or incident["components"]
        for part_index, component in enumerate(components):
            ring = [(float(y), float(x)) for x, y in list(component.exterior.coords)]
            rp = incident["representative"] if part_index == 0 else (float(component.representative_point().y), float(component.representative_point().x))
            rows.append({
                "incident_key": incident["incident_key"],
                "incident_uid": incident["incident_uid"],
                "feature": incident["feature"],
                "ring": ring,
                "representative": rp,
                "distance": incident["distance"],
                "part_index": part_index,
                "part_count": len(components),
                "label_cluster_index": 0,
                "label_visible": bool(incident.get("label_visible", True)) and part_index == 0,
                "merged_source_features": incident["merged_source_features"],
                "merged_source_polygon_parts": incident["merged_source_polygon_parts"],
                "interior_ring_count": 0,
            })
    return rows


def nifc_fire_remarks(props: Dict[str, Any], distance_miles: Optional[float], simplified: bool, simplify_note: str) -> str:
    name = nifc_incident_name(props)
    code = nifc_type_code(props)
    type_label = NIFC_FIRE_COLORS.get(code, NIFC_FIRE_COLORS["WF"])["label"]
    acres = nifc_acres(props)
    contained = parse_float(props.get("attr_PercentContained"))
    source_updated_at, _source_timestamp_field, _source_timestamp_status = nifc_source_freshness(props)
    updated = _nifc_iso_millis(source_updated_at) if source_updated_at is not None else ""
    discovered = arcgis_epoch_ms_to_iso(props.get("attr_FireDiscoveryDateTime"))
    state = first_text(props, "attr_POOState")
    source = first_text(props, "poly_Source", "attr_Source") or "WFIGS/NIFC"
    lines = [
        "NIFC Fire Perimeter",
        f"Incident: {name}",
        f"Type: {type_label}",
    ]
    if acres:
        lines.append(f"Acres: {acres:,.1f}")
    if contained is not None:
        lines.append(f"Contained: {contained:g}%")
    if updated:
        lines.append(f"Updated: {updated}")
    if discovered:
        lines.append(f"Discovered: {discovered}")
    if state:
        lines.append(f"State: {state}")
    if distance_miles is not None:
        lines.append(f"Distance from center: {distance_miles:.1f} mi")
    if simplified:
        lines.append(f"Geometry: topology-preserving simplified ({simplify_note})")
    lines.append(f"Source: {source}; WFIGS Current Interagency Fire Perimeters")
    return "\n".join(lines)


def nifc_perimeter_to_cot(feature: Dict[str, Any], stale_seconds: int, distance_miles: Optional[float], ring: List[Tuple[float, float]], part_index: int, max_vertices: int, result: Dict[str, Any], *, representative: Optional[Tuple[float, float]] = None, label_visible: bool = True, part_count: int = 1, label_cluster_index: int = 0, merged_source_features: int = 1, merged_source_polygon_parts: int = 1, incident_key: str = "", incident_uid: str = "", interior_ring_count: int = 0, source_updated_at: Optional[dt.datetime] = None, source_timestamp_field: str = "") -> Optional[Tuple[str, str, int, int]]:
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    effective_key = incident_key or nifc_incident_key(props)
    effective_incident_uid = incident_uid or nifc_incident_uid(effective_key)
    source_time = source_updated_at
    source_field = str(source_timestamp_field or "")
    if source_time is None:
        source_time, source_field, _source_status = nifc_source_freshness(props)
    if source_time is None:
        result["skipped_missing_source_timestamp"] = int(result.get("skipped_missing_source_timestamp", 0)) + 1
        return None
    source_expiry = source_time + dt.timedelta(seconds=max(1, int(stale_seconds)))
    simplified, original_count, was_simplified, simplify_note = simplify_nifc_ring_for_cot(ring, max_vertices, result)
    if len(simplified) < 3:
        return None
    closed_ring = list(simplified)
    if closed_ring[0] != closed_ring[-1]:
        closed_ring.append(closed_ring[0])
    rep = representative or ring_representative_point(simplified) or simplified[0]
    lat, lon = rep
    uid = nifc_uid(props, part_index, effective_key)
    name = nifc_incident_name(props)
    code = nifc_type_code(props)
    color = NIFC_FIRE_COLORS.get(code, NIFC_FIRE_COLORS["WF"])
    fill_argb = signed_argb_with_alpha(color["stroke_argb"], int(color.get("fill_alpha", 64)))
    event_text = _nifc_iso_millis(source_time)
    stale_text = _nifc_iso_millis(source_expiry)
    callsign = safe_short_text(f"NIFC {color['label']}: {name}", 64)
    contact = f'<contact callsign="{xml_attr(callsign)}"/>' if label_visible else ""
    remarks = nifc_fire_remarks(props, distance_miles, was_simplified, simplify_note)
    links = "".join(f'<link point="{plat:.7f},{plon:.7f}"/>' for plat, plon in closed_ring)
    source_id = nifc_source_id(props, effective_key)
    cot = (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="u-d-f" how="h-g-i-g-o" time="{event_text}" start="{event_text}" stale="{stale_text}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'{contact}'
        f'<remarks>{xml_text(remarks)}</remarks>'
        f'<strokeColor value="{xml_attr(color["stroke_argb"])}"/>'
        f'<strokeWeight value="4.0"/>'
        f'<strokeStyle value="solid"/>'
        f'<fillColor value="{xml_attr(fill_argb)}"/>'
        f'<labels_on value="{str(label_visible).lower()}"/>'
        f'<archive value="false"/>'
        f'{links}'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="nifc_fire_perimeters" adapter="wfigs-current-perimeters" '
        f'render="atak_closed_link_polygon_incident_child" gateway_data_component="true" incident_uid="{xml_attr(effective_incident_uid)}" '
        f'incident_name="{xml_attr(name)}" incident_type="{xml_attr(code)}" '
        f'acres="{nifc_acres(props):.2f}" source_id="{xml_attr(source_id)}" incident_key="{xml_attr(effective_key)}" '
        f'source_updated_at="{xml_attr(event_text)}" source_expires_at="{xml_attr(stale_text)}" source_timestamp_field="{xml_attr(source_field)}" source_expiry_absolute="true" '
        f'part_index="{part_index}" part_count="{part_count}" label_cluster_index="{label_cluster_index}" '
        f'label_visible="{str(label_visible).lower()}" merged_source_features="{merged_source_features}" '
        f'merged_source_polygon_parts="{merged_source_polygon_parts}" overlap_dissolved="true" one_incident_label="true" '
        f'nearby_label_distance_meters="{int(NIFC_NEARBY_LABEL_DISTANCE_METERS)}" interior_ring_count="{int(interior_ring_count)}" minimum_component_acres="{NIFC_MIN_COMPONENT_ACRES:g}" '
        f'vertices="{len(closed_ring)}" original_vertices="{original_count}" simplified="{xml_attr(str(was_simplified).lower())}" '
        f'fill_argb="{xml_attr(fill_argb)}"/>'
        f'</detail></event>'
    )
    return cot, uid, len(closed_ring), original_count

def nifc_incident_gateway_feature(incident: Dict[str, Any], stale_seconds: int) -> Optional[Dict[str, Any]]:
    geometry = incident.get("geometry")
    if geometry is None or shapely_mapping is None:
        return None
    mapped = shapely_mapping(geometry)
    if str(mapped.get("type") or "") not in ("Polygon", "MultiPolygon"):
        components = _nifc_polygon_components(geometry)
        if not components:
            return None
        mapped = shapely_mapping(shapely_unary_union(components))
    props = incident["feature"].get("properties") or {}
    source_time = incident.get("source_updated_at")
    source_field = str(incident.get("source_timestamp_field") or "")
    if not isinstance(source_time, dt.datetime):
        source_time, source_field, _source_status = nifc_source_freshness(props)
    if source_time is None:
        return None
    source_expiry = source_time + dt.timedelta(seconds=max(1, int(stale_seconds)))
    event_text = _nifc_iso_millis(source_time)
    stale_text = _nifc_iso_millis(source_expiry)
    name = nifc_incident_name(props)
    code = nifc_type_code(props)
    color = NIFC_FIRE_COLORS.get(code, NIFC_FIRE_COLORS["WF"])
    fill_argb = signed_argb_with_alpha(color["stroke_argb"], int(color.get("fill_alpha", 64)))
    metadata = {
        "source_id": nifc_source_id(props, incident["incident_key"]),
        "incident_key": incident["incident_key"],
        "incident_uid": incident["incident_uid"],
        "incident_name": name,
        "incident_type": code,
        "acres": f"{nifc_acres(props):.2f}",
        "source_updated_at": event_text,
        "source_expires_at": stale_text,
        "source_timestamp_field": source_field,
        "source_expiry_absolute": "true",
        "geometry_model": "incident-level-multipolygon",
        "transport_child_components": str(len(incident.get("components") or [])),
        "merged_source_features": str(incident.get("merged_source_features") or 1),
        "merged_source_polygon_parts": str(incident.get("merged_source_polygon_parts") or 1),
        "one_incident_label": "true",
        "label_group_key": str(incident.get("label_group_key") or ""),
        "label_visible": str(bool(incident.get("label_visible", True))).lower(),
        "minimum_component_acres": f"{NIFC_MIN_COMPONENT_ACRES:g}",
        "interior_holes_removed": "true",
        "component_acres": ",".join(f"{float(value):.2f}" for value in (incident.get("component_acres") or [])),
    }
    feature = {
        "type": "Feature",
        "id": incident["incident_uid"],
        "geometry": {"type": mapped["type"], "coordinates": mapped["coordinates"]},
        "properties": {
            "uid": incident["incident_uid"],
            "source": "nifc_fire_perimeters",
            "title": safe_short_text(f"NIFC {color['label']}: {name}", 100),
            "label_visible": bool(incident.get("label_visible", True)),
            "remarks": nifc_fire_remarks(props, incident.get("distance"), False, "incident-level geometry"),
            "cot_type": "u-d-f",
            "event_time": event_text,
            "start_at": event_text,
            "stale_at": stale_text,
            "metadata": metadata,
        },
        "style": {
            "stroke": _gateway_data_argb_hex(color["stroke_argb"]),
            "fill": _gateway_data_argb_hex(fill_argb),
            "stroke_weight": 4.0,
        },
    }
    valid, reason = _gateway_data_validate_feature(feature)
    if not valid:
        log(f"NIFC incident Gateway Data feature rejected {incident['incident_uid']}: {reason}")
        return None
    return feature

def process_nifc_fire_perimeters(cfg: Dict[str, str]) -> Dict[str, Any]:
    prefix = "EXTSRC_NIFC_FIRE_PERIMETERS"
    last_fetch = now_iso()
    requested_range = float_value(cfg.get(f"{prefix}_RANGE_MILES", "200"), 200.0, 0.0)
    range_miles = min(requested_range, NIFC_RANGE_CAP_MILES) if requested_range > 0 else 0.0
    max_incidents = int_value(cfg.get(f"{prefix}_MAX_FEATURES", "100"), 100, 1)
    max_vertices = int_value(cfg.get(f"{prefix}_MAX_POLYGON_VERTICES", "500"), 500, 50)
    include_prescribed = bool_env(cfg.get(f"{prefix}_INCLUDE_PRESCRIBED", "false"))
    stale_seconds = duration_seconds(cfg, prefix, "STALE", ("1", "0", "0")) or 86400
    center_lat, center_lon, center_source, center_meta = resolve_nifc_center(cfg)
    result: Dict[str, Any] = {
        "adapter_live": True,
        "api_url": NIFC_WFIGS_PERIMETERS_URL,
        "state": "fetching",
        "message": "Fetching and validating NIFC/WFIGS current fire perimeters.",
        "last_fetch": last_fetch,
        "next_update_seconds": max(60, duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "15", "0")) or 900),
        "range_miles_requested": requested_range,
        "range_miles_used": range_miles,
        "range_cap_miles": int(NIFC_RANGE_CAP_MILES),
        "range_capped": bool(requested_range > NIFC_RANGE_CAP_MILES),
        "wfigs_record_max": NIFC_ARCGIS_MAX_RECORD_COUNT,
        "geometry_precision": NIFC_GEOMETRY_PRECISION,
        "include_prescribed": include_prescribed,
        "center_source_used": center_source,
        "shapely_available": bool(SHAPELY_AVAILABLE),
        "features_received": 0,
        "source_records_dated": 0,
        "source_records_current": 0,
        "source_records_expired": 0,
        "source_records_missing_timestamp": 0,
        "source_records_invalid_timestamp": 0,
        "source_records_undated": 0,
        "source_timestamp_fallback_count": 0,
        "source_timestamp_coverage_ratio": 1.0,
        "source_timestamp_coverage_suspicious": False,
        "expired_incident_candidates": 0,
        "oldest_source_update": "",
        "newest_source_update": "",
        "earliest_source_expiry": "",
        "latest_source_expiry": "",
        "expiry_cleanup_transport_deletes_sent": 0,
        "expiry_cleanup_transport_delete_errors": 0,
        "expiry_cleanup_logical_objects_removed": 0,
        "gateway_data_tombstones_planned": 0,
        "features_after_type_filter": 0,
        "features_in_range": 0,
        "features_published": 0,
        "incidents_published": 0,
        "gateway_data_incidents_published": 0,
        "polygons_published": 0,
        "incidents_grouped": 0,
        "incident_multipolygons": 0,
        "incident_interior_rings": 0,
        "interior_holes_removed": 0,
        "minimum_component_acres": NIFC_MIN_COMPONENT_ACRES,
        "sub_10_acre_components_filtered": 0,
        "sub_10_acre_area_filtered_acres": 0.0,
        "incidents_omitted_under_10_acres": 0,
        "same_name_label_groups": 0,
        "duplicate_labels_suppressed": 0,
        "source_polygon_parts_received": 0,
        "dissolved_polygon_components": 0,
        "transport_child_components": 0,
        "transport_holes_decomposed": 0,
        "transport_hole_free_parts": 0,
        "transport_holes_omitted": 0,
        "transport_component_limit_per_incident": int(NIFC_MAX_TRANSPORT_COMPONENTS_PER_INCIDENT),
        "transport_component_limit_per_cycle": int(NIFC_MAX_TRANSPORT_COMPONENTS_PER_CYCLE),
        "transport_vertex_budget_per_cycle": int(NIFC_MAX_TRANSPORT_VERTICES_PER_CYCLE),
        "transport_components_planned": 0,
        "transport_vertices_planned": 0,
        "transport_budget_exceeded": False,
        "overlap_or_containment_parts_removed": 0,
        "interior_rings_preserved": 0,
        "identity_fallback_merges": 0,
        "labels_published": 0,
        "labels_planned": 0,
        "nearby_labels_suppressed": 0,
        "distant_components_same_incident": 0,
        "nearby_label_distance_meters": int(NIFC_NEARBY_LABEL_DISTANCE_METERS),
        "polygon_vertices_published": 0,
        "polygon_original_vertices_total": 0,
        "polygons_over_vertex_limit": 0,
        "polygons_simplified": 0,
        "polygon_vertices_removed_by_simplify": 0,
        "skipped_no_geometry": 0,
        "skipped_no_polygon_geometry": 0,
        "skipped_outside_range": 0,
        "skipped_non_wildfire": 0,
        "skipped_prescribed": 0,
        "skipped_too_many_vertices": 0,
        "skipped_invalid_geometry": 0,
        "incidents_truncated_by_limit": 0,
        "send_errors": 0,
        "send_attempts": 0,
        "send_retries_used": 0,
        "last_known_good_retained": False,
        "last_success": "",
        "last_error": "",
    }
    result.update(center_meta)
    if SHAPELY_IMPORT_ERROR:
        result["shapely_import_error"] = SHAPELY_IMPORT_ERROR
        result["shapely_warning"] = "Shapely is unavailable; NIFC incident geometry cannot be normalized safely."
    if not SHAPELY_AVAILABLE or shapely_unary_union is None:
        result.update({
            "state": "degraded",
            "message": "Shapely is unavailable, so NIFC geometry was not processed and the prior incident set was retained.",
            "last_error": SHAPELY_IMPORT_ERROR or "Shapely unavailable",
            "last_known_good_retained": True,
        })
        preserve_external_uid_registry("nifc_fire_perimeters", result, "shapely-unavailable")
        return result
    if center_lat is None or center_lon is None or range_miles <= 0:
        result.update({
            "state": "no-center",
            "message": "No valid NIFC manual center or EUD priority-chain/fallback center is available; the prior NIFC set was retained.",
            "last_known_good_retained": True,
        })
        preserve_external_uid_registry("nifc_fire_perimeters", result, "no-valid-center")
        return result
    result["center_lat"] = center_lat
    result["center_lon"] = center_lon
    publish_source_progress("nifc_fire_perimeters", {**result, "state": "fetching", "message": "Fetching WFIGS perimeter records."}, cfg)

    try:
        data, query_url, bbox = fetch_nifc_fire_perimeters(center_lat, center_lon, range_miles, include_prescribed)
        features = _validate_nifc_arcgis_response(data)
    except Exception as exc:
        result.update({
            "state": "degraded",
            "message": f"NIFC refresh failed validation; last-known-good objects were retained: {safe_short_text(exc, 220)}",
            "last_error": str(exc),
            "last_known_good_retained": True,
            "fetch_validation_failed": True,
        })
        preserve_external_uid_registry("nifc_fire_perimeters", result, "fetch-validation-failure")
        return result
    result["arcgis_query_bbox"] = bbox
    result["arcgis_query_url"] = query_url
    result["features_received"] = len(features)
    result["fetch_validated"] = True
    publish_source_progress("nifc_fire_perimeters", {**result, "state": "validating", "message": f"WFIGS returned {len(features)} validated perimeter record(s); checking last-known-good safety."}, cfg)
    with interprocess_file_lock(EXTERNAL_UID_LOCK_FILE):
        registry_snapshot = external_uid_registry_load()
        previous_nifc = ((registry_snapshot.get("sources") or {}).get("nifc_fire_perimeters") or {}) if isinstance(registry_snapshot, dict) else {}
    previous_active = len(previous_nifc) if isinstance(previous_nifc, dict) else 0
    if features:
        try:
            NIFC_EMPTY_STATE_FILE.unlink(missing_ok=True)
        except Exception:
            pass
    elif previous_active > 0:
        empty_state = read_json(NIFC_EMPTY_STATE_FILE, {})
        same_query = isinstance(empty_state, dict) and str(empty_state.get("bbox") or "") == str(bbox)
        consecutive = int(empty_state.get("consecutive_empty_cycles") or 0) + 1 if same_query else 1
        atomic_write_json(NIFC_EMPTY_STATE_FILE, {
            "bbox": bbox,
            "center_lat": center_lat,
            "center_lon": center_lon,
            "consecutive_empty_cycles": consecutive,
            "updated_at": now_iso(),
        })
        result["empty_cycle_confirmation"] = consecutive
        result["empty_cycles_required_before_cleanup"] = 2
        if consecutive < 2:
            result.update({
                "state": "degraded",
                "message": "NIFC returned a validated empty result, but prior incidents exist. One additional consecutive empty scheduled cycle is required before cleanup; last-known-good objects were retained.",
                "last_error": "suspicious empty NIFC result awaiting consecutive-cycle confirmation",
                "last_known_good_retained": True,
                "suspicious_empty_blocked": True,
            })
            preserve_external_uid_registry("nifc_fire_perimeters", result, "first-consecutive-empty-cycle")
            return result
    current_features, timestamp_coverage_suspicious = filter_nifc_features_by_source_expiry(
        features,
        stale_seconds,
        result,
    )
    if timestamp_coverage_suspicious:
        result.update({
            "state": "degraded",
            "message": (
                f"NIFC perimeter timestamp coverage was unsafe ({result.get('source_records_undated', 0)} of "
                f"{len(features)} record(s) missing or invalid). The prior incident set was retained without extending any stale time."
            ),
            "last_error": "suspicious or absent WFIGS perimeter timestamp coverage",
            "last_known_good_retained": True,
            "timestamp_validation_failed": True,
        })
        preserve_external_uid_registry("nifc_fire_perimeters", result, "unsafe-source-timestamp-coverage")
        return result

    result["expired_records_removed_before_grouping"] = int(result.get("source_records_expired", 0))
    lkg_response = dict(data)
    lkg_response["features"] = list(current_features)
    try:
        atomic_write_json(NIFC_LKG_FILE, {
            "saved_at": now_iso(),
            "center_lat": center_lat,
            "center_lon": center_lon,
            "range_miles": range_miles,
            "raw_feature_count": len(features),
            "feature_count": len(current_features),
            "source_timestamp_policy": result.get("source_timestamp_policy"),
            "oldest_source_update": result.get("oldest_source_update"),
            "newest_source_update": result.get("newest_source_update"),
            "response": lkg_response,
        })
        result["last_known_good_cache_written"] = True
    except Exception as exc:
        result["last_known_good_cache_write_error"] = str(exc)

    publish_source_progress(
        "nifc_fire_perimeters",
        {
            **result,
            "state": "grouping",
            "message": (
                f"Applying source-based expiry left {len(current_features)} current perimeter record(s); "
                f"repairing and dissolving them by incident."
            ),
        },
        cfg,
    )
    incidents = build_nifc_grouped_incidents(current_features, center_lat, center_lon, range_miles, include_prescribed, result)
    if result.get("features_in_range", 0) > 0 and not incidents and not result.get("incidents_omitted_under_10_acres", 0):
        result.update({
            "state": "degraded",
            "message": "NIFC records were in range, but no safe incident geometry could be produced. The prior incident set was retained.",
            "last_error": "in-range WFIGS geometry could not be normalized or encoded safely",
            "last_known_good_retained": True,
        })
        preserve_external_uid_registry("nifc_fire_perimeters", result, "geometry-normalization-failure")
        return result
    selected_incidents = incidents[:max_incidents]
    # Reapply the one-label-per-normalized-name policy after the incident limit
    # so a selected secondary record is never left unlabeled merely because a
    # larger same-name incident was outside the configured result cap.
    selected_name_groups: Dict[str, List[Dict[str, Any]]] = {}
    for incident in selected_incidents:
        incident["label_visible"] = True
        key = incident.get("label_group_key") or incident["incident_key"]
        selected_name_groups.setdefault(key, []).append(incident)
    for group in selected_name_groups.values():
        main = max(group, key=lambda item: (
            float(item.get("largest_component_acres") or 0.0),
            float(item.get("total_geometry_acres") or 0.0),
            fire_updated_epoch(item["feature"]["properties"]),
            item["incident_key"],
        ))
        for incident in group:
            incident["label_visible"] = incident is main
    result["same_name_label_groups"] = len(selected_name_groups)
    result["duplicate_labels_suppressed"] = sum(max(0, len(group) - 1) for group in selected_name_groups.values())
    result["labels_planned"] = sum(1 for incident in selected_incidents if incident.get("label_visible"))
    result["incidents_truncated_by_limit"] = max(0, len(incidents) - len(selected_incidents))
    result["incident_limit_applied"] = max_incidents
    planned_components = sum(len(incident.get("transport_components") or []) for incident in selected_incidents)
    planned_vertices = sum(
        min(max_vertices, max(0, len(list(component.exterior.coords)) - 1))
        for incident in selected_incidents
        for component in (incident.get("transport_components") or [])
    )
    per_incident_over = [
        incident for incident in selected_incidents
        if len(incident.get("transport_components") or []) > NIFC_MAX_TRANSPORT_COMPONENTS_PER_INCIDENT
    ]
    result["transport_components_planned"] = planned_components
    result["transport_vertices_planned"] = planned_vertices
    if per_incident_over or planned_components > NIFC_MAX_TRANSPORT_COMPONENTS_PER_CYCLE or planned_vertices > NIFC_MAX_TRANSPORT_VERTICES_PER_CYCLE:
        result.update({
            "state": "degraded",
            "message": "NIFC transport geometry exceeded the bounded ATAK publication budget; no partial refresh was sent and last-known-good objects were retained.",
            "last_error": (
                f"transport budget exceeded: components={planned_components}/{NIFC_MAX_TRANSPORT_COMPONENTS_PER_CYCLE}, "
                f"vertices={planned_vertices}/{NIFC_MAX_TRANSPORT_VERTICES_PER_CYCLE}, "
                f"incidents_over_component_cap={len(per_incident_over)}"
            ),
            "last_known_good_retained": True,
            "transport_budget_exceeded": True,
        })
        preserve_external_uid_registry("nifc_fire_perimeters", result, "transport-budget-exceeded")
        return result
    publish_source_progress(
        "nifc_fire_perimeters",
        {**result, "state": "preparing-transport", "message": f"Prepared {len(selected_incidents)} incident(s) as {planned_components} bounded ATAK transport polygon(s)."},
        cfg,
    )

    published_children = 0
    completed_incidents = 0
    send_errors: List[str] = []
    current_records: List[Dict[str, Any]] = []
    parent_features: List[Dict[str, Any]] = []
    seen_uids: set[str] = set()
    result["duplicates_suppressed"] = 0

    publish_source_progress("nifc_fire_perimeters", {**result, "state": "publishing", "message": f"Publishing {planned_components} bounded transport polygon(s) for {len(selected_incidents)} incident(s).", "publication_completed": 0, "publication_total": planned_components}, cfg)
    last_progress_at = time.monotonic()
    for incident in selected_incidents:
        child_uids: List[str] = []
        incident_complete = True
        components = incident.get("transport_components") or []
        for part_index, component in enumerate(components):
            ring = [(float(y), float(x)) for x, y in list(component.exterior.coords)]
            representative = incident["representative"] if part_index == 0 else (
                float(component.representative_point().y), float(component.representative_point().x)
            )
            built = nifc_perimeter_to_cot(
                incident["feature"], stale_seconds, incident["distance"], ring, part_index, max_vertices, result,
                representative=representative,
                label_visible=bool(incident.get("label_visible", True)) and part_index == 0,
                part_count=len(components),
                label_cluster_index=0,
                merged_source_features=incident["merged_source_features"],
                merged_source_polygon_parts=incident["merged_source_polygon_parts"],
                incident_key=incident["incident_key"],
                incident_uid=incident["incident_uid"],
                interior_ring_count=0,
                source_updated_at=incident.get("source_updated_at"),
                source_timestamp_field=str(incident.get("source_timestamp_field") or ""),
            )
            if not built:
                incident_complete = False
                send_errors.append(f"{incident['incident_key']} part {part_index + 1}: geometry could not be encoded")
                continue
            cot, uid, vertex_count, original_count = built
            if uid in seen_uids:
                result["duplicates_suppressed"] += 1
                continue
            seen_uids.add(uid)
            ok, msg, attempts = send_external_cot_with_retries(cot, cfg, NIFC_SEND_ATTEMPTS, "NIFC polygon")
            result["send_attempts"] += attempts
            result["send_retries_used"] += max(0, attempts - 1)
            if ok:
                published_children += 1
                child_uids.append(uid)
                if published_children == planned_components or published_children % 10 == 0 or time.monotonic() - last_progress_at >= 2.0:
                    publish_source_progress(
                        "nifc_fire_perimeters",
                        {**result, "state": "publishing", "message": f"Published {published_children} of {planned_components} bounded transport polygon(s).", "publication_completed": published_children, "publication_total": planned_components},
                        cfg,
                    )
                    last_progress_at = time.monotonic()
                result["polygon_vertices_published"] += vertex_count
                result["polygon_original_vertices_total"] += original_count
                if bool(incident.get("label_visible", True)) and part_index == 0:
                    result["labels_published"] += 1
            else:
                incident_complete = False
                send_errors.append(msg)
                log(f"NIFC polygon send error: {msg}")
        if incident_complete and len(child_uids) == len(components):
            completed_incidents += 1
            logical_id = hashlib.sha1(incident["incident_key"].encode("utf-8", "replace")).hexdigest()[:24]
            register_external_uid(current_records, logical_id, child_uids[0], *child_uids[1:])
            parent = nifc_incident_gateway_feature(incident, stale_seconds)
            if parent is not None:
                parent_features.append(parent)
            else:
                send_errors.append(f"{incident['incident_key']}: incident-level Gateway Data geometry could not be built")

    result["incidents_published"] = completed_incidents
    result["features_published"] = completed_incidents
    result["polygons_published"] = published_children
    result["send_errors"] = len(send_errors)

    if send_errors:
        preserve_external_uid_registry("nifc_fire_perimeters", result, "partial-publication-failure")
        result["last_known_good_retained"] = True
        result["last_error"] = "; ".join(send_errors[:4])
        result["state"] = "degraded"
        result["message"] = (
            f"NIFC validated {len(features)} source record(s), retained {len(current_features)} current record(s), and grouped {len(incidents)} incident(s), but "
            f"the refresh was incomplete ({len(send_errors)} error(s)). The prior incident registry and Gateway Data snapshot were retained; "
            f"{published_children} transport child polygon(s) were sent with bounded retries."
        )
        return result

    publish_source_progress("nifc_fire_perimeters", {**result, "state": "committing", "message": f"Committing {completed_incidents} incident-level Gateway Data object(s) and lifecycle registry."}, cfg)
    update_external_uid_registry("nifc_fire_perimeters", current_records, cfg, result)
    result["expiry_cleanup_transport_deletes_sent"] = int(result.get("registry_cleanup_deletes_sent", 0))
    result["expiry_cleanup_transport_delete_errors"] = int(result.get("registry_cleanup_delete_errors", 0))
    result["expiry_cleanup_logical_objects_removed"] = int(result.get("registry_cleanup_logical_objects_removed", 0))
    try:
        existing_state = _gateway_data_state()
        existing_nifc_ids = {
            str(uid)
            for uid, feature in (existing_state.get("objects") or {}).items()
            if isinstance(feature, dict)
            and str(((feature.get("properties") or {}).get("source") if isinstance(feature.get("properties"), dict) else "") or "") == "nifc_fire_perimeters"
        }
        current_nifc_ids = {str(feature.get("id") or "") for feature in parent_features if str(feature.get("id") or "")}
        result["gateway_data_tombstones_planned"] = len(existing_nifc_ids - current_nifc_ids)
    except Exception as exc:
        result["gateway_data_tombstone_plan_error"] = str(exc)
    queue_gateway_data_nifc_snapshot(parent_features)
    result["gateway_data_incidents_published"] = len(parent_features)
    if result.get("registry_cleanup_delete_errors"):
        result["state"] = "degraded"
        result["last_error"] = f"{result['registry_cleanup_delete_errors']} prior transport child deletion(s) will be retried."
        result["message"] = (
            f"NIFC published {completed_incidents} incident-level Polygon/MultiPolygon object(s) and "
            f"{published_children} ATAK transport child polygon(s), with one label per normalized fire name; cleanup has retryable delete errors."
        )
    elif completed_incidents > 0:
        result["state"] = "publishing"
        result["message"] = (
            f"NIFC fetched {len(features)} source perimeter record(s), removed {result.get('source_records_expired', 0)} expired record(s), and retained "
            f"{len(current_features)} current record(s); {completed_incidents} incident-level Polygon/MultiPolygon object(s) published as "
            f"{published_children} ATAK transport child polygon(s), with {result.get('labels_published', 0)} normalized fire-name label(s)."
        )
        result["last_success"] = now_iso()
    else:
        result["state"] = "ok-no-perimeters"
        result["message"] = (
            f"NIFC fetched and validated {len(features)} source perimeter record(s), removed "
            f"{result.get('source_records_expired', 0)} expired record(s), and found no current incident geometry matching type/range settings."
        )
        result["last_success"] = now_iso()
    return result



def aisstream_bbox_for_range(center_lat: float, center_lon: float, range_miles: float) -> List[List[List[float]]]:
    lat_delta = max(0.01, float(range_miles) / 69.0)
    cos_lat = max(0.2, abs(math.cos(math.radians(center_lat))))
    lon_delta = max(0.01, float(range_miles) / (69.0 * cos_lat))
    lat_min = max(-90.0, center_lat - lat_delta)
    lat_max = min(90.0, center_lat + lat_delta)
    lon_min = max(-180.0, center_lon - lon_delta)
    lon_max = min(180.0, center_lon + lon_delta)
    return [[[round(lat_min, 6), round(lon_min, 6)], [round(lat_max, 6), round(lon_max, 6)]]]


def aisstream_safe_float(value: Any) -> Optional[float]:
    try:
        if value in (None, ""):
            return None
        val = float(str(value).strip())
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    except Exception:
        return None


def aisstream_safe_int(value: Any) -> Optional[int]:
    try:
        if value in (None, ""):
            return None
        return int(float(str(value).strip()))
    except Exception:
        return None


def aisstream_first_present(mapping: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping.get(key) not in (None, ""):
            return mapping.get(key)
    return None



def ais_connection_state() -> Dict[str, Any]:
    state = read_json(AIS_CONNECTION_STATE, {})
    if not isinstance(state, dict):
        state = {}
    state.setdefault("consecutive_failures", 0)
    state.setdefault("last_attempt", "")
    state.setdefault("last_successful_connection", "")
    state.setdefault("next_retry_at", "")
    state.setdefault("last_error", "")
    state.setdefault("last_error_class", "")
    return state


def ais_classify_connection_error(exc: Exception) -> Tuple[str, str]:
    raw = safe_short_text(str(exc or "AISStream connection failed"), 500)
    lower = raw.lower()
    if "503" in lower or "service unavailable" in lower:
        return "upstream-http-503", "AISStream unavailable: HTTP 503 Service Unavailable"
    if "no response" in lower or "timed out" in lower or "timeout" in lower:
        return "upstream-no-handshake", "AISStream unavailable: no WebSocket handshake response"
    if "401" in lower or "403" in lower or "unauthorized" in lower or "forbidden" in lower:
        return "upstream-auth-rejected", "AISStream rejected the connection or credentials"
    if "name or service not known" in lower or "temporary failure in name resolution" in lower:
        return "network-dns", "AISStream unavailable: DNS resolution failed"
    return "connection-error", f"AISStream connection failed: {raw}"


def ais_retry_delay_seconds(consecutive_failures: int) -> int:
    exponent = max(0, min(10, int(consecutive_failures) - 1))
    base = min(AIS_RETRY_MAX_SECONDS, AIS_RETRY_BASE_SECONDS * (2 ** exponent))
    return max(AIS_RETRY_BASE_SECONDS, min(AIS_RETRY_MAX_SECONDS, int(round(base * random.uniform(0.85, 1.15)))))


def ais_cache_status(stale_seconds: int) -> Dict[str, Any]:
    cache = read_json(AIS_VESSEL_CACHE_STATE, {})
    if not isinstance(cache, dict):
        return {"count": 0, "retained": False, "retained_until": ""}
    saved = parse_iso_time(str(cache.get("saved_at") or ""))
    if not saved:
        return {"count": 0, "retained": False, "retained_until": ""}
    retained_until = saved + dt.timedelta(seconds=max(60, int(cache.get("stale_seconds") or stale_seconds)))
    now = dt.datetime.now(dt.timezone.utc)
    vessels = cache.get("vessels") if isinstance(cache.get("vessels"), dict) else {}
    return {
        "count": len(vessels),
        "retained": bool(vessels) and retained_until > now,
        "retained_until": retained_until.isoformat(timespec="seconds").replace("+00:00", "Z"),
    }


def ais_record_connection_failure(exc: Exception, stale_seconds: int) -> Dict[str, Any]:
    state = ais_connection_state()
    failures = int(state.get("consecutive_failures") or 0) + 1
    delay = ais_retry_delay_seconds(failures)
    now = dt.datetime.now(dt.timezone.utc)
    error_class, diagnostic = ais_classify_connection_error(exc)
    next_retry = now + dt.timedelta(seconds=delay)
    state.update({
        "consecutive_failures": failures,
        "last_attempt": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "next_retry_at": next_retry.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "last_error": safe_short_text(str(exc), 500),
        "last_error_class": error_class,
        "diagnostic_message": diagnostic,
        "retry_delay_seconds": delay,
    })
    atomic_write_json(AIS_CONNECTION_STATE, state)
    state.update({f"cached_{k}": v for k, v in ais_cache_status(stale_seconds).items()})
    return state


def ais_record_connection_success(vessels: Dict[str, Dict[str, Any]], stale_seconds: int) -> Dict[str, Any]:
    now_text = now_iso()
    state = ais_connection_state()
    state.update({
        "consecutive_failures": 0,
        "last_attempt": now_text,
        "last_successful_connection": now_text,
        "next_retry_at": "",
        "last_error": "",
        "last_error_class": "",
        "diagnostic_message": "AISStream connected successfully",
        "retry_delay_seconds": 0,
    })
    atomic_write_json(AIS_CONNECTION_STATE, state)
    atomic_write_json(AIS_VESSEL_CACHE_STATE, {
        "saved_at": now_text,
        "stale_seconds": max(60, int(stale_seconds)),
        "vessels": vessels,
    })
    return state


def aisstream_ws_send_text(sock: ssl.SSLSocket, text: str) -> None:
    payload = text.encode("utf-8")
    mask_key = os.urandom(4)
    header = bytearray([0x81])
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length <= 65535:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + mask_key + masked)


def aisstream_ws_recv_exact(sock: ssl.SSLSocket, nbytes: int) -> bytes:
    data = bytearray()
    while len(data) < nbytes:
        chunk = sock.recv(nbytes - len(data))
        if not chunk:
            raise EOFError("websocket truncated")
        data.extend(chunk)
    return bytes(data)


def aisstream_ws_recv_frame(sock: ssl.SSLSocket) -> Tuple[int, bytes]:
    first = aisstream_ws_recv_exact(sock, 2)
    b1, b2 = first[0], first[1]
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        raw = aisstream_ws_recv_exact(sock, 2)
        length = struct.unpack("!H", raw)[0]
    elif length == 127:
        raw = aisstream_ws_recv_exact(sock, 8)
        length = struct.unpack("!Q", raw)[0]
    mask = aisstream_ws_recv_exact(sock, 4) if masked else b""
    payload = bytearray(aisstream_ws_recv_exact(sock, length))
    if masked and mask:
        payload = bytearray(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, bytes(payload)


def aisstream_connect_and_subscribe(api_key: str, bbox: List[List[List[float]]], timeout: float = 15.0) -> ssl.SSLSocket:
    raw_sock = socket.create_connection((AISSTREAM_HOST, 443), timeout=timeout)
    sock = ssl.create_default_context().wrap_socket(raw_sock, server_hostname=AISSTREAM_HOST)
    sock.settimeout(timeout)
    sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
    request = (
        f"GET {AISSTREAM_PATH} HTTP/1.1\r\n"
        f"Host: {AISSTREAM_HOST}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {sec_key}\r\n"
        f"Sec-WebSocket-Version: 13\r\n"
        f"User-Agent: {NWS_USER_AGENT}\r\n"
        f"\r\n"
    )
    sock.sendall(request.encode("ascii"))
    response = b""
    while b"\r\n\r\n" not in response and len(response) < 8192:
        chunk = sock.recv(1024)
        if not chunk:
            break
        response += chunk
    first_line = response.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
    if " 101 " not in first_line:
        try:
            sock.close()
        except Exception:
            pass
        raise RuntimeError(f"AISstream WebSocket handshake failed: {first_line or 'no response'}")
    subscription = {
        "APIKey": api_key,
        "BoundingBoxes": bbox,
        "FilterMessageTypes": AISSTREAM_FILTER_MESSAGE_TYPES,
    }
    aisstream_ws_send_text(sock, json.dumps(subscription, separators=(",", ":")))
    return sock


def aisstream_pick_ship_type_code(*values: Any) -> Optional[int]:
    """Return a usable AIS ship/cargo type code from common AISstream fields."""
    for value in values:
        code = aisstream_safe_int(value)
        if code is not None and 0 <= code <= 255:
            return code
    return None


def aisstream_extract_static_data(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract AIS static/voyage fields such as vessel type, name, IMO, and callsign."""
    meta = message.get("MetaData") if isinstance(message.get("MetaData"), dict) else {}
    body = message.get("Message") if isinstance(message.get("Message"), dict) else {}
    msg_type = str(message.get("MessageType") or "")

    static = body.get("ShipStaticData") if isinstance(body.get("ShipStaticData"), dict) else {}
    if not static and isinstance(body.get("StaticDataReport"), dict):
        report = body.get("StaticDataReport") or {}
        # AIS Message 24 can arrive as ReportA (name) and ReportB (type/callsign/dimensions).
        report_a = report.get("ReportA") if isinstance(report.get("ReportA"), dict) else {}
        report_b = report.get("ReportB") if isinstance(report.get("ReportB"), dict) else {}
        static = {}
        for src in (report, report_a, report_b):
            if isinstance(src, dict):
                static.update({k: v for k, v in src.items() if v not in (None, "")})
    if not static and msg_type not in ("ShipStaticData", "StaticDataReport"):
        return None

    mmsi = (
        first_text(meta, "MMSI", "Mmsi", "mmsi")
        or first_text(static, "UserID", "UserId", "MMSI", "Mmsi", "mmsi")
    )
    if not mmsi:
        return None

    ship_type_code = aisstream_pick_ship_type_code(
        aisstream_first_present(static, "Type", "ShipType", "ship_type", "VesselType", "vessel_type"),
        aisstream_first_present(meta, "ShipType", "ship_type", "VesselType", "vessel_type", "Type"),
    )
    ship_name = safe_short_text(
        first_text(static, "Name", "ShipName", "ship_name", "shipName")
        or first_text(meta, "ShipName", "ship_name", "shipName", "Name"),
        80,
    )
    callsign = safe_short_text(
        first_text(static, "CallSign", "Callsign", "call_sign", "callsign")
        or first_text(meta, "CallSign", "Callsign", "call_sign", "callsign"),
        32,
    )
    imo_raw = aisstream_first_present(static, "ImoNumber", "IMONumber", "IMO", "Imo", "imo")
    imo = safe_short_text(imo_raw if imo_raw not in (None, 0, "0") else first_text(meta, "IMO", "Imo", "imo"), 32)
    destination = safe_short_text(first_text(static, "Destination", "destination"), 80)
    draught = aisstream_safe_float(aisstream_first_present(static, "MaximumStaticDraught", "Draught", "Draft", "draught"))
    return {
        "mmsi": re.sub(r"\D", "", str(mmsi)) or str(mmsi).strip(),
        "ship_name": ship_name,
        "callsign": callsign,
        "imo": imo,
        "destination": destination,
        "draught": draught,
        "ais_type_code": ship_type_code,
        "raw_static_message_type": msg_type or "StaticData",
    }


def aisstream_merge_vessel_static(vessel: Dict[str, Any], static: Dict[str, Any]) -> Dict[str, Any]:
    """Merge static AIS data into a live position report without clobbering positions."""
    merged = dict(vessel)
    for key, value in static.items():
        if value in (None, ""):
            continue
        if key in ("lat", "lon", "sog", "cog", "heading", "nav_status", "observed", "raw_message_type"):
            continue
        if not merged.get(key):
            merged[key] = value
        elif key in ("ais_type_code", "destination", "draught", "raw_static_message_type"):
            merged[key] = value
    return merged


def aisstream_extract_vessel(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    meta = message.get("MetaData") if isinstance(message.get("MetaData"), dict) else {}
    body = message.get("Message") if isinstance(message.get("Message"), dict) else {}
    msg_type = str(message.get("MessageType") or "")
    report = body.get(msg_type) if isinstance(body.get(msg_type), dict) else {}
    if msg_type not in POSITION_TYPES or not report:
        return None
    mmsi = first_text(meta, "MMSI", "Mmsi", "mmsi") or first_text(report, "UserID", "UserId", "MMSI", "mmsi")
    if not mmsi:
        return None
    lat = aisstream_safe_float(report.get("Latitude"))
    lon = aisstream_safe_float(report.get("Longitude"))
    if lat is None:
        lat = aisstream_safe_float(meta.get("latitude") or meta.get("Latitude"))
    if lon is None:
        lon = aisstream_safe_float(meta.get("longitude") or meta.get("Longitude"))
    if lat is None or lon is None or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    sog = aisstream_safe_float(aisstream_first_present(report, "Sog", "SOG", "SpeedOverGround"))
    cog = aisstream_safe_float(aisstream_first_present(report, "Cog", "COG", "CourseOverGround"))
    heading = aisstream_safe_int(aisstream_first_present(report, "TrueHeading", "Heading"))
    nav_status = report.get("NavigationalStatus")
    observed = first_text(meta, "time_utc", "Time_UTC", "Timestamp", "timestamp")
    ship_name = safe_short_text(first_text(report, "Name", "ShipName") or first_text(meta, "ShipName", "ship_name", "shipName", "Name"), 80)
    callsign = safe_short_text(first_text(meta, "CallSign", "Callsign", "call_sign", "callsign"), 32)
    imo = safe_short_text(first_text(meta, "IMO", "Imo", "imo"), 32)
    ship_type_code = aisstream_pick_ship_type_code(
        aisstream_first_present(report, "Type", "ShipType", "VesselType"),
        aisstream_first_present(meta, "ShipType", "ship_type", "VesselType", "vessel_type", "Type", "AISShipType")
    )
    return {
        "mmsi": re.sub(r"\D", "", str(mmsi)) or str(mmsi).strip(),
        "ship_name": ship_name,
        "callsign": callsign,
        "imo": imo,
        "lat": lat,
        "lon": lon,
        "sog": sog,
        "cog": cog,
        "heading": heading,
        "nav_status": nav_status,
        "observed": observed,
        "ais_type_code": ship_type_code,
        "raw_message_type": str(message.get("MessageType") or "PositionReport"),
    }


def fetch_aisstream_vessels(api_key: str, bbox: List[List[List[float]]], collection_window_seconds: int, max_messages: int = 5000) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    vessels: Dict[str, Dict[str, Any]] = {}
    static_by_mmsi: Dict[str, Dict[str, Any]] = {}
    stats: Dict[str, Any] = {
        "messages_received": 0,
        "position_reports": 0,
        "static_data_messages": 0,
        "static_data_cached": 0,
        "non_position_messages": 0,
        "parse_errors": 0,
        "closed_by_server": False,
    }
    sock = aisstream_connect_and_subscribe(api_key, bbox, timeout=15.0)
    deadline = time.time() + max(5, int(collection_window_seconds))
    try:
        while time.time() < deadline and int(stats["messages_received"]) < max_messages:
            sock.settimeout(max(0.5, min(5.0, deadline - time.time())))
            try:
                opcode, payload = aisstream_ws_recv_frame(sock)
            except socket.timeout:
                continue
            if opcode == 0x8:
                stats["closed_by_server"] = True
                break
            if opcode == 0x9:  # ping -> pong
                try:
                    # Minimal pong frame with masked payload.
                    mask_key = os.urandom(4)
                    data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
                    sock.sendall(bytes([0x8A, 0x80 | len(payload)]) + mask_key + data)
                except Exception:
                    pass
                continue
            if opcode not in (0x1, 0x2):
                continue
            stats["messages_received"] += 1
            try:
                decoded = json.loads(payload.decode("utf-8", errors="replace"))
            except Exception:
                stats["parse_errors"] += 1
                continue
            decoded_msg = decoded if isinstance(decoded, dict) else {}

            static = aisstream_extract_static_data(decoded_msg)
            if static:
                stats["static_data_messages"] += 1
                mmsi = str(static.get("mmsi") or "")
                if mmsi:
                    current = static_by_mmsi.get(mmsi, {})
                    current.update({k: v for k, v in static.items() if v not in (None, "")})
                    static_by_mmsi[mmsi] = current
                    stats["static_data_cached"] = len(static_by_mmsi)
                    if mmsi in vessels:
                        vessels[mmsi] = aisstream_merge_vessel_static(vessels[mmsi], current)

            vessel = aisstream_extract_vessel(decoded_msg)
            if not vessel:
                if not static:
                    stats["non_position_messages"] += 1
                continue
            stats["position_reports"] += 1
            mmsi = str(vessel["mmsi"])
            if mmsi in static_by_mmsi:
                vessel = aisstream_merge_vessel_static(vessel, static_by_mmsi[mmsi])
            vessels[mmsi] = vessel
    finally:
        try:
            sock.close()
        except Exception:
            pass
    return vessels, stats


def ais_vessel_uid(vessel: Dict[str, Any]) -> str:
    mmsi = str(vessel.get("mmsi") or "").strip()
    if mmsi:
        return f"TAKGATE-AIS-{mmsi}"
    return stable_uid("AIS", f"{vessel.get('lat')},{vessel.get('lon')},{vessel.get('ship_name')}")


def ais_vessel_watchlist_values(vessel: Dict[str, Any]) -> set[str]:
    """Return normalized AIS watchlist match values for one vessel."""
    values: set[str] = set()
    for key in ("mmsi", "ship_name", "callsign", "imo"):
        raw = vessel.get(key)
        norm = normalize_ais_watchlist_entry(raw)
        if norm:
            values.add(norm)
    return values


def ais_vessel_watchlisted(vessel: Dict[str, Any], watchlist: set[str]) -> bool:
    if not watchlist:
        return False
    return bool(ais_vessel_watchlist_values(vessel) & watchlist)


def ais_vessel_classification_text(vessel: Dict[str, Any]) -> str:
    """Return normalized text used for AIS vessel-role name hints."""
    parts = []
    for key in ("ship_name", "destination", "callsign"):
        val = str(vessel.get(key) or "").strip()
        if val:
            parts.append(val)
    return " ".join(parts).upper()


def ais_vessel_role_from_code(code: Optional[int]) -> Optional[Tuple[str, str]]:
    """Map AIS numeric ship/cargo type to a neutral MIL-STD CoT type and label."""
    if code is None or code == 0:
        return None
    if code == 30:
        return ("a-n-S-X-F", "Fishing")
    if code in (31, 32):
        return ("a-n-S-X-M-T-O", "Towing Vessel")
    if code == 33:
        return ("a-n-S-X-F-D-R", "Dredge")
    if code in (36, 37):
        return ("a-n-S-X-R", "Leisure Craft")
    if code == 52:
        return ("a-n-S-X-M-T-U", "Tug")
    if code == 55:
        return ("a-n-S-X-L", "Law Enforcement Vessel")
    if 60 <= code <= 69:
        return ("a-n-S-X-M-P", "Passenger")
    if 70 <= code <= 79:
        return ("a-n-S-X-M-C", "Cargo")
    if 80 <= code <= 89:
        return ("a-n-S-X-M-O", "Oil Tanker")
    return None


def ais_vessel_symbol_for(vessel: Dict[str, Any]) -> Tuple[str, str]:
    """Choose the best neutral sea-surface MIL-STD symbol for an AIS vessel."""
    text = ais_vessel_classification_text(vessel)
    # Name/destination hints fill gaps that AIS numeric ship type does not cleanly expose.
    name_hints: List[Tuple[Tuple[str, ...], Tuple[str, str]]] = [
        (("FERRY",), ("a-n-S-X-M-F", "Ferry")),
        (("TRAWLER",), ("a-n-S-X-F-T-R", "Trawler")),
        (("DRIFTER",), ("a-n-S-X-F-D-F", "Drifter")),
        (("DREDGE", "DREDGER", "DREDGING"), ("a-n-S-X-F-D-R", "Dredge")),
        (("HOVERCRAFT",), ("a-n-S-X-H", "Hovercraft")),
        (("POLICE", "SHERIFF", "LAW ENFORCEMENT", "USCG", "COAST GUARD"), ("a-n-S-X-L", "Law Enforcement Vessel")),
        (("TUG", "TUGBOAT"), ("a-n-S-X-M-T-U", "Tug")),
        (("TOWING", "TOWBOAT", " TOW "), ("a-n-S-X-M-T-O", "Towing Vessel")),
        (("OIL TANKER", "TANKER", "PETROLEUM"), ("a-n-S-X-M-O", "Oil Tanker")),
        (("CARGO", "CONTAINER", "FREIGHTER"), ("a-n-S-X-M-C", "Cargo")),
        (("PASSENGER", "CRUISE"), ("a-n-S-X-M-P", "Passenger")),
        (("YACHT", "PLEASURE", "SAILING", "SAILBOAT"), ("a-n-S-X-R", "Leisure Craft")),
    ]
    padded = f" {text} "
    for needles, role in name_hints:
        if any(needle in padded for needle in needles):
            return role
    role = ais_vessel_role_from_code(aisstream_safe_int(vessel.get("ais_type_code")))
    if role:
        return role
    return (AIS_VESSEL_COT_TYPE_DEFAULT, "Merchant")


def ais_vessel_filter_key(vessel: Dict[str, Any]) -> str:
    _cot_type, vessel_class = ais_vessel_symbol_for(vessel)
    key = str(vessel_class or "merchant").strip().lower()
    key = key.replace(" ", "_").replace("-", "_")
    mapping = {
        "merchant": "merchant",
        "cargo": "cargo",
        "oil_tanker": "oil",
        "passenger": "passenger",
        "ferry": "ferry",
        "fishing": "fishing",
        "trawler": "trawler",
        "drifter": "drifter",
        "dredge": "dredge",
        "tug": "tug",
        "towing_vessel": "towing",
        "law_enforcement_vessel": "law",
        "leisure_craft": "leisure",
        "hovercraft": "hovercraft",
    }
    return mapping.get(key, "merchant")


def ais_vessel_matches_filter(vessel: Dict[str, Any], ais_filter: str) -> bool:
    selected = normalize_ais_filter_values(ais_filter)
    if selected == ["all"]:
        return True
    if not selected:
        return False
    return ais_vessel_filter_key(vessel) in set(selected)


def write_ais_live_state(items: List[Dict[str, Any]], active_filter: str) -> None:
    try:
        atomic_write_json(AIS_LIVE_STATE, {
            "updated": now_iso(),
            "active_filter": ais_filter_storage_value(active_filter),
            "active_filter_label": ais_filter_label_text(active_filter),
            "vessels": items[-1000:],
        })
    except Exception as exc:
        log(f"AIS live state write failed: {exc}")


def ais_vessel_remarks(vessel: Dict[str, Any], distance_miles: Optional[float], watchlisted: bool = False) -> str:
    lines = ["AIS Vessel"]
    name = str(vessel.get("ship_name") or "").strip()
    if name:
        lines.append(f"Name: {name}")
    lines.append(f"MMSI: {vessel.get('mmsi')}")
    if vessel.get("callsign"):
        lines.append(f"Callsign: {vessel.get('callsign')}")
    if vessel.get("imo"):
        lines.append(f"IMO: {vessel.get('imo')}")
    cot_type, vessel_class = ais_vessel_symbol_for(vessel)
    ais_type_code = aisstream_safe_int(vessel.get("ais_type_code"))
    if ais_type_code is not None:
        lines.append(f"Vessel Type: {vessel_class} (AIS {ais_type_code})")
    else:
        lines.append(f"Vessel Type: {vessel_class}")
    if vessel.get("destination"):
        lines.append(f"Destination: {vessel.get('destination')}")
    if vessel.get("draught") is not None:
        lines.append(f"Draught: {float(vessel.get('draught')):.1f} m")
    if watchlisted:
        lines.append("Watchlist: Yes")
    if vessel.get("sog") is not None:
        lines.append(f"Speed: {float(vessel.get('sog')):.1f} kn")
    if vessel.get("cog") is not None:
        lines.append(f"Course: {float(vessel.get('cog')):.0f}°")
    if vessel.get("heading") not in (None, "", 511):
        lines.append(f"Heading: {vessel.get('heading')}°")
    if vessel.get("nav_status") not in (None, ""):
        lines.append(f"Navigation Status: {vessel.get('nav_status')}")
    if vessel.get("observed"):
        lines.append(f"Observed: {vessel.get('observed')}")
    if distance_miles is not None:
        lines.append(f"Distance: {distance_miles:.1f} mi")
    provider = str(vessel.get("_position_provider") or "aisstream")
    label = "Open Waters AIScast" if provider == "openwaters" else "AISstream.io"
    lines.append(f"Source: {label}")
    seen = vessel.get("_provider_seen") or {}
    if isinstance(seen, dict) and len(seen) > 1:
        lines.append("AIS Providers: " + ", ".join(sorted(seen.keys())))
    return "\n".join([line for line in lines if line])


def ais_vessel_to_cot(vessel: Dict[str, Any], stale_seconds: int, distance_miles: Optional[float], watchlisted: bool = False) -> Optional[str]:
    lat = aisstream_safe_float(vessel.get("lat"))
    lon = aisstream_safe_float(vessel.get("lon"))
    if lat is None or lon is None:
        return None
    uid = ais_vessel_uid(vessel)
    t, stale = cot_stale_time(max(60, stale_seconds))
    name = safe_short_text(vessel.get("ship_name") or "", 48)
    mmsi = safe_short_text(vessel.get("mmsi") or "AIS Vessel", 32)
    callsign = safe_short_text(name or f"AIS {mmsi}", 64)
    cot_type, vessel_class = ais_vessel_symbol_for(vessel)
    remarks = ais_vessel_remarks(vessel, distance_miles, watchlisted)
    course_attr = "" if vessel.get("cog") is None else f'{float(vessel.get("cog")):.0f}'
    speed_attr = "" if vessel.get("sog") is None else f'{float(vessel.get("sog")):.1f}'
    watch_attr = "true" if watchlisted else "false"
    ais_type_code_attr = "" if vessel.get("ais_type_code") is None else str(vessel.get("ais_type_code"))
    vessel_class_attr = safe_short_text(vessel_class, 48)
    icon_variant = "law" if ais_vessel_filter_key(vessel) == "law" else "civil"
    icon_asset = "ais-law.png" if icon_variant == "law" else "ais-civil.png"
    icon_width = "27" if icon_variant == "law" else "20"
    icon_height = "27" if icon_variant == "law" else "22"
    cot = (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="{xml_attr(cot_type)}" how="m-g" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'<contact callsign="{xml_attr(callsign)}"/>'
        f'<remarks>{xml_text(remarks)}</remarks>'
        f'<status readiness="true"/>'
        f'<track course="" speed="{xml_attr(speed_attr)}"/>'
        f'<archive value="false"/>'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="ais_vessels" adapter="aisstream-websocket-collection" symbol="{xml_attr(vessel_class_attr)}" cot_type="{xml_attr(cot_type)}" ais_type_code="{xml_attr(ais_type_code_attr)}" mmsi="{xml_attr(mmsi)}" speed_kn="{xml_attr(speed_attr)}" course_deg="{xml_attr(course_attr)}" watchlisted="{xml_attr(watch_attr)}" icon_variant="{xml_attr(icon_variant)}" icon_asset="{xml_attr(icon_asset)}" icon_width="{xml_attr(icon_width)}" icon_height="{xml_attr(icon_height)}" icon_rotate="false"/>'
        f'</detail></event>'
    )
    return cot


def process_ais_vessels(cfg: Dict[str, str], preloaded_vessels: Optional[Dict[str, Dict[str, Any]]] = None, provider_stats: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    prefix = "EXTSRC_AIS_VESSELS"
    center_lat, center_lon, center_source = resolve_adsb_center(source_id="ais")
    requested_range = float_value(cfg.get(f"{prefix}_RANGE_MILES", "100"), 100.0, 0.0)
    range_miles = min(requested_range, AIS_RANGE_CAP_MILES) if requested_range > 0 else 0.0
    update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "5", "0"))
    stale_minutes = float_value(cfg.get(f"{prefix}_STALE_MINUTES", "10"), 10.0, 0.0)
    stale_hours = float_value(cfg.get(f"{prefix}_STALE_HOURS", "0"), 0.0, 0.0)
    stale_seconds = int((stale_hours * 60.0 + stale_minutes) * 60.0) or 600
    collection_window = min(int_value(cfg.get(f"{prefix}_COLLECTION_WINDOW_SECONDS", "45"), 45, 5), 300)
    min_speed_kn = float_value(cfg.get(f"{prefix}_MIN_SPEED_KN", "0"), 0.0, 0.0)
    max_features = int_value(cfg.get(f"{prefix}_MAX_FEATURES", "1000"), 1000, 1)
    api_key = str(cfg.get(f"{prefix}_API_KEY", "")).strip()
    watchlist_entries = read_ais_watchlist()
    watchlist = set(watchlist_entries)
    ais_filter = ais_filter_storage_value(cfg.get(f"{prefix}_FILTER", "all"))
    prior_connection = ais_connection_state()
    cache_status = ais_cache_status(stale_seconds)
    result: Dict[str, Any] = {
        "id": "ais_vessels", "name": "AIS Vessels", "adapter_live": True,
        "api_url": AISSTREAM_WS_URL, "openwaters_url": OPENWATERS_WS_URL, "connection_mode": str(cfg.get(f"{prefix}_CONNECTION_MODE", "timed")),
        "providers": provider_stats or {}, "state": "fetching", "message": "Fetching AIS vessels.",
        "last_fetch": now_iso(), "last_attempt": now_iso(), "last_error": "",
        "last_success": str(prior_connection.get("last_successful_connection") or ""),
        "last_successful_connection": str(prior_connection.get("last_successful_connection") or ""),
        "next_retry_at": str(prior_connection.get("next_retry_at") or ""),
        "retry_backoff_attempt": int(prior_connection.get("consecutive_failures") or 0),
        "retry_delay_seconds": 0,
        "next_update_seconds": max(60, update_seconds or 300),
        "center_source_used": center_source, "center_lat": center_lat, "center_lon": center_lon,
        "range_miles_requested": requested_range, "range_miles_used": range_miles,
        "range_cap_miles": int(AIS_RANGE_CAP_MILES), "range_capped": bool(requested_range > AIS_RANGE_CAP_MILES),
        "collection_window_seconds_used": collection_window, "minimum_speed_kn_used": min_speed_kn,
        "api_key_configured": bool(api_key), "watchlist_count": len(watchlist_entries),
        "active_filter": ais_filter, "active_filter_values": normalize_ais_filter_values(ais_filter),
        "active_filter_label": ais_filter_label_text(ais_filter),
        "watchlist_matches": 0, "watchlist_published": 0, "vessels_received": 0,
        "vessels_after_speed": 0, "vessels_in_range": 0, "vessels_after_filter": 0,
        "skipped_filter": 0, "features_published": 0, "vessels_published": 0,
        "skipped_missing_api_key": 0, "skipped_bad_coordinates": 0,
        "skipped_below_speed": 0, "skipped_outside_range": 0, "send_errors": 0,
        "cached_vessels_count": int(cache_status.get("count") or 0),
        "cached_vessels_retained": bool(cache_status.get("retained")),
        "cached_vessels_retained_until": str(cache_status.get("retained_until") or ""),
    }
    if not api_key and preloaded_vessels is None:
        result.update({"state": "missing-api-key", "message": "AISstream API key is not configured; vessels were not fetched.", "skipped_missing_api_key": 1})
        return result
    if center_lat is None or center_lon is None or range_miles <= 0:
        result.update({"state": "no-center", "message": "No EUD priority-chain or fallback center is available yet; AIS vessels were not fetched."})
        return result
    bbox = aisstream_bbox_for_range(center_lat, center_lon, range_miles)
    result["aisstream_bounding_boxes"] = bbox
    if preloaded_vessels is not None:
        vessels = preloaded_vessels
        result["providers"] = provider_stats or {}
        connected = [name for name, entry in (provider_stats or {}).items() if entry.get("connected")]
        if not connected and not vessels:
            result["diagnostic_message"] = "No AIS providers connected; awaiting valid vessel positions"
        result["cached_vessels_count"] = len(vessels)
        result["cached_vessels_retained"] = bool(vessels)
        result["active_providers"] = connected
        result["last_successful_connection"] = max((str(item.get("last_connected") or "") for item in (provider_stats or {}).values()), default="")
    else:
        try:
            vessels, stats = fetch_aisstream_vessels(api_key, bbox, collection_window, max_messages=max(1000, max_features * 50))
        except Exception as exc:
            failure = ais_record_connection_failure(exc, stale_seconds)
            result.update({
                "state": "error",
                "message": str(failure.get("diagnostic_message") or "AISStream connection failed"),
                "diagnostic_message": str(failure.get("diagnostic_message") or ""),
                "last_error": str(failure.get("last_error") or str(exc)),
                "last_error_class": str(failure.get("last_error_class") or "connection-error"),
                "last_attempt": str(failure.get("last_attempt") or result["last_attempt"]),
                "last_success": str(failure.get("last_successful_connection") or ""),
                "last_successful_connection": str(failure.get("last_successful_connection") or ""),
                "next_retry_at": str(failure.get("next_retry_at") or ""),
                "retry_delay_seconds": int(failure.get("retry_delay_seconds") or AIS_RETRY_BASE_SECONDS),
                "next_update_seconds": int(failure.get("retry_delay_seconds") or AIS_RETRY_BASE_SECONDS),
                "retry_backoff_attempt": int(failure.get("consecutive_failures") or 1),
                "cached_vessels_count": int(failure.get("cached_count") or 0),
                "cached_vessels_retained": bool(failure.get("cached_retained")),
                "cached_vessels_retained_until": str(failure.get("cached_retained_until") or ""),
            })
            return result

        connection = ais_record_connection_success(vessels, stale_seconds)
        result.update(stats)
        result.update({
            "last_attempt": str(connection.get("last_attempt") or result["last_attempt"]),
            "last_successful_connection": str(connection.get("last_successful_connection") or ""),
            "retry_backoff_attempt": 0, "next_retry_at": "", "diagnostic_message": "AISStream connected successfully",
            "cached_vessels_count": len(vessels), "cached_vessels_retained": bool(vessels),
            "cached_vessels_retained_until": str(ais_cache_status(stale_seconds).get("retained_until") or ""),
        })
    result["vessels_received"] = len(vessels)
    candidates: List[Tuple[int, float, Dict[str, Any]]] = []
    for vessel in vessels.values():
        lat = aisstream_safe_float(vessel.get("lat")); lon = aisstream_safe_float(vessel.get("lon"))
        if lat is None or lon is None:
            result["skipped_bad_coordinates"] += 1; continue
        sog = vessel.get("sog")
        if sog is not None and float(sog) < min_speed_kn:
            result["skipped_below_speed"] += 1; continue
        result["vessels_after_speed"] += 1
        dist = haversine_miles(center_lat, center_lon, lat, lon)
        if dist > range_miles:
            result["skipped_outside_range"] += 1; continue
        result["vessels_in_range"] += 1
        if not ais_vessel_matches_filter(vessel, ais_filter):
            result["skipped_filter"] += 1; continue
        result["vessels_after_filter"] += 1
        watchlisted = ais_vessel_watchlisted(vessel, watchlist)
        if watchlisted: result["watchlist_matches"] += 1
        candidates.append((0 if watchlisted else 1, dist, vessel))
    candidates.sort(key=lambda item: (item[0], item[1]))
    published = 0; send_errors: List[str] = []; live_state_items: List[Dict[str, Any]] = []
    current_records: List[Dict[str, Any]] = []; seen_uids: set[str] = set(); result["duplicates_suppressed"] = 0
    for watch_rank, dist, vessel in candidates[:max_features]:
        watchlisted = watch_rank == 0
        cot = ais_vessel_to_cot(vessel, stale_seconds, dist, watchlisted)
        if not cot: result["skipped_bad_coordinates"] += 1; continue
        uid = ais_vessel_uid(vessel)
        if uid in seen_uids: result["duplicates_suppressed"] += 1; continue
        seen_uids.add(uid)
        ok, msg = send_external_cot(cot, cfg)
        if ok:
            published += 1; register_external_uid(current_records, vessel.get("mmsi") or uid, uid)
            cot_type, vessel_class = ais_vessel_symbol_for(vessel)
            live_state_items.append({"uid": uid, "type": cot_type, "class": ais_vessel_filter_key(vessel), "class_label": vessel_class,
                                     "callsign": safe_short_text(vessel.get("ship_name") or f"AIS {vessel.get('mmsi')}", 64),
                                     "lat": aisstream_safe_float(vessel.get("lat")), "lon": aisstream_safe_float(vessel.get("lon"))})
            if watchlisted: result["watchlist_published"] += 1
        else:
            send_errors.append(msg); log(f"AIS Vessels send error: {msg}")
    write_ais_live_state(live_state_items, ais_filter)
    update_external_uid_registry("ais_vessels", current_records, cfg, result)
    result["features_published"] = published; result["vessels_published"] = published; result["send_errors"] = len(send_errors)
    if provider_stats and not any(v.get("connected") for v in provider_stats.values()):
        result["diagnostic_message"] = "AIS providers reconnecting; only unexpired cached positions are published"
    if send_errors:
        result["last_error"] = "; ".join(send_errors[:3]); result["state"] = "error" if published == 0 and candidates else "degraded"
        result["message"] = f"AIS Vessels fetched {len(vessels)} vessel(s); {published} point(s) published, {len(send_errors)} send errors."
    elif published > 0:
        result["state"] = "publishing"; result["message"] = f"AIS Vessels fetched {len(vessels)} vessel(s); {published} matching vessel point(s) published."; result["last_success"] = now_iso()
    else:
        result["state"] = "ok-no-vessels"; result["message"] = f"AIS Vessels fetched {len(vessels)} vessel(s); no vessels matched speed/range/filter settings."; result["last_success"] = now_iso()
    return result

def normalize_firms_sensor(value: Any) -> str:
    text = str(value or "").strip().upper()
    if text in NASA_FIRMS_ALLOWED_SENSORS:
        return text
    # Preserve backward compatibility with older v32-v41 configs that used a
    # generic VIIRS value before the dropdown was simplified.
    if text in ("VIIRS", "VIIRS_NRT", "VIIRS_SNPP", "SNPP"):
        return "VIIRS_SNPP_NRT"
    if text in ("NOAA20", "VIIRS_NOAA20"):
        return "VIIRS_NOAA20_NRT"
    if text in ("NOAA21", "VIIRS_NOAA21"):
        return "VIIRS_NOAA21_NRT"
    if text in ("MODIS",):
        return "MODIS_NRT"
    return NASA_FIRMS_DEFAULT_SENSOR


def normalize_firms_confidence_filter(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in ("l", "lo", "low", "all", "any"):
        return "low"
    if text in ("n", "nom", "nominal", "medium", "med"):
        return "nominal"
    if text in ("h", "hi", "high"):
        return "high"
    return "nominal"


def firms_detection_confidence_class(sensor: str, raw_value: Any) -> str:
    text = str(raw_value or "").strip().lower()
    if sensor.startswith("VIIRS"):
        if text in ("h", "hi", "high", "2"):
            return "high"
        if text in ("n", "nom", "nominal", "1"):
            return "nominal"
        if text in ("l", "lo", "low", "0"):
            return "low"
        return "nominal"
    try:
        pct = float(text)
    except Exception:
        return "nominal"
    if pct >= 80.0:
        return "high"
    if pct >= 30.0:
        return "nominal"
    return "low"


def firms_confidence_passes(conf_class: str, minimum: str) -> bool:
    return NASA_FIRMS_CONFIDENCE_ORDER.get(conf_class, 1) >= NASA_FIRMS_CONFIDENCE_ORDER.get(minimum, 1)


def firms_day_range_from_lookback(hours: float) -> int:
    if hours <= 0:
        return 1
    return max(1, min(5, int(math.ceil(hours / 24.0))))


def parse_firms_acquired_utc(row: Dict[str, Any]) -> Optional[dt.datetime]:
    date_text = str(row.get("acq_date") or row.get("ACQ_DATE") or "").strip()
    time_text = str(row.get("acq_time") or row.get("ACQ_TIME") or "").strip()
    if not date_text or not time_text:
        return None
    try:
        # FIRMS acq_time is UTC HHMM, often emitted without leading zeroes.
        time_text = re.sub(r"\D", "", time_text).zfill(4)[-4:]
        parsed = dt.datetime.strptime(f"{date_text} {time_text}", "%Y-%m-%d %H%M")
        return parsed.replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


def firms_row_float(row: Dict[str, Any], key: str) -> Optional[float]:
    for k, v in row.items():
        if str(k).lower() == key.lower():
            return parse_float(str(v).strip())
    return None


def firms_row_text(row: Dict[str, Any], key: str) -> str:
    for k, v in row.items():
        if str(k).lower() == key.lower():
            return str(v or "").strip()
    return ""


def fetch_nasa_firms_csv(map_key: str, sensor: str, bbox: str, day_range: int) -> Tuple[List[Dict[str, str]], str, str]:
    url = "/".join([
        NASA_FIRMS_AREA_CSV_URL.rstrip("/"),
        urllib.parse.quote(str(map_key).strip(), safe=""),
        urllib.parse.quote(sensor, safe=""),
        urllib.parse.quote(bbox, safe=",.-"),
        str(int(day_range)),
    ])
    text = http_get_text(url, timeout=60.0, accept="text/csv, text/plain;q=0.9, */*;q=0.8")
    stripped = text.strip()
    if not stripped:
        return [], url, "empty-response"
    first_line = stripped.splitlines()[0].strip().lower()
    if "," not in first_line or "latitude" not in first_line:
        # FIRMS returns plain text messages for errors such as invalid MAP_KEY.
        return [], url, safe_short_text(stripped, 500)
    reader = csv.DictReader(io.StringIO(stripped))
    rows = [dict(r) for r in reader if isinstance(r, dict)]
    return rows, url, "ok"


def nasa_firms_uid(sensor: str, row: Dict[str, Any], acquired: Optional[dt.datetime]) -> str:
    lat = firms_row_text(row, "latitude")
    lon = firms_row_text(row, "longitude")
    satellite = firms_row_text(row, "satellite")
    acq = acquired.isoformat(timespec="minutes") if acquired else f"{firms_row_text(row, 'acq_date')} {firms_row_text(row, 'acq_time')}"
    return stable_uid("NASA-FIRMS", f"{sensor}:{satellite}:{lat}:{lon}:{acq}")


def nasa_firms_remarks(sensor: str, row: Dict[str, Any], conf_class: str, acquired: Optional[dt.datetime], distance_miles: Optional[float]) -> str:
    frp = firms_row_float(row, "frp")
    daynight = firms_row_text(row, "daynight")
    satellite = firms_row_text(row, "satellite")
    confidence_raw = firms_row_text(row, "confidence")
    lines = [
        "NASA FIRMS Heat Detection",
        f"Sensor: {sensor}",
        f"Satellite: {satellite}" if satellite else "",
        f"Confidence: {conf_class.title()} ({confidence_raw})" if confidence_raw else f"Confidence: {conf_class.title()}",
    ]
    if frp is not None:
        lines.append(f"FRP: {frp:g} MW, heat estimate")
    if acquired:
        lines.append(f"Acquired: {acquired.isoformat(timespec='minutes').replace('+00:00', 'Z')}")
    if daynight:
        lines.append(f"Day/Night: {daynight}")
    if distance_miles is not None:
        lines.append(f"Distance: {distance_miles:.1f} mi")
    lines.append("Source: NASA FIRMS")
    return "\n".join([line for line in lines if line])


def nasa_firms_detection_to_cot(sensor: str, row: Dict[str, Any], conf_class: str, acquired: Optional[dt.datetime], stale_seconds: int, distance_miles: Optional[float]) -> Optional[str]:
    lat = firms_row_float(row, "latitude")
    lon = firms_row_float(row, "longitude")
    if lat is None or lon is None:
        return None
    uid = nasa_firms_uid(sensor, row, acquired)
    color = NASA_FIRMS_COLORS.get(conf_class, NASA_FIRMS_COLORS["nominal"])
    t, stale = cot_stale_time(max(300, stale_seconds))
    callsign = safe_short_text(f"FIRMS: {color['label']} Confidence Heat Detected", 64)
    remarks = nasa_firms_remarks(sensor, row, conf_class, acquired, distance_miles)
    frp = firms_row_float(row, "frp")
    cot = (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="{xml_attr(color["type"])}" how="m-g" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'<contact callsign="{xml_attr(callsign)}"/>'
        f'<remarks>{xml_text(remarks)}</remarks>'
        f'<status readiness="true"/>'
        f'<color argb="{xml_attr(color["argb"])}" value="{xml_attr(color.get("hex", "#9C27B0"))}"/>'
        f'<usericon iconsetpath="COT_MAPPING_SPOTMAP/b-m-p-s-m/{xml_attr(color["argb"])}"/>'
        f'<archive value="false"/>'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="nasa_firms" adapter="firms-area-csv-active-fire" sensor="{xml_attr(sensor)}" '
        f'confidence="{xml_attr(conf_class)}" raw_confidence="{xml_attr(firms_row_text(row, "confidence"))}" '
        f'frp_mw="{xml_attr("" if frp is None else f"{frp:g}")}" acquired="{xml_attr(acquired.isoformat(timespec="minutes") if acquired else "")}"/>'
        f'</detail></event>'
    )
    return cot


def process_nasa_firms(cfg: Dict[str, str]) -> Dict[str, Any]:
    prefix = "EXTSRC_NASA_FIRMS"
    center_lat, center_lon, center_source = resolve_adsb_center(source_id="firms")
    requested_range = float_value(cfg.get(f"{prefix}_RANGE_MILES", "100"), 100.0, 0.0)
    range_miles = min(requested_range, NASA_FIRMS_RANGE_CAP_MILES) if requested_range > 0 else 0.0
    update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "15", "0"))
    stale_seconds = duration_seconds(cfg, prefix, "STALE", ("1", "0", "0")) or 86400
    max_features = int_value(cfg.get(f"{prefix}_MAX_FEATURES", "500"), 500, 1)
    lookback_hours = float_value(cfg.get(f"{prefix}_LOOKBACK_HOURS", "24"), 24.0, 1.0)
    sensor = normalize_firms_sensor(cfg.get(f"{prefix}_SENSOR", NASA_FIRMS_DEFAULT_SENSOR))
    min_conf = normalize_firms_confidence_filter(cfg.get(f"{prefix}_CONFIDENCE", "nominal"))
    map_key = str(cfg.get(f"{prefix}_MAP_KEY", "")).strip()
    day_range = firms_day_range_from_lookback(lookback_hours)
    result: Dict[str, Any] = {
        "adapter_live": True,
        "api_url": NASA_FIRMS_AREA_CSV_URL,
        "state": "fetching",
        "message": "Fetching NASA FIRMS heat detections.",
        "last_fetch": now_iso(),
        "next_update_seconds": max(60, update_seconds or 900),
        "center_source_used": center_source,
        "range_miles_requested": requested_range,
        "range_miles_used": range_miles,
        "range_cap_miles": int(NASA_FIRMS_RANGE_CAP_MILES),
        "range_capped": bool(requested_range > NASA_FIRMS_RANGE_CAP_MILES),
        "transaction_limit_note": NASA_FIRMS_TRANSACTION_LIMIT_NOTE,
        "lookback_hours_used": lookback_hours,
        "firms_day_range_used": day_range,
        "sensor_used": sensor,
        "sensor_options": list(NASA_FIRMS_ALLOWED_SENSORS),
        "minimum_confidence_used": min_conf,
        "confidence_options": ["low", "nominal", "high"],
        "map_key_configured": bool(map_key),
        "features_received": 0,
        "features_after_lookback": 0,
        "features_after_confidence": 0,
        "features_in_range": 0,
        "features_published": 0,
        "skipped_missing_map_key": 0,
        "skipped_outside_lookback": 0,
        "skipped_below_confidence": 0,
        "skipped_outside_range": 0,
        "skipped_bad_coordinates": 0,
        "send_errors": 0,
        "last_success": "",
        "last_error": "",
        "frp_units": "MW",
    }
    if not map_key:
        result["state"] = "missing-map-key"
        result["message"] = "NASA FIRMS MAP_KEY is not configured; heat detections were not fetched."
        result["skipped_missing_map_key"] = 1
        return result
    if center_lat is None or center_lon is None or range_miles <= 0:
        result.update({
            "state": "no-center",
            "message": "No EUD priority-chain or fallback center is available yet; NASA FIRMS detections were not fetched.",
        })
        return result
    result["center_lat"] = center_lat
    result["center_lon"] = center_lon
    bbox = polygon_bbox_for_range(center_lat, center_lon, range_miles)
    result["firms_query_bbox"] = bbox
    rows, query_url, fetch_state = fetch_nasa_firms_csv(map_key, sensor, bbox, day_range)
    result["firms_query_url"] = query_url.replace(map_key, "<MAP_KEY>")
    if fetch_state != "ok":
        result["state"] = "error"
        result["last_error"] = fetch_state
        result["message"] = f"NASA FIRMS fetch failed: {fetch_state}"
        return result
    result["features_received"] = len(rows)
    now_utc = dt.datetime.now(dt.timezone.utc)
    cutoff = now_utc - dt.timedelta(hours=lookback_hours)
    candidates: List[Tuple[float, float, int, Dict[str, str], str, Optional[dt.datetime]]] = []
    for row in rows:
        lat = firms_row_float(row, "latitude")
        lon = firms_row_float(row, "longitude")
        if lat is None or lon is None:
            result["skipped_bad_coordinates"] += 1
            continue
        acquired = parse_firms_acquired_utc(row)
        if acquired and acquired < cutoff:
            result["skipped_outside_lookback"] += 1
            continue
        result["features_after_lookback"] += 1
        conf_class = firms_detection_confidence_class(sensor, firms_row_text(row, "confidence"))
        if not firms_confidence_passes(conf_class, min_conf):
            result["skipped_below_confidence"] += 1
            continue
        result["features_after_confidence"] += 1
        dist = haversine_miles(center_lat, center_lon, lat, lon)
        if dist > range_miles:
            result["skipped_outside_range"] += 1
            continue
        result["features_in_range"] += 1
        acquired_ts = acquired.timestamp() if acquired else 0.0
        conf_rank = NASA_FIRMS_CONFIDENCE_ORDER.get(conf_class, 1)
        candidates.append((dist, -acquired_ts, -conf_rank, row, conf_class, acquired))
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    published = 0
    send_errors: List[str] = []
    live_state_items: List[Dict[str, Any]] = []
    current_records: List[Dict[str, Any]] = []
    seen_uids: set[str] = set()
    result["duplicates_suppressed"] = 0
    for dist, _neg_ts, _neg_conf, row, conf_class, acquired in candidates[:max_features]:
        cot = nasa_firms_detection_to_cot(sensor, row, conf_class, acquired, stale_seconds, dist)
        if not cot:
            result["skipped_bad_coordinates"] += 1
            continue
        uid = nasa_firms_uid(sensor, row, acquired)
        if uid in seen_uids:
            result["duplicates_suppressed"] += 1
            continue
        seen_uids.add(uid)
        ok, msg = send_external_cot(cot, cfg)
        if ok:
            published += 1
            register_external_uid(current_records, uid, uid)
        else:
            send_errors.append(msg)
            log(f"NASA FIRMS send error: {msg}")
    update_external_uid_registry("nasa_firms", current_records, cfg, result)
    result["features_published"] = published
    result["send_errors"] = len(send_errors)
    if send_errors:
        result["last_error"] = "; ".join(send_errors[:3])
        result["state"] = "error" if published == 0 and candidates else "degraded"
        result["message"] = f"NASA FIRMS fetched {len(rows)} detections; {published} point(s) published, {len(send_errors)} send errors."
    elif published > 0:
        result["state"] = "publishing"
        result["message"] = f"NASA FIRMS fetched {len(rows)} detections; {published} matching heat detection point(s) published."
        result["last_success"] = now_iso()
    else:
        result["state"] = "ok-no-detections"
        result["message"] = f"NASA FIRMS fetched {len(rows)} detections; no detections matched lookback/confidence/range settings."
        result["last_success"] = now_iso()
    return result


def nhc_safe_key(value: Any, fallback: str = "UNKNOWN") -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value or "").strip()).strip("-")
    return (text or fallback)[:80]


def nhc_storm_id(storm: Dict[str, Any]) -> str:
    for key in ("id", "stormId", "storm_id", "stormID", "binNumber", "stormNumber"):
        val = str(storm.get(key) or "").strip()
        if val:
            return nhc_safe_key(val.upper(), "STORM")
    basis = "|".join(str(storm.get(k) or "") for k in ("name", "stormName", "classification", "latitude", "longitude"))
    return stable_uid("NHC-STORM", basis).replace("TAKGATE-NHC-STORM-", "NHC-")


def nhc_storm_name(storm: Dict[str, Any]) -> str:
    return first_text(storm, "name", "stormName", "storm_name", "stormNameLong") or nhc_storm_id(storm)



def nhc_semantic_slot(feature: Optional[Dict[str, Any]], fallback_index: int = 0) -> str:
    """Return a stable logical role independent of advisory geometry or labels."""
    feature = feature or {}
    hour = nhc_forecast_hour(feature)
    if hour is not None:
        return f"hour-{int(hour):03d}"
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    for key in ("TAU", "tau", "ForecastHour", "forecastHour", "FHOUR", "FHR", "band_index", "contour_index"):
        value = str(props.get(key) or "").strip()
        if value:
            return "role-" + nhc_safe_key(value.lower(), f"slot-{fallback_index:03d}")
    return f"slot-{int(fallback_index):03d}"


def nhc_canonical_uid(storm: Dict[str, Any], product: str, feature: Optional[Dict[str, Any]] = None, index: int = 0, qualifier: Any = "") -> str:
    sid = nhc_storm_id(storm)
    role = nhc_semantic_slot(feature, index)
    suffix = f":{nhc_safe_key(qualifier, 'CURRENT')}" if str(qualifier or "").strip() else ""
    return stable_uid(f"NHC-{nhc_safe_key(product).upper()}-V160", f"{sid}:{role}{suffix}")


def nhc_previous_registry_records_for_storm(storm_id: str) -> List[Dict[str, Any]]:
    """Return previous NHC registry records for a storm when a publish is partial."""
    registry = external_uid_registry_load()
    source = (registry.get("sources") or {}).get("nhc_tropical") or {}
    prefix = uid_component(storm_id, "STORM", 120) + ":"
    out: List[Dict[str, Any]] = []
    if not isinstance(source, dict):
        return out
    for logical, data in source.items():
        if str(logical).startswith(prefix) and isinstance(data, dict):
            register_external_uid(out, logical, *(data.get("uids") or []))
    return out


def nhc_legacy_uids_from_replay(max_uids: int = 3000, max_files: int = 1000) -> List[str]:
    """Find advisory/geometry-dependent NHC UIDs created before i160."""
    base = STATE_DIR / "replay"
    if not base.exists():
        return []
    legacy_prefixes = (
        "TAKGATE-NHC-TOA-BAND-V147-", "TAKGATE-NHC-TOA-CONTOUR-V147-",
        "TAKGATE-NHC-FCST-", "TAKGATE-NHC-WIND-RADII-",
        "TAKGATE-NHC-CONE-", "TAKGATE-NHC-CONE-SEG-",
    )
    files = sorted(base.rglob("*.jsonl.gz"), key=lambda path: path.stat().st_mtime if path.exists() else 0, reverse=True)[:max_files]
    found: List[str] = []
    for path in files:
        try:
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    if "NHC" not in line:
                        continue
                    matches = re.findall(r'(?:"uid"\s*:\s*"|\buid=\\?")([^"\\]+)', line)
                    for uid in matches:
                        if uid.startswith(legacy_prefixes) and uid not in found:
                            found.append(uid)
                            if len(found) >= max_uids:
                                return found
        except Exception as exc:
            log(f"NHC i160 lifecycle cleanup replay scan error for {path}: {exc}")
    return found


def maybe_run_nhc_lifecycle_cleanup(cfg: Dict[str, str]) -> Dict[str, Any]:
    state = read_json(NHC_LIFECYCLE_CLEANUP_STATE, {})
    if isinstance(state, dict) and state.get("version") == NHC_LIFECYCLE_CLEANUP_VERSION and state.get("completed"):
        return state
    uids = nhc_legacy_uids_from_replay()
    sent = 0
    errors = 0
    for uid in uids:
        ok, message = send_external_delete(uid, cfg, "i160-nhc-canonical-lifecycle-migration")
        if ok:
            sent += 1
        else:
            errors += 1
            log(f"NHC i160 lifecycle cleanup send error uid={uid}: {message}")
    state = {
        "version": NHC_LIFECYCLE_CLEANUP_VERSION, "completed": errors == 0,
        "updated_at": now_iso(), "uids_seen": len(uids),
        "deletes_sent": sent, "delete_errors": errors,
    }
    atomic_write_json(NHC_LIFECYCLE_CLEANUP_STATE, state)
    return state


def nhc_classification(storm: Dict[str, Any]) -> str:
    return first_text(storm, "classification", "stormType", "type", "status") or "Tropical Cyclone"


def nhc_basin_code(storm: Dict[str, Any]) -> str:
    sid = nhc_storm_id(storm).upper()
    if len(sid) >= 2 and sid[:2] in NHC_ALLOWED_BASIN_CODES:
        return sid[:2]
    basin = (first_text(storm, "basin", "basinCode") or "").lower()
    if "atl" in basin:
        return "AL"
    if "central" in basin or basin == "cp":
        return "CP"
    if "east" in basin or "pac" in basin or basin == "ep":
        return "EP"
    return ""


def nhc_enabled_basin_codes(cfg: Dict[str, str]) -> List[str]:
    codes: List[str] = []
    if bool_env(cfg.get("EXTSRC_NHC_BASIN_ATLANTIC", "true")):
        codes.append("AL")
    if bool_env(cfg.get("EXTSRC_NHC_BASIN_EASTERN_PACIFIC", "true")):
        codes.append("EP")
    if bool_env(cfg.get("EXTSRC_NHC_BASIN_CENTRAL_PACIFIC", "true")):
        codes.append("CP")
    return codes


def nhc_enabled_products(cfg: Dict[str, str]) -> Dict[str, bool]:
    return {
        "center": bool_env(cfg.get("EXTSRC_NHC_PRODUCT_CENTER", "true")),
        "track": bool_env(cfg.get("EXTSRC_NHC_PRODUCT_TRACK", "true")),
        "cone": bool_env(cfg.get("EXTSRC_NHC_PRODUCT_CONE", "true")),
        "wind_radii": bool_env(cfg.get("EXTSRC_NHC_PRODUCT_WIND_RADII", "true")),
    }


def nhc_test_mode_enabled(cfg: Dict[str, str]) -> bool:
    return bool_env(cfg.get("EXTSRC_NHC_TEST_MODE", "false"))


def nhc_test_center_from_cfg(cfg: Dict[str, str], priority_lat: Optional[float], priority_lon: Optional[float], priority_source: str) -> Tuple[Optional[float], Optional[float], str]:
    """Resolve the synthetic NHC TEST sample center.

    Live NHC products always use the normal EUD / Priority Chain center for range
    filtering. Simulation Mode can be placed manually offshore so validation does
    not clutter the live operating picture.
    """
    mode = (cfg.get("EXTSRC_NHC_TEST_CENTER_MODE", "priority_center") or "priority_center").strip().lower()
    if mode == "manual":
        lat = parse_float(cfg.get("EXTSRC_NHC_TEST_CENTER_LAT", "29.859597"))
        lon = parse_float(cfg.get("EXTSRC_NHC_TEST_CENTER_LON", "-64.576780"))
        if lat is not None and lon is not None and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            return lat, lon, "manual"
        return None, None, "manual-invalid"
    return priority_lat, priority_lon, priority_source or "priority_center"


def nhc_test_sample_url(center_lat: float, center_lon: float) -> str:
    return f"takgate-sample://nhc/tropical-test.kml?lat={center_lat:.6f}&lon={center_lon:.6f}"


def nhc_test_sample_storm(center_lat: float, center_lon: float) -> Dict[str, Any]:
    return {
        "stormId": "AL99TEST",
        "id": "AL99TEST",
        "name": "TEST SAMPLE - NOT REAL",
        "classification": "Tropical Storm TEST SAMPLE",
        "latitude": center_lat,
        "longitude": center_lon,
        "intensity": "50 kt TEST SAMPLE",
        "pressure": "1000 mb TEST SAMPLE",
        "movement": "NW",
        "movementSpeed": "12 kt",
        "advisoryNumber": "TEST",
        "lastUpdate": now_iso(),
        "publicAdvisory": "TEST SAMPLE ONLY - not an official NHC product",
        "testSample": True,
        "r34NE": 120,
        "r34SE": 100,
        "r34SW": 75,
        "r34NW": 95,
        "r50NE": 70,
        "r50SE": 55,
        "r50SW": 35,
        "r50NW": 50,
        "r64NE": 35,
        "r64SE": 25,
        "r64SW": 15,
        "r64NW": 20,
        "sampleKmlUrl": nhc_test_sample_url(center_lat, center_lon),
    }


def nhc_sample_kml_text(center_lat: float, center_lon: float) -> str:
    # Geometry is intentionally generated near the active TAK Gateway center so
    # the operator can validate ATAK rendering without waiting for a real storm.
    # KML coordinate order is lon,lat[,alt]. All labels repeatedly state TEST.
    p0 = (center_lat, center_lon)
    p1 = (center_lat + 0.30, center_lon - 0.35)
    p2 = (center_lat + 0.62, center_lon - 0.78)
    p3 = (center_lat + 0.95, center_lon - 1.20)
    track = [p0, p1, p2, p3]
    cone = [
        (center_lat - 0.25, center_lon + 0.15),
        (center_lat + 0.20, center_lon - 0.65),
        (center_lat + 0.62, center_lon - 1.28),
        (center_lat + 1.20, center_lon - 1.75),
        (center_lat + 1.52, center_lon - 1.02),
        (center_lat + 1.05, center_lon - 0.35),
        (center_lat + 0.45, center_lon + 0.20),
        (center_lat - 0.25, center_lon + 0.15),
    ]

    def coord(pt: Tuple[float, float]) -> str:
        lat = max(-89.0, min(89.0, pt[0]))
        lon = max(-179.0, min(179.0, pt[1]))
        return f"{lon:.6f},{lat:.6f},0"

    point_placemarks = []
    for idx, pt in enumerate(track):
        point_placemarks.append(f'''
        <Placemark>
            <name>TEST NHC Forecast Point {idx}</name>
            <ExtendedData><Data name="validTime"><value>TEST +{idx * 12}h</value></Data></ExtendedData>
            <Point><coordinates>{coord(pt)}</coordinates></Point>
        </Placemark>''')
    track_coords = " ".join(coord(pt) for pt in track)
    cone_coords = " ".join(coord(pt) for pt in cone)
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>TAK Gateway NHC TEST SAMPLE - NOT REAL</name>
    {''.join(point_placemarks)}
    <Placemark>
      <name>TEST NHC Forecast Track - NOT REAL</name>
      <LineString><coordinates>{track_coords}</coordinates></LineString>
    </Placemark>
    <Placemark>
      <name>TEST NHC Cone - NOT REAL</name>
      <Polygon><outerBoundaryIs><LinearRing><coordinates>{cone_coords}</coordinates></LinearRing></outerBoundaryIs></Polygon>
    </Placemark>
  </Document>
</kml>'''


def nhc_value_float(storm: Dict[str, Any], *keys: str) -> Optional[float]:
    for key in keys:
        val = parse_float(storm.get(key))
        if val is not None:
            return val
    return None


def nhc_storm_lat_lon(storm: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    lat = nhc_value_float(storm, "latitude", "lat", "centerLat", "center_lat")
    lon = nhc_value_float(storm, "longitude", "lon", "lng", "centerLon", "center_lon")
    # CurrentStorms.json may also expose location as a small object.
    loc = storm.get("location")
    if isinstance(loc, dict):
        if lat is None:
            lat = nhc_value_float(loc, "latitude", "lat")
        if lon is None:
            lon = nhc_value_float(loc, "longitude", "lon", "lng")
    if lat is not None and lon is not None and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        return lat, lon
    return None, None


def nhc_find_urls(obj: Any, path: str = "") -> List[Tuple[str, str]]:
    urls: List[Tuple[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            next_path = f"{path}.{k}" if path else str(k)
            urls.extend(nhc_find_urls(v, next_path))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            urls.extend(nhc_find_urls(v, f"{path}[{i}]"))
    elif isinstance(obj, str):
        text_value = str(obj).strip()
        sample_matches = re.findall(r'takgate-sample://[^\s\'"<>]+', text_value)
        http_matches = re.findall(r'https?://[^\s\'"<>]+', text_value)
        for match in sample_matches + http_matches:
            clean = match.rstrip(".,);]")
            lower = clean.lower()
            if lower.startswith("takgate-sample://nhc/") or ("nhc.noaa.gov" in lower and (".kml" in lower or ".kmz" in lower or ".zip" in lower)):
                urls.append((clean, path))
    # Deduplicate while preserving order.
    dedup: List[Tuple[str, str]] = []
    seen = set()
    for url, label in urls:
        if url not in seen:
            seen.add(url)
            dedup.append((url, label))
    return dedup


def nhc_product_hint(url: str, label: str = "") -> str:
    """Strictly classify one NHC linked GIS product family."""
    text = f"{label} {url}".lower()
    compact = re.sub(r"[^a-z0-9]", "", text)
    if str(url).lower().startswith("takgate-sample://nhc/"):
        return "track"
    if any(token in compact for token in (
        "earliestarrivaltimetswindsgis", "earliestreasonabletoa34",
        "earliestreasonable", "earliesttoa", "toa34",
    )):
        return "arrival_time"
    if any(token in compact for token in ("besttrackgis", "besttrack")):
        return "best_track"
    if any(token in compact for token in (
        "initialwindextent", "initialradii", "forecastwindradiigis",
        "forecastwindradii", "forecastradii", "windextent", "windradii",
    )):
        return "wind_radii"
    if any(token in compact for token in ("trackconekmzfile", "trackcone", "advcone", "cone")):
        return "cone"
    if any(token in compact for token in ("forecasttrackzipfile", "forecasttrackkmzfile", "forecasttrack", "advtrack", "5day")):
        return "track"
    return "unknown"

def nhc_fetch_bytes(url: str, timeout: float = 30.0) -> bytes:
    if str(url).startswith("takgate-sample://nhc/"):
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        lat = parse_float((qs.get("lat") or [None])[0]) or 25.0
        lon = parse_float((qs.get("lon") or [None])[0]) or -75.0
        return nhc_sample_kml_text(lat, lon).encode("utf-8")
    req = urllib.request.Request(url, headers={"User-Agent": NWS_USER_AGENT, "Accept": "application/vnd.google-earth.kmz, application/vnd.google-earth.kml+xml, application/xml, text/xml, */*;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(NHC_MAX_DOWNLOAD_BYTES + 1)
    if len(data) > NHC_MAX_DOWNLOAD_BYTES:
        raise RuntimeError(f"download exceeded {NHC_MAX_DOWNLOAD_BYTES} bytes")
    return data


def nhc_parse_coordinates(text: str) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    for token in re.split(r"\s+", str(text or "").strip()):
        if not token or "," not in token:
            continue
        parts = token.split(",")
        if len(parts) < 2:
            continue
        lon = parse_float(parts[0])
        lat = parse_float(parts[1])
        if lat is not None and lon is not None and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            pts.append((lat, lon))
    return pts


def nhc_elem_text(elem: ET.Element, local_name: str) -> str:
    for child in elem.iter():
        if child.tag.split("}")[-1] == local_name:
            return str(child.text or "").strip()
    return ""


def nhc_kml_props(placemark: ET.Element) -> Dict[str, Any]:
    props: Dict[str, Any] = {}
    for child in placemark:
        lname = child.tag.split("}")[-1]
        if lname in ("name", "description", "styleUrl"):
            props[lname] = str(child.text or "").strip()
    for data in placemark.iter():
        lname = data.tag.split("}")[-1]
        if lname == "Data":
            key = data.attrib.get("name") or ""
            val = nhc_elem_text(data, "value")
            if key and val:
                props[key] = val
        elif lname == "SimpleData":
            key = data.attrib.get("name") or ""
            val = str(data.text or "").strip()
            if key and val:
                props[key] = val
    return props


def nhc_geometries_from_placemark(placemark: ET.Element) -> List[Dict[str, Any]]:
    geoms: List[Dict[str, Any]] = []
    for elem in placemark.iter():
        lname = elem.tag.split("}")[-1]
        if lname == "Point":
            coords = nhc_parse_coordinates(nhc_elem_text(elem, "coordinates"))
            if coords:
                geoms.append({"kind": "point", "points": coords[:1]})
        elif lname == "LineString":
            coords = nhc_parse_coordinates(nhc_elem_text(elem, "coordinates"))
            if len(coords) >= 2:
                geoms.append({"kind": "line", "points": coords})
        elif lname == "Polygon":
            # Use the first outer ring found under this polygon.
            rings: List[List[Tuple[float, float]]] = []
            for ring in elem.iter():
                if ring.tag.split("}")[-1] == "LinearRing":
                    coords = nhc_parse_coordinates(nhc_elem_text(ring, "coordinates"))
                    if len(coords) >= 3:
                        rings.append(coords)
            if rings:
                geoms.append({"kind": "polygon", "points": rings[0]})
    return geoms


def nhc_kml_color_to_rgb(value: Any) -> Optional[int]:
    """Convert KML aabbggrr into a 24-bit RGB integer."""
    text = re.sub(r"[^0-9a-fA-F]", "", str(value or ""))
    if len(text) == 6:
        text = "ff" + text
    if len(text) != 8:
        return None
    try:
        bb, gg, rr = int(text[2:4], 16), int(text[4:6], 16), int(text[6:8], 16)
        return (rr << 16) | (gg << 8) | bb
    except Exception:
        return None

def nhc_rgb_to_signed_argb(rgb: int, alpha: int = 255) -> str:
    value = ((max(0, min(255, int(alpha))) & 0xFF) << 24) | (int(rgb) & 0x00FFFFFF)
    if value > 0x7FFFFFFF:
        value -= 0x100000000
    return str(value)

def nhc_parse_style_element(style_elem: ET.Element) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for elem in style_elem.iter():
        lname = elem.tag.split("}")[-1]
        if lname == "LineStyle":
            color = nhc_elem_text(elem, "color")
            width = nhc_elem_text(elem, "width")
            rgb = nhc_kml_color_to_rgb(color)
            if rgb is not None:
                out["line_rgb"] = rgb
            if width:
                out["line_width"] = parse_float(width)
        elif lname == "PolyStyle":
            color = nhc_elem_text(elem, "color")
            rgb = nhc_kml_color_to_rgb(color)
            if rgb is not None:
                out["poly_rgb"] = rgb
    return out

def nhc_parse_kml_text(text: str, source_url: str = "", product_hint: str = "unknown") -> List[Dict[str, Any]]:
    features: List[Dict[str, Any]] = []
    try:
        root = ET.fromstring(text.encode("utf-8", errors="replace") if isinstance(text, str) else text)
    except Exception as exc:
        raise RuntimeError(f"KML parse failed: {exc}")

    styles: Dict[str, Dict[str, Any]] = {}
    style_maps: Dict[str, str] = {}
    for elem in root.iter():
        lname = elem.tag.split("}")[-1]
        elem_id = elem.attrib.get("id") or ""
        if lname == "Style" and elem_id:
            styles[elem_id] = nhc_parse_style_element(elem)
        elif lname == "StyleMap" and elem_id:
            for pair in elem:
                if pair.tag.split("}")[-1] != "Pair":
                    continue
                key = nhc_elem_text(pair, "key").lower()
                style_url = nhc_elem_text(pair, "styleUrl").lstrip("#")
                if key == "normal" and style_url:
                    style_maps[elem_id] = style_url
                    break

    for pm in root.iter():
        if pm.tag.split("}")[-1] != "Placemark":
            continue
        props = nhc_kml_props(pm)
        style: Dict[str, Any] = {}
        style_url = str(props.get("styleUrl") or "").lstrip("#")
        if style_url in style_maps:
            style_url = style_maps[style_url]
        if style_url in styles:
            style.update(styles[style_url])
        for child in pm:
            if child.tag.split("}")[-1] == "Style":
                style.update(nhc_parse_style_element(child))
        for geom in nhc_geometries_from_placemark(pm):
            features.append({
                "kind": geom["kind"],
                "points": geom["points"],
                "properties": props,
                "style": style,
                "source_url": source_url,
                "product_hint": product_hint,
            })
    return features

def nhc_parse_kml_or_kmz(data: bytes, url: str, product_hint: str) -> List[Dict[str, Any]]:
    lower = url.lower()
    features: List[Dict[str, Any]] = []
    if lower.endswith(".kmz") or lower.endswith(".zip") or data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for name in sorted(zf.namelist()):
                if not name.lower().endswith(".kml"):
                    continue
                try:
                    kml_data = zf.read(name)
                    member_source = f"{url}#{name}"
                    member_hint = nhc_product_hint(member_source, name)
                    effective_hint = member_hint if member_hint != "unknown" else product_hint
                    features.extend(nhc_parse_kml_text(kml_data.decode("utf-8", errors="replace"), member_source, effective_hint))
                except Exception as exc:
                    log(f"NHC KMZ member parse error {url}#{name}: {exc}")
    else:
        features.extend(nhc_parse_kml_text(data.decode("utf-8", errors="replace"), url, product_hint))
    return features


def nhc_feature_time(props: Dict[str, Any]) -> str:
    for key in ("validTime", "ValidTime", "TAU", "time", "Time", "DateTime", "DATELBL", "FLDATELBL"):
        text = first_text(props, key)
        if text:
            return text
    return ""


def nhc_intensity_kt(storm: Dict[str, Any]) -> str:
    for key in ("intensity", "maxWind", "max_wind", "maximumWind", "wind"):
        text = first_text(storm, key)
        if text:
            return text
    return ""


def nhc_kt_to_mph(kt: Any) -> Optional[int]:
    val = nhc_numeric_value(kt)
    if val is None:
        return None
    return int(round(val * NHC_KT_TO_MPH))


def nhc_speed_text_mph(value: Any) -> str:
    """Convert user-facing NHC wind speed text from knots to mph only.

    Internal parsing/category decisions stay in knots because NHC source products use knots.
    If the text contains explicit kt/kts/knot units, replace each speed. If the
    value is numeric without a unit, treat it as knots because CurrentStorms
    wind fields are knot-based.
    """
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""

    def repl(match: re.Match) -> str:
        raw = match.group(1)
        try:
            mph = int(round(float(raw.replace(",", "")) * NHC_KT_TO_MPH))
            return f"{mph} mph"
        except Exception:
            return match.group(0)

    converted = re.sub(r"(?<![A-Za-z0-9])(-?\d+(?:\.\d+)?)\s*(?:kt|kts|knots?)\b", repl, text, flags=re.IGNORECASE)
    if converted != text:
        return converted
    if re.fullmatch(r"-?\d+(?:\.\d+)?", text.replace(",", "")):
        mph = nhc_kt_to_mph(text)
        return f"{mph} mph" if mph is not None else text
    return text


def nhc_threshold_label_mph(kt: int) -> str:
    color = NHC_WIND_RADII_COLORS.get(int(kt)) or {}
    label = str(color.get("label") or "").strip()
    if label:
        return label
    mph = nhc_kt_to_mph(kt)
    return f"{mph} mph Winds" if mph is not None else f"{kt} mph Winds"


def nhc_storm_remarks(storm: Dict[str, Any], distance_miles: Optional[float]) -> str:
    name = nhc_storm_name(storm)
    sid = nhc_storm_id(storm)
    cls = nhc_classification(storm)
    pressure = first_text(storm, "pressure", "minimumPressure", "minimum_pressure")
    movement = first_text(storm, "movement", "movementDir", "movementDirection")
    movement_speed = first_text(storm, "movementSpeed", "movement_speed")
    advisory = first_text(storm, "advisoryNumber", "advisory", "advNum")
    updated = first_text(storm, "lastUpdate", "last_update", "updated")
    public_adv = first_text(storm, "publicAdvisory", "publicAdvisoryUrl", "public_advisory")
    lines = [
        "NOAA NHC Tropical Cyclone",
        "TEST SAMPLE - NOT REAL" if bool_env(str(storm.get("testSample", "false"))) else "",
        f"Storm: {name}",
        f"Storm ID: {sid}",
        f"Classification: {cls}",
    ]
    intensity = nhc_intensity_kt(storm)
    lines = [line for line in lines if line]
    if intensity:
        display_intensity = nhc_speed_text_mph(intensity)
        lines.append(f"Intensity: {display_intensity}")
    if pressure:
        lines.append(f"Pressure: {pressure}")
    if movement or movement_speed:
        display_movement = nhc_speed_text_mph(movement) if movement else ""
        display_movement_speed = nhc_speed_text_mph(movement_speed) if movement_speed else ""
        lines.append(f"Movement: {' '.join(x for x in (display_movement, display_movement_speed) if x)}")
    if advisory:
        lines.append(f"Advisory: {advisory}")
    if updated:
        lines.append(f"Updated: {updated}")
    if distance_miles is not None:
        lines.append(f"Distance from center: {distance_miles:.1f} mi")
    if public_adv:
        lines.append(f"Public advisory: {public_adv}")
    if bool_env(str(storm.get("testSample", "false"))):
        lines.append("Source: TAK Gateway bundled NHC TEST sample KML - NOT REAL")
    else:
        lines.append("Source: NOAA National Hurricane Center CurrentStorms.json / linked GIS products")
    return "\n".join(lines)



def nhc_storm_color(storm: Dict[str, Any]) -> Dict[str, str]:
    cls = nhc_classification(storm).strip().lower()
    wind = nhc_numeric_value(nhc_intensity_kt(storm))
    if wind is not None and wind >= 96:
        return NHC_CLASS_COLORS["major hurricane"]
    if "major" in cls:
        return NHC_CLASS_COLORS["major hurricane"]
    for key in ("hurricane", "tropical storm", "tropical depression", "potential tropical cyclone", "post-tropical cyclone"):
        if key in cls:
            return NHC_CLASS_COLORS[key]
    return NHC_CLASS_COLORS["default"]



def nhc_numeric_value(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if math.isfinite(float(value)):
            return float(value)
        return None
    text = str(value).strip()
    if not text:
        return None
    # NHC radii are commonly nautical miles. Keep the numeric part only.
    m = re.search(r"-?\d+(?:\.\d+)?", text.replace(",", ""))
    if not m:
        return None
    try:
        val = float(m.group(0))
        return val if math.isfinite(val) else None
    except Exception:
        return None


def nhc_extract_wind_radii(storm: Dict[str, Any]) -> Dict[int, Dict[str, float]]:
    """Return official NHC wind radii in nautical miles by threshold/quadrant.

    The live CurrentStorms.json schema has changed over time, so this accepts
    several common flat and nested forms, including r34NE, ne34, wind34NE, and
    list/dict objects with threshold/speed plus NE/SE/SW/NW fields. Missing or
    zero quadrants are left as 0.0. TAK Gateway does not synthesize wind fields
    for live storms when official radii are unavailable.
    """
    radii: Dict[int, Dict[str, float]] = {34: {}, 50: {}, 64: {}}
    q_aliases = {
        "NE": ("ne", "northeast", "north_east", "nequadrant", "ne_quad", "quadne"),
        "SE": ("se", "southeast", "south_east", "sequadrant", "se_quad", "quadse"),
        "SW": ("sw", "southwest", "south_west", "swquadrant", "sw_quad", "quadsw"),
        "NW": ("nw", "northwest", "north_west", "nwquadrant", "nw_quad", "quadnw"),
    }

    def norm_key(key: Any) -> str:
        return re.sub(r"[^a-z0-9]", "", str(key).lower())

    flat = {norm_key(k): v for k, v in storm.items()}
    for kt in (34, 50, 64):
        for quad, aliases in q_aliases.items():
            candidates = []
            for alias in aliases:
                na = norm_key(alias)
                candidates.extend([
                    f"r{kt}{na}", f"rad{kt}{na}", f"radii{kt}{na}", f"radius{kt}{na}",
                    f"wind{kt}{na}", f"windradii{kt}{na}", f"windradius{kt}{na}",
                    f"{na}{kt}", f"{kt}{na}", f"{na}r{kt}",
                ])
            for key in candidates:
                val = nhc_numeric_value(flat.get(key))
                if val is not None:
                    radii[kt][quad] = max(0.0, val)
                    break

    def visit(obj: Any) -> None:
        if isinstance(obj, dict):
            keys = {norm_key(k): v for k, v in obj.items()}
            threshold = None
            for tk in ("wind", "windspeed", "threshold", "speed", "kt", "radii", "radius"):
                val = nhc_numeric_value(keys.get(tk))
                if val is not None and int(round(val)) in radii:
                    threshold = int(round(val))
                    break
            # Also detect names such as wind34/r34 in nested objects.
            if threshold is None:
                for k in keys:
                    m = re.search(r"(?:wind|r|radius|radii)(34|50|64)", k)
                    if m:
                        threshold = int(m.group(1))
                        break
            if threshold in radii:
                for quad, aliases in q_aliases.items():
                    if quad in radii[threshold] and radii[threshold][quad] > 0:
                        continue
                    for alias in aliases:
                        val = nhc_numeric_value(keys.get(norm_key(alias)))
                        if val is not None:
                            radii[threshold][quad] = max(0.0, val)
                            break
            for v in obj.values():
                visit(v)
        elif isinstance(obj, list):
            for item in obj:
                visit(item)

    visit(storm)
    # Normalize to all quadrants and discard thresholds with no positive official radius.
    cleaned: Dict[int, Dict[str, float]] = {}
    for kt, quads in radii.items():
        qmap = {q: float(quads.get(q, 0.0) or 0.0) for q in ("NE", "SE", "SW", "NW")}
        if any(v > 0 for v in qmap.values()):
            cleaned[kt] = qmap
    return cleaned


def nhc_feature_text(feature: Dict[str, Any]) -> str:
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    values = [feature.get("source_url", ""), feature.get("product_hint", "")]
    values.extend(str(v) for v in props.values())
    return " ".join(str(v or "") for v in values)


def nhc_wind_threshold_from_feature(feature: Dict[str, Any]) -> Optional[int]:
    """Extract a 34/50/64-kt threshold from NHC wind-product metadata."""
    text = nhc_feature_text(feature)
    patterns = (
        r"\b(?:wind|winds|radius|radii|kt|kts)?\s*(34|50|64)\s*(?:kt|kts|knot|knots)?\b",
        r"\b(34|50|64)\s*(?:kt|kts|knot|knots|nm)?\b",
        r"\b(?:r|rad|wind)(34|50|64)\b",
    )
    for pattern in patterns:
        m = re.search(pattern, text, flags=re.I)
        if m:
            try:
                value = int(m.group(1))
                if value in (34, 50, 64):
                    return value
            except Exception:
                pass
    # Common NHC KML fields sometimes expose the threshold as a bare numeric value.
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    for key in ("RADII", "RADIUS", "WIND", "WINDSPD", "WIND_SPEED", "THRESHOLD", "INTENSITY"):
        value = nhc_numeric_value(props.get(key))
        if value is not None and int(round(value)) in (34, 50, 64):
            return int(round(value))
    return None


def nhc_direct_wind_ring_to_cot(storm: Dict[str, Any], ring: List[Tuple[float, float]], kt: int, stale_seconds: int, source_url: str = "") -> Optional[str]:
    """Publish one official NHC wind-radius polygon without fabricating quadrants."""
    color = NHC_WIND_RADII_COLORS.get(int(kt))
    if not color or len(ring) < 3:
        return None
    simplified, original = simplify_ring_for_cot(ring, max_vertices=96)
    if len(simplified) < 3:
        return None
    closed = list(simplified)
    if closed[0] != closed[-1]:
        closed.append(closed[0])
    sid = nhc_storm_id(storm)
    signature = ";".join(f"{lat:.3f},{lon:.3f}" for lat, lon in closed[::max(1, len(closed)//12)][:12])
    uid = nhc_canonical_uid(storm, "WIND-RADII", None, 0, f"{int(kt)}KT-CURRENT")
    t, stale = cot_stale_time(max(300, stale_seconds))
    fill_argb = signed_argb_with_alpha(color["stroke_argb"], int(color.get("fill_alpha", 0)))
    links = "".join(f'<link point="{plat:.7f},{plon:.7f}"/>' for plat, plon in closed)
    threshold_label = nhc_threshold_label_mph(int(kt))
    test_sample = bool_env(str(storm.get("testSample", "false")))
    remarks = (
        f"NOAA NHC Wind Radii Polygon\n"
        f"{'TEST SAMPLE - NOT REAL\n' if test_sample else ''}"
        f"Storm: {nhc_storm_name(storm)}\nStorm ID: {sid}\n"
        f"Wind threshold: {threshold_label}\n"
        f"Source: {'TAK Gateway bundled NHC TEST sample - NOT REAL' if test_sample else 'NOAA NHC official wind-radius GIS product'}"
    )
    rep = ring_representative_point(simplified) or simplified[0]
    callsign = safe_short_text(("TEST " if test_sample else "") + "NHC " + threshold_label + ": " + nhc_storm_name(storm), 64)
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="u-d-f" how="h-g-i-g-o" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{rep[0]:.7f}" lon="{rep[1]:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail><contact callsign="{xml_attr(callsign)}"/>'
        f'<remarks>{xml_text(remarks)}</remarks><strokeColor value="{xml_attr(color["stroke_argb"])}"/><strokeWeight value="3.0"/>'
        f'<strokeStyle value="solid"/><fillColor value="{xml_attr(fill_argb)}"/><labels_on value="false"/><archive value="false"/>{links}'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="nhc_tropical" adapter="nhc-currentstorms" storm_id="{xml_attr(sid)}" product="wind-radii" threshold_kt="{int(kt)}" geometry_source="official-kml" vertices="{len(closed)}" original_vertices="{original}" source_url="{xml_attr(source_url)}"/>'
        f'</detail></event>'
    )


def geodesic_destination(lat: float, lon: float, bearing_deg: float, distance_miles: float) -> Tuple[float, float]:
    radius_miles = 3958.7613
    brng = math.radians(bearing_deg)
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    dr = distance_miles / radius_miles
    lat2 = math.asin(math.sin(lat1) * math.cos(dr) + math.cos(lat1) * math.sin(dr) * math.cos(brng))
    lon2 = lon1 + math.atan2(math.sin(brng) * math.sin(dr) * math.cos(lat1), math.cos(dr) - math.sin(lat1) * math.sin(lat2))
    lon_deg = ((math.degrees(lon2) + 540.0) % 360.0) - 180.0
    return math.degrees(lat2), lon_deg


def nhc_wind_radius_for_bearing(quads_nm: Dict[str, float], bearing: float) -> float:
    b = bearing % 360.0
    if 0 <= b < 90:
        return float(quads_nm.get("NE", 0.0) or 0.0)
    if 90 <= b < 180:
        return float(quads_nm.get("SE", 0.0) or 0.0)
    if 180 <= b < 270:
        return float(quads_nm.get("SW", 0.0) or 0.0)
    return float(quads_nm.get("NW", 0.0) or 0.0)


def nhc_wind_radii_ring(center_lat: float, center_lon: float, quads_nm: Dict[str, float], step_degrees: int = 5) -> List[Tuple[float, float]]:
    ring: List[Tuple[float, float]] = []
    for bearing in range(0, 360, max(1, int(step_degrees))):
        radius_nm = nhc_wind_radius_for_bearing(quads_nm, float(bearing))
        # Use a tiny nonzero radius for missing quadrants so the ring remains a valid polygon
        # but visibly collapses where NHC reports no winds in that quadrant.
        radius_miles = max(0.05, radius_nm * NHC_NM_TO_MILES)
        ring.append(geodesic_destination(center_lat, center_lon, float(bearing), radius_miles))
    return ring


def nhc_wind_radii_to_cot(storm: Dict[str, Any], lat: float, lon: float, kt: int, quads_nm: Dict[str, float], stale_seconds: int) -> Optional[str]:
    color = NHC_WIND_RADII_COLORS.get(int(kt))
    if not color:
        return None
    if not any(float(v or 0.0) > 0.0 for v in quads_nm.values()):
        return None
    ring = nhc_wind_radii_ring(lat, lon, quads_nm)
    simplified, original = simplify_ring_for_cot(ring, max_vertices=96)
    if len(simplified) < 3:
        return None
    closed = list(simplified)
    if closed[0] != closed[-1]:
        closed.append(closed[0])
    sid = nhc_storm_id(storm)
    uid = nhc_canonical_uid(storm, "WIND-RADII", None, 0, f"{int(kt)}KT-CURRENT")
    t, stale = cot_stale_time(max(300, stale_seconds))
    fill_argb = signed_argb_with_alpha(color["stroke_argb"], int(color.get("fill_alpha", 0)))
    links = "".join(f'<link point="{plat:.7f},{plon:.7f}"/>' for plat, plon in closed)
    test_sample = bool_env(str(storm.get("testSample", "false")))
    qtxt = ", ".join(f"{q}: {float(quads_nm.get(q, 0.0) or 0.0) * NHC_NM_TO_MILES:.0f} mi" for q in ("NE", "SE", "SW", "NW"))
    threshold_label = nhc_threshold_label_mph(int(kt))
    remarks = (
        f"NOAA NHC Wind Radii Polygon\n"
        f"{'TEST SAMPLE - NOT REAL\n' if test_sample else ''}"
        f"Storm: {nhc_storm_name(storm)}\nStorm ID: {sid}\n"
        f"Wind threshold: {threshold_label}\nQuadrant radii: {qtxt}\n"
        f"Source: {'TAK Gateway bundled NHC TEST sample values - NOT REAL' if test_sample else 'NOAA NHC official storm radii when available'}"
    )
    callsign = safe_short_text(("TEST " if test_sample else "") + "NHC " + threshold_label + ": " + nhc_storm_name(storm), 64)
    rep = ring_representative_point(simplified) or (lat, lon)
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="u-d-f" how="h-g-i-g-o" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{rep[0]:.7f}" lon="{rep[1]:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail><contact callsign="{xml_attr(callsign)}"/>'
        f'<remarks>{xml_text(remarks)}</remarks><strokeColor value="{xml_attr(color["stroke_argb"])}"/><strokeWeight value="3.0"/>'
        f'<strokeStyle value="solid"/><fillColor value="{xml_attr(fill_argb)}"/><labels_on value="false"/><archive value="false"/>{links}'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="nhc_tropical" adapter="nhc-currentstorms" storm_id="{xml_attr(sid)}" product="wind-radii" threshold_kt="{int(kt)}" ne_nm="{float(quads_nm.get("NE",0) or 0):.0f}" se_nm="{float(quads_nm.get("SE",0) or 0):.0f}" sw_nm="{float(quads_nm.get("SW",0) or 0):.0f}" nw_nm="{float(quads_nm.get("NW",0) or 0):.0f}" vertices="{len(closed)}" original_vertices="{original}"/>'
        f'</detail></event>'
    )

def nhc_center_to_cot(storm: Dict[str, Any], lat: float, lon: float, stale_seconds: int, distance_miles: Optional[float]) -> str:
    sid = nhc_storm_id(storm)
    color = nhc_storm_color(storm)
    t, stale = cot_stale_time(max(300, stale_seconds))
    prefix = "TEST NHC" if bool_env(str(storm.get("testSample", "false"))) else "NHC"
    callsign = safe_short_text(f"{prefix} {color['label']}: {nhc_storm_name(storm)}", 64)
    remarks = nhc_storm_remarks(storm, distance_miles)
    uid = f"TAK-GATEWAY-NHC-STORM-{nhc_safe_key(sid)}"
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="b-m-p-s-m" how="m-g" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail>'
        f'<contact callsign="{xml_attr(callsign)}"/>'
        f'<remarks>{xml_text(remarks)}</remarks>'
        f'<status readiness="true"/>'
        f'<color argb="{xml_attr(color["argb"])}" value="{xml_attr(color["hex"])}"/>'
        f'<archive value="false"/>'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="nhc_tropical" adapter="nhc-currentstorms" storm_id="{xml_attr(sid)}" product="center"/>'
        f'</detail></event>'
    )


def nhc_track_point_to_cot(storm: Dict[str, Any], feature: Dict[str, Any], idx: int, stale_seconds: int, distance_miles: Optional[float]) -> Optional[str]:
    pts = feature.get("points") or []
    if not pts:
        return None
    lat, lon = pts[0]
    sid = nhc_storm_id(storm)
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    valid = nhc_feature_time(props)
    forecast_hour = nhc_forecast_hour(feature)
    forecast_label = f"+{forecast_hour}h" if forecast_hour is not None and forecast_hour > 0 else ("0h" if forecast_hour == 0 else "")
    uid = nhc_canonical_uid(storm, "FORECAST-POINT", feature, idx)
    t, stale = cot_stale_time(max(300, stale_seconds))
    test_sample = bool_env(str(storm.get("testSample", "false")))
    callsign = safe_short_text(f"{'TEST ' if test_sample else ''}NHC Fcst: {nhc_storm_name(storm)}", 64)
    remarks = ["NOAA NHC Forecast Point", f"Storm: {nhc_storm_name(storm)}", f"Storm ID: {sid}"]
    if test_sample:
        remarks.insert(0, "TEST SAMPLE - NOT REAL")
    if valid:
        remarks.append(f"Valid: {valid}")
    if forecast_hour is not None:
        remarks.append(f"Forecast lead: {forecast_hour} hours")
    if props.get("name"):
        remarks.append(f"Label: {nhc_speed_text_mph(props.get('name'))}")
    if distance_miles is not None:
        remarks.append(f"Distance from center: {distance_miles:.1f} mi")
    remarks.append("Source: TAK Gateway bundled NHC TEST sample KML - NOT REAL" if test_sample else "Source: NOAA NHC linked forecast GIS product")
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="b-m-p-s-m" how="m-g" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail><contact callsign="{xml_attr(callsign)}"/><remarks>{xml_text("\n".join(remarks))}</remarks>'
        f'<color argb="{xml_attr(NHC_FORECAST_POINT_ARGB)}" value="{xml_attr(NHC_FORECAST_POINT_HEX)}"/>'
        f'<usericon iconsetpath="COT_MAPPING_SPOTMAP/b-m-p-s-m/{xml_attr(NHC_FORECAST_POINT_ARGB)}"/>'
        f'<archive value="false"/>'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="nhc_tropical" adapter="nhc-currentstorms" storm_id="{xml_attr(sid)}" product="forecast-point" forecast_hour="{xml_attr(forecast_hour if forecast_hour is not None else "")}" forecast_label="{xml_attr(forecast_label)}"/>'
        f'</detail></event>'
    )



def nhc_forecast_hour(feature: Dict[str, Any]) -> Optional[int]:
    """Best-effort extraction of the NHC forecast lead hour from KML attributes."""
    props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
    for key in ("TAU", "tau", "ForecastHour", "forecastHour", "FHOUR", "FHR"):
        raw = first_text(props, key)
        if raw:
            m = re.search(r"-?\d+", str(raw))
            if m:
                try:
                    return max(0, int(m.group(0)))
                except Exception:
                    pass
    combined = " ".join(str(props.get(k) or "") for k in ("name", "validTime", "ValidTime", "DATELBL", "FLDATELBL", "description"))
    for pattern in (r"\+\s*(\d{1,3})\s*h", r"\b(12|24|36|48|60|72|96|120)\s*(?:h|hr|hrs|hour|hours)\b"):
        m = re.search(pattern, combined, flags=re.I)
        if m:
            try:
                return int(m.group(1))
            except Exception:
                pass
    return None


def nhc_xy_miles(origin_lat: float, origin_lon: float, lat: float, lon: float) -> Tuple[float, float]:
    mean_lat = math.radians((origin_lat + lat) / 2.0)
    return ((lon - origin_lon) * 69.172 * math.cos(mean_lat), (lat - origin_lat) * 69.0)


def nhc_latlon_from_xy(origin_lat: float, origin_lon: float, x_miles: float, y_miles: float) -> Tuple[float, float]:
    lat = origin_lat + y_miles / 69.0
    c = max(0.05, math.cos(math.radians((origin_lat + lat) / 2.0)))
    lon = origin_lon + x_miles / (69.172 * c)
    return (max(-89.9, min(89.9, lat)), ((lon + 180.0) % 360.0) - 180.0)


def nhc_ring_centroid_miles(origin_lat: float, origin_lon: float, ring: List[Tuple[float, float]]) -> Tuple[float, float]:
    pts = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring
    if not pts:
        return (0.0, 0.0)
    xy = [nhc_xy_miles(origin_lat, origin_lon, float(lat), float(lon)) for lat, lon in pts]
    return (sum(x for x, _ in xy) / len(xy), sum(y for _, y in xy) / len(xy))


def nhc_ring_area_xy(origin_lat: float, origin_lon: float, ring: List[Tuple[float, float]]) -> float:
    pts = [nhc_xy_miles(origin_lat, origin_lon, float(lat), float(lon)) for lat, lon in ring]
    if len(pts) < 3:
        return 0.0
    area = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        area += x1 * y2 - x2 * y1
    return abs(area) * 0.5


def nhc_select_official_cone_ring(center_lat: float, center_lon: float,
                                  forecast_features: List[Dict[str, Any]],
                                  rings: List[List[Tuple[float, float]]]) -> Optional[List[Tuple[float, float]]]:
    """Choose the cone polygon that is geographically tied to the advisory track."""
    track_xy = []
    for feat in forecast_features:
        pts = feat.get("points") or []
        hour = nhc_forecast_hour(feat)
        if pts and hour is not None and 0 <= hour <= 120:
            track_xy.append(nhc_xy_miles(center_lat, center_lon, float(pts[0][0]), float(pts[0][1])))
    if not track_xy:
        track_xy = [(0.0, 0.0)]
    scored = []
    for ring in rings:
        if len(ring) < 4:
            continue
        cx, cy = nhc_ring_centroid_miles(center_lat, center_lon, ring)
        nearest = min(math.hypot(cx - tx, cy - ty) for tx, ty in track_xy)
        area = nhc_ring_area_xy(center_lat, center_lon, ring)
        # Reject unrelated/global/support polygons while allowing large 5-day cones.
        if nearest > 900.0 or area <= 1.0:
            continue
        scored.append((nearest, -area, ring))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1]))
    return scored[0][2]


def nhc_build_trapezoid(
    storm: Dict[str, Any],
    center_lat: float,
    center_lon: float,
    forecast_features: List[Dict[str, Any]],
    official_cone_rings: List[List[Tuple[float, float]]],
    wind_radii: Dict[int, Dict[str, float]],
) -> Optional[Dict[str, Any]]:
    """Build one true four-sided trapezoid from one advisory track and cone."""
    by_hour: Dict[int, Tuple[float, float, Dict[str, Any]]] = {}
    for feat in forecast_features:
        pts = feat.get("points") or []
        hour = nhc_forecast_hour(feat)
        if not pts or hour is None or hour not in (0, 12, 24, 36, 48, 60, 72, 96, 120):
            continue
        by_hour.setdefault(hour, (float(pts[0][0]), float(pts[0][1]), feat))
    positive = [h for h in sorted(by_hour) if 0 < h <= 120]
    if not positive:
        return None
    end_hour = 72 if 72 in by_hour else max([h for h in positive if h <= 72] or positive)
    end_lat, end_lon, _ = by_hour[end_hour]
    ex, ey = nhc_xy_miles(center_lat, center_lon, end_lat, end_lon)
    length = math.hypot(ex, ey)
    if length < 5.0:
        return None
    ux, uy = ex / length, ey / length
    px, py = -uy, ux

    rear_half = 12.0
    # Size the rear edge from the innermost current wind band that actually
    # exists. Tropical storms often have no 64-kt field, so falling straight
    # back to 12 miles makes the trapezoid look like a collapsed wedge.
    for threshold in (64, 50, 34):
        band = wind_radii.get(threshold) or {}
        vals = [float(v or 0.0) * NHC_NM_TO_MILES for v in band.values() if float(v or 0.0) > 0.0]
        if vals:
            rear_half = max(8.0, min(250.0, max(vals)))
            break

    selected_ring = nhc_select_official_cone_ring(center_lat, center_lon, forecast_features, official_cone_rings)
    if not selected_ring:
        return None
    cone_xy = []
    for rlat, rlon in selected_ring:
        x, y = nhc_xy_miles(center_lat, center_lon, float(rlat), float(rlon))
        cone_xy.append((x * ux + y * uy, x * px + y * py))
    # Measure cone width locally around the chosen horizon, not from unrelated
    # vertices elsewhere in the polygon.
    window = max(20.0, length * 0.12)
    cross = [abs(c) for a, c in cone_xy if abs(a - length) <= window]
    if len(cross) < 2:
        cross = [abs(c) for a, c in cone_xy if length * 0.82 <= a <= length * 1.18]
    if not cross:
        return None
    front_half = max(rear_half * 3.0, min(600.0, max(cross)))

    rear_left = nhc_latlon_from_xy(center_lat, center_lon, px * rear_half, py * rear_half)
    rear_right = nhc_latlon_from_xy(center_lat, center_lon, -px * rear_half, -py * rear_half)
    front_left = nhc_latlon_from_xy(center_lat, center_lon, ex + px * front_half, ey + py * front_half)
    front_right = nhc_latlon_from_xy(center_lat, center_lon, ex - px * front_half, ey - py * front_half)
    ring = [rear_left, front_left, front_right, rear_right, rear_left]

    segments = []
    for hour in (24, 48, 72):
        if hour > end_hour:
            continue
        if hour in by_hour:
            plat, plon, _ = by_hour[hour]
            x, y = nhc_xy_miles(center_lat, center_lon, plat, plon)
            along = max(0.0, min(length, x * ux + y * uy))
        else:
            along = length * (float(hour) / float(end_hour))
        frac = max(0.0, min(1.0, along / length))
        half = rear_half + (front_half - rear_half) * frac
        cx, cy = ux * along, uy * along
        left = nhc_latlon_from_xy(center_lat, center_lon, cx + px * half, cy + py * half)
        right = nhc_latlon_from_xy(center_lat, center_lon, cx - px * half, cy - py * half)
        segments.append({"hour": hour, "left": left, "right": right, "center": nhc_latlon_from_xy(center_lat, center_lon, cx, cy)})
    return {
        "ring": ring, "segments": segments, "end_hour": end_hour,
        "rear_half_width_miles": rear_half, "front_half_width_miles": front_half,
        "front_center": (end_lat, end_lon), "cone_ring_vertices": len(selected_ring),
    }

def nhc_cone_segment_to_cot(storm: Dict[str, Any], segment: Dict[str, Any], stale_seconds: int) -> Optional[str]:
    left, right = segment.get("left"), segment.get("right")
    center = segment.get("center")
    hour = int(segment.get("hour") or 0)
    if not left or not right or not center or hour <= 0:
        return None
    sid = nhc_storm_id(storm)
    uid = nhc_canonical_uid(storm, "CONE-SEGMENT", {"properties": {"forecastHour": hour}}, 0)
    t, stale = cot_stale_time(max(300, stale_seconds))
    test_sample = bool_env(str(storm.get("testSample", "false")))
    links = f'<link point="{left[0]:.7f},{left[1]:.7f}"/><link point="{right[0]:.7f},{right[1]:.7f}"/>'
    remarks = f"NOAA NHC forecast timing crossbar\nStorm: {nhc_storm_name(storm)}\nForecast lead: {hour} hours"
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="u-d-f" how="h-g-i-g-o" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{center[0]:.7f}" lon="{center[1]:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail><contact callsign="{xml_attr(("TEST " if test_sample else "") + "NHC " + str(hour) + "h")}"/>'
        f'<remarks>{xml_text(remarks)}</remarks><strokeColor value="{xml_attr(NHC_CONE_SEGMENT_ARGB)}"/><strokeWeight value="2.0"/>'
        f'<strokeStyle value="dashed"/><fillColor value="0"/><labels_on value="true"/><archive value="false"/>{links}'
        f'<takgateway_external source="nhc_tropical" adapter="nhc-currentstorms" storm_id="{xml_attr(sid)}" product="forecast-cone-segment" forecast_hour="{hour}"/>'
        f'</detail></event>'
    )

def nhc_track_line_to_cot(storm: Dict[str, Any], points: List[Tuple[float, float]], stale_seconds: int) -> Optional[str]:
    # v81 design: suppress the forecast track line. Forecast points plus the
    # light-purple cone are cleaner in ATAK and avoid clutter over the ocean.
    return None


def nhc_cone_to_cot(storm: Dict[str, Any], ring: List[Tuple[float, float]], stale_seconds: int, part_index: int = 0, metadata: Optional[Dict[str, Any]] = None) -> Optional[str]:
    # i142: ring is expected to be the four-corner trapezoid plus closure.
    simplified, original = simplify_ring_for_cot(ring, max_vertices=8)
    if len(simplified) < 4:
        return None
    closed = list(simplified)
    if closed[0] != closed[-1]:
        closed.append(closed[0])
    # Enforce a true quadrilateral after closure.
    unique = []
    for pt in closed[:-1]:
        if not unique or pt != unique[-1]:
            unique.append(pt)
    if len(unique) != 4:
        return None
    closed = unique + [unique[0]]
    rep = ring_representative_point(unique) or unique[0]
    sid = nhc_storm_id(storm)
    uid = nhc_canonical_uid(storm, "CONE", {"properties": {"forecastHour": int((metadata or {}).get("end_hour") or 0)}}, part_index, "TRAPEZOID")
    t, stale = cot_stale_time(max(300, stale_seconds))
    fill_argb = signed_argb_with_alpha(NHC_CONE_STROKE_ARGB, NHC_CONE_FILL_ALPHA)
    links = "".join(f'<link point="{lat:.7f},{lon:.7f}"/>' for lat, lon in closed)
    test_sample = bool_env(str(storm.get("testSample", "false")))
    metadata = metadata or {}
    end_hour = int(metadata.get("end_hour") or 0)
    rear_width = float(metadata.get("rear_half_width_miles") or 0.0) * 2.0
    front_width = float(metadata.get("front_half_width_miles") or 0.0) * 2.0
    remarks = (
        f"NOAA NHC Forecast Movement Area - 4-sided trapezoid\n"
        f"{'TEST SAMPLE - NOT REAL\n' if test_sample else ''}"
        f"Storm: {nhc_storm_name(storm)}\nStorm ID: {sid}\n"
        f"Forecast horizon: {end_hour} hours\nRear width: {rear_width:.0f} mi\nFront width: {front_width:.0f} mi\n"
        f"Axis/timing and uncertainty derived from official NHC forecast-track and cone products. "
        f"This is a TAK Gateway simplified display, not the official NHC cone geometry."
    )
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="u-d-f" how="h-g-i-g-o" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{rep[0]:.7f}" lon="{rep[1]:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail><contact callsign="{xml_attr(safe_short_text(("TEST " if test_sample else "") + "NHC Forecast Area: " + nhc_storm_name(storm), 64))}"/>'
        f'<remarks>{xml_text(remarks)}</remarks><strokeColor value="{xml_attr(NHC_CONE_STROKE_ARGB)}"/><strokeWeight value="3.0"/>'
        f'<strokeStyle value="solid"/><fillColor value="{xml_attr(fill_argb)}"/><labels_on value="false"/><archive value="false"/>{links}'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="nhc_tropical" adapter="nhc-currentstorms" storm_id="{xml_attr(sid)}" product="forecast-cone-trapezoid" vertices="4" forecast_hour="{end_hour}"/>'
        f'</detail></event>'
    )

def nhc_toa_feature_label(feature: Dict[str, Any], fallback: str = "") -> str:
    props = feature.get("properties") or {}
    text = first_text(props, "name", "Name", "DATELBL", "FLDATELBL", "validTime", "ValidTime", "time", "Time")
    text = re.sub(r"<[^>]+>", " ", str(text or fallback))
    text = re.sub(r"\s+", " ", text).strip()
    return safe_short_text(text, 56)


def nhc_toa_polygon_to_cot(storm: Dict[str, Any], feature: Dict[str, Any], band_index: int,
                           band_count: int, stale_seconds: int) -> Optional[str]:
    ring = list(feature.get("points") or [])
    if len(ring) < 3:
        return None
    coordinated = bool((feature.get("properties") or {}).get("coordinatedGeometry"))
    if coordinated and len(ring) <= 240:
        simplified, original = list(ring), max(0, len(ring) - (1 if ring and ring[0] == ring[-1] else 0))
    else:
        simplified, original = simplify_ring_for_cot(ring, max_vertices=240 if coordinated else 120)
    if len(simplified) < 3:
        return None
    closed = list(simplified)
    if closed[0] != closed[-1]:
        closed.append(closed[0])
    style = feature.get("style") or {}
    rgb = style.get("poly_rgb") or style.get("line_rgb")
    if rgb is None:
        palette_index = min(len(NHC_TOA_FALLBACK_RGB) - 1,
                            int(round((band_index / max(1, band_count - 1)) * (len(NHC_TOA_FALLBACK_RGB) - 1))))
        rgb = NHC_TOA_FALLBACK_RGB[palette_index]
    stroke_argb = nhc_rgb_to_signed_argb(int(rgb), NHC_TOA_STROKE_ALPHA)
    fill_argb = nhc_rgb_to_signed_argb(int(rgb), NHC_TOA_FILL_ALPHA)
    sid = nhc_storm_id(storm)
    label = nhc_toa_feature_label(feature, f"Arrival band {band_index + 1}")
    uid = nhc_canonical_uid(storm, "ARRIVAL-BAND", feature, band_index)
    t, stale = cot_stale_time(max(300, stale_seconds))
    rep = ring_representative_point(simplified) or simplified[0]
    links = "".join(f'<link point="{lat:.7f},{lon:.7f}"/>' for lat, lon in closed)
    remarks = (
        f"NOAA NHC Earliest Reasonable Arrival of Tropical-Storm-Force Winds\n"
        f"Storm: {nhc_storm_name(storm)}\nStorm ID: {sid}\n"
        f"Band: {label}\nFill transparency: 80%\n"
        f"Source: NOAA NHC official earliest-reasonable-arrival GIS product"
    )
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="u-d-f" how="h-g-i-g-o" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{rep[0]:.7f}" lon="{rep[1]:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail><contact callsign="{xml_attr(safe_short_text("NHC Arrival: " + nhc_storm_name(storm), 64))}"/>'
        f'<remarks>{xml_text(remarks)}</remarks><strokeColor value="{xml_attr(stroke_argb)}"/><strokeWeight value="2.3"/>'
        f'<strokeStyle value="solid"/><fillColor value="{xml_attr(fill_argb)}"/><labels_on value="false"/><archive value="false"/>{links}'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="nhc_tropical" adapter="nhc-currentstorms" storm_id="{xml_attr(sid)}" product="arrival-time-band" band_index="{band_index}" transparency_percent="80" vertices="{len(closed)}" original_vertices="{original}"/>'
        f'</detail></event>'
    )


def nhc_toa_contour_to_cot(storm: Dict[str, Any], feature: Dict[str, Any], contour_index: int,
                           stale_seconds: int) -> Optional[str]:
    points = list(feature.get("points") or [])
    if len(points) < 2:
        return None
    simplified, original = simplify_ring_for_cot(points, max_vertices=80)
    if len(simplified) < 2:
        simplified = points[:80]
    label = nhc_toa_feature_label(feature, f"Arrival contour {contour_index + 1}")
    # Skip generic support-line names that add no useful timing information.
    low = label.lower()
    if not label or low in ("line", "linestring", "contour"):
        return None
    style = feature.get("style") or {}
    rgb = style.get("line_rgb")
    if rgb is None:
        rgb = 0x202020
    stroke_argb = nhc_rgb_to_signed_argb(int(rgb), 245)
    sid = nhc_storm_id(storm)
    uid = nhc_canonical_uid(storm, "ARRIVAL-CONTOUR", feature, contour_index)
    t, stale = cot_stale_time(max(300, stale_seconds))
    mid = simplified[len(simplified)//2]
    links = "".join(f'<link point="{lat:.7f},{lon:.7f}"/>' for lat, lon in simplified)
    remarks = (
        f"NOAA NHC Earliest Reasonable Arrival Time Contour\n"
        f"Storm: {nhc_storm_name(storm)}\nStorm ID: {sid}\nTime: {label}\n"
        f"Source: NOAA NHC official earliest-reasonable-arrival GIS product"
    )
    return (
        f'<event version="2.0" uid="{xml_attr(uid)}" type="u-d-f" how="h-g-i-g-o" time="{t}" start="{t}" stale="{stale}">'
        f'<point lat="{mid[0]:.7f}" lon="{mid[1]:.7f}" hae="0.0" ce="9999999" le="9999999"/>'
        f'<detail><contact callsign="{xml_attr(label)}"/><remarks>{xml_text(remarks)}</remarks>'
        f'<strokeColor value="{xml_attr(stroke_argb)}"/><strokeWeight value="2.0"/><strokeStyle value="solid"/>'
        f'<fillColor value="0"/><labels_on value="true"/><archive value="false"/>{links}'
        f'<takv device="TAK Gateway" platform="TAK Gateway" version="i194"/>'
        f'<takgateway_external source="nhc_tropical" adapter="nhc-currentstorms" storm_id="{xml_attr(sid)}" product="arrival-time-contour" contour_index="{contour_index}" original_vertices="{original}"/>'
        f'</detail></event>'
    )


def nhc_sort_toa_polygons(features: List[Dict[str, Any]], center_lat: float, center_lon: float) -> List[Dict[str, Any]]:
    """Sort outer-to-inner so nested translucent bands remain legible in ATAK."""
    scored = []
    for feat in features:
        ring = feat.get("points") or []
        area = nhc_ring_area_xy(center_lat, center_lon, ring) if len(ring) >= 3 else 0.0
        scored.append((-area, nhc_toa_feature_label(feat), feat))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored]



def nhc_feature_center(feature: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    pts = list(feature.get("points") or [])
    if not pts:
        return None
    if len(pts) == 1:
        return float(pts[0][0]), float(pts[0][1])
    lat = sum(float(p[0]) for p in pts) / len(pts)
    lon = sum(float(p[1]) for p in pts) / len(pts)
    return lat, lon


def nhc_ring_radius_miles(center_lat: float, center_lon: float, ring: List[Tuple[float, float]]) -> float:
    vals = [haversine_miles(center_lat, center_lon, float(lat), float(lon)) for lat, lon in ring]
    vals = [v for v in vals if v > 0]
    if not vals:
        return 0.0
    vals.sort()
    return vals[min(len(vals) - 1, int(round((len(vals) - 1) * 0.80)))]


def nhc_build_arrival_swath_fallback(
    storm: Dict[str, Any],
    center_lat: float,
    center_lon: float,
    forecast_features: List[Dict[str, Any]],
    wind_ring_candidates: Dict[int, List[Tuple[int, List[Tuple[float, float]], str]]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Build smooth rounded arrival-time bands from official NHC inputs.

    NHC arrival-time KMZ products may be image overlays rather than directly
    publishable vector polygons.  This ATAK renderer therefore uses the official
    advisory forecast positions and official 34-kt wind-radius geometry to make
    circular-buffer bands.  Each successive band is the newly reached portion
    of a cumulative union of overlapping circles, producing rounded ends and
    curved sides rather than trapezoids or straight-edged cells.
    """
    nodes: List[Dict[str, Any]] = []
    for feat in forecast_features:
        hour = nhc_forecast_hour(feat)
        pts = list(feat.get("points") or [])
        if hour is None or not pts or hour < 0 or hour > 120:
            continue
        nodes.append({"hour": int(hour), "lat": float(pts[0][0]), "lon": float(pts[0][1]), "feature": feat})
    if not any(n["hour"] == 0 for n in nodes):
        nodes.append({"hour": 0, "lat": float(center_lat), "lon": float(center_lon), "feature": {"properties": {"name": "Current"}}})

    unique: Dict[int, Dict[str, Any]] = {}
    for node in sorted(nodes, key=lambda n: n["hour"]):
        unique.setdefault(node["hour"], node)
    nodes = [unique[h] for h in sorted(unique) if h in (0, 12, 24, 36, 48, 60, 72, 96, 120)]
    if len(nodes) < 2:
        return [], []

    radii_by_hour: Dict[int, float] = {}
    for hour, ring, _source in wind_ring_candidates.get(34, []):
        if len(ring) < 3:
            continue
        clat = sum(float(p[0]) for p in ring) / len(ring)
        clon = sum(float(p[1]) for p in ring) / len(ring)
        radius = nhc_ring_radius_miles(clat, clon, ring)
        if radius > 0:
            radii_by_hour[int(hour)] = max(radii_by_hour.get(int(hour), 0.0), radius)

    def radius_for(hour: int) -> float:
        available = sorted(radii_by_hour)
        if hour in radii_by_hour:
            return max(22.0, min(350.0, radii_by_hour[hour]))
        if available:
            nearest = min(available, key=lambda h: abs(h - hour))
            base = radii_by_hour[nearest]
            growth = max(0, hour - nearest) * 0.65
        else:
            base = 34.0
            growth = hour * 0.65
        # Increasing radius reflects expanding forecast uncertainty while the
        # base remains tied to official 34-kt radii whenever available.
        return max(22.0, min(350.0, base + growth))

    for node in nodes:
        node["radius"] = radius_for(int(node["hour"]))
        node["x"], node["y"] = nhc_xy_miles(center_lat, center_lon, node["lat"], node["lon"])

    # Local helper: polygonal circle in tangent-plane miles.
    def circle_polygon(x: float, y: float, radius: float, steps: int = 40):
        ring = [
            (x + radius * math.cos((2.0 * math.pi * i) / steps),
             y + radius * math.sin((2.0 * math.pi * i) / steps))
            for i in range(steps)
        ]
        return ShapelyPolygon(ring) if SHAPELY_AVAILABLE and ShapelyPolygon is not None else ring

    # Bands are generated from the storm core outward, while the shared palette
    # is declared outer-to-core. Reverse it here so the core is dark red and
    # the outer bands progress through yellow into light/medium/dark blue.
    palette = list(reversed(NHC_TOA_FALLBACK_RGB))
    bands: List[Dict[str, Any]] = []
    contours: List[Dict[str, Any]] = []

    # The accumulated arrival swath starts with the current (0-hour) circular
    # footprint. Earlier releases used this as a subtraction mask only, leaving
    # an unfilled hole around the current storm position. Publish it explicitly
    # as the first band, without altering the downstream forecast geometry.
    current = nodes[0]
    current_xy = circle_polygon(current["x"], current["y"], current["radius"])
    if SHAPELY_AVAILABLE and ShapelyPolygon is not None and isinstance(current_xy, ShapelyPolygon):
        current_ring_xy = list(current_xy.exterior.coords)
    else:
        current_ring_xy = list(current_xy)
    current_ring = [
        nhc_latlon_from_xy(center_lat, center_lon, float(x), float(y))
        for x, y in current_ring_xy
    ]
    if current_ring and current_ring[0] != current_ring[-1]:
        current_ring.append(current_ring[0])
    if len(current_ring) >= 4:
        bands.append({
            "kind": "polygon", "points": current_ring,
            "properties": {
                "name": "Current (0h)", "forecastHour": 0,
                "derivedFrom": "official-track-and-34kt-radii-rounded-buffers",
                "currentStormFootprint": True,
            },
            "style": {"poly_rgb": palette[0], "line_rgb": palette[0], "line_width": 2.0},
            "source_url": "derived:official-nhc-track-and-radii-rounded-buffers",
            "product_hint": "arrival_time",
        })

    def local_rings_from_geometry(geom: Any) -> List[List[Tuple[float, float]]]:
        """Extract local tangent-plane (x, y) rings without lat/lon swapping."""
        rings: List[List[Tuple[float, float]]] = []
        if geom is None or getattr(geom, "is_empty", True):
            return rings
        if ShapelyPolygon is not None and isinstance(geom, ShapelyPolygon):
            coords = [(float(x), float(y)) for x, y, *_rest in list(geom.exterior.coords)]
            if len(coords) >= 4:
                rings.append(coords)
            return rings
        if ShapelyMultiPolygon is not None and isinstance(geom, ShapelyMultiPolygon):
            for part in sorted(list(geom.geoms), key=lambda g: getattr(g, "area", 0.0), reverse=True):
                rings.extend(local_rings_from_geometry(part))
            return rings
        if ShapelyGeometryCollection is not None and isinstance(geom, ShapelyGeometryCollection):
            for part in sorted(list(geom.geoms), key=lambda g: getattr(g, "area", 0.0), reverse=True):
                rings.extend(local_rings_from_geometry(part))
        return rings

    if SHAPELY_AVAILABLE and shapely_unary_union is not None and ShapelyPolygon is not None:
        cumulative = circle_polygon(nodes[0]["x"], nodes[0]["y"], nodes[0]["radius"])
        previous = cumulative
        for i in range(len(nodes) - 1):
            a, b = nodes[i], nodes[i + 1]
            dx, dy = b["x"] - a["x"], b["y"] - a["y"]
            distance = math.hypot(dx, dy)
            samples = max(2, int(math.ceil(distance / 12.0)))
            additions = []
            for sample in range(1, samples + 1):
                f = sample / samples
                x = a["x"] + dx * f
                y = a["y"] + dy * f
                radius = float(a["radius"]) + (float(b["radius"]) - float(a["radius"])) * f
                additions.append(circle_polygon(x, y, radius))
            cumulative = shapely_unary_union([previous] + additions)
            band_geom = cumulative.difference(previous)
            ring_sets = local_rings_from_geometry(band_geom)
            if not ring_sets:
                ring_sets = local_rings_from_geometry(cumulative)
            # Keep the largest connected portion.  Normal forecast spacing makes
            # the circles overlap, so this is ordinarily the only component.
            ring_sets.sort(key=lambda ring: abs(nhc_ring_area_xy(center_lat, center_lon, [
                nhc_latlon_from_xy(center_lat, center_lon, float(x), float(y)) for x, y in ring
            ])), reverse=True)
            if ring_sets:
                xy_ring = ring_sets[0]
                latlon_ring = [nhc_latlon_from_xy(center_lat, center_lon, float(x), float(y)) for x, y in xy_ring]
                if latlon_ring and latlon_ring[0] != latlon_ring[-1]:
                    latlon_ring.append(latlon_ring[0])
                end_hour = int(b["hour"])
                label = f"+{end_hour} h"
                rgb = palette[min(i, len(palette) - 1)]
                bands.append({
                    "kind": "polygon", "points": latlon_ring,
                    "properties": {"name": label, "forecastHour": end_hour, "derivedFrom": "official-track-and-34kt-radii-rounded-buffers"},
                    "style": {"poly_rgb": rgb, "line_rgb": rgb, "line_width": 2.0},
                    "source_url": "derived:official-nhc-track-and-radii-rounded-buffers", "product_hint": "arrival_time",
                })
            previous = cumulative

            # Curved transverse contour centered on the official forecast point.
            prev_node = nodes[max(0, i)]
            next_node = nodes[min(len(nodes) - 1, i + 2)]
            tx, ty = next_node["x"] - prev_node["x"], next_node["y"] - prev_node["y"]
            mag = math.hypot(tx, ty) or 1.0
            tx, ty = tx / mag, ty / mag
            px, py = -ty, tx
            radius = float(b["radius"])
            contour_xy = []
            for j in range(13):
                u = -1.0 + (2.0 * j / 12.0)
                # A shallow forward bow resembles the curved NHC arrival-time
                # contours while remaining clearly transverse to the track.
                bow = (1.0 - u * u) * radius * 0.14
                contour_xy.append((b["x"] + px * radius * u + tx * bow,
                                   b["y"] + py * radius * u + ty * bow))
            contour_points = [nhc_latlon_from_xy(center_lat, center_lon, x, y) for x, y in contour_xy]
            contours.append({
                "kind": "line", "points": contour_points,
                "properties": {"name": f"+{int(b['hour'])} h", "forecastHour": int(b["hour"]), "derivedFrom": "official-track-and-34kt-radii-rounded-buffers"},
                "style": {"line_rgb": 0x202020, "line_width": 2.0},
                "source_url": "derived:official-nhc-track-and-radii-rounded-buffers", "product_hint": "arrival_time",
            })
        return bands, contours

    # Dependency-safe fallback: rounded variable-width cells made from sampled
    # semicircular end caps.  This keeps the design curved even without Shapely.
    for i in range(len(nodes) - 1):
        a, b = nodes[i], nodes[i + 1]
        dx, dy = b["x"] - a["x"], b["y"] - a["y"]
        mag = math.hypot(dx, dy) or 1.0
        angle = math.atan2(dy, dx)
        pts_xy: List[Tuple[float, float]] = []
        for j in range(17):
            theta = angle + math.pi / 2.0 + math.pi * j / 16.0
            pts_xy.append((a["x"] + a["radius"] * math.cos(theta), a["y"] + a["radius"] * math.sin(theta)))
        for j in range(17):
            theta = angle - math.pi / 2.0 + math.pi * j / 16.0
            pts_xy.append((b["x"] + b["radius"] * math.cos(theta), b["y"] + b["radius"] * math.sin(theta)))
        latlon_ring = [nhc_latlon_from_xy(center_lat, center_lon, x, y) for x, y in pts_xy]
        latlon_ring.append(latlon_ring[0])
        end_hour = int(b["hour"])
        rgb = palette[min(i, len(palette) - 1)]
        bands.append({
            "kind": "polygon", "points": latlon_ring,
            "properties": {"name": f"+{end_hour} h", "forecastHour": end_hour, "derivedFrom": "official-track-rounded-caps-no-shapely"},
            "style": {"poly_rgb": rgb, "line_rgb": rgb, "line_width": 2.0},
            "source_url": "derived:official-track-rounded-caps-no-shapely", "product_hint": "arrival_time",
        })
        px, py = -dy / mag, dx / mag
        contour = [
            nhc_latlon_from_xy(center_lat, center_lon, b["x"] + px * b["radius"] * u, b["y"] + py * b["radius"] * u)
            for u in (-1.0, -0.75, -0.5, -0.25, 0.0, 0.25, 0.5, 0.75, 1.0)
        ]
        contours.append({
            "kind": "line", "points": contour,
            "properties": {"name": f"+{end_hour} h", "forecastHour": end_hour, "derivedFrom": "official-track-rounded-caps-no-shapely"},
            "style": {"line_rgb": 0x202020, "line_width": 2.0},
            "source_url": "derived:official-track-rounded-caps-no-shapely", "product_hint": "arrival_time",
        })
    return bands, contours


def nhc_reconcile_arrival_geometry_set(
    bands: List[Dict[str, Any]], contours: List[Dict[str, Any]],
    center_lat: float, center_lon: float,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """Normalize one advisory's complete rounded swath as a coordinated set.

    Successive bands are clipped against the already accepted inner geometry so
    they share exact seams and cannot retain overlapping advisory cells. Rings
    are closed, ordered by forecast hour, and validated before any CoT is sent.
    """
    ordered = sorted(
        [dict(feature) for feature in bands],
        key=lambda feature: (nhc_forecast_hour(feature) if nhc_forecast_hour(feature) is not None else 9999, nhc_toa_feature_label(feature)),
    )
    normalized: List[Dict[str, Any]] = []
    diagnostics: Dict[str, Any] = {
        "valid": True, "bands_input": len(bands), "bands_output": 0,
        "self_intersections": 0, "overlap_area_sq_miles": 0.0,
        "forecast_hours": [], "geometry_engine": "shapely" if SHAPELY_AVAILABLE else "coordinate-only",
        "maximum_seam_gap_miles": 0.0, "rings_reoriented": 0,
    }
    occupied = None
    accepted_polygons: List[Any] = []
    for index, feature in enumerate(ordered):
        ring = [(float(lat), float(lon)) for lat, lon in list(feature.get("points") or [])]
        if len(ring) < 3:
            diagnostics["valid"] = False
            continue
        # Remove consecutive duplicates and close the ring.
        clean: List[Tuple[float, float]] = []
        for point in ring:
            if not clean or point != clean[-1]:
                clean.append(point)
        if clean and clean[0] != clean[-1]:
            clean.append(clean[0])
        if len(clean) < 4:
            diagnostics["valid"] = False
            continue
        hour = nhc_forecast_hour(feature)
        if hour is not None:
            diagnostics["forecast_hours"].append(int(hour))
        if SHAPELY_AVAILABLE and ShapelyPolygon is not None and shapely_unary_union is not None:
            xy = [nhc_xy_miles(center_lat, center_lon, lat, lon) for lat, lon in clean]
            polygon = ShapelyPolygon(xy)
            if not polygon.is_valid:
                diagnostics["self_intersections"] += 1
                polygon = polygon.buffer(0)
            if polygon.is_empty:
                diagnostics["valid"] = False
                continue
            if occupied is not None:
                seam_gap = float(getattr(polygon, "distance", lambda _x: 0.0)(occupied) or 0.0)
                diagnostics["maximum_seam_gap_miles"] = max(float(diagnostics.get("maximum_seam_gap_miles") or 0.0), seam_gap)
                if seam_gap > 1.0:
                    diagnostics["valid"] = False
                overlap = polygon.intersection(occupied)
                diagnostics["overlap_area_sq_miles"] += float(getattr(overlap, "area", 0.0) or 0.0)
                polygon = polygon.difference(occupied)
            if polygon.is_empty:
                diagnostics["valid"] = False
                continue
            if ShapelyMultiPolygon is not None and isinstance(polygon, ShapelyMultiPolygon):
                polygon = max(list(polygon.geoms), key=lambda geom: getattr(geom, "area", 0.0))
            elif ShapelyGeometryCollection is not None and isinstance(polygon, ShapelyGeometryCollection):
                candidates = [geom for geom in polygon.geoms if ShapelyPolygon is not None and isinstance(geom, ShapelyPolygon)]
                if not candidates:
                    diagnostics["valid"] = False
                    continue
                polygon = max(candidates, key=lambda geom: getattr(geom, "area", 0.0))
            coords = [(float(x), float(y)) for x, y, *_rest in list(polygon.exterior.coords)]
            clean = [nhc_latlon_from_xy(center_lat, center_lon, x, y) for x, y in coords]
            occupied = polygon if occupied is None else shapely_unary_union([occupied, polygon])
            accepted_polygons.append(polygon)
        # Normalize exterior rings to counter-clockwise orientation in the local
        # tangent plane so every advisory uses the same TAK polygon ordering.
        orient_xy = [nhc_xy_miles(center_lat, center_lon, lat, lon) for lat, lon in clean]
        signed_area = 0.0
        for pos in range(len(orient_xy) - 1):
            x1, y1 = orient_xy[pos]
            x2, y2 = orient_xy[pos + 1]
            signed_area += x1 * y2 - x2 * y1
        if signed_area < 0.0:
            clean = list(reversed(clean))
            diagnostics["rings_reoriented"] += 1
        if clean and clean[0] != clean[-1]:
            clean.append(clean[0])
        props = dict(feature.get("properties") or {})
        props["coordinatedGeometry"] = True
        props["coordinatedIndex"] = index
        feature["properties"] = props
        feature["points"] = clean
        normalized.append(feature)

    # Pairwise overlap check after reconciliation. Numerical seam contact is fine;
    # positive-area overlap above a tiny tolerance is not.
    if accepted_polygons:
        residual = 0.0
        for i, left in enumerate(accepted_polygons):
            for right in accepted_polygons[i + 1:]:
                residual += float(getattr(left.intersection(right), "area", 0.0) or 0.0)
        diagnostics["residual_overlap_area_sq_miles"] = residual
        if residual > 0.05:
            diagnostics["valid"] = False
    diagnostics["bands_output"] = len(normalized)
    diagnostics["forecast_hours"] = sorted(set(diagnostics["forecast_hours"]))

    normalized_contours: List[Dict[str, Any]] = []
    seen_hours: set[Any] = set()
    for index, feature in enumerate(sorted(
        [dict(item) for item in contours],
        key=lambda item: (nhc_forecast_hour(item) if nhc_forecast_hour(item) is not None else 9999, nhc_toa_feature_label(item)),
    )):
        points = [(float(lat), float(lon)) for lat, lon in list(feature.get("points") or [])]
        if len(points) < 2:
            continue
        hour = nhc_forecast_hour(feature)
        key = hour if hour is not None else nhc_toa_feature_label(feature).lower()
        if key in seen_hours:
            continue
        seen_hours.add(key)
        props = dict(feature.get("properties") or {})
        props["coordinatedGeometry"] = True
        props["coordinatedIndex"] = index
        feature["properties"] = props
        feature["points"] = points
        normalized_contours.append(feature)
    diagnostics["contours_output"] = len(normalized_contours)
    return normalized, normalized_contours, diagnostics


def nhc_points_match_range(points: List[Tuple[float, float]], center_lat: float, center_lon: float, range_miles: float) -> Tuple[bool, Optional[float]]:
    nearest = None
    for lat, lon in points:
        dist = haversine_miles(center_lat, center_lon, lat, lon)
        if nearest is None or dist < nearest:
            nearest = dist
        if dist <= range_miles:
            return True, dist
    return False, nearest


def process_nhc_tropical(cfg: Dict[str, str]) -> Dict[str, Any]:
    prefix = "EXTSRC_NHC"
    ensure_runtime_dirs()
    NHC_STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    NHC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    requested_range = float_value(cfg.get(f"{prefix}_RANGE_MILES", "1500"), 1500.0, 0.0)
    range_miles = requested_range
    update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "10", "0"))
    stale_seconds = duration_seconds(cfg, prefix, "STALE", ("0", "12", "0")) or 43200
    max_storms = int_value(cfg.get(f"{prefix}_MAX_STORMS", "10"), 10, 1)
    max_features = int_value(cfg.get(f"{prefix}_MAX_FEATURES", "500"), 500, 1)
    enabled_basins = nhc_enabled_basin_codes(cfg)
    products = nhc_enabled_products(cfg)
    test_mode = nhc_test_mode_enabled(cfg)
    center_lat, center_lon, center_source = resolve_adsb_center(source_id="nhc")
    test_center_lat, test_center_lon, test_center_source = nhc_test_center_from_cfg(cfg, center_lat, center_lon, center_source)
    result: Dict[str, Any] = {
        "adapter_live": True,
        "api_url": NHC_CURRENT_STORMS_URL,
        "state": "fetching",
        "message": "Fetching NOAA NHC active tropical cyclones.",
        "last_fetch": now_iso(),
        "next_update_seconds": max(60, update_seconds or 600),
        "center_source_used": center_source,
        "range_miles_used": range_miles,
        "enabled_basins": enabled_basins,
        "enabled_products": products,
        "test_mode": test_mode,
        "test_center_mode": cfg.get("EXTSRC_NHC_TEST_CENTER_MODE", "priority_center"),
        "test_center_source": test_center_source if test_mode else "",
        "test_center_lat": test_center_lat if test_mode else None,
        "test_center_lon": test_center_lon if test_mode else None,
        "test_mode_warning": "NHC Simulation Mode publishes clearly marked synthetic NOT REAL features only." if test_mode else "",
        "max_storms": max_storms,
        "max_features": max_features,
        "active_storm_count": 0,
        "storms_after_basin_filter": 0,
        "storms_in_range": 0,
        "product_urls_checked": 0,
        "kml_features_parsed": 0,
        "center_points_published": 0,
        "forecast_points_published": 0,
        "track_lines_published": 0,
        "cone_polygons_published": 0,
        "wind_radii_polygons_published": 0,
        "arrival_time_polygons_published": 0,
        "arrival_time_contours_published": 0,
        "features_published": 0,
        "send_errors": 0,
        "last_success": "",
        "last_error": "",
        "storms": [],
    }
    if not any(products.values()):
        result["state"] = "ok-no-products"
        result["message"] = "NOAA NHC Tropical Cyclones is enabled, but all NHC products are disabled."
        update_external_uid_registry("nhc_tropical", [], cfg, result)
        atomic_write_json(NHC_STATUS_FILE, result)
        return result
    if test_mode:
        if test_center_lat is None or test_center_lon is None or range_miles <= 0:
            result["state"] = "test-sample-no-center"
            result["message"] = "NHC Simulation Mode is enabled, but the selected simulation center is invalid or unavailable."
            atomic_write_json(NHC_STATUS_FILE, result)
            return result
        center_lat, center_lon, center_source = test_center_lat, test_center_lon, test_center_source
        result["center_source_used"] = center_source
        result["center_lat"] = center_lat
        result["center_lon"] = center_lon
        result["api_url"] = "bundled:tak-gateway-nhc-test-sample"
        result["state"] = "test-sample-active"
        result["message"] = "NOAA NHC Simulation Mode active: publishing synthetic NOT REAL center/forecast-points/cone/wind-radii features near the selected simulation center."
        data = {"activeStorms": [nhc_test_sample_storm(center_lat, center_lon)]}
    else:
        if center_lat is None or center_lon is None or range_miles <= 0:
            result["state"] = "no-center"
            result["message"] = "No EUD priority-chain or fallback center is available yet; NHC tropical cyclone products were not fetched."
            atomic_write_json(NHC_STATUS_FILE, result)
            return result
        result["center_lat"] = center_lat
        result["center_lon"] = center_lon
        try:
            data = http_get_json(NHC_CURRENT_STORMS_URL, timeout=30.0, user_agent=NWS_USER_AGENT, accept="application/json, */*;q=0.8")
        except Exception as exc:
            result["state"] = "error"
            result["last_error"] = str(exc)
            result["message"] = f"NOAA NHC fetch failed: {exc}"
            atomic_write_json(NHC_STATUS_FILE, result)
            return result
    cleanup_state = maybe_run_nhc_lifecycle_cleanup(cfg)
    result["lifecycle_migration"] = cleanup_state
    storms = data.get("activeStorms") if isinstance(data, dict) else []
    if not isinstance(storms, list):
        storms = []
    result["active_storm_count"] = len(storms)
    if not storms:
        result["state"] = "ok-no-active-storms"
        result["message"] = "NOAA NHC reports no active tropical cyclones. Enable NHC Simulation Mode in the GUI to publish clearly marked synthetic NOT REAL center/forecast-points/cone/wind-radii features."
        result["last_success"] = now_iso()
        update_external_uid_registry("nhc_tropical", [], cfg, result)
        atomic_write_json(NHC_STATUS_FILE, result)
        return result
    candidates: List[Tuple[float, Dict[str, Any], Optional[float], Optional[float]]] = []
    for storm in storms:
        if not isinstance(storm, dict):
            continue
        basin = nhc_basin_code(storm)
        if basin and enabled_basins and basin not in enabled_basins:
            continue
        result["storms_after_basin_filter"] += 1
        lat, lon = nhc_storm_lat_lon(storm)
        dist = None
        if lat is not None and lon is not None:
            dist = haversine_miles(center_lat, center_lon, lat, lon)
            if dist <= range_miles:
                candidates.append((dist, storm, lat, lon))
            else:
                # Still allow product geometry to pull the storm into range later.
                candidates.append((dist, storm, lat, lon))
        else:
            candidates.append((999999.0, storm, None, None))
    candidates.sort(key=lambda item: item[0])
    published = 0
    send_errors: List[str] = []
    live_state_items: List[Dict[str, Any]] = []
    current_records: List[Dict[str, Any]] = []
    storms_status: List[Dict[str, Any]] = []
    for dist, storm, lat, lon in candidates[:max_storms]:
        storm_status: Dict[str, Any] = {
            "id": nhc_storm_id(storm),
            "name": nhc_storm_name(storm),
            "basin": nhc_basin_code(storm),
            "classification": nhc_classification(storm),
            "test_sample": bool_env(str(storm.get("testSample", "false"))),
            "distance_miles": None if dist >= 999998 else round(dist, 1),
            "center_published": False,
            "forecast_points_published": 0,
            "track_lines_published": 0,
            "cone_polygons_published": 0,
            "wind_radii_polygons_published": 0,
            "arrival_time_polygons_published": 0,
            "arrival_time_contours_published": 0,
            "wind_radii_available": {},
            "product_urls": [],
            "errors": [],
        }
        center_in_range = lat is not None and lon is not None and dist <= range_miles
        any_in_range = bool(center_in_range)
        # Live CurrentStorms.json may omit center coordinates and wind radii.
        # Defer center and wind publication until official linked products are parsed.
        wind_radii: Dict[int, Dict[str, float]] = nhc_extract_wind_radii(storm) if (lat is not None and lon is not None) else {}

        urls = nhc_find_urls(storm)
        checked_for_storm = 0
        all_track_points: List[Tuple[float, float]] = []
        forecast_features: List[Dict[str, Any]] = []
        official_cone_rings: List[List[Tuple[float, float]]] = []
        arrival_time_polygons: List[Dict[str, Any]] = []
        arrival_time_contours: List[Dict[str, Any]] = []
        wind_ring_candidates: Dict[int, List[Tuple[int, List[Tuple[float, float]], str]]] = {34: [], 50: [], 64: []}
        seen_forecast_points: set[Tuple[int, int]] = set()
        seen_forecast_hours: set[int] = set()
        seen_cone_signatures: set[str] = set()
        for url, label in urls:
            hint = nhc_product_hint(url, label)
            if hint == "best_track":
                # Historical best-track products are not forecast points and would
                # clutter the live advisory with old positions.
                continue
            if hint in ("cone", "arrival_time") and not products.get("cone"):
                continue
            # Track points and wind-radii products are also internal inputs for
            # the arrival-swath fallback. They may be fetched when the visible
            # Track/Wind Radii toggles are off, but are not published unless the
            # corresponding product toggle is enabled.
            if hint == "track" and not (products.get("track") or products.get("cone")):
                continue
            if hint == "wind_radii" and not (products.get("wind_radii") or products.get("cone")):
                continue
            if hint == "unknown" and not (products.get("track") or products.get("cone") or products.get("wind_radii")):
                continue
            checked_for_storm += 1
            if checked_for_storm > NHC_MAX_PRODUCT_URLS_PER_STORM or published >= max_features:
                break
            result["product_urls_checked"] += 1
            storm_status["product_urls"].append({"url": url, "hint": hint, "label": label})
            try:
                raw = nhc_fetch_bytes(url)
                feats = nhc_parse_kml_or_kmz(raw, url, hint)
                result["kml_features_parsed"] += len(feats)
            except Exception as exc:
                log(f"NHC product fetch/parse error {url}: {exc}")
                storm_status["errors"].append(f"{url}: {exc}")
                continue
            for feat in feats:
                if published >= max_features:
                    break
                feature_hint = str(feat.get("product_hint") or hint)
                # A member-specific classification is authoritative; never let
                # geometry from another NHC product family enter this branch.
                if feature_hint != hint:
                    continue
                kind = feat.get("kind")
                pts = feat.get("points") or []
                if not pts:
                    continue
                if hint == "arrival_time" and products.get("cone"):
                    match, _d2 = nhc_points_match_range(pts, center_lat, center_lon, range_miles)
                    if not match:
                        continue
                    any_in_range = True
                    if kind == "polygon":
                        arrival_time_polygons.append(feat)
                    elif kind == "line":
                        arrival_time_contours.append(feat)
                    continue
                if hint == "wind_radii" and kind in ("polygon", "line") and (products.get("wind_radii") or products.get("cone")):
                    source_text = (str(label) + " " + str(url) + " " + nhc_feature_text(feat)).lower()
                    ring = list(pts)
                    if kind == "line" and len(ring) >= 3 and ring[0] != ring[-1]:
                        ring.append(ring[0])
                    if len(ring) < 3:
                        continue
                    match, _d2, _reason = ring_matches_range(ring, center_lat, center_lon, range_miles)
                    if not match:
                        continue
                    threshold = nhc_wind_threshold_from_feature(feat)
                    if threshold not in (34, 50, 64):
                        continue
                    hour = nhc_forecast_hour(feat)
                    # Initial radii products often omit TAU; treat them as current-hour geometry.
                    if hour is None:
                        hour = 0 if "initial" in nhc_feature_text(feat).lower() else 999
                    wind_ring_candidates[threshold].append((int(hour), ring, str(feat.get("source_url") or url)))
                    any_in_range = True
                elif hint == "cone" and kind in ("polygon", "line") and products.get("cone"):
                    ring = list(pts)
                    if kind == "line" and len(ring) >= 3 and ring[0] != ring[-1]:
                        ring.append(ring[0])
                    if len(ring) < 3:
                        continue
                    match, _d2, _reason = ring_matches_range(ring, center_lat, center_lon, range_miles)
                    if not match:
                        continue
                    any_in_range = True
                    sig = ";".join(f"{p[0]:.3f},{p[1]:.3f}" for p in ring[::max(1, len(ring)//12)][:12])
                    if sig not in seen_cone_signatures:
                        seen_cone_signatures.add(sig)
                        official_cone_rings.append(ring)
                elif hint == "track" and kind == "line" and (products.get("track") or products.get("cone")):
                    match, d2 = nhc_points_match_range(pts, center_lat, center_lon, range_miles)
                    if not match:
                        continue
                    any_in_range = True
                    all_track_points.extend(pts)
                    if products.get("track"):
                        cot = nhc_track_line_to_cot(storm, pts, stale_seconds)
                        if cot:
                            ok, msg = send_external_cot(cot, cfg)
                            if ok:
                                published += 1
                                result["track_lines_published"] += 1
                                storm_status["track_lines_published"] += 1
                            else:
                                send_errors.append(msg)
                                storm_status["errors"].append(msg)
                elif hint == "track" and kind == "point" and (products.get("track") or products.get("cone")):
                    hour = nhc_forecast_hour(feat)
                    if hour is None or hour not in (0, 12, 24, 36, 48, 60, 72, 96, 120):
                        continue
                    match, d2 = nhc_points_match_range(pts, center_lat, center_lon, range_miles)
                    if not match:
                        continue
                    any_in_range = True
                    point_key = (int(round(float(pts[0][0]) * 100000)), int(round(float(pts[0][1]) * 100000)))
                    if point_key in seen_forecast_points or hour in seen_forecast_hours:
                        continue
                    seen_forecast_points.add(point_key)
                    seen_forecast_hours.add(hour)
                    all_track_points.extend(pts[:1])
                    forecast_features.append(feat)
                    if products.get("track"):
                        cot = nhc_track_point_to_cot(storm, feat, len(forecast_features) - 1, stale_seconds, d2)
                        if cot:
                            ok, msg = send_external_cot(cot, cfg)
                            if ok:
                                published += 1
                                result["forecast_points_published"] += 1
                                storm_status["forecast_points_published"] += 1
                                register_external_uid(current_records, f"{nhc_storm_id(storm)}:forecast-point:{nhc_semantic_slot(feat, len(forecast_features)-1)}", extract_cot_uid(cot))
                            else:
                                send_errors.append(msg)
                                storm_status["errors"].append(msg)
        # Recover the live center from the earliest official forecast point when
        # CurrentStorms.json does not include coordinates.
        if (lat is None or lon is None) and forecast_features:
            ordered = sorted(
                forecast_features,
                key=lambda feat: (0 if nhc_forecast_hour(feat) == 0 else 1, nhc_forecast_hour(feat) if nhc_forecast_hour(feat) is not None else 9999),
            )
            first_pts = ordered[0].get("points") or []
            if first_pts:
                lat, lon = float(first_pts[0][0]), float(first_pts[0][1])
                dist = haversine_miles(center_lat, center_lon, lat, lon)
                center_in_range = dist <= range_miles
                storm_status["distance_miles"] = round(dist, 1)
                storm_status["center_source"] = "official-forecast-point"

        if products.get("center") and center_in_range and lat is not None and lon is not None and published < max_features:
            cot = nhc_center_to_cot(storm, lat, lon, stale_seconds, dist)
            ok, msg = send_external_cot(cot, cfg)
            if ok:
                published += 1
                result["center_points_published"] += 1
                storm_status["center_published"] = True
                register_external_uid(current_records, f"{nhc_storm_id(storm)}:center", extract_cot_uid(cot))
            else:
                send_errors.append(msg)
                storm_status["errors"].append(msg)

        # i150: render one consistent rounded/circular ATAK swath from official
        # forecast positions and 34-kt radii.  This intentionally replaces the
        # earlier straight-edged cells and also normalizes raster or inconsistent
        # vector arrival products into the approved circular-band presentation.
        arrival_geometry_source = "official-vector-kmz"
        if products.get("cone") and forecast_features and lat is not None and lon is not None:
            rounded_bands, rounded_contours = nhc_build_arrival_swath_fallback(
                storm, float(lat), float(lon), forecast_features, wind_ring_candidates
            )
            if rounded_bands:
                arrival_time_polygons, arrival_time_contours, geometry_validation = nhc_reconcile_arrival_geometry_set(
                    rounded_bands, rounded_contours, float(lat), float(lon)
                )
                storm_status["arrival_geometry_validation"] = geometry_validation
                arrival_geometry_source = "official-track-and-34kt-radii-rounded-buffers"
                any_in_range = True
        elif products.get("cone") and not arrival_time_polygons:
            arrival_geometry_source = "unavailable"

        if products.get("cone") and arrival_time_polygons:
            if not storm_status.get("arrival_geometry_validation"):
                arrival_time_polygons, arrival_time_contours, geometry_validation = nhc_reconcile_arrival_geometry_set(
                    arrival_time_polygons, arrival_time_contours, float(lat if lat is not None else center_lat), float(lon if lon is not None else center_lon)
                )
                storm_status["arrival_geometry_validation"] = geometry_validation
            geometry_validation = storm_status.get("arrival_geometry_validation") or {}
            if not bool(geometry_validation.get("valid", False)):
                storm_status["errors"].append(
                    "NHC arrival swath withheld: coordinated advisory geometry failed seam, overlap, or ring validation."
                )
                arrival_time_polygons = []
                arrival_time_contours = []
            ordered_bands = sorted(arrival_time_polygons, key=lambda feat: (nhc_forecast_hour(feat) if nhc_forecast_hour(feat) is not None else 9999, nhc_toa_feature_label(feat)))
            band_count = len(ordered_bands)
            for band_index, feat in enumerate(ordered_bands):
                if published >= max_features:
                    break
                cot = nhc_toa_polygon_to_cot(storm, feat, band_index, band_count, stale_seconds)
                if not cot:
                    continue
                ok, msg = send_external_cot(cot, cfg)
                if ok:
                    published += 1
                    result["arrival_time_polygons_published"] += 1
                    result["cone_polygons_published"] += 1
                    storm_status["arrival_time_polygons_published"] += 1
                    storm_status["cone_polygons_published"] += 1
                    register_external_uid(current_records, f"{nhc_storm_id(storm)}:arrival-band:{nhc_semantic_slot(feat, band_index)}", extract_cot_uid(cot))
                else:
                    send_errors.append(msg)
                    storm_status["errors"].append(msg)
            seen_labels = set()
            for contour_index, feat in enumerate(arrival_time_contours):
                if published >= max_features:
                    break
                label = nhc_toa_feature_label(feat)
                key = label.lower()
                if not key or key in seen_labels:
                    continue
                seen_labels.add(key)
                cot = nhc_toa_contour_to_cot(storm, feat, contour_index, stale_seconds)
                if not cot:
                    continue
                ok, msg = send_external_cot(cot, cfg)
                if ok:
                    published += 1
                    result["arrival_time_contours_published"] += 1
                    storm_status["arrival_time_contours_published"] += 1
                    register_external_uid(current_records, f"{nhc_storm_id(storm)}:arrival-contour:{nhc_semantic_slot(feat, contour_index)}", extract_cot_uid(cot))
                else:
                    send_errors.append(msg)
                    storm_status["errors"].append(msg)
            storm_status["arrival_time_swath"] = {
                "source": arrival_geometry_source,
                "fill_transparency_percent": 80,
                "polygons": storm_status["arrival_time_polygons_published"],
                "contours": storm_status["arrival_time_contours_published"],
            }
        elif products.get("cone"):
            storm_status["errors"].append("NHC arrival swath unavailable: no vector arrival polygons and insufficient official track/radii data for fallback geometry.")

        # Forecast track lines remain intentionally suppressed in i150.
        if any_in_range:
            result["storms_in_range"] += 1
        storms_status.append(storm_status)
    result["storms"] = storms_status
    result["features_published"] = published
    result["send_errors"] = len(send_errors)
    if send_errors:
        result["registry_cleanup_deferred"] = True
        result["registry_cleanup_reason"] = "One or more NHC CoT sends failed; prior advisory registry retained until a complete publish succeeds."
    else:
        update_external_uid_registry("nhc_tropical", current_records, cfg, result)
    if send_errors:
        result["last_error"] = "; ".join(send_errors[:3])
        result["state"] = "error" if published == 0 else "degraded"
        result["message"] = f"NOAA NHC fetched {len(storms)} active storm(s); published {published} feature(s), {len(send_errors)} send error(s)."
    elif published > 0:
        result["state"] = "test-sample-publishing" if test_mode else "publishing"
        if test_mode:
            result["message"] = f"NOAA NHC Simulation Mode published {published} clearly marked synthetic NOT REAL feature(s)."
        else:
            result["message"] = (
                f"NOAA NHC fetched {len(storms)} active storm(s); published {published} feature(s): "
                f"{result['center_points_published']} center, {result['forecast_points_published']} forecast point(s), "
                f"{result['arrival_time_polygons_published']} arrival-time band(s), "
                f"{result['arrival_time_contours_published']} arrival-time contour(s)."
            )
        result["last_success"] = now_iso()
    else:
        result["state"] = "test-sample-no-features" if test_mode else "ok-no-publishable-products"
        result["message"] = (
            "NOAA NHC Simulation Mode is active, but no synthetic arrival swath could be produced."
            if test_mode else
            f"NOAA NHC fetched {len(storms)} active storm(s), but no publishable vector arrival geometry or official-track/radii fallback geometry was produced."
        )
        result["last_success"] = now_iso()
    atomic_write_json(NHC_STATUS_FILE, result)
    return result

def maybe_consume_nws_rebuild_request() -> None:
    if not NWS_REBUILD_REQUEST_FILE.exists():
        return
    try:
        payload = read_json(NWS_REBUILD_REQUEST_FILE, {})
    except Exception:
        payload = {}
    try:
        NWS_REBUILD_REQUEST_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    _NEXT_FETCH.pop("nws_alerts", None)
    _FORCED_FETCH_REASON["nws_alerts"] = str(
        payload.get("reason") or "configuration-change"
    )


def maybe_run_live_sources(cfg: Dict[str, str]) -> None:
    maybe_consume_nws_rebuild_request()
    if not bool_env(cfg.get("EXTERNAL_SOURCES_ENABLE", "false")):
        return
    maybe_run_legacy_external_cleanup(cfg)
    if bool_env(cfg.get("EXTSRC_USGS_EARTHQUAKES_ENABLE", "false")):
        prefix = "EXTSRC_USGS_EARTHQUAKES"
        update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "5", "0"))
        interval = max(60, update_seconds or 300)
        now = time.time()
        if now >= _NEXT_FETCH.get("usgs_earthquakes", 0.0):
            fetch_reason = "service-start" if "usgs_earthquakes" not in _NEXT_FETCH else "scheduled-interval"
            fetch_started_at = now_iso()
            cycle_started_monotonic = time.monotonic()
            _NEXT_FETCH["usgs_earthquakes"] = now + interval
            try:
                result = process_usgs_earthquakes(cfg)
            except Exception as exc:
                result = {
                    "state": "error",
                    "message": f"USGS Earthquakes adapter error: {exc}",
                    "last_fetch": now_iso(),
                    "last_error": str(exc),
                    "next_update_seconds": interval,
                    "adapter_live": True,
                }
                log(f"USGS Earthquakes adapter error: {exc}")
            result["fetch_reason"] = fetch_reason
            result["fetch_started_at"] = fetch_started_at
            cycle_completed_at = now_iso()
            result["fetch_completed_at"] = cycle_completed_at
            result["cycle_started_at"] = fetch_started_at
            result["cycle_completed_at"] = cycle_completed_at
            result["total_cycle_duration_seconds"] = round(max(0.0, time.monotonic() - cycle_started_monotonic), 3)
            _RUNTIME_STATE["usgs_earthquakes"] = result
    if bool_env(cfg.get("EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE", "false")):
        prefix = "EXTSRC_NIFC_FIRE_PERIMETERS"
        update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "15", "0"))
        interval = max(60, update_seconds or 900)
        now = time.time()
        if now >= _NEXT_FETCH.get("nifc_fire_perimeters", 0.0):
            fetch_reason = "service-start" if "nifc_fire_perimeters" not in _NEXT_FETCH else "scheduled-interval"
            fetch_started_at = now_iso()
            cycle_started_monotonic = time.monotonic()
            _NEXT_FETCH["nifc_fire_perimeters"] = now + interval
            try:
                result = process_nifc_fire_perimeters(cfg)
            except Exception as exc:
                result = {
                    "state": "error",
                    "message": f"NIFC adapter error: {exc}",
                    "last_fetch": now_iso(),
                    "last_error": str(exc),
                    "next_update_seconds": interval,
                    "adapter_live": True,
                }
                log(f"NIFC adapter error: {exc}")
            result["fetch_reason"] = fetch_reason
            result["fetch_started_at"] = fetch_started_at
            cycle_completed_at = now_iso()
            result["fetch_completed_at"] = cycle_completed_at
            result["cycle_started_at"] = fetch_started_at
            result["cycle_completed_at"] = cycle_completed_at
            result["total_cycle_duration_seconds"] = round(max(0.0, time.monotonic() - cycle_started_monotonic), 3)
            _RUNTIME_STATE["nifc_fire_perimeters"] = result
    if bool_env(cfg.get("EXTSRC_NASA_FIRMS_ENABLE", "false")):
        prefix = "EXTSRC_NASA_FIRMS"
        update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "15", "0"))
        interval = max(60, update_seconds or 900)
        now = time.time()
        if now >= _NEXT_FETCH.get("nasa_firms", 0.0):
            fetch_reason = "service-start" if "nasa_firms" not in _NEXT_FETCH else "scheduled-interval"
            fetch_started_at = now_iso()
            cycle_started_monotonic = time.monotonic()
            _NEXT_FETCH["nasa_firms"] = now + interval
            try:
                result = process_nasa_firms(cfg)
            except Exception as exc:
                result = {
                    "state": "error",
                    "message": f"NASA FIRMS adapter error: {exc}",
                    "last_fetch": now_iso(),
                    "last_error": str(exc),
                    "next_update_seconds": interval,
                    "adapter_live": True,
                }
                log(f"NASA FIRMS adapter error: {exc}")
            result["fetch_reason"] = fetch_reason
            result["fetch_started_at"] = fetch_started_at
            cycle_completed_at = now_iso()
            result["fetch_completed_at"] = cycle_completed_at
            result["cycle_started_at"] = fetch_started_at
            result["cycle_completed_at"] = cycle_completed_at
            result["total_cycle_duration_seconds"] = round(max(0.0, time.monotonic() - cycle_started_monotonic), 3)
            _RUNTIME_STATE["nasa_firms"] = result
    if bool_env(cfg.get("EXTSRC_AIS_VESSELS_ENABLE", "false")):
        prefix = "EXTSRC_AIS_VESSELS"
        update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "5", "0"))
        interval = max(60, update_seconds or 300)
        now = time.time()
        if now >= _NEXT_FETCH.get("ais_vessels", 0.0):
            fetch_reason = "service-start" if "ais_vessels" not in _NEXT_FETCH else "scheduled-interval"
            fetch_started_at = now_iso()
            cycle_started_monotonic = time.monotonic()
            try:
                result = process_ais_vessels(cfg)
            except Exception as exc:
                failure = ais_record_connection_failure(exc, duration_seconds(cfg, prefix, "STALE", ("0", "0", "10")) or 600)
                result = {
                    "state": "error",
                    "message": str(failure.get("diagnostic_message") or f"AIS Vessels adapter error: {exc}"),
                    "diagnostic_message": str(failure.get("diagnostic_message") or ""),
                    "last_fetch": now_iso(),
                    "last_attempt": str(failure.get("last_attempt") or now_iso()),
                    "last_successful_connection": str(failure.get("last_successful_connection") or ""),
                    "next_retry_at": str(failure.get("next_retry_at") or ""),
                    "retry_delay_seconds": int(failure.get("retry_delay_seconds") or interval),
                    "retry_backoff_attempt": int(failure.get("consecutive_failures") or 1),
                    "last_error": str(failure.get("last_error") or str(exc)),
                    "last_error_class": str(failure.get("last_error_class") or "adapter-error"),
                    "cached_vessels_count": int(failure.get("cached_count") or 0),
                    "cached_vessels_retained": bool(failure.get("cached_retained")),
                    "cached_vessels_retained_until": str(failure.get("cached_retained_until") or ""),
                    "next_update_seconds": int(failure.get("retry_delay_seconds") or interval),
                    "adapter_live": True,
                }
                log(f"AIS Vessels adapter error: {exc}")
            retry_delay = int(result.get("retry_delay_seconds") or interval)
            _NEXT_FETCH["ais_vessels"] = now + max(60, retry_delay)
            result["next_update_seconds"] = max(60, retry_delay)
            result["fetch_reason"] = fetch_reason
            result["fetch_started_at"] = fetch_started_at
            cycle_completed_at = now_iso()
            result["fetch_completed_at"] = cycle_completed_at
            result["cycle_started_at"] = fetch_started_at
            result["cycle_completed_at"] = cycle_completed_at
            result["total_cycle_duration_seconds"] = round(max(0.0, time.monotonic() - cycle_started_monotonic), 3)
            _RUNTIME_STATE["ais_vessels"] = result
    if bool_env(cfg.get("EXTSRC_NHC_ENABLE", "false")):
        prefix = "EXTSRC_NHC"
        update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "10", "0"))
        interval = max(60, update_seconds or 600)
        now = time.time()
        if now >= _NEXT_FETCH.get("nhc_tropical", 0.0):
            fetch_reason = "service-start" if "nhc_tropical" not in _NEXT_FETCH else "scheduled-interval"
            fetch_started_at = now_iso()
            cycle_started_monotonic = time.monotonic()
            _NEXT_FETCH["nhc_tropical"] = now + interval
            try:
                result = process_nhc_tropical(cfg)
            except Exception as exc:
                result = {
                    "state": "error",
                    "message": f"NOAA NHC adapter error: {exc}",
                    "last_fetch": now_iso(),
                    "last_error": str(exc),
                    "next_update_seconds": interval,
                    "adapter_live": True,
                }
                log(f"NOAA NHC adapter error: {exc}")
                try:
                    NHC_STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_json(NHC_STATUS_FILE, result)
                except Exception:
                    pass
            result["fetch_reason"] = fetch_reason
            result["fetch_started_at"] = fetch_started_at
            cycle_completed_at = now_iso()
            result["fetch_completed_at"] = cycle_completed_at
            result["cycle_started_at"] = fetch_started_at
            result["cycle_completed_at"] = cycle_completed_at
            result["total_cycle_duration_seconds"] = round(max(0.0, time.monotonic() - cycle_started_monotonic), 3)
            _RUNTIME_STATE["nhc_tropical"] = result
    # i179 startup order: run CPU-heavy NWS after lighter sources.
    if bool_env(cfg.get("EXTSRC_NWS_ALERTS_ENABLE", "false")):
        cleanup = maybe_run_nws_pre_v45_cleanup(cfg)
        prefix = "EXTSRC_NWS_ALERTS"
        update_seconds = duration_seconds(cfg, prefix, "UPDATE", ("0", "0", "5", "0"))
        interval = max(30, update_seconds or 300)
        now = time.time()
        if now >= _NEXT_FETCH.get("nws_alerts", 0.0):
            fetch_reason = _FORCED_FETCH_REASON.pop("nws_alerts", "") or (
                "service-start" if "nws_alerts" not in _NEXT_FETCH else "scheduled-interval"
            )
            fetch_started_at = now_iso()
            cycle_started_monotonic = time.monotonic()
            raster_profile = nws_raster_fabric_profile(
                cfg.get("EXTSRC_NWS_ALERTS_RASTER_CELL_METERS", str(NWS_RASTER_FABRIC_DEFAULT_OUTPUT_CELL_METERS))
            )
            polygon_extent_mode = normalize_nws_polygon_extent_mode(
                cfg.get("EXTSRC_NWS_ALERTS_POLYGON_EXTENT_MODE", NWS_POLYGON_EXTENT_CLIP_RANGE)
            )
            polygon_extent_label = (
                "Clip to Range"
                if polygon_extent_mode == NWS_POLYGON_EXTENT_CLIP_RANGE
                else "Full Original Shape"
            )
            _NEXT_FETCH["nws_alerts"] = now + interval
            private_status = get_geos314_runtime().status()
            _RUNTIME_STATE["nws_alerts"] = {
                "state": "fetching",
                "message": (
                    "Fetching active NWS alerts; configured raster cell size "
                    f"{int(raster_profile['output_cell_meters_int'])} m; "
                    f"polygon extent {polygon_extent_label}."
                ),
                "last_fetch": fetch_started_at,
                "fetch_reason": fetch_reason,
                "fetch_started_at": fetch_started_at,
                "next_update_seconds": interval,
                "adapter_live": True,
                "coverage_pipeline": nws_coverage_pipeline_name(polygon_extent_mode),
                "coverage_polygon_extent_mode": polygon_extent_mode,
                "coverage_polygon_extent_label": polygon_extent_label,
                "coverage_full_original_shape": polygon_extent_mode == NWS_POLYGON_EXTENT_FULL_ORIGINAL,
                "coverage_clean_applied": False,
                "coverage_simplify_applied": False,
                "coverage_raster_fabric_output_cell_meters": float(raster_profile["output_cell_meters"]),
                "coverage_raster_fabric_base_cell_meters": float(raster_profile["base_cell_meters"]),
                "coverage_raster_fabric_supersample": int(raster_profile["supersample"]),
                "coverage_raster_fabric_gaussian_sigma": float(raster_profile["gaussian_sigma"]),
                "coverage_raster_fabric_profile_label": str(raster_profile["label"]),
                "coverage_raster_fabric_relative_workload_percent": float(raster_profile["relative_workload_percent"]),
                **nws_private_geos_status_fields(private_status),
                "shapely_available": bool(SHAPELY_AVAILABLE),
                "shapely_version": SHAPELY_VERSION,
                "geos_version": SHAPELY_GEOS_VERSION,
            }
            if private_status.get("error"):
                _RUNTIME_STATE["nws_alerts"]["coverage_private_geos_error"] = safe_short_text(
                    private_status.get("error"), 240
                )
            try:
                atomic_write_json(EXTERNAL_STATUS, build_status(cfg))
            except Exception:
                pass
            try:
                result = process_nws_alerts(cfg)
            except Exception as exc:
                result = {
                    "state": "error",
                    "message": f"NWS adapter error: {exc}",
                    "last_fetch": now_iso(),
                    "last_error": str(exc),
                    "next_update_seconds": interval,
                    "adapter_live": True,
                }
                log(f"NWS adapter error: {exc}")
            result["uid_generation"] = "V45"
            result["legacy_pre_v45_cleanup_completed"] = bool(cleanup.get("completed"))
            result["legacy_pre_v45_cleanup_uids_seen"] = int(cleanup.get("uids_seen") or 0)
            result["legacy_pre_v45_cleanup_deletes_sent"] = int(cleanup.get("deletes_sent") or 0)
            result["legacy_pre_v45_cleanup_delete_errors"] = int(cleanup.get("delete_errors") or 0)
            result["fetch_reason"] = fetch_reason
            result["fetch_started_at"] = fetch_started_at
            cycle_completed_at = now_iso()
            result["fetch_completed_at"] = cycle_completed_at
            result["cycle_started_at"] = fetch_started_at
            result["cycle_completed_at"] = cycle_completed_at
            result["total_cycle_duration_seconds"] = round(max(0.0, time.monotonic() - cycle_started_monotonic), 3)
            _RUNTIME_STATE["nws_alerts"] = result

SOURCE_WORKER_SPECS: Dict[str, Dict[str, Any]] = {
    "usgs_earthquakes": {"env": "EXTSRC_USGS_EARTHQUAKES_ENABLE", "prefix": "EXTSRC_USGS_EARTHQUAKES", "defaults": ("0", "0", "5", "0"), "fallback": 300, "minimum": 60, "deadline": 120, "label": "USGS Earthquakes"},
    "nws_alerts": {"env": "EXTSRC_NWS_ALERTS_ENABLE", "prefix": "EXTSRC_NWS_ALERTS", "defaults": ("0", "0", "5", "0"), "fallback": 300, "minimum": 30, "deadline": 600, "label": "NWS Weather Alerts"},
    "nifc_fire_perimeters": {"env": "EXTSRC_NIFC_FIRE_PERIMETERS_ENABLE", "prefix": "EXTSRC_NIFC_FIRE_PERIMETERS", "defaults": ("0", "0", "15", "0"), "fallback": 900, "minimum": 60, "deadline": 300, "label": "NIFC Fire Perimeters"},
    "nasa_firms": {"env": "EXTSRC_NASA_FIRMS_ENABLE", "prefix": "EXTSRC_NASA_FIRMS", "defaults": ("0", "0", "15", "0"), "fallback": 900, "minimum": 60, "deadline": 180, "label": "NASA FIRMS Heat Detections"},
    "ais_vessels": {"env": "EXTSRC_AIS_VESSELS_ENABLE", "prefix": "EXTSRC_AIS_VESSELS", "defaults": ("0", "0", "5", "0"), "fallback": 300, "minimum": 60, "deadline": 180, "label": "AIS Vessels"},
    "nhc_tropical": {"env": "EXTSRC_NHC_ENABLE", "prefix": "EXTSRC_NHC", "defaults": ("0", "0", "10", "0"), "fallback": 600, "minimum": 60, "deadline": 180, "label": "NOAA NHC Tropical Cyclones"},
}


def source_worker_interval(cfg: Dict[str, str], source_id: str) -> int:
    spec = SOURCE_WORKER_SPECS[source_id]
    configured = duration_seconds(cfg, spec["prefix"], "UPDATE", spec["defaults"])
    return max(int(spec["minimum"]), int(configured or spec["fallback"]))



def source_worker_deadline(source_id: str) -> int:
    spec = SOURCE_WORKER_SPECS[source_id]
    return max(30, int(spec.get("deadline") or 180))

def _seed_worker_statuses_from_legacy_status() -> None:
    EXTERNAL_WORKER_DIR.mkdir(parents=True, exist_ok=True)
    legacy = read_json(EXTERNAL_STATUS, {})
    rows = legacy.get("sources") if isinstance(legacy, dict) else []
    by_id = {str(row.get("id") or ""): row for row in rows or [] if isinstance(row, dict)}
    for source_id in SOURCE_WORKER_SPECS:
        path = source_worker_status_path(source_id)
        if path.exists():
            continue
        row = by_id.get(source_id)
        if not isinstance(row, dict):
            continue
        if row.get("fetch_completed_at") or row.get("last_success") or row.get("last_fetch"):
            atomic_write_json(path, {
                "source_id": source_id,
                "refreshing": False,
                "last_completed": dict(row),
                "migrated_from_shared_status_at": now_iso(),
            })


def _mark_source_refresh_started(source_id: str, reason: str, due_epoch: float) -> None:
    path = source_worker_status_path(source_id)
    payload = read_json(path, {})
    if not isinstance(payload, dict):
        payload = {}
    started_epoch = time.time()
    payload.update({
        "source_id": source_id,
        "refreshing": True,
        "refresh_state": "fetching",
        "refresh_message": f"{SOURCE_WORKER_SPECS[source_id]['label']} refresh is running in an isolated worker.",
        "refresh_started_at": now_iso(),
        "refresh_updated_at": now_iso(),
        "refresh_reason": reason,
        "queue_delay_seconds": round(max(0.0, started_epoch - float(due_epoch or started_epoch)), 3),
        "worker_pid": 0,
        "last_refresh_error": "",
        "refresh_failed_at": "",
    })
    atomic_write_json(path, payload)


def _finalize_source_worker_status(source_id: str, result: Dict[str, Any]) -> None:
    path = source_worker_status_path(source_id)
    payload = read_json(path, {})
    if not isinstance(payload, dict):
        payload = {}
    retain_previous = bool(result.get("last_known_good_retained")) or str(result.get("state") or "") == "error" or bool(result.get("registry_cleanup_skipped_for_coverage_failure"))
    previous = payload.get("last_completed") if isinstance(payload.get("last_completed"), dict) else {}
    payload.update({
        "source_id": source_id,
        "refreshing": False,
        "refresh_state": "",
        "refresh_message": "",
        "refresh_updated_at": now_iso(),
        "worker_pid": os.getpid(),
        "last_attempt": dict(result),
    })
    if retain_previous and previous:
        payload["last_refresh_error"] = str(result.get("last_error") or result.get("message") or "refresh failed")
        payload["refresh_failed_at"] = str(result.get("fetch_completed_at") or now_iso())
        payload["last_completed_retained"] = True
    else:
        payload["last_completed"] = dict(result)
        payload["last_refresh_error"] = ""
        payload["refresh_failed_at"] = ""
        payload["last_completed_retained"] = False
    atomic_write_json(path, payload)


def _run_source_adapter(source_id: str, cfg: Dict[str, str]) -> Dict[str, Any]:
    interval = source_worker_interval(cfg, source_id)
    if source_id == "usgs_earthquakes":
        return process_usgs_earthquakes(cfg)
    if source_id == "nifc_fire_perimeters":
        return process_nifc_fire_perimeters(cfg)
    if source_id == "nasa_firms":
        return process_nasa_firms(cfg)
    if source_id == "ais_vessels":
        try:
            return process_ais_vessels(cfg)
        except Exception as exc:
            failure = ais_record_connection_failure(exc, duration_seconds(cfg, "EXTSRC_AIS_VESSELS", "STALE", ("0", "0", "10")) or 600)
            return {
                "state": "error",
                "message": str(failure.get("diagnostic_message") or f"AIS Vessels adapter error: {exc}"),
                "diagnostic_message": str(failure.get("diagnostic_message") or ""),
                "last_fetch": now_iso(),
                "last_attempt": str(failure.get("last_attempt") or now_iso()),
                "last_successful_connection": str(failure.get("last_successful_connection") or ""),
                "next_retry_at": str(failure.get("next_retry_at") or ""),
                "retry_delay_seconds": int(failure.get("retry_delay_seconds") or interval),
                "retry_backoff_attempt": int(failure.get("consecutive_failures") or 1),
                "last_error": str(failure.get("last_error") or str(exc)),
                "last_error_class": str(failure.get("last_error_class") or "adapter-error"),
                "cached_vessels_count": int(failure.get("cached_count") or 0),
                "cached_vessels_retained": bool(failure.get("cached_retained")),
                "cached_vessels_retained_until": str(failure.get("cached_retained_until") or ""),
                "next_update_seconds": int(failure.get("retry_delay_seconds") or interval),
                "adapter_live": True,
            }
    if source_id == "nhc_tropical":
        return process_nhc_tropical(cfg)
    if source_id == "nws_alerts":
        cleanup = maybe_run_nws_pre_v45_cleanup(cfg)
        result = process_nws_alerts(cfg)
        result["uid_generation"] = "V45"
        result["legacy_pre_v45_cleanup_completed"] = bool(cleanup.get("completed"))
        result["legacy_pre_v45_cleanup_uids_seen"] = int(cleanup.get("uids_seen") or 0)
        result["legacy_pre_v45_cleanup_deletes_sent"] = int(cleanup.get("deletes_sent") or 0)
        result["legacy_pre_v45_cleanup_delete_errors"] = int(cleanup.get("delete_errors") or 0)
        return result
    raise ValueError(f"unsupported external source worker: {source_id}")


def _ais_provider_subscription(provider: str, cfg: Dict[str, str], bbox: List[List[List[float]]]) -> Dict[str, Any]:
    if provider == "aisstream":
        return {"APIKey": str(cfg.get("EXTSRC_AIS_VESSELS_API_KEY") or ""),
                "BoundingBoxes": bbox, "FilterMessageTypes": AISSTREAM_FILTER_MESSAGE_TYPES}
    # Open Waters v1 expects [south,west,north,east] and supports snapshot replay.
    return {"type": "subscribe", "bbox": [[float(pair[0][0]), float(pair[0][1]), float(pair[1][0]), float(pair[1][1])] for pair in bbox],
            "snapshot": True}


def _ais_inbound(provider: str, message: Dict[str, Any], fusion: AisFusionState) -> None:
    if provider == "openwaters":
        if message.get("type") == "error":
            raise RuntimeError("Open Waters subscription rejected: " + safe_short_text(message.get("error"), 160))
        if message.get("type") != "event":
            return
        msg_type = str(message.get("msg_type") or "")
        mmsi = valid_mmsi(message.get("mmsi"))
        if not mmsi:
            return
        raw = message.get("message") if isinstance(message.get("message"), dict) else {}
        # Static messages can include cached lat/lon; never treat them as a new fix.
        raw = dict(raw)
        if msg_type in POSITION_TYPES:
            raw.setdefault("Latitude", message.get("lat"))
            raw.setdefault("Longitude", message.get("lon"))
        envelope = {"MessageType": msg_type, "Message": {msg_type: raw},
                    "MetaData": {"MMSI": mmsi, "time_utc": message.get("time")}}
        upstream = str(message.get("source") or "")
        when = event_epoch(message.get("time"), time.time())
    else:
        envelope = message
        meta = message.get("MetaData") if isinstance(message.get("MetaData"), dict) else {}
        msg_type = str(message.get("MessageType") or "")
        when = event_epoch(first_text(meta, "time_utc", "Time_UTC", "Timestamp", "timestamp"), time.time())
        upstream = "aisstream"
    static = aisstream_extract_static_data(envelope)
    vessel = aisstream_extract_vessel(envelope)
    if static or vessel:
        fusion.absorb(provider, vessel, static, when, msg_type, upstream=upstream)


def _ais_single_provider_worker(provider: str, fusion: AisFusionState, cfg: Dict[str, str], bbox: List[List[List[float]]],
                                stop: threading.Event, mode: str) -> None:
    failures = 0
    window = min(3600, max(5, int_value(cfg.get("EXTSRC_AIS_VESSELS_COLLECTION_WINDOW_SECONDS", "45"), 45, 5)))
    delay_interval = max(30, duration_seconds(cfg, "EXTSRC_AIS_VESSELS", "UPDATE", ("0", "0", "5", "0")) or 300)
    while not stop.is_set():
        if provider == "aisstream" and not str(cfg.get("EXTSRC_AIS_VESSELS_API_KEY") or "").strip():
            fusion.source_state(provider, connected=False, state="missing-api-key", last_error="AISstream API key is not configured")
            stop.wait(10)
            continue
        host, path = (AISSTREAM_HOST, AISSTREAM_PATH) if provider == "aisstream" else (OPENWATERS_WS_HOST, OPENWATERS_WS_PATH)
        headers = {}
        if provider == "openwaters" and str(cfg.get("EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN") or "").strip():
            headers["Authorization"] = "Bearer " + str(cfg["EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN"]).strip()
        ws = None
        try:
            fusion.source_state(provider, state="connecting", connected=False, last_error="", next_retry_at="")
            ws = SimpleAisWebSocket(host, path, headers=headers)
            ws.send_json(_ais_provider_subscription(provider, cfg, bbox))
            failures = 0
            started = time.monotonic()
            fusion.source_state(provider, connected=True, state="connected", last_connected=now_iso(), last_error="")
            last_ping = time.monotonic()
            while not stop.is_set():
                if mode == "timed" and time.monotonic()-started >= window:
                    break
                try:
                    decoded = ws.receive_json()
                except socket.timeout:
                    if time.monotonic()-last_ping > 25:
                        ws.send(9, os.urandom(4))
                        last_ping = time.monotonic()
                    continue
                if isinstance(decoded, dict):
                    _ais_inbound(provider, decoded, fusion)
            if mode == "timed":
                fusion.source_state(provider, connected=False, state="scheduled-idle", last_error="")
            else:
                fusion.source_state(provider, connected=False, state="stopped", last_error="")
        except Exception as exc:
            failures += 1
            # Secrets are never included in diagnostic errors or status files.
            message = safe_short_text(str(exc), 150)
            token = str(cfg.get("EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN") or "")
            key = str(cfg.get("EXTSRC_AIS_VESSELS_API_KEY") or "")
            for secret in (token, key):
                if secret: message = message.replace(secret, "[redacted]")
            fusion.source_state(provider, connected=False, state="reconnecting", last_error=message)
        finally:
            if ws is not None: ws.close()
        if stop.is_set(): return
        wait_time = delay_interval if mode == "timed" and failures == 0 else min(300, 5*(2**min(failures, 6)))
        wait_time = max(3, wait_time * random.uniform(0.9, 1.1))
        next_at = dt.datetime.fromtimestamp(time.time()+wait_time, dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        fusion.source_state(provider, next_retry_at=next_at)
        stop.wait(wait_time)


def run_ais_fusion_worker(cfg: Dict[str, str]) -> int:
    """Persistent source worker; coordinator monitors a heartbeat and never 180s-kills it."""
    global _WORKER_MODE, _WORKER_SOURCE_ID, _CYCLE_PUBLICATION_SECONDS, _CYCLE_FETCH_SECONDS
    _WORKER_MODE = True
    _WORKER_SOURCE_ID = "ais_vessels"
    _CYCLE_PUBLICATION_SECONDS = 0.0
    _CYCLE_FETCH_SECONDS = 0.0
    mode = str(cfg.get("EXTSRC_AIS_VESSELS_CONNECTION_MODE", "timed")).strip().lower()
    mode = mode if mode in ("continuous", "timed") else "timed"
    center_lat, center_lon, _ = resolve_adsb_center(source_id="ais")
    range_miles = min(AIS_RANGE_CAP_MILES, float_value(cfg.get("EXTSRC_AIS_VESSELS_RANGE_MILES", "100"), 100.0, 0.0))
    # Start workers only if a valid center exists; retry after config changes.
    cache = read_json(AIS_VESSEL_CACHE_STATE, {})
    fusion = AisFusionState(cache)
    stop = threading.Event()
    cfg_signature = (cfg.get("EXTSRC_AIS_VESSELS_API_KEY"), cfg.get("EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN"),
                     cfg.get("EXTSRC_AIS_VESSELS_RANGE_MILES"), mode,
                     cfg.get("EXTSRC_AIS_VESSELS_COLLECTION_WINDOW_SECONDS"),
                     cfg.get("EXTSRC_AIS_VESSELS_UPDATE_HOURS"), cfg.get("EXTSRC_AIS_VESSELS_UPDATE_MINUTES"))
    workers = []
    if center_lat is not None and center_lon is not None and range_miles > 0:
        bbox = aisstream_bbox_for_range(center_lat, center_lon, range_miles)
        for provider in ("aisstream", "openwaters"):
            thread = threading.Thread(target=_ais_single_provider_worker, args=(provider, fusion, cfg, bbox, stop, mode),
                                      daemon=True, name="ais-" + provider)
            thread.start(); workers.append(thread)
    else:
        for provider in ("aisstream", "openwaters"):
            fusion.source_state(provider, state="waiting-for-center")
    started = time.monotonic()
    try:
        while True:
            live_cfg = parse_env(EXTERNAL_ENV)
            current_mode = str(live_cfg.get("EXTSRC_AIS_VESSELS_CONNECTION_MODE", "timed")).strip().lower()
            live_signature = (live_cfg.get("EXTSRC_AIS_VESSELS_API_KEY"), live_cfg.get("EXTSRC_AIS_VESSELS_OPENWATERS_TOKEN"),
                              live_cfg.get("EXTSRC_AIS_VESSELS_RANGE_MILES"), current_mode,
                              live_cfg.get("EXTSRC_AIS_VESSELS_COLLECTION_WINDOW_SECONDS"),
                              live_cfg.get("EXTSRC_AIS_VESSELS_UPDATE_HOURS"), live_cfg.get("EXTSRC_AIS_VESSELS_UPDATE_MINUTES"))
            if not bool_env(live_cfg.get("EXTERNAL_SOURCES_ENABLE", "false")) or not bool_env(live_cfg.get("EXTSRC_AIS_VESSELS_ENABLE", "false")):
                return 0
            new_lat, new_lon, _ = resolve_adsb_center(source_id="ais")
            if live_signature != cfg_signature or (new_lat, new_lon) != (center_lat, center_lon):
                # Coordinator restarts the worker with the revised settings or center.
                return 0
            if any(not thread.is_alive() for thread in workers):
                raise RuntimeError("One AIS provider worker unexpectedly stopped")
            # Stale setting is minutes, not a 4-field source update schedule.
            ttl = max(60, int(60 * (float_value(live_cfg.get("EXTSRC_AIS_VESSELS_STALE_HOURS", "0"), 0, 0) * 60 + float_value(live_cfg.get("EXTSRC_AIS_VESSELS_STALE_MINUTES", "10"), 10, 0))))
            current_vessels, providers = fusion.view(ttl)
            t0 = time.monotonic()
            result = process_ais_vessels(live_cfg, preloaded_vessels=current_vessels, provider_stats=providers)
            result.update({"worker_pid": os.getpid(), "connection_mode": mode,
                           "cycle_started_at": now_iso(), "fetch_reason": "streaming-refresh",
                           "fetch_completed_at": now_iso(), "cycle_completed_at": now_iso(),
                           "total_cycle_duration_seconds": round(time.monotonic()-t0, 3),
                           "worker_isolated": True, "next_update_seconds": 15})
            try:
                commit_worker_gateway_data(live_cfg)
            except Exception as exc:
                result["last_error"] = "Gateway Data commit: " + safe_short_text(exc, 120)
                result["state"] = "degraded"
                log("AIS Gateway Data commit error: " + safe_short_text(exc, 120))
            try:
                atomic_write_json(AIS_VESSEL_CACHE_STATE, fusion.disk_snapshot())
                atomic_write_json(AIS_CONNECTION_STATE, {"mode": mode, "providers": providers, "updated_at": now_iso()})
            except Exception as exc:
                log("AIS cache write error: " + safe_short_text(exc, 120))
            _finalize_source_worker_status("ais_vessels", result)
            # preserve service responsiveness and avoid busy loops
            time.sleep(15)
    finally:
        stop.set()
        for thread in workers: thread.join(timeout=4)


def run_source_worker(source_id: str) -> int:
    global _WORKER_MODE, _WORKER_SOURCE_ID, _CYCLE_FETCH_SECONDS, _CYCLE_PUBLICATION_SECONDS
    if source_id not in SOURCE_WORKER_SPECS:
        log(f"Unknown source worker requested: {source_id}")
        return 2
    if source_id == "ais_vessels":
        return run_ais_fusion_worker(parse_env(EXTERNAL_ENV))
    _WORKER_MODE = True
    _WORKER_SOURCE_ID = source_id
    _CYCLE_FETCH_SECONDS = 0.0
    _CYCLE_PUBLICATION_SECONDS = 0.0
    ensure_runtime_dirs()
    EXTERNAL_WORKER_DIR.mkdir(parents=True, exist_ok=True)
    cfg = parse_env(EXTERNAL_ENV)
    fetch_started_at = now_iso()
    started = time.monotonic()
    due_epoch = float(os.environ.get("TAKGATE_EXTERNAL_DUE_EPOCH") or time.time())
    fetch_reason = str(os.environ.get("TAKGATE_EXTERNAL_FETCH_REASON") or "scheduled-interval")
    queue_delay = max(0.0, time.time() - due_epoch)
    try:
        result = _run_source_adapter(source_id, cfg)
    except Exception as exc:
        log(f"{SOURCE_WORKER_SPECS[source_id]['label']} worker error: {exc}")
        result = {
            "state": "error",
            "message": f"{SOURCE_WORKER_SPECS[source_id]['label']} adapter error: {exc}",
            "last_fetch": now_iso(),
            "last_error": str(exc),
            "next_update_seconds": source_worker_interval(cfg, source_id),
            "adapter_live": True,
        }
    completed_at = now_iso()
    total = max(0.0, time.monotonic() - started)
    result["fetch_reason"] = fetch_reason
    result["fetch_started_at"] = fetch_started_at
    result["fetch_completed_at"] = completed_at
    result["cycle_started_at"] = fetch_started_at
    result["cycle_completed_at"] = completed_at
    result["queue_delay_seconds"] = round(queue_delay, 3)
    result["fetch_duration_seconds"] = round(max(0.0, _CYCLE_FETCH_SECONDS), 3)
    result["publication_duration_seconds"] = round(max(0.0, _CYCLE_PUBLICATION_SECONDS), 3)
    result["processing_duration_seconds"] = round(max(0.0, total - _CYCLE_FETCH_SECONDS - _CYCLE_PUBLICATION_SECONDS), 3)
    result["total_cycle_duration_seconds"] = round(total, 3)
    result["worker_pid"] = os.getpid()
    result["worker_isolated"] = True
    try:
        publish_source_progress(source_id, {**result, "state": "committing", "message": f"Committing {SOURCE_WORKER_SPECS[source_id]['label']} Gateway Data and status."}, cfg)
        commit_worker_gateway_data(cfg)
    except Exception as exc:
        result["gateway_data_commit_error"] = str(exc)
        result["state"] = "degraded" if str(result.get("state") or "") != "error" else "error"
        result["last_error"] = "; ".join(filter(None, [str(result.get("last_error") or ""), f"Gateway Data commit: {exc}"]))
        log(f"Gateway Data worker commit error source={source_id}: {exc}")
    completed_at = now_iso()
    total = max(0.0, time.monotonic() - started)
    result["fetch_completed_at"] = completed_at
    result["cycle_completed_at"] = completed_at
    result["fetch_duration_seconds"] = round(max(0.0, _CYCLE_FETCH_SECONDS), 3)
    result["publication_duration_seconds"] = round(max(0.0, _CYCLE_PUBLICATION_SECONDS), 3)
    result["processing_duration_seconds"] = round(max(0.0, total - _CYCLE_FETCH_SECONDS - _CYCLE_PUBLICATION_SECONDS), 3)
    result["total_cycle_duration_seconds"] = round(total, 3)
    _finalize_source_worker_status(source_id, result)
    return 0


def _coordinator_flush_gateway_data(cfg: Dict[str, str], status: Dict[str, Any]) -> None:
    global _GATEWAY_DATA_STATE, _GATEWAY_DATA_DIRTY
    with interprocess_file_lock(GATEWAY_DATA_LOCK_FILE):
        _GATEWAY_DATA_STATE = None
        gateway_data_flush(cfg, status, force=True)
        _GATEWAY_DATA_STATE = None
        _GATEWAY_DATA_DIRTY = False


def run_external_coordinator() -> int:
    ensure_runtime_dirs()
    EXTERNAL_WORKER_DIR.mkdir(parents=True, exist_ok=True)
    _seed_worker_statuses_from_legacy_status()
    workers: Dict[str, subprocess.Popen] = {}
    worker_started: Dict[str, float] = {}
    next_due: Dict[str, float] = {}
    launch_count: Dict[str, int] = {}
    log("External Sources i215 coordinator starting with isolated no-overlap workers for every live source.")
    while True:
        loop_started = time.monotonic()
        try:
            cfg = parse_env(EXTERNAL_ENV)
            global_enabled = bool_env(cfg.get("EXTERNAL_SOURCES_ENABLE", "false"))
            maybe_consume_nws_rebuild_request()
            if global_enabled:
                maybe_run_legacy_external_cleanup(cfg)
            now_epoch = time.time()
            for source_id, process in list(workers.items()):
                return_code = process.poll()
                elapsed = max(0.0, time.monotonic() - worker_started.get(source_id, time.monotonic()))
                deadline = source_worker_deadline(source_id)
                # AIS worker streams indefinitely; health is proven by regular
                # status refreshes, not an elapsed worker runtime limit.
                if source_id == "ais_vessels":
                    payload_ais = read_json(source_worker_status_path(source_id), {})
                    heartbeat = parse_iso_time(str(payload_ais.get("refresh_updated_at") or "")) if isinstance(payload_ais, dict) else None
                    heartbeat_age = (dt.datetime.now(dt.timezone.utc)-heartbeat).total_seconds() if heartbeat else elapsed
                    timed_out = return_code is None and heartbeat_age > 120
                else:
                    timed_out = return_code is None and elapsed > deadline
                if timed_out:
                    process.terminate()
                    try:
                        return_code = process.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        return_code = process.wait(timeout=5.0)
                if return_code is None:
                    continue
                workers.pop(source_id, None)
                worker_started.pop(source_id, None)
                payload = read_json(source_worker_status_path(source_id), {})
                if not isinstance(payload, dict):
                    payload = {}
                if timed_out:
                    error = f"isolated worker exceeded its {deadline}s deadline and was terminated"
                    payload.update({
                        "refreshing": False,
                        "refresh_state": "",
                        "refresh_message": "",
                        "refresh_updated_at": now_iso(),
                        "last_refresh_error": error,
                        "refresh_failed_at": now_iso(),
                        "worker_exit_code": return_code,
                        "last_attempt": {
                            "state": "error",
                            "message": error,
                            "last_error": error,
                            "worker_deadline_seconds": deadline,
                            "total_cycle_duration_seconds": round(elapsed, 3),
                            "fetch_completed_at": now_iso(),
                            "last_known_good_retained": True,
                        },
                    })
                    atomic_write_json(source_worker_status_path(source_id), payload)
                elif payload.get("refreshing"):
                    payload.update({
                        "refreshing": False,
                        "refresh_updated_at": now_iso(),
                        "last_refresh_error": f"isolated worker exited with code {return_code} before final status",
                        "refresh_failed_at": now_iso(),
                        "worker_exit_code": return_code,
                    })
                    atomic_write_json(source_worker_status_path(source_id), payload)
                runtime = _source_worker_runtime(payload)
                retry_delay = int(runtime.get("retry_delay_seconds") or source_worker_interval(cfg, source_id))
                next_due[source_id] = time.time() + (5 if source_id == "ais_vessels" else max(int(SOURCE_WORKER_SPECS[source_id]["minimum"]), retry_delay))
                payload = read_json(source_worker_status_path(source_id), {})
                if isinstance(payload, dict):
                    payload["next_due_at_epoch"] = next_due[source_id]
                    payload["next_due_at"] = dt.datetime.fromtimestamp(next_due[source_id], tz=dt.timezone.utc).isoformat(timespec="seconds")
                    atomic_write_json(source_worker_status_path(source_id), payload)
            if not global_enabled:
                for source_id, process in list(workers.items()):
                    process.terminate()
                    workers.pop(source_id, None)
                    worker_started.pop(source_id, None)
            else:
                forced_nws_reason = _FORCED_FETCH_REASON.pop("nws_alerts", "")
                if forced_nws_reason and "nws_alerts" not in workers:
                    next_due["nws_alerts"] = 0.0
                for source_id, spec in SOURCE_WORKER_SPECS.items():
                    enabled = bool_env(cfg.get(spec["env"], "false"))
                    if not enabled:
                        if source_id in workers:
                            workers[source_id].terminate()
                            workers.pop(source_id, None)
                            worker_started.pop(source_id, None)
                        continue
                    if source_id in workers:
                        continue
                    due = next_due.get(source_id, now_epoch)
                    if now_epoch < due:
                        continue
                    reason = forced_nws_reason if source_id == "nws_alerts" and forced_nws_reason else (
                        "service-start" if launch_count.get(source_id, 0) == 0 else "scheduled-interval"
                    )
                    _mark_source_refresh_started(source_id, reason, due)
                    env = dict(os.environ)
                    env["TAKGATE_EXTERNAL_FETCH_REASON"] = reason
                    env["TAKGATE_EXTERNAL_DUE_EPOCH"] = str(due)
                    process = subprocess.Popen(
                        [sys.executable, str(Path(__file__).resolve()), "--source-worker", source_id],
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        close_fds=True,
                    )
                    workers[source_id] = process
                    worker_started[source_id] = time.monotonic()
                    launch_count[source_id] = launch_count.get(source_id, 0) + 1
                    next_due[source_id] = float("inf")
                    payload = read_json(source_worker_status_path(source_id), {})
                    if isinstance(payload, dict):
                        payload["worker_pid"] = process.pid
                        atomic_write_json(source_worker_status_path(source_id), payload)
            load_source_worker_runtime()
            status = build_status(cfg)
            status["scheduler"] = {
                "architecture": "isolated-per-source-process-workers",
                "heartbeat_seconds": WORKER_COORDINATOR_HEARTBEAT_SECONDS,
                "active_worker_count": len(workers),
                "active_workers": sorted(workers.keys()),
                "no_overlap_per_source": True,
                "coordinator_responsive_during_nws_build": True,
                "worker_deadlines_seconds": {source_id: source_worker_deadline(source_id) for source_id in SOURCE_WORKER_SPECS},
                "next_cycle_scheduled_from_completion": True,
            }
            _coordinator_flush_gateway_data(cfg, status)
            atomic_write_json(EXTERNAL_STATUS, status)
        except Exception as exc:
            log(f"External Sources coordinator error: {exc}")
            try:
                atomic_write_json(EXTERNAL_STATUS, {
                    "module": "external-hazard-sources",
                    "version": "v89",
                    "updated_at": now_iso(),
                    "state": "error",
                    "message": str(exc),
                    "scheduler": {"architecture": "isolated-per-source-process-workers"},
                    "live_fetching_enabled": True,
                    "live_publishing_enabled": False,
                })
            except Exception:
                pass
        elapsed = time.monotonic() - loop_started
        time.sleep(max(0.2, WORKER_COORDINATOR_HEARTBEAT_SECONDS - elapsed))


def main() -> int:
    ensure_runtime_dirs()
    if len(sys.argv) >= 3 and sys.argv[1] == "--source-worker":
        return run_source_worker(str(sys.argv[2]))
    once = bool_env(os.environ.get("TAKGATE_EXTERNAL_ONCE", "false"))
    if once:
        log("External Sources i192 one-shot compatibility cycle starting.")
        cfg = parse_env(EXTERNAL_ENV)
        maybe_run_live_sources(cfg)
        status = build_status(cfg)
        gateway_data_flush(cfg, status, force=True)
        atomic_write_json(EXTERNAL_STATUS, status)
        return 0
    return run_external_coordinator()


if __name__ == "__main__":
    raise SystemExit(main())
