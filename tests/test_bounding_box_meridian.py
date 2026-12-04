import pytest

from polytope_mars.config import PolytopeMarsConfig
from polytope_mars.features.boundingbox import BoundingBox
from polytope_mars.utils.areas import (
    bbox_lon_intervals,
    get_boundingbox_area,
    normalise_lon,
)


def _client_config():
    return PolytopeMarsConfig()


def _bbox(points, axes=None):
    feature_config = {"type": "boundingbox", "points": [list(p) for p in points]}
    if axes is not None:
        feature_config["axes"] = list(axes)
    return BoundingBox(feature_config, _client_config())


def _boxes(bbox):
    shapes = bbox.get_shapes()
    assert len(shapes) == 1
    union = shapes[0]
    return list(union._shapes), union


def _lon(box, axes):
    i = list(box.axes()).index("longitude")
    return box._lower_corner[i], box._upper_corner[i]


def _legacy_shapes(points, axes):
    """Reproduce the pre-change get_shapes() output exactly, to characterise
    that non-crossing boxes are unchanged (only longitude values may differ)."""
    from polytope_feature import shapes

    if len(points[0]) == 2:
        return [
            shapes.Union(
                ["latitude", "longitude"],
                shapes.Box(
                    ["latitude", "longitude"],
                    lower_corner=[points[0][axes.index("latitude")], points[0][axes.index("longitude")]],
                    upper_corner=[points[1][axes.index("latitude")], points[1][axes.index("longitude")]],
                ),
            )
        ]
    return [
        shapes.Union(
            [axes[0], axes[1], axes[2]],
            shapes.Box(
                [axes[0], axes[1], axes[2]],
                lower_corner=[points[0][0], points[0][1], points[0][2]],
                upper_corner=[points[1][0], points[1][1], points[1][2]],
            ),
        )
    ]


def _assert_box_equal(a, b):
    assert list(a.axes()) == list(b.axes())
    assert list(a._lower_corner) == list(b._lower_corner)
    assert list(a._upper_corner) == list(b._upper_corner)


class TestEquivalenceWithPrevious:
    """The request handed to polytope must be identical to before, except that
    a west>east box is normalised (and, if still crossing, split)."""

    @pytest.mark.parametrize(
        "points, axes",
        [
            ([[0, 10], [1, 20]], ["latitude", "longitude"]),  # ordinary 2D
            ([[-1, 170], [1, 190]], ["latitude", "longitude"]),  # antimeridian in [0,360)
            ([[-1, -0.1], [1, 0.1]], ["latitude", "longitude"]),  # signed prime-meridian, W<E
            ([[0.2, 0.1], [0.3, 0.2]], ["longitude", "latitude"]),  # 2D lonlat axis order
            ([[-1, 170, 1000], [1, 190, 500]], ["latitude", "longitude", "levelist"]),  # 3D
        ],
    )
    def test_non_crossing_identical_to_previous(self, points, axes):
        new = _bbox(points, axes=axes if axes != ["latitude", "longitude"] else None).get_shapes()
        old = _legacy_shapes(points, axes)
        assert len(new) == len(old) == 1
        new_boxes = list(new[0]._shapes)
        old_boxes = list(old[0]._shapes)
        assert len(new_boxes) == len(old_boxes) == 1
        assert list(new[0].axes()) == list(old[0].axes())
        _assert_box_equal(new_boxes[0], old_boxes[0])

    def test_normalised_box_differs_only_in_longitude(self):
        # W=359.9 > E=0.1 : normalised to signed, but everything else identical
        # to the legacy shape built from the *normalised* longitudes.
        new = _bbox([[-1, 359.9], [1, 0.1]]).get_shapes()
        legacy_norm = _legacy_shapes([[-1, -0.1], [1, 0.1]], ["latitude", "longitude"])
        new_box = list(new[0]._shapes)[0]
        old_box = list(legacy_norm[0]._shapes)[0]
        assert list(new_box.axes()) == list(old_box.axes())
        assert new_box._lower_corner == pytest.approx(old_box._lower_corner)
        assert new_box._upper_corner == pytest.approx(old_box._upper_corner)


class TestNormaliseLon:
    @pytest.mark.parametrize(
        "raw, expected",
        [(0, 0), (180, -180), (-180, -180), (359.9, -0.1), (360, 0), (190, -170), (10, 10)],
    )
    def test_normalise(self, raw, expected):
        assert normalise_lon(raw) == pytest.approx(expected)


class TestBoundingBoxMeridian:
    def test_ordinary_box_untouched(self):
        # W < E -> single box, values passed through unchanged
        boxes, _ = _boxes(_bbox([[0, 10], [1, 20]]))
        assert len(boxes) == 1
        assert _lon(boxes[0], ["latitude", "longitude"]) == (10, 20)

    def test_antimeridian_in_0_360_untouched(self):
        # 170 -> 190 stays within [0, 360) and W < E, so it is a single box
        boxes, _ = _boxes(_bbox([[-1, 170], [1, 190]]))
        assert len(boxes) == 1
        assert _lon(boxes[0], ["latitude", "longitude"]) == (170, 190)

    def test_prime_meridian_wrapped_normalised(self):
        # W=359.9 > E=0.1 -> normalise to signed, single box straddling 0
        boxes, _ = _boxes(_bbox([[-1, 359.9], [1, 0.1]]))
        assert len(boxes) == 1
        w, e = _lon(boxes[0], ["latitude", "longitude"])
        assert w == pytest.approx(-0.1)
        assert e == pytest.approx(0.1)

    def test_prime_meridian_signed_single_box(self):
        # Already signed and W < E -> untouched single box
        boxes, _ = _boxes(_bbox([[-1, -0.1], [1, 0.1]]))
        assert len(boxes) == 1
        assert _lon(boxes[0], ["latitude", "longitude"]) == (-0.1, 0.1)

    def test_antimeridian_splits_into_two_boxes(self):
        # W=179.9 > E=-179.9 and stays W' > E' after normalising -> split
        boxes, _ = _boxes(_bbox([[-1, 179.9], [1, -179.9]]))
        assert len(boxes) == 2
        lons = sorted(_lon(b, ["latitude", "longitude"]) for b in boxes)
        assert lons[0][0] == pytest.approx(-180)
        assert lons[0][1] == pytest.approx(-179.9)
        assert lons[1][0] == pytest.approx(179.9)
        assert lons[1][1] == pytest.approx(180)

    def test_split_preserves_latitude(self):
        boxes, _ = _boxes(_bbox([[-2, 179.9], [3, -179.9]]))
        assert len(boxes) == 2
        for b in boxes:
            lat_i = list(b.axes()).index("latitude")
            assert b._lower_corner[lat_i] == -2
            assert b._upper_corner[lat_i] == 3

    def test_split_preserves_levelist_3d(self):
        # 3-axis crossing box: levelist bound must be preserved on both boxes
        boxes, _ = _boxes(_bbox([[-1, 179.9, 1000], [1, -179.9, 500]], axes=["latitude", "longitude", "levelist"]))
        assert len(boxes) == 2
        for b in boxes:
            lev_i = list(b.axes()).index("levelist")
            assert b._lower_corner[lev_i] == 1000
            assert b._upper_corner[lev_i] == 500

    def test_equal_longitudes_is_zero_width_box(self):
        # W == E -> a single zero-width box on that longitude, NOT a whole-globe
        # sweep. A grid point that lands exactly on this meridian is returned.
        boxes, _ = _boxes(_bbox([[0, 10], [1, 10]]))
        assert len(boxes) == 1
        assert _lon(boxes[0], ["latitude", "longitude"]) == (10, 10)

    def test_equal_longitudes_at_zero_is_zero_width_box(self):
        boxes, _ = _boxes(_bbox([[0, 0], [1, 0]]))
        assert len(boxes) == 1
        assert _lon(boxes[0], ["latitude", "longitude"]) == (0, 0)

    def test_full_wrap_around_explicit_360(self):
        # An explicit full sweep is requested as west=W, east=W+360. This must
        # stay a single box on the cyclic longitude axis (W <= E), not split.
        boxes, _ = _boxes(_bbox([[0, 10], [1, 370]]))
        assert len(boxes) == 1
        assert _lon(boxes[0], ["latitude", "longitude"]) == (10, 370)

    def test_full_wrap_around_from_zero(self):
        boxes, _ = _boxes(_bbox([[0, 0], [1, 360]]))
        assert len(boxes) == 1
        assert _lon(boxes[0], ["latitude", "longitude"]) == (0, 360)


class TestBboxLonIntervals:
    @pytest.mark.parametrize(
        "west, east, expected",
        [
            (10, 20, [(10, 20)]),  # ordinary W < E
            (10, 10, [(10, 10)]),  # zero-width
            (10, 370, [(10, 370)]),  # explicit full sweep
            (170, 190, [(170, 190)]),  # antimeridian inside [0,360), W < E
            (359.9, 0.1, [(-0.1, 0.1)]),  # wrapped prime-meridian crossing
            (179.9, -179.9, [(179.9, 180), (-180, -179.9)]),  # antimeridian split
            (350, -10, [(-10, -10)]),  # same longitude, W > E -> zero-width
            (370, 10, [(10, 10)]),  # same longitude, W > E -> zero-width
            (180, -180, [(-180, -180)]),  # same longitude, W > E -> zero-width
            (-10, 350, [(-10, 350)]),  # W <= E full circle, unchanged
            (170, -170, [(170, 180), (-180, -170)]),  # antimeridian split, unchanged
            (-5, 5, [(-5, 5)]),  # ordinary signed crossing of 0, unchanged
        ],
    )
    def test_intervals(self, west, east, expected):
        result = bbox_lon_intervals(west, east)
        assert len(result) == len(expected)
        for got, exp in zip(result, expected):
            assert got[0] == pytest.approx(exp[0])
            assert got[1] == pytest.approx(exp[1])


class TestSameLongitudeDifferentlyWritten:
    """west > east numerically but both edges normalise to the same longitude:
    a zero-width box (the "equal" rule wins), not the whole globe."""

    @pytest.mark.parametrize("west, east, lon", [(350, -10, -10), (370, 10, 10), (180, -180, -180)])
    def test_zero_width_single_box(self, west, east, lon):
        boxes, _ = _boxes(_bbox([[-1, west], [1, east]]))
        assert len(boxes) == 1
        w, e = _lon(boxes[0], ["latitude", "longitude"])
        assert w == pytest.approx(lon)
        assert e == pytest.approx(lon)

    @pytest.mark.parametrize("west, east", [(350, -10), (370, 10), (180, -180)])
    def test_zero_width_area_is_zero(self, west, east):
        assert get_boundingbox_area([[-1, west], [1, east]]) == pytest.approx(0)

    @pytest.mark.parametrize("west, east", [(350.1, -9.9), (370.1, 10.1), (180.5, -179.5), (359.7, -0.3)])
    def test_float_spellings_of_same_longitude_are_zero_width(self, west, east):
        # Normalising these leaves w'/e' differing by a few ulps; they must still
        # be recognised as the same longitude (regression: used to select the
        # whole globe).
        intervals = bbox_lon_intervals(west, east)
        assert len(intervals) == 1
        assert intervals[0][0] == intervals[0][1]
        assert intervals[0][0] == pytest.approx(normalise_lon(west))
        boxes, _ = _boxes(_bbox([[-1, west], [1, east]]))
        assert len(boxes) == 1
        lo, hi = _lon(boxes[0], ["latitude", "longitude"])
        assert lo == hi
        assert get_boundingbox_area([[-1, west], [1, east]]) == pytest.approx(0)

    def test_near_miss_is_not_zero_width(self):
        # 350.1 -> -9.9 and -9.8 differ by 0.1 degrees: a real crossing box.
        intervals = bbox_lon_intervals(350.1, -9.8)
        assert len(intervals) == 1
        assert intervals[0] == pytest.approx((-9.9, -9.8))
        area = get_boundingbox_area([[-1, 350.1], [1, -9.8]])
        reference = get_boundingbox_area([[-1, 0.0], [1, 0.1]])
        assert area == pytest.approx(reference, rel=1e-3)
        assert 0 < area < 1e5

    @pytest.mark.parametrize("west, east", [(10, 370), (-10, 350), (0, 360)])
    def test_full_circle_unchanged(self, west, east):
        boxes, _ = _boxes(_bbox([[-1, west], [1, east]]))
        assert len(boxes) == 1
        assert _lon(boxes[0], ["latitude", "longitude"]) == (west, east)
        assert get_boundingbox_area([[-1, west], [1, east]]) > 1e6

    @pytest.mark.parametrize(
        "west, east, nboxes",
        [(10, 10, 1), (170, -170, 2), (170, 190, 1), (-5, 5, 1), (359.9, 0.1, 1)],
    )
    def test_other_cases_keep_shape_count_and_nonzero_area(self, west, east, nboxes):
        boxes, _ = _boxes(_bbox([[-1, west], [1, east]]))
        assert len(boxes) == nboxes
        if west != east:
            assert get_boundingbox_area([[-1, west], [1, east]]) > 0


class TestBoundingBoxArea:
    """The area/cost estimate must be normalisation-aware: signed and wrapped
    representations of the same physical box yield the same area, and crossing
    boxes do not spuriously span the globe."""

    def test_signed_and_wrapped_prime_meridian_areas_match(self):
        signed = get_boundingbox_area([[-1, -0.1], [1, 0.1]])
        wrapped = get_boundingbox_area([[-1, 359.9], [1, 0.1]])
        assert signed == pytest.approx(wrapped)

    def test_crossing_box_is_not_whole_globe(self):
        # A 0.2-degree-wide meridian-crossing box must be tiny, not ~10^7 km^2.
        small = get_boundingbox_area([[-1, 359.9], [1, 0.1]])
        reference = get_boundingbox_area([[-1, 0.0], [1, 0.2]])  # same width, no crossing
        assert small == pytest.approx(reference, rel=1e-6)
        assert small < 1e5

    def test_antimeridian_split_area_matches_equivalent_non_crossing(self):
        crossing = get_boundingbox_area([[-1, 179.9], [1, -179.9]])  # 0.2 deg wide
        reference = get_boundingbox_area([[-1, 179.8], [1, 180.0]])  # same width, W < E
        assert crossing == pytest.approx(reference, rel=1e-6)

    def test_non_crossing_area_unchanged(self):
        # Ordinary W < E box area is a positive, finite value.
        area = get_boundingbox_area([[0, 10], [10, 20]])
        assert area > 0


class TestAreaRespectsAxesOrder:
    """The area computed at construction must map points by axis name, so a
    reordered axes list gives the same (finite) area as the lat/lon form."""

    @pytest.mark.parametrize(
        "lat_lon_points",
        [
            [[-1, 179.9], [1, -179.9]],  # antimeridian crossing
            [[-1, 359.9], [1, 0.1]],  # prime meridian, wrapped
            [[0, 10], [10, 20]],  # ordinary
        ],
    )
    def test_lonlat_axes_matches_latlon(self, lat_lon_points):
        expected = _bbox(lat_lon_points).area_bb
        swapped = [[p[1], p[0]] for p in lat_lon_points]
        got = _bbox(swapped, axes=["longitude", "latitude"]).area_bb
        assert got == pytest.approx(expected)
        assert got == got and got < float("inf")  # finite, not NaN

    @pytest.mark.parametrize(
        "axes",
        [
            ["latitude", "longitude", "levelist"],
            ["levelist", "latitude", "longitude"],
            ["longitude", "latitude", "levelist"],
            ["levelist", "longitude", "latitude"],
        ],
    )
    def test_three_axes_orders_match_latlon(self, axes):
        lat_lon = [[-1, 179.9], [1, -179.9]]
        expected = _bbox(lat_lon).area_bb
        values = {"latitude": (-1, 1), "longitude": (179.9, -179.9), "levelist": (1000, 500)}
        points = [[values[a][0] for a in axes], [values[a][1] for a in axes]]
        got = _bbox(points, axes=axes).area_bb
        assert got == pytest.approx(expected)
        assert got == got and got > 0

    def test_area_matches_geometry_for_reordered_axes(self):
        # Shapes and area agree: the antimeridian box splits into two boxes and
        # the area is that of the 0.2-degree-wide strip, not the whole globe.
        bbox = _bbox([[179.9, -1], [-179.9, 1]], axes=["longitude", "latitude"])
        boxes, _ = _boxes(bbox)
        assert len(boxes) == 2
        assert bbox.area_bb < 1e5


class TestBoundingBoxValidation:
    def test_south_greater_than_north_raises(self):
        bbox = _bbox([[1, 10], [-1, 20]])
        with pytest.raises(ValueError):
            bbox.parse({"param": "164"}, {"type": "boundingbox", "points": [[1, 10], [-1, 20]]})

    def test_latitude_out_of_range_raises(self):
        bbox = _bbox([[-91, 10], [1, 20]])
        with pytest.raises(ValueError):
            bbox.parse({"param": "164"}, {"type": "boundingbox", "points": [[-91, 10], [1, 20]]})
