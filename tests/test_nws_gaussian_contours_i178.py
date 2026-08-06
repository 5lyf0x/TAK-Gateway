#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

from tak_gateway_nws_raster_fabric import build_shared_gaussian_fabric


PRESETS = {
    125: (500.0, 4, 1.5),
    200: (600.0, 3, 1.25),
    250: (500.0, 2, 1.5),
    300: (600.0, 2, 1.25),
    500: (500.0, 1, 1.5),
}


def _record(geometry, class_key, priority):
    return {
        "geometry": geometry,
        "domain": "terrestrial",
        "class_key": class_key,
        "priority": priority,
    }


def _non_axis_segments(geometry, tolerance=1.0e-6):
    count = 0
    for polygon in (
        [geometry]
        if geometry.geom_type == "Polygon"
        else list(geometry.geoms)
    ):
        rings = [polygon.exterior, *polygon.interiors]
        for ring in rings:
            coordinates = list(ring.coords)
            for left, right in zip(coordinates, coordinates[1:]):
                dx = abs(float(right[0]) - float(left[0]))
                dy = abs(float(right[1]) - float(left[1]))
                if dx > tolerance and dy > tolerance:
                    count += 1
    return count


def test_every_cell_preset_publishes_subcell_gaussian_diagonal_contours():
    # Two classes share a long diagonal. The former row-run polygonizer could
    # only publish horizontal/vertical cell edges, especially obvious at 500 m.
    lower = Polygon([(0, 0), (20_000, 0), (0, 20_000)])
    upper = Polygon([(20_000, 0), (20_000, 20_000), (0, 20_000)])

    for output_cell, (base_cell, supersample, sigma) in PRESETS.items():
        components, stats = build_shared_gaussian_fabric(
            [
                _record(lower, (1, 1), (1, 1)),
                _record(upper, (3, 3), (3, 3)),
            ],
            base_cell_meters=base_cell,
            supersample=supersample,
            gaussian_sigma=sigma,
            minimum_component_sq_meters=1.0,
        )
        assert components is not None
        assert len(components) == 2
        assert stats["vectorization_mode"] == "gaussian-marching-squares-exclusive"
        assert stats["contour_resolution_meters"] == float(output_cell)
        assert stats["contour_segments"] > 0
        assert stats["same_domain_overlap_sq_meters"] == 0.0

        geometries = [component["geometry"] for component in components]
        assert all(geometry.is_valid for geometry in geometries)
        assert unary_union(geometries).is_valid
        assert geometries[0].intersection(geometries[1]).area <= 1.0e-6
        assert geometries[0].boundary.intersection(geometries[1].boundary).length > 0.0
        assert sum(_non_axis_segments(geometry) for geometry in geometries) > 0


def test_sigma_1_5_fastest_profile_preserves_curved_contour_and_exact_mask_clip():
    outer = box(-12_000, -12_000, 12_000, 12_000)
    inner = Point(0, 0).buffer(6_000, quad_segs=64)
    processing_mask = Point(0, 0).buffer(10_000, quad_segs=96)

    components, stats = build_shared_gaussian_fabric(
        [
            _record(outer, (1, 1), (1, 1)),
            _record(inner, (3, 3), (3, 3)),
        ],
        base_cell_meters=500.0,
        supersample=1,
        gaussian_sigma=1.5,
        minimum_component_sq_meters=1.0,
        processing_mask_geometry=processing_mask,
    )

    assert components is not None
    assert len(components) == 2
    assert stats["gaussian_sigma"] == 1.5
    assert stats["output_cell_meters"] == 500.0
    assert stats["vectorization_mode"] == "gaussian-marching-squares-exclusive"
    assert stats["processing_mask_vector_clipped"] is True
    assert stats["same_domain_overlap_sq_meters"] == 0.0

    geometries = [component["geometry"] for component in components]
    assert all(geometry.is_valid for geometry in geometries)
    assert all(geometry.difference(processing_mask).area <= 1.0e-6 for geometry in geometries)
    assert sum(_non_axis_segments(geometry) for geometry in geometries) > 20
