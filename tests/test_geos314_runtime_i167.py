#!/usr/bin/env python3
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import tak_gateway_geos314 as geos


def test_wrapper_and_installer_contract():
    wrapper = (ROOT / "app/tak_gateway_geos314.py").read_text()
    installer = (ROOT / "install.sh").read_text()
    assert geos.GEOS_VENDOR_VERSION == "3.14.1"
    assert geos.GEOS_MERGE_MIN_INDEX == 3
    for symbol in (
        "GEOSCoverageCleanWithParams_r",
        "GEOSCoverageCleanParams_setOverlapMergeStrategy_r",
        "GEOSCoverageIsValid_r",
        "GEOSCoverageSimplifyVW_r",
    ):
        assert symbol in wrapper
    assert "3c20919cda9a505db07b5216baa980bacdaa0702da715b43f176fb07eff7e716" in installer
    assert 'tak_gateway_geos314.py" --self-test' in installer
    assert "install_private_geos" in installer
    assert geos._version_tuple("3.14.1-CAPI-1.20.5") >= (3, 14, 0)
    assert geos._version_number("3.14.1-CAPI-1.20.5") == "3.14.1"


def test_private_pointer_ownership_boundary_contract():
    source = (ROOT / "app/tak_gateway_geos314.py").read_text()
    assert "bytes(collection.wkb)" in source
    assert "GEOSWKBReader_read_r" in source
    assert "GEOSWKBWriter_write_r" in source
    assert "GEOSGeom_destroy_r" in source
    assert "GEOSFree_r" in source
    assert "no Shapely GEOS pointer ever crosses" in source


if __name__ == "__main__":
    test_wrapper_and_installer_contract()
    test_private_pointer_ownership_boundary_contract()
    print("Private GEOS 3.14 runtime contract i167 tests passed")
