import math
from numbers import Real

from polytope_feature import shapes
from shapely.geometry import Polygon

from ..feature import Feature
from ..utils.areas import field_area, get_polygon_area
from ..utils.labels import validate_labels


class Polygons(Feature):
    def __init__(self, feature_config, client_config):
        assert feature_config.pop("type") == "polygon"
        self.shape = feature_config.pop("shape")
        self.labels = feature_config.pop("labels", None)
        self.max_area = client_config.polygonrules.max_area
        self.field_area = 0
        depth = _shape_depth(self.shape)
        if depth not in (2, 3, 4):
            raise ValueError(_SHAPE_FORMS)
        if depth == 2:
            self.shape = [self.shape]
        self.polygons = [[ring] for ring in self.shape] if depth < 4 else self.shape
        self.axes = feature_config.pop("axes", ["latitude", "longitude"])
        if len(self.axes) != 2 or set(self.axes) != {"latitude", "longitude"}:
            raise ValueError("Polygon feature must have two axes, latitude and longitude")

        n_points = 0
        for polygon_index, rings in enumerate(self.polygons):
            for ring_index, ring in enumerate(rings):
                if any(not _is_point(point) for point in ring):
                    raise ValueError(_SHAPE_FORMS)
                if len({tuple(point) for point in ring}) < 3:
                    raise ValueError(
                        f"Polygon {polygon_index} ring {ring_index} must have at least 3 distinct vertices. {_SHAPE_FORMS}"
                    )
                n_points += len(ring)
        if n_points > client_config.polygonrules.max_points:
            raise ValueError(
                f"Number of points {n_points} exceeds the maximum of {client_config.polygonrules.max_points}"
            )

        validate_labels(self.labels, len(self.polygons), "Polygon", "polygons")
        self.area = 0
        for polygon_index, rings in enumerate(self.polygons):
            if depth < 4:
                # Preserve existing area estimates, including their lat-first convention.
                self.area += get_polygon_area(rings[0])
                continue
            lon_lat = [self._lon_lat(ring) for ring in rings]
            if len(rings) > 1:
                outer = Polygon(lon_lat[0])
                for ring_index, ring in enumerate(lon_lat):
                    signed_area = sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]))
                    if (ring_index == 0 and signed_area <= 0) or (ring_index > 0 and signed_area >= 0):
                        direction = "anticlockwise" if ring_index == 0 else "clockwise"
                        raise ValueError(
                            f"Polygon {polygon_index} ring {ring_index} must be {direction} in (longitude, latitude)"
                        )
                    if ring_index > 0 and not outer.covers(Polygon(ring)):
                        raise ValueError(
                            f"Polygon {polygon_index} ring {ring_index} hole must be inside its outer ring"
                        )
            areas = [get_polygon_area([[lat, lon] for lon, lat in ring]) for ring in lon_lat]
            self.area += areas[0] - sum(areas[1:])

        assert len(feature_config) == 0, f"Unexpected keys in config: {feature_config.keys()}"

    def get_shapes(self):
        # NOTE: Polygons share the cyclic-longitude datacube walker with
        # BoundingBox and therefore have the same meridian/antimeridian-crossing
        # failure mode (a shape whose longitudes straddle the 0/360 seam can
        # over-select). Unlike BoundingBox, this cannot be fixed by a simple
        # west/east split because it depends on vertex winding; it is
        # intentionally out of scope here and handled by the caller for now.
        # Each polygon is tagged (index, label) so its points can be grouped per polygon downstream.
        # Output is the same with or without labels; labels only add metadata.
        labels = self.labels if self.labels is not None else [None] * len(self.polygons)
        polygons = []
        for rings, tag in zip(self.polygons, enumerate(labels)):
            points = [list(point) for point in rings[0]]
            if len(rings) > 1:
                holes = [[list(point) for point in ring] for ring in rings[1:]]
                polygons.append(shapes.PolygonWithHoles(self.axes, points, holes=holes, tag=tag))
            else:
                polygons.append(shapes.Polygon(self.axes, points, tag=tag))
        return [shapes.Union(self.axes, *polygons)]

    def _lon_lat(self, ring):
        lon, lat = self.axes.index("longitude"), self.axes.index("latitude")
        return [[point[lon], point[lat]] for point in ring]

    def incompatible_keys(self):
        return []

    def coverage_type(self):
        return "MultiPoint"

    def name(self):
        return "Polygon"

    def required_keys(self):
        return ["type", "shape"]

    def required_axes(self):
        return ["latitude", "longitude"]

    def parse(self, request, feature_config):
        self.field_area = field_area(request, self.area)
        if "axes" in request:
            if len(request["axes"]) != 2:
                raise ValueError("Polygon feature must have two axes, latitude and longitude")

        return request


_SHAPE_FORMS = (
    "Polygon shape must be a non-empty list of points [[lat, lon], ...], "
    "a list of rings [ring, ...] (filled polygons), or a list of polygons "
    "[[outer, hole, ...], ...] in axes order; empty or mixed nesting and depth >= 5 are not supported"
)


def _shape_depth(value, level=0):
    """Require uniform, non-empty list nesting; bound recursion before parsing geometry."""
    if not isinstance(value, list):
        return 0
    if not value or level >= 4:
        raise ValueError(_SHAPE_FORMS)
    depths = {_shape_depth(child, level + 1) for child in value}
    if len(depths) != 1:
        raise ValueError(_SHAPE_FORMS)
    return 1 + depths.pop()


def _is_point(point):
    return len(point) == 2 and all(isinstance(v, Real) and not isinstance(v, bool) and math.isfinite(v) for v in point)
