"""Polygon validation before geometry construction or datacube access."""

import copy
from pathlib import Path

import pytest

from polytope_mars.config import PolytopeMarsConfig
from polytope_mars.features.polygon import Polygons
from polytope_mars.testing.golden import load_case, run_case_stream

RING = [[40, 10], [40, 11], [41, 11]]
HOLE = [[40.1, 10.2], [40.1, 10.3], [40.2, 10.3]]


def polygon(shape, **kwargs):
    return Polygons({"type": "polygon", "shape": copy.deepcopy(shape), **kwargs}, PolytopeMarsConfig())


@pytest.mark.parametrize("shape", [[], [[]], [[], RING], [RING, []], [[40, 10]], RING[:2], RING[:2] * 2])
def test_polygon_requires_three_distinct_vertices(shape):
    with pytest.raises(ValueError, match="polygon needs at least 3 distinct vertices"):
        polygon(shape)


@pytest.mark.parametrize("shape", [[[RING, HOLE]], [[RING]], [[[RING, HOLE]]], [RING, [RING, HOLE]]])
def test_polygon_holes_are_rejected(shape):
    with pytest.raises(ValueError, match="polygon holes are not supported"):
        polygon(shape)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
@pytest.mark.parametrize("axis", [0, 1])
@pytest.mark.parametrize("multiple", [False, True])
def test_polygon_non_finite_coordinate(value, axis, multiple):
    ring = copy.deepcopy(RING)
    ring[1][axis] = value
    with pytest.raises(ValueError, match="non-finite coordinate"):
        polygon([RING, ring] if multiple else ring)


@pytest.mark.parametrize("vertex", [[1], [1, 2, 3], 1, ["invalid", 1]])
def test_polygon_malformed_vertex(vertex):
    with pytest.raises(ValueError, match="polygon (vertices must be coordinate pairs|coordinates must be numbers)"):
        polygon([RING[0], vertex, RING[2]])


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("multiple", [False, True])
def test_polygon_preserves_vertices_closure_and_winding(closed, reverse, multiple):
    ring = copy.deepcopy(RING)
    if reverse:
        ring.reverse()
    if closed:
        ring.append(ring[0])
    rings = [ring, ring] if multiple else [ring]
    feature = polygon(rings if multiple else ring)
    assert feature.shape == rings
    assert feature.area == pytest.approx(polygon(RING).area * len(rings))
    assert feature.get_shapes()


@pytest.mark.parametrize("layout", ["legacy", "spec"])
def test_optional_closing_vertex_preserves_covjson_bytes(layout):
    case = load_case(Path(__file__).parent / "golden/cases/efas_polygon_fc.yaml")
    config = {"encoders": {"covjson": {"layout": layout}}}
    closed = run_case_stream(case, config_update=config)
    ring = case["request"]["feature"]["shape"]
    assert ring[0] == ring[-1]
    case["request"]["feature"]["shape"] = ring[:-1]
    assert run_case_stream(case, config_update=config) == closed
