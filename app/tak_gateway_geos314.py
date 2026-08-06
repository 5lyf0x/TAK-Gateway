#!/usr/bin/env python3
"""Private GEOS 3.14 CoverageCleaner bridge for TAK Gateway.

The operating system Shapely package may be linked to an older GEOS release.
This module deliberately uses WKB as the interchange format and calls the
private GEOS C API installed under /opt/tak-gateway/vendor/geos-3.14.1.  That
keeps the NWS coverage cleaner isolated from every non-NWS geometry path and
avoids replacing Debian's system GEOS libraries.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

GEOS_REQUIRED_VERSION = (3, 14, 0)
GEOS_VENDOR_VERSION = "3.14.1"
GEOS_MERGE_MIN_INDEX = 3
DEFAULT_VENDOR_PREFIX = Path(f"/opt/tak-gateway/vendor/geos-{GEOS_VENDOR_VERSION}")


class GEOS314Error(RuntimeError):
    """Raised when the private GEOS runtime cannot complete an operation."""


def _version_tuple(text: str) -> tuple[int, int, int]:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", str(text or ""))
    if not match:
        return (0, 0, 0)
    return tuple(int(match.group(index) or 0) for index in (1, 2, 3))


def _version_number(text: str) -> str:
    version = _version_tuple(text)
    return ".".join(str(part) for part in version) if version != (0, 0, 0) else ""


def _candidate_library_paths() -> List[Path]:
    explicit = str(os.environ.get("TAKGW_GEOS314_LIBRARY") or "").strip()
    prefixes: List[Path] = []
    prefix_text = str(os.environ.get("TAKGW_GEOS314_PREFIX") or "").strip()
    if prefix_text:
        prefixes.append(Path(prefix_text))
    prefixes.append(DEFAULT_VENDOR_PREFIX)
    paths: List[Path] = []
    if explicit:
        paths.append(Path(explicit))
    for prefix in prefixes:
        for libdir in (prefix / "lib", prefix / "lib64"):
            paths.extend((
                libdir / "libgeos_c.so.1",
                libdir / "libgeos_c.so",
            ))
    return paths


def _load_shapely_helpers():
    try:
        from shapely.geometry import GeometryCollection
        from shapely.wkb import loads as load_wkb
    except Exception as exc:  # pragma: no cover - install self-test exercises this
        raise GEOS314Error(f"Shapely is required for WKB interchange: {exc}") from exc
    return GeometryCollection, load_wkb


class GEOS314CoverageRuntime:
    """Thin ctypes wrapper around the re-entrant private GEOS C API."""

    def __init__(self, library_path: Optional[Path] = None) -> None:
        self.library_path = Path(library_path) if library_path else self._find_library()
        self.lib: Optional[ctypes.CDLL] = None
        self.version = ""
        self.error = ""
        self.available = False
        if self.library_path is None:
            self.error = "private GEOS 3.14 C library not found"
            return
        try:
            self.lib = self._load_library(self.library_path)
            self._configure_signatures()
            self.version = self._read_version()
            if _version_tuple(self.version) < GEOS_REQUIRED_VERSION:
                raise GEOS314Error(
                    f"private GEOS {self.version or 'unknown'} is older than 3.14.0"
                )
            for symbol in (
                "GEOSCoverageCleanWithParams_r",
                "GEOSCoverageCleanParams_create_r",
                "GEOSCoverageCleanParams_setOverlapMergeStrategy_r",
                "GEOSCoverageIsValid_r",
                "GEOSCoverageSimplifyVW_r",
            ):
                if not hasattr(self.lib, symbol):
                    raise GEOS314Error(f"required GEOS symbol is missing: {symbol}")
            self.available = True
        except Exception as exc:
            self.error = str(exc)
            self.available = False

    @staticmethod
    def _find_library() -> Optional[Path]:
        for path in _candidate_library_paths():
            try:
                if path.is_file():
                    return path.resolve()
            except Exception:
                continue
        return None

    @staticmethod
    def _load_library(path: Path) -> ctypes.CDLL:
        # Load the matching C++ library first so libgeos_c resolves against the
        # private runtime even on hosts that also have an older system GEOS.
        libdir = path.parent
        core_candidates = sorted(libdir.glob("libgeos.so*"), reverse=True)
        for candidate in core_candidates:
            if candidate.name.startswith("libgeos_c") or not candidate.is_file():
                continue
            try:
                ctypes.CDLL(str(candidate), mode=ctypes.RTLD_GLOBAL)
                break
            except OSError:
                continue
        return ctypes.CDLL(str(path), mode=ctypes.RTLD_LOCAL)

    def _configure_signatures(self) -> None:
        assert self.lib is not None
        lib = self.lib
        void_p = ctypes.c_void_p
        size_p = ctypes.POINTER(ctypes.c_size_t)

        lib.GEOSversion.argtypes = []
        lib.GEOSversion.restype = ctypes.c_char_p
        lib.GEOS_init_r.argtypes = []
        lib.GEOS_init_r.restype = void_p
        lib.GEOS_finish_r.argtypes = [void_p]
        lib.GEOS_finish_r.restype = None

        lib.GEOSWKBReader_create_r.argtypes = [void_p]
        lib.GEOSWKBReader_create_r.restype = void_p
        lib.GEOSWKBReader_destroy_r.argtypes = [void_p, void_p]
        lib.GEOSWKBReader_destroy_r.restype = None
        lib.GEOSWKBReader_read_r.argtypes = [
            void_p, void_p, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_size_t
        ]
        lib.GEOSWKBReader_read_r.restype = void_p

        lib.GEOSWKBWriter_create_r.argtypes = [void_p]
        lib.GEOSWKBWriter_create_r.restype = void_p
        lib.GEOSWKBWriter_destroy_r.argtypes = [void_p, void_p]
        lib.GEOSWKBWriter_destroy_r.restype = None
        lib.GEOSWKBWriter_write_r.argtypes = [void_p, void_p, void_p, size_p]
        lib.GEOSWKBWriter_write_r.restype = ctypes.POINTER(ctypes.c_ubyte)

        lib.GEOSGeom_destroy_r.argtypes = [void_p, void_p]
        lib.GEOSGeom_destroy_r.restype = None
        lib.GEOSFree_r.argtypes = [void_p, void_p]
        lib.GEOSFree_r.restype = None

        lib.GEOSCoverageCleanParams_create_r.argtypes = [void_p]
        lib.GEOSCoverageCleanParams_create_r.restype = void_p
        lib.GEOSCoverageCleanParams_destroy_r.argtypes = [void_p, void_p]
        lib.GEOSCoverageCleanParams_destroy_r.restype = None
        lib.GEOSCoverageCleanParams_setSnappingDistance_r.argtypes = [
            void_p, void_p, ctypes.c_double
        ]
        lib.GEOSCoverageCleanParams_setSnappingDistance_r.restype = ctypes.c_int
        lib.GEOSCoverageCleanParams_setGapMaximumWidth_r.argtypes = [
            void_p, void_p, ctypes.c_double
        ]
        lib.GEOSCoverageCleanParams_setGapMaximumWidth_r.restype = ctypes.c_int
        lib.GEOSCoverageCleanParams_setOverlapMergeStrategy_r.argtypes = [
            void_p, void_p, ctypes.c_int
        ]
        lib.GEOSCoverageCleanParams_setOverlapMergeStrategy_r.restype = ctypes.c_int
        lib.GEOSCoverageCleanWithParams_r.argtypes = [void_p, void_p, void_p]
        lib.GEOSCoverageCleanWithParams_r.restype = void_p

        lib.GEOSCoverageIsValid_r.argtypes = [
            void_p, void_p, ctypes.c_double, ctypes.POINTER(void_p)
        ]
        lib.GEOSCoverageIsValid_r.restype = ctypes.c_int

        lib.GEOSCoverageSimplifyVW_r.argtypes = [
            void_p, void_p, ctypes.c_double, ctypes.c_int
        ]
        lib.GEOSCoverageSimplifyVW_r.restype = void_p

    def _read_version(self) -> str:
        assert self.lib is not None
        raw = self.lib.GEOSversion()
        return raw.decode("utf-8", "replace") if raw else ""

    def status(self) -> Dict[str, Any]:
        symbols = {
            name: bool(self.lib is not None and hasattr(self.lib, name))
            for name in (
                "GEOSCoverageCleanWithParams_r",
                "GEOSCoverageCleanParams_create_r",
                "GEOSCoverageCleanParams_setSnappingDistance_r",
                "GEOSCoverageCleanParams_setGapMaximumWidth_r",
                "GEOSCoverageCleanParams_setOverlapMergeStrategy_r",
                "GEOSCoverageIsValid_r",
                "GEOSCoverageSimplifyVW_r",
            )
        }
        return {
            "available": bool(self.available),
            "version": self.version,
            "version_number": _version_number(self.version),
            "library_path": str(self.library_path or ""),
            "backend": "private-geos-c-api",
            "capability_source": "private-library-version-and-symbol-probe",
            "symbols": symbols,
            "coverage_cleaner": bool(
                self.available and symbols["GEOSCoverageCleanWithParams_r"]
            ),
            "coverage_validator": bool(
                self.available and symbols["GEOSCoverageIsValid_r"]
            ),
            "coverage_simplifier": bool(
                self.available and symbols["GEOSCoverageSimplifyVW_r"]
            ),
            "error": self.error,
        }

    @staticmethod
    def _geometry_collection(geometries: Sequence[Any]) -> Any:
        GeometryCollection, _ = _load_shapely_helpers()
        return GeometryCollection(list(geometries))

    @staticmethod
    def _collection_parts(geometry: Any, expected: int) -> List[Any]:
        parts = list(getattr(geometry, "geoms", []))
        if len(parts) != expected:
            raise GEOS314Error(
                f"GEOS coverage operation returned {len(parts)} geometries; expected {expected}"
            )
        return parts

    def _execute(self, collection: Any, operation) -> Any:
        if not self.available or self.lib is None:
            raise GEOS314Error(self.error or "private GEOS 3.14 runtime is unavailable")
        _, load_wkb = _load_shapely_helpers()
        input_wkb = bytes(collection.wkb)
        if not input_wkb:
            raise GEOS314Error("cannot process empty WKB")

        lib = self.lib
        context = reader = writer = input_geom = output_geom = params = None
        output_buffer = None
        try:
            context = lib.GEOS_init_r()
            if not context:
                raise GEOS314Error("GEOS_init_r failed")
            reader = lib.GEOSWKBReader_create_r(context)
            writer = lib.GEOSWKBWriter_create_r(context)
            if not reader or not writer:
                raise GEOS314Error("GEOS WKB reader/writer initialization failed")
            raw = (ctypes.c_ubyte * len(input_wkb)).from_buffer_copy(input_wkb)
            input_geom = lib.GEOSWKBReader_read_r(context, reader, raw, len(input_wkb))
            if not input_geom:
                raise GEOS314Error("private GEOS could not parse input WKB")
            output_geom, params = operation(lib, context, input_geom)
            if not output_geom:
                raise GEOS314Error("private GEOS coverage operation returned NULL")
            output_size = ctypes.c_size_t(0)
            output_buffer = lib.GEOSWKBWriter_write_r(
                context, writer, output_geom, ctypes.byref(output_size)
            )
            if not output_buffer or output_size.value == 0:
                raise GEOS314Error("private GEOS returned empty output WKB")
            output_wkb = ctypes.string_at(output_buffer, output_size.value)
            return load_wkb(output_wkb)
        finally:
            if context and output_buffer:
                lib.GEOSFree_r(context, output_buffer)
            if context and params:
                lib.GEOSCoverageCleanParams_destroy_r(context, params)
            if context and output_geom:
                lib.GEOSGeom_destroy_r(context, output_geom)
            if context and input_geom:
                lib.GEOSGeom_destroy_r(context, input_geom)
            if context and writer:
                lib.GEOSWKBWriter_destroy_r(context, writer)
            if context and reader:
                lib.GEOSWKBReader_destroy_r(context, reader)
            if context:
                lib.GEOS_finish_r(context)

    def clean(
        self,
        geometries: Sequence[Any],
        *,
        snapping_distance: float,
        gap_maximum_width: float,
        overlap_merge_strategy: int = GEOS_MERGE_MIN_INDEX,
    ) -> List[Any]:
        collection = self._geometry_collection(geometries)

        def operation(lib, context, input_geom):
            params = lib.GEOSCoverageCleanParams_create_r(context)
            if not params:
                raise GEOS314Error("GEOSCoverageCleanParams_create_r failed")
            settings = (
                lib.GEOSCoverageCleanParams_setSnappingDistance_r(
                    context, params, float(snapping_distance)
                ),
                lib.GEOSCoverageCleanParams_setGapMaximumWidth_r(
                    context, params, float(gap_maximum_width)
                ),
                lib.GEOSCoverageCleanParams_setOverlapMergeStrategy_r(
                    context, params, int(overlap_merge_strategy)
                ),
            )
            if any(value != 1 for value in settings):
                lib.GEOSCoverageCleanParams_destroy_r(context, params)
                raise GEOS314Error("GEOS CoverageCleaner parameter setup failed")
            return lib.GEOSCoverageCleanWithParams_r(context, input_geom, params), params

        output = self._execute(collection, operation)
        parts = self._collection_parts(output, len(geometries))
        if not self.validate(parts, gap_width=0.0):
            raise GEOS314Error("private GEOS CoverageCleaner returned an invalid coverage")
        return parts

    def simplify(
        self,
        geometries: Sequence[Any],
        *,
        tolerance: float,
        preserve_boundary: bool = True,
    ) -> List[Any]:
        collection = self._geometry_collection(geometries)

        def operation(lib, context, input_geom):
            output = lib.GEOSCoverageSimplifyVW_r(
                context,
                input_geom,
                float(tolerance),
                1 if preserve_boundary else 0,
            )
            return output, None

        output = self._execute(collection, operation)
        parts = self._collection_parts(output, len(geometries))
        if not self.validate(parts, gap_width=0.0):
            raise GEOS314Error("private GEOS coverage simplifier returned an invalid coverage")
        return parts

    def validate(self, geometries: Sequence[Any], *, gap_width: float = 0.0) -> bool:
        """Validate a polygonal coverage in the same private GEOS context.

        WKB remains the ownership boundary: no Shapely GEOS pointer ever crosses
        into the private GEOS 3.14 runtime.
        """
        if not self.available or self.lib is None:
            raise GEOS314Error(self.error or "private GEOS 3.14 runtime is unavailable")
        collection = self._geometry_collection(geometries)
        input_wkb = bytes(collection.wkb)
        if not input_wkb:
            raise GEOS314Error("cannot validate empty WKB")

        lib = self.lib
        context = reader = input_geom = None
        invalid_edges = ctypes.c_void_p()
        try:
            context = lib.GEOS_init_r()
            if not context:
                raise GEOS314Error("GEOS_init_r failed")
            reader = lib.GEOSWKBReader_create_r(context)
            if not reader:
                raise GEOS314Error("GEOS WKB reader initialization failed")
            raw = (ctypes.c_ubyte * len(input_wkb)).from_buffer_copy(input_wkb)
            input_geom = lib.GEOSWKBReader_read_r(context, reader, raw, len(input_wkb))
            if not input_geom:
                raise GEOS314Error("private GEOS could not parse validation WKB")
            outcome = int(lib.GEOSCoverageIsValid_r(
                context,
                input_geom,
                float(gap_width),
                ctypes.byref(invalid_edges),
            ))
            if outcome == 2:
                raise GEOS314Error("GEOSCoverageIsValid_r reported an exception")
            return outcome == 1
        finally:
            if context and invalid_edges.value:
                lib.GEOSGeom_destroy_r(context, invalid_edges)
            if context and input_geom:
                lib.GEOSGeom_destroy_r(context, input_geom)
            if context and reader:
                lib.GEOSWKBReader_destroy_r(context, reader)
            if context:
                lib.GEOS_finish_r(context)

    def self_test(self) -> Dict[str, Any]:
        if not self.available:
            raise GEOS314Error(self.error or "private GEOS runtime is unavailable")
        try:
            from shapely.geometry import Polygon
            from shapely.ops import unary_union
        except Exception as exc:
            raise GEOS314Error(f"Shapely self-test dependency is unavailable: {exc}") from exc

        high = Polygon([(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)])
        low = Polygon([(8, 0), (18, 0), (18, 10), (8, 10), (8, 0)])
        cleaned = self.clean(
            [high, low],
            snapping_distance=0.0,
            gap_maximum_width=0.0,
            overlap_merge_strategy=GEOS_MERGE_MIN_INDEX,
        )
        if len(cleaned) != 2:
            raise GEOS314Error("CoverageCleaner self-test changed member count")
        if any(geometry is None or geometry.is_empty or not geometry.is_valid for geometry in cleaned):
            raise GEOS314Error("CoverageCleaner self-test returned invalid geometry")
        overlap = float(cleaned[0].intersection(cleaned[1]).area)
        if overlap > 1e-8:
            raise GEOS314Error(f"CoverageCleaner self-test left overlap area {overlap}")
        if not math.isclose(float(cleaned[0].area), 100.0, rel_tol=0.0, abs_tol=1e-8):
            raise GEOS314Error(
                f"MERGE_MIN_INDEX did not preserve first-input ownership: {cleaned[0].area}"
            )
        if not math.isclose(float(cleaned[1].area), 80.0, rel_tol=0.0, abs_tol=1e-8):
            raise GEOS314Error(
                f"MERGE_MIN_INDEX did not remove overlap from later input: {cleaned[1].area}"
            )
        expected_union = float(unary_union([high, low]).area)
        actual_union = float(unary_union(cleaned).area)
        if not math.isclose(actual_union, expected_union, rel_tol=0.0, abs_tol=1e-8):
            raise GEOS314Error(
                f"CoverageCleaner self-test changed union area: {actual_union} != {expected_union}"
            )
        if not self.validate(cleaned, gap_width=0.0):
            raise GEOS314Error("private GEOS coverage validator rejected cleaned output")
        simplified = self.simplify(cleaned, tolerance=0.25, preserve_boundary=True)
        if len(simplified) != 2 or any(geometry.is_empty for geometry in simplified):
            raise GEOS314Error("coverage simplifier self-test failed")
        return {
            **self.status(),
            "self_test": "passed",
            "overlap_area": overlap,
            "input_union_area": expected_union,
            "output_union_area": actual_union,
            "merge_strategy": "minimum-input-index",
        }


_RUNTIME: Optional[GEOS314CoverageRuntime] = None


def get_geos314_runtime(*, refresh: bool = False) -> GEOS314CoverageRuntime:
    global _RUNTIME
    if refresh or _RUNTIME is None:
        _RUNTIME = GEOS314CoverageRuntime()
    return _RUNTIME


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="TAK Gateway private GEOS 3.14 runtime")
    parser.add_argument("--status", action="store_true", help="print runtime status as JSON")
    parser.add_argument("--self-test", action="store_true", help="run a real CoverageCleaner smoke test")
    args = parser.parse_args(argv)
    runtime = get_geos314_runtime(refresh=True)
    try:
        payload = runtime.self_test() if args.self_test else runtime.status()
    except Exception as exc:
        payload = {**runtime.status(), "self_test": "failed", "error": str(exc)}
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 1
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0 if payload.get("available") else 1


if __name__ == "__main__":
    raise SystemExit(main())
