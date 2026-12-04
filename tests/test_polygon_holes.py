"""Request-side polygon rings and holes, including fake-GribJump streaming (no FDB)."""

import copy
import json
from pathlib import Path

import pytest
from polytope_feature import shapes
from shapely.geometry import Point, Polygon

from polytope_mars.config import PolytopeMarsConfig
from polytope_mars.features.polygon import Polygons
from polytope_mars.limits import estimate_points_per_field
from polytope_mars.testing.configs import fake_gribjump_config_dict
from polytope_mars.testing.golden import load_case, make_polytope_mars
from polytope_mars.utils.areas import get_polygon_area

# Anticlockwise outer and clockwise holes in (lon, lat); closing vertex omitted.
OUTER = [[40, 10], [40, 12], [42, 12], [42, 10]]
HOLE = [[40.5, 10.5], [41.5, 10.5], [41.5, 11.5], [40.5, 11.5]]
OTHER = [[43, 10], [43, 11], [44, 11], [44, 10]]
SMALL_HOLE = [[40.1, 10.1], [40.3, 10.1], [40.3, 10.3], [40.1, 10.3]]


def feature(shape, **kwargs):
    return Polygons({"type": "polygon", "shape": copy.deepcopy(shape), **kwargs}, PolytopeMarsConfig())


def extract(shape, axes=None, labels=None):
    case = load_case(Path(__file__).parent / "golden" / "cases" / "o1280_bbox_ensemble.yaml")
    case["request"].update({"number": "1", "step": "0"})
    case["request"]["feature"] = {"type": "polygon", "shape": copy.deepcopy(shape)}
    if axes is not None:
        case["request"]["feature"]["axes"] = axes
    if labels is not None:
        case["request"]["feature"]["labels"] = labels
    pm, request = make_polytope_mars(case)
    return b"".join(pm.extract_stream(request))


def cells(payload):
    result = set()
    for coverage in json.loads(payload)["coverages"]:
        composite = coverage["domain"]["axes"]["composite"]
        # Legacy polygon output names these x/y/z but still writes lat/lon/level.
        result.update((p[0], p[1]) for p in composite["values"])
    return result


@pytest.mark.parametrize("shape", [OUTER, [OUTER, OTHER]])
def test_legacy_filled_polygons_are_direction_free(shape):
    reversed_shape = shape[::-1] if shape is OUTER else [ring[::-1] for ring in shape]
    assert cells(extract(shape)) == cells(extract(reversed_shape))
    expected_area = get_polygon_area(OUTER) + (get_polygon_area(OTHER) if shape is not OUTER else 0)
    assert feature(shape).area == expected_area


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("lon_first", [False, True])
def test_holes_excluded_and_outer_points_preserved(closed, lon_first):
    polygons = [[OUTER, HOLE, SMALL_HOLE], [OTHER]]
    if closed:
        polygons = [[ring + ring[:1] for ring in polygon] for polygon in polygons]
    axes = ["latitude", "longitude"]
    if lon_first:
        polygons = [[[p[::-1] for p in ring] for ring in polygon] for polygon in polygons]
        axes.reverse()
    selected = cells(extract(polygons, axes=axes, labels=["shore", "island"]))
    filled = cells(extract([OUTER, OTHER]))
    hole_geoms = [Polygon([(lon, lat) for lat, lon in ring]) for ring in [HOLE, SMALL_HOLE]]
    # Avoid specifying edge inclusion: pin every strictly interior hole point as excluded.
    expected = {p for p in filled if not any(h.contains(Point(p[1], p[0])) for h in hole_geoms)}
    assert selected == expected
    assert 0 < len(selected) < len(filled)
    assert selected & cells(extract(OTHER))
    assert selected & cells(extract(OUTER))


def test_closing_vertex_optional_and_axes_equivalent():
    open_shape = [[OUTER, HOLE]]
    closed = [[ring + ring[:1] for ring in open_shape[0]]]
    swapped = [[[p[::-1] for p in ring] for ring in open_shape[0]]]
    expected = cells(extract(open_shape))
    assert cells(extract(closed)) == expected
    assert cells(extract(swapped, axes=["longitude", "latitude"])) == expected


@pytest.mark.parametrize("reverse", [False, True])
def test_new_single_ring_polygon_is_direction_free_and_uses_legacy_shape(reverse):
    ring = OUTER[::-1] if reverse else OUTER
    assert cells(extract([[ring]])) == cells(extract(OUTER))
    assert isinstance(feature([[ring]]).get_shapes()[0]._shapes[0], shapes.Polygon)


@pytest.mark.parametrize("ring_index,direction", [(0, "anticlockwise"), (1, "clockwise")])
@pytest.mark.parametrize("lon_first", [False, True])
def test_wrong_winding_names_polygon_and_ring(ring_index, direction, lon_first):
    polygon = copy.deepcopy([OUTER, HOLE])
    polygon[ring_index].reverse()
    axes = ["latitude", "longitude"]
    if lon_first:
        polygon = [[p[::-1] for p in ring] for ring in polygon]
        axes.reverse()
    with pytest.raises(ValueError, match=f"Polygon 1 ring {ring_index} must be {direction}"):
        feature([[OTHER], polygon], axes=axes)


@pytest.mark.parametrize(
    "hole",
    [
        [[lat + 5, lon] for lat, lon in HOLE],
        [[lat + 1, lon] for lat, lon in HOLE],
        [[39, 9], [43, 9], [43, 13], [39, 13]],
    ],
    ids=["outside", "partly-outside", "enclosing"],
)
def test_hole_must_be_covered_by_outer(hole):
    with pytest.raises(ValueError, match="Polygon 0 ring 1 hole must be inside its outer ring"):
        feature([[OUTER, hole]])


@pytest.mark.parametrize(
    "shape",
    [
        [],
        [OUTER, []],
        [[OUTER, []]],
        [[[]]],
        [OUTER, [HOLE]],
        [[OUTER], OTHER],
        [[[OUTER, HOLE]]],
        [[[[OUTER]]]],
        [[1, 2], [3, 4]],
        [[1, 2], [3, 4], [1, 2]],
        [[40, 10, 0], [40, 12, 0], [42, 12, 0]],
        [[40, 10], [40, float("nan")], [42, 12]],
        [[40, 10], [40, "12"], [42, 12]],
    ],
)
def test_invalid_shapes_have_actionable_errors(shape):
    with pytest.raises(ValueError, match="list of points.*list of rings.*list of polygons"):
        feature(shape)


@pytest.mark.parametrize(
    "labels,message",
    [
        (["shore"], r"Number of labels \(1\) must match number of polygons \(2\)"),
        (["shore", "shore"], "Polygon labels must be unique"),
        ([True, "island"], "Polygon labels must be strings or integers"),
        ("shore", "Polygon labels must be a list"),
    ],
)
def test_labels_count_polygons_not_rings(labels, message):
    with pytest.raises(ValueError, match=message):
        feature([[OUTER, HOLE], [OTHER]], labels=labels)


def test_one_tag_per_polygon_including_all_its_triangles():
    union = feature([[OUTER, HOLE], [OTHER]], labels=["shore", 2]).get_shapes()[0]
    assert isinstance(union._shapes[0], shapes.PolygonWithHoles)
    assert isinstance(union._shapes[1], shapes.Polygon)
    assert {p.tag for p in union._shapes[0].polytope()} == {(0, "shore")}
    assert {p.tag for p in union._shapes[1].polytope()} == {(1, 2)}


def test_vertex_limit_counts_all_rings_and_closing_vertices():
    config = PolytopeMarsConfig()
    config.limits.max_polygon_points = 8
    Polygons({"type": "polygon", "shape": [[OUTER, HOLE]]}, config)
    with pytest.raises(ValueError, match="Number of points 9 exceeds the maximum of 8"):
        Polygons({"type": "polygon", "shape": [[OUTER + OUTER[:1], HOLE]]}, config)


def test_area_and_point_estimate_subtract_holes_in_axes_order():
    polygon = feature([[OUTER, HOLE], [OTHER]])
    swapped = feature(
        [[[p[::-1] for p in ring] for ring in rings] for rings in [[OUTER, HOLE], [OTHER]]],
        axes=["longitude", "latitude"],
    )
    expected = get_polygon_area(OUTER) - get_polygon_area(HOLE) + get_polygon_area(OTHER)
    assert polygon.area == pytest.approx(expected)
    assert swapped.area == pytest.approx(expected)
    options = fake_gribjump_config_dict("octahedral_1280")["options"]
    assert estimate_points_per_field(polygon, options) == pytest.approx(estimate_points_per_field(swapped, options))
    assert estimate_points_per_field(feature([[OUTER, HOLE]]), options) < estimate_points_per_field(
        feature(OUTER), options
    )


def test_legacy_nested_rings_remain_filled_not_holes():
    selected = cells(extract([OUTER, HOLE]))
    assert selected == cells(extract(OUTER))
    assert selected & cells(extract(HOLE))


def test_legacy_lon_first_and_closing_vertex_optional():
    expected = cells(extract(OUTER))
    assert cells(extract(OUTER + OUTER[:1])) == expected
    assert cells(extract([p[::-1] for p in OUTER], axes=["longitude", "latitude"])) == expected
