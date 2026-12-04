"""Bounding-box semantics (#108) in streaming: the size estimates and the extraction.

The longitude axis is cyclic, so a box is defined by the longitude interval(s) it selects, not by the order of its
corners: ``west 170, east -170`` is the 20 degree box over the antimeridian (not the 340 degree box between the
same corner values), ``axes`` may list ``longitude`` first, and ``west 350, east -10`` is the same longitude
twice, a zero-width box with area 0.  These tests pin that the pre-slicing estimates
(:func:`polytope_mars.limits.estimate_points_per_field` and ``estimate_tree_bytes``) and the cells that
``extract`` / ``extract_stream`` return follow it, against the fake GribJump of ``polytope_mars.testing`` (no FDB).
"""

import copy
import json
import math
from pathlib import Path

import pytest

from polytope_mars.config import PolytopeMarsConfig
from polytope_mars.features.boundingbox import BoundingBox
from polytope_mars.limits import (
    _centre_latitude,
    estimate_points_per_field,
    estimate_tree_bytes,
    grid_density,
)
from polytope_mars.testing.configs import fake_gribjump_config_dict
from polytope_mars.testing.golden import load_case, make_polytope_mars

GOLDEN = Path(__file__).parent / "golden"
CDT_OPTIONS = fake_gribjump_config_dict("healpix_1024")["options"]
O1280 = fake_gribjump_config_dict("octahedral_1280")["options"]
#: a regular lat/lon grid: its density depends on the latitude, so the centre latitude matters
REGULAR = {
    "axis_config": [
        {"axis_name": "values", "transformations": [{"name": "mapper", "type": "regular", "resolution": 320}]}
    ]
}

#: "Europe hourly for a month" on climate-dt: 720 branches of the tree
HOURLY_MONTH = {
    "dataset": "climate-dt",
    "class": "d1",
    "date": "20200101/to/20200130",
    "time": "0000/to/2300",
    "param": "167",
    "levtype": "sfc",
}

#: the same 20 degree wide, 2 degree high box, written four ways
LAT_LON_ANTIMERIDIAN = ([[10, 170], [12, -170]], None)
LAT_LON_UNWRAPPED = ([[10, 170], [12, 190]], None)
LON_LAT_ANTIMERIDIAN = ([[170, 10], [-170, 12]], ["longitude", "latitude"])
LAT_LON_PLAIN = ([[10, 10], [12, 30]], None)
SAME_LONGITUDE = ([[10, 350], [12, -10]], None)


def case(name):
    return load_case(GOLDEN / "cases" / f"{name}.yaml")


def box(spec):
    points, axes = spec
    config = {"type": "boundingbox", "points": copy.deepcopy(points)}
    if axes is not None:
        config["axes"] = list(axes)
    return BoundingBox(config, PolytopeMarsConfig())


# --- the centre latitude reads the corners by axis name ---------------------------------------------


@pytest.mark.parametrize(
    "spec,expected",
    [
        (([[10, 170], [30, -170]], None), 20.0),
        (([[170, 10], [-170, 30]], ["longitude", "latitude"]), 20.0),
        (([[10, 170, 500], [30, -170, 500]], ["latitude", "longitude", "levelist"]), 20.0),
        (([[500, 170, 10], [500, -170, 30]], ["levelist", "longitude", "latitude"]), 20.0),
        (([[170, 500, 10], [-170, 500, 30]], ["longitude", "levelist", "latitude"]), 20.0),
    ],
)
def test_centre_latitude_is_mapped_by_axes(spec, expected):
    assert _centre_latitude(box(spec)) == pytest.approx(expected)


def test_centre_latitude_of_the_other_features_is_unchanged():
    class Circle:
        center = [[40.0, 100.0]]
        axes = ["latitude", "longitude"]

    class Polygon:
        shape = [[[10.0, 0.0], [10.0, 10.0], [30.0, 10.0], [30.0, 0.0]]]
        axes = ["latitude", "longitude"]

    class NoAxes:
        points = [[5.0, 100.0], [15.0, 120.0]]

    assert _centre_latitude(Circle()) == 40.0
    assert _centre_latitude(Polygon()) == 20.0
    assert _centre_latitude(NoAxes()) == 10.0  # a feature without axes is latitude first
    assert _centre_latitude(object()) == 0.0


def test_a_lon_first_box_is_sized_at_its_own_latitude_not_its_longitude():
    # on a regular grid the density depends on the latitude: a lon-first box at 60-62 N read positionally
    # would be sized at latitude (0 + 20) / 2 = 10, where the grid is much denser in km^2 terms.
    lat_lon = box(([[60, 0], [62, 20]], None))
    lon_lat = box(([[0, 60], [20, 62]], ["longitude", "latitude"]))
    assert lat_lon.area_bb == pytest.approx(lon_lat.area_bb)
    assert estimate_points_per_field(lon_lat, REGULAR) == pytest.approx(estimate_points_per_field(lat_lon, REGULAR))
    assert grid_density(REGULAR, 61) > grid_density(REGULAR, 0)  # the latitude does matter on this grid
    assert estimate_points_per_field(lon_lat, REGULAR) > 1.5 * lon_lat.area_bb * grid_density(REGULAR, 0)


# --- the estimates of an antimeridian / lon-first box -----------------------------------------------


@pytest.mark.parametrize("options", [O1280, REGULAR, CDT_OPTIONS], ids=["o1280", "regular", "healpix"])
@pytest.mark.parametrize("spec", [LAT_LON_UNWRAPPED, LON_LAT_ANTIMERIDIAN], ids=["unwrapped", "lon-first"])
def test_points_per_field_of_an_antimeridian_box_equal_its_equivalents(spec, options):
    crossing = estimate_points_per_field(box(LAT_LON_ANTIMERIDIAN), options)
    assert crossing is not None and math.isfinite(crossing) and crossing > 0
    assert estimate_points_per_field(box(spec), options) == pytest.approx(crossing, rel=1e-9)
    # as many points as a 20 degree wide box in the same latitude band (to the geodesic area's few tenths of a
    # percent: the edges are geodesics, so two 10 degree pieces are not one 20 degree piece), and a small part of
    # the globe: 20/360 of the band, not the 340 degrees between the two corner values
    assert crossing == pytest.approx(estimate_points_per_field(box(LAT_LON_PLAIN), options), rel=0.02)
    wide = estimate_points_per_field(box(([[10, 170], [12, 10]], None)), options)  # lon 170 -> 10: 200 degrees
    assert crossing < wide / 5


def test_the_antimeridian_estimate_is_the_sum_of_its_two_pieces():
    area = box(LAT_LON_ANTIMERIDIAN).area_bb
    assert area == pytest.approx(
        box(([[10, 170], [12, 180]], None)).area_bb + box(([[10, -180], [12, -170]], None)).area_bb
    )
    band = box(([[10, 0], [12, 360]], None)).area_bb  # the whole 2 degree band: an explicit full sweep
    assert 0 < area < 0.06 * band  # 20/360 of it


def test_tree_bytes_of_an_antimeridian_box_equal_its_equivalents():
    crossing = estimate_tree_bytes(HOURLY_MONTH, box(LAT_LON_ANTIMERIDIAN), CDT_OPTIONS, 40)
    assert crossing is not None and math.isfinite(crossing) and crossing > 0
    for spec in (LAT_LON_UNWRAPPED, LON_LAT_ANTIMERIDIAN):
        assert estimate_tree_bytes(HOURLY_MONTH, box(spec), CDT_OPTIONS, 40) == pytest.approx(crossing, rel=1e-9)
    # comparable to the 20 degree box in the same band, not to the 340 degree one between the corner values
    plain = estimate_tree_bytes(HOURLY_MONTH, box(LAT_LON_PLAIN), CDT_OPTIONS, 40)
    assert crossing == pytest.approx(plain, rel=0.02)


@pytest.mark.parametrize("points", [[[10, 350], [12, -10]], [[10, 370], [12, 10]], [[10, 180], [12, -180]]])
def test_a_same_longitude_box_has_area_zero_and_no_estimate(points):
    feature = box((points, None))
    assert feature.area_bb == 0
    assert estimate_points_per_field(feature, O1280) is None
    assert estimate_tree_bytes(HOURLY_MONTH, feature, CDT_OPTIONS, 40) is None


def test_a_same_longitude_box_in_lon_first_axes_has_no_estimate_either():
    feature = box(([[350, 10], [-10, 12]], ["longitude", "latitude"]))
    assert feature.area_bb == 0
    assert estimate_points_per_field(feature, O1280) is None


def test_max_points_per_field_sizes_an_antimeridian_box_as_the_small_box_it_is():
    # ~7000 points per field on O1280: a limit of 20000 passes the 20 degree box over the seam, and a
    # box sized from its corner values (170 -> 10 = 160 degrees, ~58000 points) would be refused.
    c = case("o1280_bbox_ensemble")
    c["request"].update({"number": "1", "step": "0"})
    for spec, refused in ((LAT_LON_ANTIMERIDIAN, False), (([[10, 170], [12, 10]], None), True)):
        c["request"]["feature"] = {"type": "boundingbox", "points": spec[0]}
        pm, request = make_polytope_mars(c, None, {"limits": {"max_points_per_field": 20000}})
        if refused:
            with pytest.raises(ValueError, match="grid points per field"):
                pm.extract(request)
        else:
            assert pm.extract(request)["coverages"]


# --- the cells extract / extract_stream return -----------------------------------------------------


def _cells(coverage_doc):
    """``[(latitude, longitude), ...]`` of every coverage of an extraction, by coordinate name."""
    cells = []
    for coverage in coverage_doc["coverages"]:
        composite = coverage["domain"]["axes"]["composite"]
        names = composite["coordinates"]
        lat, lon = names.index("latitude"), names.index("longitude")
        cells += [(v[lat], v[lon]) for v in composite["values"]]
    return cells


def _signed(lon):
    return ((lon + 180) % 360) - 180


def _antimeridian_case(spec):
    c = case("o1280_bbox_ensemble")
    points, axes = spec
    c["request"].update({"number": "1", "step": "0"})
    c["request"]["feature"] = {"type": "boundingbox", "points": points}
    if axes is not None:
        c["request"]["feature"]["axes"] = axes
    return c


def _extract(c):
    pm, request = make_polytope_mars(c)
    return pm.extract(request)


@pytest.mark.parametrize("spec", [LAT_LON_ANTIMERIDIAN, LON_LAT_ANTIMERIDIAN], ids=["lat-lon", "lon-first"])
def test_an_antimeridian_box_returns_cells_on_both_sides_of_the_seam(spec):
    cells = _cells(_extract(_antimeridian_case(spec)))
    assert cells
    lats = [lat for lat, _ in cells]
    lons = [lon for _, lon in cells]
    # nothing outside the 20 degree band across the seam, nor outside the latitudes of the box
    assert all(10 <= lat <= 12 for lat in lats)
    assert all(-180 <= _signed(lon) <= -170 or 170 <= _signed(lon) <= 180 for lon in lons), (min(lons), max(lons))
    # and both pieces of the box are there: east of 170 and west of -170
    east = [lon for lon in lons if 170 <= lon <= 180]
    west = [lon for lon in lons if 180 < lon <= 190 or -180 <= lon <= -170]
    assert east and west
    assert max(lons) - min(lons) <= 20 + 1e-6  # in one convention, no cell near the prime meridian
    # about half and half (the grid is regular in longitude)
    assert 0.4 < len(east) / len(cells) < 0.6


def test_the_lon_first_antimeridian_box_returns_the_same_cells_as_lat_lon():
    lat_lon = _cells(_extract(_antimeridian_case(LAT_LON_ANTIMERIDIAN)))
    lon_lat = _cells(_extract(_antimeridian_case(LON_LAT_ANTIMERIDIAN)))
    assert sorted(lat_lon) == sorted(lon_lat)


def test_extract_stream_of_an_antimeridian_box_equals_extract():
    c = _antimeridian_case(LAT_LON_ANTIMERIDIAN)
    pm, request = make_polytope_mars(c)
    streamed = b"".join(pm.extract_stream(request))
    assert json.loads(streamed) == _extract(c)
