#!/usr/bin/env python3
"""Shared Gaussian raster display fabric for TAK Gateway NWS polygons.

This module intentionally generalizes NWS display geometry.  It operates on
metric Shapely polygons, keeps terrestrial and marine domains separate, closes
small raster gaps, fills bounded enclosed holes, smooths one shared
classification fabric, and vectorizes the result with exact shared boundaries.

It is deliberately independent from TAK Gateway's alert/CoT metadata layer.
Callers provide geometry, domain, class key, and deterministic class priority;
the result returns source-record indices for metadata reconstruction.
"""
from __future__ import annotations

import math
import time
from collections import Counter, defaultdict, deque
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import numpy as np
    NUMPY_AVAILABLE = True
    NUMPY_IMPORT_ERROR = ""
except Exception as exc:  # pragma: no cover - deployment fallback
    np = None  # type: ignore
    NUMPY_AVAILABLE = False
    NUMPY_IMPORT_ERROR = str(exc)

try:
    from shapely.geometry import LineString, Point, box
    from shapely.ops import polygonize, unary_union, transform as shapely_transform
    from shapely.prepared import prep
    try:
        from shapely import contains_xy as _contains_xy
    except Exception:
        _contains_xy = None
except Exception:  # pragma: no cover - imported only with Shapely runtime
    Point = None  # type: ignore
    box = None  # type: ignore
    unary_union = None  # type: ignore
    shapely_transform = None  # type: ignore
    prep = None  # type: ignore
    _contains_xy = None

NEIGHBORS_4 = ((-1, 0), (1, 0), (0, -1), (0, 1))
NEIGHBORS_8 = (
    (-1, -1), (-1, 0), (-1, 1),
    (0, -1),            (0, 1),
    (1, -1),  (1, 0),   (1, 1),
)


def _transform_values(value: Any, fn) -> Any:
    try:
        if isinstance(value, (str, bytes)):
            raise TypeError
        return [fn(float(item)) for item in value]
    except TypeError:
        return fn(float(value))


def _local_wgs84_transformers(geometries: Sequence[Any]):
    """Return lightweight per-cluster WGS84 <-> meter transforms.

    The raster engine is defined in meters.  Live NWS geometry is WGS84, so
    each spatial cluster receives its own local equirectangular projection
    before the 500 m / sigma 1.5 / 4x fabric is evaluated.
    """
    centers = []
    for geometry in geometries:
        try:
            if geometry is not None and not geometry.is_empty:
                centers.append(geometry.centroid)
        except Exception:
            continue
    if centers:
        lon0 = sum(float(point.x) for point in centers) / len(centers)
        lat0 = sum(float(point.y) for point in centers) / len(centers)
    else:
        lon0 = 0.0
        lat0 = 0.0
    meters_per_degree_lat = 111_132.0
    meters_per_degree_lon = max(1.0, 111_320.0 * math.cos(math.radians(lat0)))

    def forward(x, y, z=None):
        xx = _transform_values(x, lambda value: (value - lon0) * meters_per_degree_lon)
        yy = _transform_values(y, lambda value: (value - lat0) * meters_per_degree_lat)
        return (xx, yy) if z is None else (xx, yy, z)

    def reverse(x, y, z=None):
        xx = _transform_values(x, lambda value: value / meters_per_degree_lon + lon0)
        yy = _transform_values(y, lambda value: value / meters_per_degree_lat + lat0)
        return (xx, yy) if z is None else (xx, yy, z)

    return forward, reverse, lon0, lat0


def _valid_geometry(geometry: Any) -> Any:
    if geometry is None or getattr(geometry, "is_empty", True):
        return None
    if getattr(geometry, "is_valid", False):
        return geometry
    try:
        repaired = geometry.buffer(0)
    except Exception:
        return None
    if repaired is None or repaired.is_empty:
        return None
    return repaired


def _polygon_parts(geometry: Any, minimum_area: float = 0.0) -> List[Any]:
    geometry = _valid_geometry(geometry)
    if geometry is None:
        return []
    if geometry.geom_type == "Polygon":
        return [geometry] if float(geometry.area) >= minimum_area else []
    if geometry.geom_type == "MultiPolygon":
        return [part for part in geometry.geoms if not part.is_empty and float(part.area) >= minimum_area]
    if geometry.geom_type == "GeometryCollection":
        output: List[Any] = []
        for part in geometry.geoms:
            if part.geom_type == "Polygon" and float(part.area) >= minimum_area:
                output.append(part)
            elif part.geom_type == "MultiPolygon":
                output.extend(
                    child for child in part.geoms
                    if not child.is_empty and float(child.area) >= minimum_area
                )
        return output
    return []


def _gaussian_kernel(sigma: float):
    sigma = max(0.01, float(sigma))
    radius = max(1, int(math.ceil(3.0 * sigma)))
    offsets = np.arange(-radius, radius + 1, dtype=np.float32)
    kernel = np.exp(-(offsets * offsets) / (2.0 * sigma * sigma))
    kernel /= kernel.sum()
    return kernel.astype(np.float32)


def _convolve_axis(array, kernel, axis: int):
    radius = len(kernel) // 2
    if axis == 1:
        padded = np.pad(array, ((0, 0), (radius, radius)), mode="constant")
        result = np.zeros_like(array, dtype=np.float32)
        width = array.shape[1]
        for index, weight in enumerate(kernel):
            result += weight * padded[:, index:index + width]
        return result
    padded = np.pad(array, ((radius, radius), (0, 0)), mode="constant")
    result = np.zeros_like(array, dtype=np.float32)
    height = array.shape[0]
    for index, weight in enumerate(kernel):
        result += weight * padded[index:index + height, :]
    return result


def _gaussian_blur(array, sigma: float):
    kernel = _gaussian_kernel(sigma)
    return _convolve_axis(_convolve_axis(array, kernel, axis=1), kernel, axis=0)


def _bilinear_upsample(array, factor: int):
    """Vectorized bilinear upsampling with the same endpoint mapping as np.interp.

    i175 interpolated every row and then every output column in Python. At a
    4x fine grid this created thousands of Python-level np.interp calls for
    every domain and display class. The vectorized form performs the identical
    two-axis interpolation with NumPy indexing and broadcasting.
    """
    if factor <= 1:
        return array.astype(np.float32, copy=True)
    source = array.astype(np.float32, copy=False)
    source_rows, source_cols = source.shape
    target_rows = source_rows * factor
    target_cols = source_cols * factor

    if source_cols <= 1:
        horizontal = np.repeat(source, target_cols, axis=1)
    else:
        x = np.linspace(0.0, float(source_cols - 1), target_cols, dtype=np.float32)
        x0 = np.floor(x).astype(np.intp)
        x1 = np.minimum(x0 + 1, source_cols - 1)
        wx = (x - x0.astype(np.float32))[None, :]
        horizontal = (
            source[:, x0] * (1.0 - wx)
            + source[:, x1] * wx
        ).astype(np.float32, copy=False)

    if source_rows <= 1:
        return np.repeat(horizontal, target_rows, axis=0).astype(
            np.float32, copy=False
        )

    y = np.linspace(0.0, float(source_rows - 1), target_rows, dtype=np.float32)
    y0 = np.floor(y).astype(np.intp)
    y1 = np.minimum(y0 + 1, source_rows - 1)
    wy = (y - y0.astype(np.float32))[:, None]
    return (
        horizontal[y0, :] * (1.0 - wy)
        + horizontal[y1, :] * wy
    ).astype(np.float32, copy=False)


def _rasterize_geometry(
    geometry: Any,
    origin_x: float,
    origin_y: float,
    cell_size: float,
    rows: int,
    cols: int,
    *,
    expand_half_cell: bool = True,
):
    mask = np.zeros((rows, cols), dtype=np.bool_)
    geometry = _valid_geometry(geometry)
    if geometry is None:
        return mask

    # A near-half-cell expansion makes the initial display fabric continuous
    # across slightly non-identical canonical zone edges. Processing masks use
    # exact cell-center containment and therefore disable this expansion.
    sample_geometry = geometry
    if expand_half_cell:
        sample_geometry = _valid_geometry(geometry.buffer(cell_size * 0.48))
    if sample_geometry is None:
        return mask
    minx, miny, maxx, maxy = sample_geometry.bounds
    min_col = max(0, int(math.floor((minx - origin_x) / cell_size)) - 1)
    max_col = min(cols - 1, int(math.floor((maxx - origin_x) / cell_size)) + 1)
    min_row = max(0, int(math.floor((miny - origin_y) / cell_size)) - 1)
    max_row = min(rows - 1, int(math.floor((maxy - origin_y) / cell_size)) + 1)
    if min_col > max_col or min_row > max_row:
        return mask

    xs = origin_x + (np.arange(min_col, max_col + 1, dtype=np.float64) + 0.5) * cell_size
    ys = origin_y + (np.arange(min_row, max_row + 1, dtype=np.float64) + 0.5) * cell_size

    if _contains_xy is not None:
        xx, yy = np.meshgrid(xs, ys)
        local = _contains_xy(sample_geometry, xx, yy)
        mask[min_row:max_row + 1, min_col:max_col + 1] = local
        return mask

    prepared = prep(sample_geometry)
    for row_index, y in enumerate(ys, start=min_row):
        for col_index, x in enumerate(xs, start=min_col):
            if prepared.intersects(Point(float(x), float(y))):
                mask[row_index, col_index] = True
    return mask


def _close_grid_gaps(grid, iterations: int) -> int:
    """Fill one-cell seams using a deterministic neighborhood vote."""
    filled = 0
    rows, cols = grid.shape
    for _ in range(max(0, int(iterations))):
        empty_rows, empty_cols = np.where(grid < 0)
        additions: List[Tuple[int, int, int]] = []
        for row, col in zip(empty_rows.tolist(), empty_cols.tolist()):
            values: List[int] = []
            for dr, dc in NEIGHBORS_8:
                nr, nc = row + dr, col + dc
                if 0 <= nr < rows and 0 <= nc < cols:
                    value = int(grid[nr, nc])
                    if value >= 0:
                        values.append(value)
            if not values:
                continue

            opposite: List[int] = []
            for (adr, adc), (bdr, bdc) in (
                ((-1, 0), (1, 0)),
                ((0, -1), (0, 1)),
                ((-1, -1), (1, 1)),
                ((-1, 1), (1, -1)),
            ):
                ar, ac = row + adr, col + adc
                br, bc = row + bdr, col + bdc
                if not (0 <= ar < rows and 0 <= ac < cols and 0 <= br < rows and 0 <= bc < cols):
                    continue
                avalue, bvalue = int(grid[ar, ac]), int(grid[br, bc])
                if avalue >= 0 and avalue == bvalue:
                    opposite.append(avalue)

            chosen: Optional[int] = None
            if opposite:
                chosen = Counter(opposite).most_common(1)[0][0]
            else:
                common = Counter(values).most_common()
                if common and common[0][1] >= 5:
                    chosen = int(common[0][0])
            if chosen is not None:
                additions.append((row, col, chosen))

        if not additions:
            break
        for row, col, value in additions:
            grid[row, col] = value
        filled += len(additions)
    return filled


def _fill_enclosed_grid_holes(grid, cell_area: float, max_area: float) -> Tuple[int, float]:
    """Fill bounded empty components from the dominant surrounding class."""
    rows, cols = grid.shape
    visited = np.zeros((rows, cols), dtype=np.bool_)
    filled_cells = 0
    filled_area = 0.0

    for start_row in range(rows):
        for start_col in range(cols):
            if grid[start_row, start_col] >= 0 or visited[start_row, start_col]:
                continue
            queue = deque([(start_row, start_col)])
            visited[start_row, start_col] = True
            component: List[Tuple[int, int]] = []
            boundary_values: List[int] = []
            touches_edge = False

            while queue:
                row, col = queue.popleft()
                component.append((row, col))
                if row in (0, rows - 1) or col in (0, cols - 1):
                    touches_edge = True
                for dr, dc in NEIGHBORS_4:
                    nr, nc = row + dr, col + dc
                    if not (0 <= nr < rows and 0 <= nc < cols):
                        touches_edge = True
                        continue
                    value = int(grid[nr, nc])
                    if value >= 0:
                        boundary_values.append(value)
                    elif not visited[nr, nc]:
                        visited[nr, nc] = True
                        queue.append((nr, nc))

            area = float(len(component)) * float(cell_area)
            if touches_edge or not boundary_values or area > max_area:
                continue
            chosen = int(Counter(boundary_values).most_common(1)[0][0])
            for row, col in component:
                grid[row, col] = chosen
            filled_cells += len(component)
            filled_area += area

    return filled_cells, filled_area


def _fill_final_holes(
    class_grid,
    class_domains: Sequence[str],
    cell_area: float,
    max_area: float,
    allowed_mask=None,
) -> Tuple[int, float]:
    """Fill fine-grid holes only when all surrounding classes share a domain."""
    rows, cols = class_grid.shape
    if allowed_mask is None:
        allowed = np.ones((rows, cols), dtype=np.bool_)
    else:
        allowed = np.asarray(allowed_mask, dtype=np.bool_)
        if allowed.shape != class_grid.shape:
            raise ValueError("final-hole allowed mask shape mismatch")
    visited = ~allowed.copy()
    filled_cells = 0
    filled_area = 0.0

    empty_rows, empty_cols = np.where((class_grid < 0) & allowed)
    for start_row, start_col in zip(empty_rows.tolist(), empty_cols.tolist()):
        if visited[start_row, start_col]:
            continue
        queue = deque([(start_row, start_col)])
        visited[start_row, start_col] = True
        component: List[Tuple[int, int]] = []
        boundary_values: List[int] = []
        touches_edge = False

        while queue:
            row, col = queue.popleft()
            component.append((row, col))
            if row in (0, rows - 1) or col in (0, cols - 1):
                touches_edge = True
            for dr, dc in NEIGHBORS_4:
                nr, nc = row + dr, col + dc
                if not (0 <= nr < rows and 0 <= nc < cols):
                    touches_edge = True
                    continue
                if not allowed[nr, nc]:
                    touches_edge = True
                    continue
                value = int(class_grid[nr, nc])
                if value >= 0:
                    boundary_values.append(value)
                elif not visited[nr, nc]:
                    visited[nr, nc] = True
                    queue.append((nr, nc))

        area = float(len(component)) * float(cell_area)
        if touches_edge or not boundary_values or area > max_area:
            continue
        domains = {class_domains[value] for value in boundary_values}
        if len(domains) != 1:
            continue
        chosen = int(Counter(boundary_values).most_common(1)[0][0])
        for row, col in component:
            class_grid[row, col] = chosen
        filled_cells += len(component)
        filled_area += area
    return filled_cells, filled_area


def _row_run_geometry(mask, origin_x: float, origin_y: float, cell_size: float) -> Any:
    rectangles: List[Any] = []
    rows, _cols = mask.shape
    for row in range(rows):
        columns = np.flatnonzero(mask[row])
        if columns.size == 0:
            continue
        start = previous = int(columns[0])
        for value in columns[1:]:
            col = int(value)
            if col == previous + 1:
                previous = col
                continue
            rectangles.append(box(
                origin_x + start * cell_size,
                origin_y + row * cell_size,
                origin_x + (previous + 1) * cell_size,
                origin_y + (row + 1) * cell_size,
            ))
            start = previous = col
        rectangles.append(box(
            origin_x + start * cell_size,
            origin_y + row * cell_size,
            origin_x + (previous + 1) * cell_size,
            origin_y + (row + 1) * cell_size,
        ))
    if not rectangles:
        return None
    return _valid_geometry(unary_union(rectangles))


def _marching_squares_geometry(
    field,
    origin_x: float,
    origin_y: float,
    cell_size: float,
) -> Tuple[Any, Dict[str, int]]:
    """Vectorize a continuous signed field with sub-cell interpolation.

    Values greater than zero are inside.  The field is sampled at raster-cell
    centers; a one-sample negative border closes contours at the outer grid.
    Every shared grid edge is interpolated in one canonical direction so
    adjacent marching-squares cells reuse bit-identical endpoints.
    """
    stats = {
        "boundary_cells": 0,
        "segments": 0,
        "polygonized_faces": 0,
        "retained_faces": 0,
    }
    if field is None or getattr(field, "ndim", 0) != 2 or field.size == 0:
        return None, stats

    source = np.asarray(field, dtype=np.float32)
    finite = source[np.isfinite(source)]
    magnitude = float(np.max(np.abs(finite))) if finite.size else 1.0
    outside_value = -max(1.0, magnitude + 1.0)
    padded = np.pad(source, 1, mode="constant", constant_values=outside_value)
    inside = padded > 0.0
    cases = (
        inside[:-1, :-1].astype(np.uint8)
        | (inside[:-1, 1:].astype(np.uint8) << 1)
        | (inside[1:, 1:].astype(np.uint8) << 2)
        | (inside[1:, :-1].astype(np.uint8) << 3)
    )
    boundary_rows, boundary_cols = np.where((cases != 0) & (cases != 15))
    stats["boundary_cells"] = int(boundary_rows.size)
    if boundary_rows.size == 0:
        return None, stats

    # Corner order: bottom-left, bottom-right, top-right, top-left.
    # Edge order: bottom, right, top, left.  Top and left are always
    # interpolated in the same canonical direction as the neighboring cell.
    edge_endpoints = {
        0: ((0, 0), (0, 1)),
        1: ((0, 1), (1, 1)),
        2: ((1, 0), (1, 1)),
        3: ((0, 0), (1, 0)),
    }
    ordinary_cases = {
        1: ((3, 0),),
        2: ((0, 1),),
        3: ((3, 1),),
        4: ((1, 2),),
        6: ((0, 2),),
        7: ((3, 2),),
        8: ((2, 3),),
        9: ((0, 2),),
        11: ((1, 2),),
        12: ((1, 3),),
        13: ((0, 1),),
        14: ((3, 0),),
    }

    def edge_point(row: int, col: int, edge: int) -> Tuple[float, float]:
        (ar, ac), (br, bc) = edge_endpoints[edge]
        ar += row
        ac += col
        br += row
        bc += col
        value_a = float(padded[ar, ac])
        value_b = float(padded[br, bc])
        denominator = value_a - value_b
        if abs(denominator) <= 1.0e-12:
            fraction = 0.5
        else:
            fraction = value_a / denominator
        fraction = min(1.0, max(0.0, fraction))
        grid_row = float(ar) + float(br - ar) * fraction
        grid_col = float(ac) + float(bc - ac) * fraction
        x = float(origin_x) + (grid_col - 0.5) * float(cell_size)
        y = float(origin_y) + (grid_row - 0.5) * float(cell_size)
        # Quantization removes harmless floating-point direction differences
        # while retaining sub-millimeter precision in the local metric frame.
        return (round(x, 6), round(y, 6))

    segments: List[Any] = []
    for row, col in zip(boundary_rows.tolist(), boundary_cols.tolist()):
        case = int(cases[row, col])
        pairs = ordinary_cases.get(case)
        if case in (5, 10):
            value_0 = float(padded[row, col])
            value_1 = float(padded[row, col + 1])
            value_2 = float(padded[row + 1, col + 1])
            value_3 = float(padded[row + 1, col])
            center_positive = (value_0 + value_1 + value_2 + value_3) > 0.0
            if case == 5:
                pairs = ((0, 1), (2, 3)) if center_positive else ((3, 0), (1, 2))
            else:
                pairs = ((3, 0), (1, 2)) if center_positive else ((0, 1), (2, 3))
        for left_edge, right_edge in pairs or ():
            left = edge_point(row, col, left_edge)
            right = edge_point(row, col, right_edge)
            if left != right:
                segments.append(LineString((left, right)))

    stats["segments"] = len(segments)
    if not segments:
        return None, stats

    faces = list(polygonize(segments))
    stats["polygonized_faces"] = len(faces)

    def sample_field(x: float, y: float) -> float:
        grid_col = (float(x) - float(origin_x)) / float(cell_size) + 0.5
        grid_row = (float(y) - float(origin_y)) / float(cell_size) + 0.5
        grid_col = min(max(0.0, grid_col), float(padded.shape[1] - 1))
        grid_row = min(max(0.0, grid_row), float(padded.shape[0] - 1))
        col_0 = int(math.floor(grid_col))
        row_0 = int(math.floor(grid_row))
        col_1 = min(col_0 + 1, padded.shape[1] - 1)
        row_1 = min(row_0 + 1, padded.shape[0] - 1)
        weight_x = grid_col - float(col_0)
        weight_y = grid_row - float(row_0)
        lower = (
            float(padded[row_0, col_0]) * (1.0 - weight_x)
            + float(padded[row_0, col_1]) * weight_x
        )
        upper = (
            float(padded[row_1, col_0]) * (1.0 - weight_x)
            + float(padded[row_1, col_1]) * weight_x
        )
        return lower * (1.0 - weight_y) + upper * weight_y

    retained: List[Any] = []
    for face in faces:
        if face.is_empty:
            continue
        point = face.representative_point()
        if sample_field(point.x, point.y) > 0.0:
            retained.append(face)
    stats["retained_faces"] = len(retained)
    if not retained:
        return None, stats
    return _valid_geometry(unary_union(retained)), stats


def _union_polygon_parts(geometry: Any, minimum_area: float = 0.0) -> Any:
    parts = _polygon_parts(geometry, minimum_area=minimum_area)
    if not parts:
        return None
    return _valid_geometry(unary_union(parts))


def _estimate_fine_grid_cells(
    records: Sequence[Dict[str, Any]],
    *,
    base_cell_meters: float,
    supersample: int,
    gaussian_sigma: float,
) -> Tuple[int, Dict[str, Any]]:
    """Estimate grid allocation before creating any NumPy raster arrays."""
    geometries = [
        _valid_geometry(record.get("geometry"))
        for record in records
    ]
    geometries = [geometry for geometry in geometries if geometry is not None]
    if not geometries or base_cell_meters <= 0 or supersample < 1:
        return 0, {"estimated_fine_cells": 0}
    all_geometry = _valid_geometry(unary_union(geometries))
    if all_geometry is None:
        return 0, {"estimated_fine_cells": 0}
    minx, miny, maxx, maxy = all_geometry.bounds
    margin_cells = max(5, int(math.ceil(3.0 * gaussian_sigma)) + 3)
    origin_x = (math.floor(minx / base_cell_meters) - margin_cells) * base_cell_meters
    origin_y = (math.floor(miny / base_cell_meters) - margin_cells) * base_cell_meters
    max_grid_x = (math.ceil(maxx / base_cell_meters) + margin_cells) * base_cell_meters
    max_grid_y = (math.ceil(maxy / base_cell_meters) + margin_cells) * base_cell_meters
    cols = int(round((max_grid_x - origin_x) / base_cell_meters))
    rows = int(round((max_grid_y - origin_y) / base_cell_meters))
    fine_rows = rows * int(supersample)
    fine_cols = cols * int(supersample)
    fine_cells = fine_rows * fine_cols
    return fine_cells, {
        "estimated_base_rows": rows,
        "estimated_base_cols": cols,
        "estimated_fine_rows": fine_rows,
        "estimated_fine_cols": fine_cols,
        "estimated_fine_cells": fine_cells,
    }


def _build_shared_gaussian_fabric_single(
    records: Sequence[Dict[str, Any]],
    *,
    base_cell_meters: float = 500.0,
    supersample: int = 4,
    gaussian_sigma: float = 1.5,
    occupancy_threshold: float = 0.43,
    gap_close_iterations: int = 2,
    hole_max_sq_meters: float = 100_000_000.0,
    minimum_component_sq_meters: float = 250_000.0,
    maximum_fine_cells: int = 45_000_000,
    processing_mask_geometry: Any = None,
) -> Tuple[Optional[List[Dict[str, Any]]], Dict[str, Any]]:
    """Return a smoothed, domain-safe display fabric and diagnostics.

    Each input record must contain:
      geometry: metric Shapely polygon/multipolygon
      domain: terrestrial or marine
      class_key: hashable severity/style key
      priority: deterministic tuple; larger values win raster ties

    Output component records contain geometry, domain, class_key, and the
    indices of contributing source records.
    """
    processing_started = time.perf_counter()
    stats: Dict[str, Any] = {
        "available": bool(NUMPY_AVAILABLE),
        "numpy_import_error": NUMPY_IMPORT_ERROR,
        "base_cell_meters": float(base_cell_meters),
        "supersample": int(supersample),
        "output_cell_meters": float(base_cell_meters) / max(1, int(supersample)),
        "gaussian_sigma": float(gaussian_sigma),
        "occupancy_threshold": float(occupancy_threshold),
        "gap_close_iterations": int(gap_close_iterations),
        "hole_max_sq_meters": float(hole_max_sq_meters),
        "input_records": len(records),
        "processing_mask_requested": processing_mask_geometry is not None,
    }
    if not NUMPY_AVAILABLE:
        stats["error"] = "numpy unavailable"
        return None, stats
    if not records:
        stats["output_components"] = 0
        return [], stats
    if base_cell_meters <= 0 or supersample < 1:
        stats["error"] = "invalid grid configuration"
        return None, stats

    valid_records: List[Dict[str, Any]] = []
    for source_index, record in enumerate(records):
        geometry = _valid_geometry(record.get("geometry"))
        if geometry is None:
            continue
        domain = str(record.get("domain") or "terrestrial")
        if domain not in {"terrestrial", "marine"}:
            domain = "terrestrial"
        valid_records.append({
            "source_index": source_index,
            "geometry": geometry,
            "domain": domain,
            "class_key": record.get("class_key"),
            "priority": tuple(record.get("priority") or ()),
        })
    if not valid_records:
        stats["error"] = "no valid polygon records"
        return None, stats

    class_keys = sorted(
        {(row["domain"], row["class_key"]) for row in valid_records},
        key=lambda value: (value[0], repr(value[1])),
    )
    class_index_by_key = {key: index for index, key in enumerate(class_keys)}
    class_domains = [key[0] for key in class_keys]
    class_priorities: List[Tuple[Any, ...]] = []
    for class_key in class_keys:
        candidates = [row["priority"] for row in valid_records if (row["domain"], row["class_key"]) == class_key]
        class_priorities.append(max(candidates) if candidates else ())

    all_geometry = _valid_geometry(unary_union([row["geometry"] for row in valid_records]))
    if all_geometry is None:
        stats["error"] = "input union failed"
        return None, stats
    minx, miny, maxx, maxy = all_geometry.bounds
    margin_cells = max(5, int(math.ceil(3.0 * gaussian_sigma)) + 3)
    origin_x = (math.floor(minx / base_cell_meters) - margin_cells) * base_cell_meters
    origin_y = (math.floor(miny / base_cell_meters) - margin_cells) * base_cell_meters
    max_grid_x = (math.ceil(maxx / base_cell_meters) + margin_cells) * base_cell_meters
    max_grid_y = (math.ceil(maxy / base_cell_meters) + margin_cells) * base_cell_meters
    cols = int(round((max_grid_x - origin_x) / base_cell_meters))
    rows = int(round((max_grid_y - origin_y) / base_cell_meters))
    fine_rows, fine_cols = rows * supersample, cols * supersample
    fine_cells = fine_rows * fine_cols
    stats.update({
        "base_rows": rows,
        "base_cols": cols,
        "fine_rows": fine_rows,
        "fine_cols": fine_cols,
        "fine_cells": fine_cells,
        "display_classes": len(class_keys),
    })
    if fine_cells > int(maximum_fine_cells):
        stats["error"] = f"fine grid {fine_cells} cells exceeds safety limit {maximum_fine_cells}"
        return None, stats

    # Rasterize one union per class.  This is much faster than repeatedly
    # sampling every alert-zone polygon and produces a stable shared source grid.
    class_geometries: List[Any] = []
    class_source_indices: List[List[int]] = []
    for domain, class_key in class_keys:
        members = [
            row for row in valid_records
            if row["domain"] == domain and row["class_key"] == class_key
        ]
        class_geometries.append(_valid_geometry(unary_union([row["geometry"] for row in members])))
        class_source_indices.append([int(row["source_index"]) for row in members])

    domain_grids: Dict[str, Any] = {
        "terrestrial": np.full((rows, cols), -1, dtype=np.int16),
        "marine": np.full((rows, cols), -1, dtype=np.int16),
    }
    base_processing_mask = None
    if processing_mask_geometry is not None:
        processing_mask_geometry = _valid_geometry(processing_mask_geometry)
        if processing_mask_geometry is None:
            stats["error"] = "processing mask geometry is invalid"
            return None, stats
        base_processing_mask = _rasterize_geometry(
            processing_mask_geometry,
            origin_x,
            origin_y,
            base_cell_meters,
            rows,
            cols,
            expand_half_cell=False,
        )
        base_inside = int(np.count_nonzero(base_processing_mask))
        stats["processing_mask_base_cells"] = base_inside
        stats["processing_mask_base_cells_excluded"] = int(rows * cols - base_inside)
    # Low-priority classes are applied first; higher-priority classes own any
    # half-cell expansion overlap along the source boundary.
    class_order = sorted(
        range(len(class_keys)),
        key=lambda index: (class_priorities[index], repr(class_keys[index][1]), index),
    )
    for class_index in class_order:
        geometry = class_geometries[class_index]
        if geometry is None:
            continue
        mask = _rasterize_geometry(
            geometry, origin_x, origin_y, base_cell_meters, rows, cols
        )
        if base_processing_mask is not None:
            mask &= base_processing_mask
        domain_grids[class_domains[class_index]][mask] = class_index

    gap_cells_filled = 0
    base_hole_cells_filled = 0
    base_hole_area_filled = 0.0
    for domain in ("terrestrial", "marine"):
        grid = domain_grids[domain]
        gap_cells_filled += _close_grid_gaps(grid, gap_close_iterations)
        count, area = _fill_enclosed_grid_holes(
            grid,
            float(base_cell_meters) * float(base_cell_meters),
            float(hole_max_sq_meters),
        )
        base_hole_cells_filled += count
        base_hole_area_filled += area

    # Smooth domain occupancy first. Every occupied fine-grid cell is assigned
    # to exactly one domain. Keep the continuous Gaussian fields so final
    # vectorization can interpolate sub-cell contours rather than unioning
    # axis-aligned raster boxes.
    domain_order = ("terrestrial", "marine")
    domain_score_arrays: List[Any] = []
    domain_adjusted_scores: List[Any] = []
    best_domain_score = np.full((fine_rows, fine_cols), -1.0, dtype=np.float32)
    domain_winner = np.full((fine_rows, fine_cols), -1, dtype=np.int8)
    domain_strength = np.zeros((fine_rows, fine_cols), dtype=np.float32)
    for domain_index, domain in enumerate(domain_order):
        base_mask = domain_grids[domain] >= 0
        score = _bilinear_upsample(
            _gaussian_blur(base_mask.astype(np.float32), gaussian_sigma),
            supersample,
        )
        domain_score_arrays.append(score)
        # The original winner pass gave terrestrial the exact-tie advantage
        # because it was processed first with a strict greater-than test.
        bias = 1.0e-6 if domain == "terrestrial" else 0.0
        adjusted = score + np.float32(bias)
        domain_adjusted_scores.append(adjusted)
        better = adjusted > best_domain_score
        domain_winner[better] = domain_index
        best_domain_score[better] = adjusted[better]
        domain_strength = np.maximum(domain_strength, score)
    occupied = domain_strength >= float(occupancy_threshold)
    del best_domain_score, domain_strength

    fine_processing_mask = None
    if processing_mask_geometry is not None:
        fine_cell_size = float(base_cell_meters) / float(supersample)
        fine_processing_mask = _rasterize_geometry(
            processing_mask_geometry,
            origin_x,
            origin_y,
            fine_cell_size,
            fine_rows,
            fine_cols,
            expand_half_cell=False,
        )
        fine_inside = int(np.count_nonzero(fine_processing_mask))
        fine_masked = int(fine_cells - fine_inside)
        stats["fine_cells_inside_processing_mask"] = fine_inside
        stats["fine_cells_masked"] = fine_masked
        stats["fine_cell_mask_reduction_percent"] = (
            (100.0 * float(fine_masked) / float(fine_cells))
            if fine_cells > 0 else 0.0
        )
        occupied &= fine_processing_mask
    else:
        stats["fine_cells_inside_processing_mask"] = int(fine_cells)
        stats["fine_cells_masked"] = 0
        stats["fine_cell_mask_reduction_percent"] = 0.0

    # Retain the two strongest continuous class scores in each domain. This
    # permits one shared zero contour of winner-minus-runner-up for every class
    # while preserving deterministic product/severity tie priority.
    best_class_score_by_domain: Dict[str, Any] = {
        domain: np.full((fine_rows, fine_cols), -1.0, dtype=np.float32)
        for domain in domain_order
    }
    second_class_score_by_domain: Dict[str, Any] = {
        domain: np.full((fine_rows, fine_cols), -1.0, dtype=np.float32)
        for domain in domain_order
    }
    best_class_index_by_domain: Dict[str, Any] = {
        domain: np.full((fine_rows, fine_cols), -1, dtype=np.int16)
        for domain in domain_order
    }
    priority_bias_by_class = {
        class_index: np.float32((order_index + 1) * 1.0e-6)
        for order_index, class_index in enumerate(class_order)
    }
    for class_index in class_order:
        domain = class_domains[class_index]
        base_mask = domain_grids[domain] == class_index
        if not bool(np.any(base_mask)):
            continue
        score = _bilinear_upsample(
            _gaussian_blur(base_mask.astype(np.float32), gaussian_sigma),
            supersample,
        )
        adjusted = score + priority_bias_by_class[class_index]
        best = best_class_score_by_domain[domain]
        second = second_class_score_by_domain[domain]
        winner = best_class_index_by_domain[domain]
        better = adjusted >= best
        second[better] = best[better]
        best[better] = adjusted[better]
        winner[better] = class_index
        runner_up = (~better) & (adjusted > second)
        second[runner_up] = adjusted[runner_up]
        del score, adjusted

    class_grid = np.full((fine_rows, fine_cols), -1, dtype=np.int16)
    for domain_index, domain in enumerate(domain_order):
        eligible = occupied & (domain_winner == domain_index)
        winner = best_class_index_by_domain[domain]
        class_grid[eligible] = winner[eligible]

    unassigned = occupied & (class_grid < 0)
    if bool(np.any(unassigned)):
        # Numerical safety for a domain with no retained winner at a few edge
        # cells. Use the highest-priority available class in that domain.
        for domain_index, domain in enumerate(domain_order):
            domain_classes = [
                index for index in reversed(class_order)
                if class_domains[index] == domain
            ]
            if not domain_classes:
                continue
            mask = unassigned & (domain_winner == domain_index)
            class_grid[mask] = int(domain_classes[0])
        unassigned = occupied & (class_grid < 0)

    fine_cell_size = float(base_cell_meters) / float(supersample)
    final_hole_cells, final_hole_area = _fill_final_holes(
        class_grid,
        class_domains,
        fine_cell_size * fine_cell_size,
        float(hole_max_sq_meters),
        allowed_mask=fine_processing_mask,
    )
    if fine_processing_mask is not None:
        class_grid[~fine_processing_mask] = -1

    contour_boundary_cells = 0
    contour_segments = 0
    contour_faces = 0
    contour_retained_faces = 0

    # First extract two mutually exclusive continuous domain envelopes. The
    # exact vector processing mask is applied after contouring, so the range
    # circle is never reduced to a stair-stepped raster edge.
    domain_geometries: Dict[str, Any] = {}
    claimed_domain_geometry = None
    for domain_index, domain in enumerate(domain_order):
        own_raw = domain_score_arrays[domain_index]
        own_adjusted = domain_adjusted_scores[domain_index]
        other_adjusted = domain_adjusted_scores[1 - domain_index]
        signed_field = np.minimum(
            own_raw - np.float32(occupancy_threshold),
            own_adjusted - other_adjusted,
        )
        candidate, contour_stats = _marching_squares_geometry(
            signed_field,
            origin_x,
            origin_y,
            fine_cell_size,
        )
        contour_boundary_cells += int(contour_stats["boundary_cells"])
        contour_segments += int(contour_stats["segments"])
        contour_faces += int(contour_stats["polygonized_faces"])
        contour_retained_faces += int(contour_stats["retained_faces"])
        if candidate is not None and processing_mask_geometry is not None:
            candidate = _valid_geometry(candidate.intersection(processing_mask_geometry))
        if candidate is not None and claimed_domain_geometry is not None:
            candidate = _valid_geometry(candidate.difference(claimed_domain_geometry))
        candidate = _union_polygon_parts(
            candidate,
            minimum_area=float(minimum_component_sq_meters),
        )
        domain_geometries[domain] = candidate
        if candidate is not None:
            claimed_domain_geometry = (
                candidate if claimed_domain_geometry is None
                else _valid_geometry(unary_union([claimed_domain_geometry, candidate]))
            )

    # Partition each domain with winner-minus-runner-up Gaussian contours.
    # Higher-priority classes are claimed first; each later class receives the
    # exact geometric remainder, guaranteeing one shared boundary chain and no
    # same-domain overlap.
    class_geometries_output: Dict[int, Any] = {}
    for domain in domain_order:
        remaining = domain_geometries.get(domain)
        if remaining is None:
            continue
        domain_classes = [
            index for index in reversed(class_order)
            if class_domains[index] == domain
        ]
        best = best_class_score_by_domain[domain]
        second = second_class_score_by_domain[domain]
        winner = best_class_index_by_domain[domain]

        for class_index in domain_classes:
            base_mask = domain_grids[domain] == class_index
            if not bool(np.any(base_mask)):
                continue
            score = _bilinear_upsample(
                _gaussian_blur(base_mask.astype(np.float32), gaussian_sigma),
                supersample,
            )
            adjusted = score + priority_bias_by_class[class_index]
            competitor = np.where(winner == class_index, second, best)
            signed_field = adjusted - competitor
            candidate, contour_stats = _marching_squares_geometry(
                signed_field,
                origin_x,
                origin_y,
                fine_cell_size,
            )
            contour_boundary_cells += int(contour_stats["boundary_cells"])
            contour_segments += int(contour_stats["segments"])
            contour_faces += int(contour_stats["polygonized_faces"])
            contour_retained_faces += int(contour_stats["retained_faces"])
            del score, adjusted, competitor, signed_field
            if candidate is None:
                continue
            candidate = _valid_geometry(candidate.intersection(remaining))
            candidate = _union_polygon_parts(
                candidate,
                minimum_area=float(minimum_component_sq_meters),
            )
            if candidate is None:
                continue
            class_geometries_output[class_index] = candidate
            remaining = _valid_geometry(remaining.difference(candidate))
            if remaining is None:
                break

        # Assign any contour-rounding sliver or intentionally absorbed tiny
        # class island to the hard winner sampled at its representative point.
        # The sliver inherits the already-smoothed domain boundary and therefore
        # cannot reintroduce a visible raster staircase.
        if remaining is not None:
            for residual in _polygon_parts(remaining):
                point = residual.representative_point()
                col = int(math.floor((float(point.x) - origin_x) / fine_cell_size))
                row = int(math.floor((float(point.y) - origin_y) / fine_cell_size))
                chosen = -1
                if 0 <= row < fine_rows and 0 <= col < fine_cols:
                    candidate_index = int(class_grid[row, col])
                    if candidate_index >= 0 and class_domains[candidate_index] == domain:
                        chosen = candidate_index
                if chosen < 0 and domain_classes:
                    distances: List[Tuple[float, int]] = []
                    for candidate_index in domain_classes:
                        geometry = class_geometries[candidate_index]
                        if geometry is None:
                            continue
                        try:
                            distances.append((float(geometry.distance(point)), candidate_index))
                        except Exception:
                            continue
                    if distances:
                        distances.sort(key=lambda value: (value[0], -value[1]))
                        chosen = int(distances[0][1])
                    else:
                        chosen = int(domain_classes[0])
                if chosen < 0:
                    continue
                previous = class_geometries_output.get(chosen)
                class_geometries_output[chosen] = (
                    residual if previous is None
                    else _valid_geometry(unary_union([previous, residual]))
                )

    output: List[Dict[str, Any]] = []
    for class_index, (domain, class_key) in enumerate(class_keys):
        geometry = _valid_geometry(class_geometries_output.get(class_index))
        if geometry is None:
            continue
        for component in _polygon_parts(
            geometry,
            minimum_area=float(minimum_component_sq_meters),
        ):
            source_indices: List[int] = []
            for source_index in class_source_indices[class_index]:
                source_geometry = records[source_index].get("geometry")
                source_geometry = _valid_geometry(source_geometry)
                if source_geometry is None:
                    continue
                try:
                    if component.intersects(source_geometry):
                        source_indices.append(source_index)
                except Exception:
                    continue
            if not source_indices:
                source_indices = list(class_source_indices[class_index])
            output.append({
                "geometry": component,
                "domain": domain,
                "class_key": class_key,
                "source_indices": sorted(set(source_indices)),
            })

    same_domain_overlap = 0.0
    for left in range(len(output)):
        for right in range(left + 1, len(output)):
            if output[left]["domain"] != output[right]["domain"]:
                continue
            try:
                same_domain_overlap += float(
                    output[left]["geometry"].intersection(output[right]["geometry"]).area
                )
            except Exception:
                same_domain_overlap = float("inf")
                break

    stats.update({
        "processing_seconds": float(time.perf_counter() - processing_started),
        "gap_cells_filled": int(gap_cells_filled),
        "base_hole_cells_filled": int(base_hole_cells_filled),
        "base_hole_area_sq_meters": float(base_hole_area_filled),
        "final_hole_cells_filled": int(final_hole_cells),
        "final_hole_area_sq_meters": float(final_hole_area),
        "occupied_fine_cells": int(np.count_nonzero(occupied)),
        "unassigned_occupied_cells": int(np.count_nonzero(occupied & (class_grid < 0))),
        "output_components": len(output),
        "same_domain_overlap_sq_meters": float(same_domain_overlap),
        "vectorization_mode": "gaussian-marching-squares-exclusive",
        "contour_resolution_meters": float(fine_cell_size),
        "contour_boundary_cells": int(contour_boundary_cells),
        "contour_segments": int(contour_segments),
        "contour_polygonized_faces": int(contour_faces),
        "contour_retained_faces": int(contour_retained_faces),
        "processing_mask_vector_clipped": bool(processing_mask_geometry is not None),
    })
    return output, stats


def _cluster_atomic_records(
    records: Sequence[Dict[str, Any]],
    join_distance_meters: float,
) -> Tuple[List[Dict[str, Any]], List[List[int]]]:
    """Split multipart records and cluster only spatially related pieces.

    A single NWS alert may contain geographically separated polygons. Treating
    that multipolygon as one raster extent recreates the national-bounding-box
    failure that i173 exposed. Each polygon part is therefore an atomic raster
    input while retaining its original source-record index for metadata.
    """
    atomic: List[Dict[str, Any]] = []
    for source_index, record in enumerate(records):
        geometry = _valid_geometry(record.get("geometry"))
        if geometry is None:
            continue
        domain = str(record.get("domain") or "terrestrial")
        if domain not in {"terrestrial", "marine"}:
            domain = "terrestrial"
        for part in _polygon_parts(geometry):
            atomic.append({
                "geometry": part,
                "domain": domain,
                "class_key": record.get("class_key"),
                "priority": tuple(record.get("priority") or ()),
                "original_source_index": int(source_index),
            })

    if not atomic:
        return [], []

    parent = list(range(len(atomic)))

    def find(value: int) -> int:
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    distance = max(0.0, float(join_distance_meters))
    bounds = [row["geometry"].bounds for row in atomic]
    for left in range(len(atomic)):
        lminx, lminy, lmaxx, lmaxy = bounds[left]
        for right in range(left + 1, len(atomic)):
            rminx, rminy, rmaxx, rmaxy = bounds[right]
            if (
                lmaxx + distance < rminx
                or rmaxx + distance < lminx
                or lmaxy + distance < rminy
                or rmaxy + distance < lminy
            ):
                continue
            try:
                if float(atomic[left]["geometry"].distance(atomic[right]["geometry"])) <= distance:
                    union(left, right)
            except Exception:
                # Bounds already prove that the records are spatially close.
                # Keep them in one cluster rather than risk an artificial seam.
                union(left, right)

    grouped: Dict[int, List[int]] = defaultdict(list)
    for index in range(len(atomic)):
        grouped[find(index)].append(index)
    clusters = sorted(
        (sorted(indices) for indices in grouped.values()),
        key=lambda indices: (
            min(atomic[index]["geometry"].bounds[0] for index in indices),
            min(atomic[index]["geometry"].bounds[1] for index in indices),
            indices[0],
        ),
    )
    return atomic, clusters


def _exclusive_vector_cluster_fallback(
    cluster_records: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Return a no-overlap vector fallback for one failed raster cluster.

    Higher-priority classes own overlap. Terrestrial ownership is resolved
    before marine only for the exceptional cross-domain overlap case; normal
    canonical NWS land/marine inputs do not overlap materially.
    """
    grouped: Dict[Tuple[str, Any], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)
    for index, record in enumerate(cluster_records):
        grouped[(str(record.get("domain") or "terrestrial"), record.get("class_key"))].append((index, record))

    class_rows: List[Dict[str, Any]] = []
    for (domain, class_key), members in grouped.items():
        geometry = _valid_geometry(unary_union([member["geometry"] for _index, member in members]))
        if geometry is None:
            continue
        priority = max((tuple(member.get("priority") or ()) for _index, member in members), default=())
        class_rows.append({
            "domain": domain,
            "class_key": class_key,
            "priority": priority,
            "geometry": geometry,
            "member_indices": [index for index, _member in members],
        })

    output: List[Dict[str, Any]] = []
    claimed_all = None
    # Deterministic domain order is only relevant if malformed source coverage
    # overlaps across the shoreline. It guarantees exclusive publication.
    for domain in ("terrestrial", "marine"):
        claimed_domain = None
        rows = sorted(
            (row for row in class_rows if row["domain"] == domain),
            key=lambda row: (row["priority"], repr(row["class_key"])),
            reverse=True,
        )
        for row in rows:
            geometry = row["geometry"]
            try:
                if claimed_domain is not None:
                    geometry = geometry.difference(claimed_domain)
                if claimed_all is not None:
                    geometry = geometry.difference(claimed_all)
            except Exception:
                pass
            geometry = _valid_geometry(geometry)
            if geometry is None:
                continue
            source_indices = sorted({
                int(cluster_records[index].get("original_source_index", index))
                for index in row["member_indices"]
            })
            for component in _polygon_parts(geometry):
                output.append({
                    "geometry": component,
                    "domain": domain,
                    "class_key": row["class_key"],
                    "source_indices": source_indices,
                    "fabric_applied": False,
                    "cluster_fallback": True,
                })
            claimed_domain = geometry if claimed_domain is None else _valid_geometry(unary_union([claimed_domain, geometry]))
            claimed_all = geometry if claimed_all is None else _valid_geometry(unary_union([claimed_all, geometry]))
    return output


def build_shared_gaussian_fabric(
    records: Sequence[Dict[str, Any]],
    *,
    base_cell_meters: float = 500.0,
    supersample: int = 4,
    gaussian_sigma: float = 1.5,
    occupancy_threshold: float = 0.43,
    gap_close_iterations: int = 2,
    hole_max_sq_meters: float = 100_000_000.0,
    minimum_component_sq_meters: float = 250_000.0,
    maximum_fine_cells: int = 45_000_000,
    maximum_total_fine_cells: Optional[int] = None,
    metric_to_wgs84=None,
    wgs84_to_metric=None,
    processing_mask_geometry: Any = None,
) -> Tuple[Optional[List[Dict[str, Any]]], Dict[str, Any]]:
    """Build the shared fabric in independent spatial clusters.

    Clustering prevents distant alerts (for example California, Alaska, and the
    East Coast) from allocating one mostly empty national grid. A Gaussian halo
    is included in the cluster join distance so pieces that can influence one
    another are processed together. One failed cluster receives an exclusive
    vector fallback without discarding successful fabric output elsewhere.
    """
    stats: Dict[str, Any] = {
        "available": bool(NUMPY_AVAILABLE),
        "numpy_import_error": NUMPY_IMPORT_ERROR,
        "base_cell_meters": float(base_cell_meters),
        "supersample": int(supersample),
        "output_cell_meters": float(base_cell_meters) / max(1, int(supersample)),
        "gaussian_sigma": float(gaussian_sigma),
        "occupancy_threshold": float(occupancy_threshold),
        "gap_close_iterations": int(gap_close_iterations),
        "hole_max_sq_meters": float(hole_max_sq_meters),
        "input_records": len(records),
        "maximum_fine_cells": int(maximum_fine_cells),
        "maximum_total_fine_cells": (
            int(maximum_total_fine_cells)
            if maximum_total_fine_cells is not None
            else None
        ),
        "cluster_local_metric_projection_requested": bool(metric_to_wgs84 and wgs84_to_metric),
        "processing_mask_requested": processing_mask_geometry is not None,
    }
    if not NUMPY_AVAILABLE:
        stats["error"] = "numpy unavailable"
        return None, stats
    if not records:
        stats.update({
            "atomic_records": 0,
            "clusters_total": 0,
            "clusters_fabric_applied": 0,
            "clusters_vector_fallback": 0,
            "output_components": 0,
        })
        return [], stats
    if base_cell_meters <= 0 or supersample < 1:
        stats["error"] = "invalid grid configuration"
        return None, stats

    gaussian_halo_cells = int(math.ceil(3.0 * float(gaussian_sigma)))
    cluster_join_distance = float(base_cell_meters) * float(
        gaussian_halo_cells + max(0, int(gap_close_iterations)) + 3
    )
    atomic, clusters = _cluster_atomic_records(records, cluster_join_distance)
    stats["atomic_records"] = len(atomic)
    stats["clusters_total"] = len(clusters)
    stats["cluster_join_distance_meters"] = cluster_join_distance
    stats["cluster_gaussian_halo_cells"] = gaussian_halo_cells
    stats["cluster_processing"] = True
    if not atomic:
        stats["error"] = "no valid polygon records"
        return None, stats

    output: List[Dict[str, Any]] = []
    cluster_details: List[Dict[str, Any]] = []
    aggregate_sum_keys = (
        "gap_cells_filled",
        "base_hole_cells_filled",
        "base_hole_area_sq_meters",
        "final_hole_cells_filled",
        "final_hole_area_sq_meters",
        "occupied_fine_cells",
        "unassigned_occupied_cells",
        "fine_cells",
        "fine_cells_inside_processing_mask",
        "fine_cells_masked",
        "processing_mask_base_cells",
        "processing_mask_base_cells_excluded",
        "processing_seconds",
        "contour_boundary_cells",
        "contour_segments",
        "contour_polygonized_faces",
        "contour_retained_faces",
    )
    for key in aggregate_sum_keys:
        stats[key] = 0.0 if key.endswith("sq_meters") or key.endswith("seconds") else 0

    clusters_fabric_applied = 0
    clusters_vector_fallback = 0
    clusters_local_metric_projected = 0
    maximum_cluster_fine_cells = 0
    estimated_total_fine_cells = 0
    for cluster_index, atomic_indices in enumerate(clusters):
        cluster_records = [atomic[index] for index in atomic_indices]
        raster_records = cluster_records
        cluster_processing_mask = processing_mask_geometry
        local_reverse = None
        local_projection_center = None
        projection_error = ""
        if metric_to_wgs84 is not None and wgs84_to_metric is not None and shapely_transform is not None:
            try:
                lonlat_geometries = [
                    _valid_geometry(shapely_transform(metric_to_wgs84, record["geometry"]))
                    for record in cluster_records
                ]
                if any(geometry is None for geometry in lonlat_geometries):
                    raise ValueError("one or more cluster geometries failed metric-to-WGS84 conversion")
                local_forward, local_reverse, center_lon, center_lat = _local_wgs84_transformers(lonlat_geometries)
                local_projection_center = [float(center_lon), float(center_lat)]
                if processing_mask_geometry is not None:
                    mask_lonlat = _valid_geometry(
                        shapely_transform(metric_to_wgs84, processing_mask_geometry)
                    )
                    if mask_lonlat is None:
                        raise ValueError("processing mask failed metric-to-WGS84 conversion")
                    cluster_processing_mask = _valid_geometry(
                        shapely_transform(local_forward, mask_lonlat)
                    )
                    if cluster_processing_mask is None:
                        raise ValueError("processing mask failed local metric projection")
                raster_records = []
                for record, lonlat_geometry in zip(cluster_records, lonlat_geometries):
                    local_geometry = _valid_geometry(shapely_transform(local_forward, lonlat_geometry))
                    if local_geometry is None:
                        raise ValueError("one or more WGS84 cluster geometries failed local metric projection")
                    projected = dict(record)
                    projected["geometry"] = local_geometry
                    raster_records.append(projected)
            except Exception as exc:
                projection_error = f"local metric projection failed: {exc}"
                raster_records = []

        if projection_error:
            components = None
            cluster_stats = {"error": projection_error}
        else:
            estimated_cells, estimate_stats = _estimate_fine_grid_cells(
                raster_records,
                base_cell_meters=base_cell_meters,
                supersample=supersample,
                gaussian_sigma=gaussian_sigma,
            )
            total_limit = (
                int(maximum_total_fine_cells)
                if maximum_total_fine_cells is not None
                else 0
            )
            if total_limit > 0 and estimated_total_fine_cells + estimated_cells > total_limit:
                components = None
                cluster_stats = dict(estimate_stats)
                cluster_stats["fine_cells"] = int(estimated_cells)
                cluster_stats["error"] = (
                    f"estimated total fine grid {estimated_total_fine_cells + estimated_cells} "
                    f"cells exceeds safety limit {total_limit}"
                )
            else:
                estimated_total_fine_cells += int(estimated_cells)
                components, cluster_stats = _build_shared_gaussian_fabric_single(
                    raster_records,
                    base_cell_meters=base_cell_meters,
                    supersample=supersample,
                    gaussian_sigma=gaussian_sigma,
                    occupancy_threshold=occupancy_threshold,
                    gap_close_iterations=gap_close_iterations,
                    hole_max_sq_meters=hole_max_sq_meters,
                    minimum_component_sq_meters=minimum_component_sq_meters,
                    maximum_fine_cells=maximum_fine_cells,
                    processing_mask_geometry=cluster_processing_mask,
                )
                for key, value in estimate_stats.items():
                    cluster_stats.setdefault(key, value)
            if components is not None and local_reverse is not None:
                try:
                    for component in components:
                        lonlat_geometry = _valid_geometry(
                            shapely_transform(local_reverse, component["geometry"])
                        )
                        if lonlat_geometry is None:
                            raise ValueError("local raster output failed reverse projection")
                        global_metric_geometry = _valid_geometry(
                            shapely_transform(wgs84_to_metric, lonlat_geometry)
                        )
                        if global_metric_geometry is None:
                            raise ValueError("WGS84 raster output failed publication metric projection")
                        component["geometry"] = global_metric_geometry
                        component["geometry_wgs84"] = lonlat_geometry
                except Exception as exc:
                    components = None
                    cluster_stats["error"] = f"local metric reverse projection failed: {exc}"
        fine_cells = int(cluster_stats.get("fine_cells") or 0)
        maximum_cluster_fine_cells = max(maximum_cluster_fine_cells, fine_cells)
        detail = {
            "cluster_index": cluster_index,
            "atomic_records": len(cluster_records),
            "fine_cells": fine_cells,
            "estimated_fine_cells": int(cluster_stats.get("estimated_fine_cells") or fine_cells),
            "fine_cells_inside_processing_mask": int(
                cluster_stats.get("fine_cells_inside_processing_mask") or fine_cells
            ),
            "fine_cells_masked": int(cluster_stats.get("fine_cells_masked") or 0),
            "output_components": int(cluster_stats.get("output_components") or 0),
            "fabric_applied": components is not None,
            "local_metric_projection": bool(local_reverse is not None),
            "vectorization_mode": str(cluster_stats.get("vectorization_mode") or ""),
            "contour_resolution_meters": float(
                cluster_stats.get("contour_resolution_meters")
                or (float(base_cell_meters) / max(1, int(supersample)))
            ),
            "contour_segments": int(cluster_stats.get("contour_segments") or 0),
        }
        if local_projection_center is not None:
            detail["local_projection_center_lonlat"] = local_projection_center
        if cluster_stats.get("error"):
            detail["error"] = str(cluster_stats.get("error"))[:240]

        if components is not None and local_reverse is not None:
            clusters_local_metric_projected += 1
        if components is None:
            clusters_vector_fallback += 1
            components = _exclusive_vector_cluster_fallback(cluster_records)
            detail["fabric_applied"] = False
            detail["vector_fallback_components"] = len(components)
            fallback_reason = str(cluster_stats.get("error") or "cluster raster fabric failed")[:240]
            for component in components:
                component["cluster_index"] = cluster_index
                component["cluster_fallback_reason"] = fallback_reason
        else:
            clusters_fabric_applied += 1
            for component in components:
                local_sources = [
                    int(index) for index in component.get("source_indices") or []
                    if 0 <= int(index) < len(cluster_records)
                ]
                component["source_indices"] = sorted({
                    int(cluster_records[index].get("original_source_index", index))
                    for index in local_sources
                })
                component["fabric_applied"] = True
                component["cluster_fallback"] = False
                component["cluster_index"] = cluster_index

        output.extend(components)
        for key in aggregate_sum_keys:
            value = cluster_stats.get(key) or 0
            stats[key] += (
                float(value)
                if key.endswith("sq_meters") or key.endswith("seconds")
                else int(value)
            )
        if len(cluster_details) < 80:
            cluster_details.append(detail)

    same_domain_overlap = 0.0
    for left in range(len(output)):
        for right in range(left + 1, len(output)):
            if output[left].get("domain") != output[right].get("domain"):
                continue
            try:
                same_domain_overlap += float(
                    output[left]["geometry"].intersection(output[right]["geometry"]).area
                )
            except Exception:
                same_domain_overlap = float("inf")
                break
        if not math.isfinite(same_domain_overlap):
            break

    if math.isfinite(same_domain_overlap) and same_domain_overlap <= 1.0e-6:
        same_domain_overlap = 0.0

    retained_sources = sorted({
        int(index)
        for component in output
        for index in component.get("source_indices") or []
    })
    stats["total_fine_cells"] = int(stats.get("fine_cells") or 0)
    stats["total_fine_cells_inside_processing_mask"] = int(
        stats.get("fine_cells_inside_processing_mask") or 0
    )
    stats["total_fine_cells_masked"] = int(stats.get("fine_cells_masked") or 0)
    total_fine_cells = int(stats.get("total_fine_cells") or 0)
    stats["total_fine_cell_mask_reduction_percent"] = (
        100.0 * float(stats["total_fine_cells_masked"]) / float(total_fine_cells)
        if total_fine_cells > 0 else 0.0
    )
    stats.update({
        "clusters_fabric_applied": clusters_fabric_applied,
        "clusters_vector_fallback": clusters_vector_fallback,
        "clusters_local_metric_projected": clusters_local_metric_projected,
        "cluster_local_metric_projection_applied": bool(clusters_local_metric_projected),
        "cluster_partial_fallback": bool(clusters_vector_fallback),
        "maximum_cluster_fine_cells": maximum_cluster_fine_cells,
        "estimated_total_fine_cells": int(estimated_total_fine_cells),
        "cluster_details": cluster_details,
        "output_components": len(output),
        "display_classes": len({
            (str(record.get("domain") or "terrestrial"), repr(record.get("class_key")))
            for record in records
        }),
        "same_domain_overlap_sq_meters": float(same_domain_overlap),
        "retained_source_records": len(retained_sources),
        "vectorization_mode": (
            "gaussian-marching-squares-exclusive"
            if clusters_fabric_applied and not clusters_vector_fallback
            else "mixed-contour-and-vector-fallback"
            if clusters_fabric_applied
            else "exclusive-vector-fallback"
        ),
        "contour_resolution_meters": float(base_cell_meters) / max(1, int(supersample)),
        "processing_mask_vector_clipped": bool(processing_mask_geometry is not None),
    })
    return output, stats

