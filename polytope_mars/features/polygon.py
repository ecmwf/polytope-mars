import math

from polytope_feature import shapes

from ..feature import Feature
from ..utils.areas import get_polygon_area
from ..utils.labels import reject_labels


def _validate_shape(shape):
    """Validate filled rings without changing their vertices, closure or winding."""
    if not isinstance(shape, (list, tuple)) or not shape:
        raise ValueError("polygon needs at least 3 distinct vertices")
    if not isinstance(shape[0], (list, tuple)) or not shape[0]:
        raise ValueError("polygon needs at least 3 distinct vertices")
    rings = shape if isinstance(shape[0][0], (list, tuple)) else [shape]
    for ring in rings:
        if not isinstance(ring, (list, tuple)) or not ring:
            raise ValueError("polygon needs at least 3 distinct vertices")
        for vertex in ring:
            if not isinstance(vertex, (list, tuple)):
                raise ValueError("polygon vertices must be coordinate pairs")
            if any(isinstance(coordinate, (list, tuple)) for coordinate in vertex):
                raise ValueError("polygon holes are not supported")
            if len(vertex) != 2:
                raise ValueError("polygon vertices must be coordinate pairs")
            try:
                finite = all(math.isfinite(coordinate) for coordinate in vertex)
            except TypeError:
                raise ValueError("polygon coordinates must be numbers") from None
            if not finite:
                raise ValueError("non-finite coordinate in polygon")
        if len({tuple(vertex) for vertex in ring}) < 3:
            raise ValueError("polygon needs at least 3 distinct vertices")


class Polygons(Feature):
    def __init__(self, feature_config, client_config):
        assert feature_config.pop("type") == "polygon"
        reject_labels(feature_config, "polygon")
        self.shape = feature_config.pop("shape")
        _validate_shape(self.shape)
        self.area = 0
        if type(self.shape[0][0]) is not list:
            self.area = get_polygon_area(self.shape)
            if len(self.shape) > client_config.limits.max_polygon_points:
                raise ValueError(
                    f"Number of points {len(self.shape)} exceeds the maximum of {client_config.limits.max_polygon_points}"  # noqa: E501
                )
            self.shape = [self.shape]
        else:
            len_polygons = 0
            area_polygons = 0
            for polygon in self.shape:
                len_polygons += len(polygon)
                area_polygons += get_polygon_area(polygon)
            self.area = area_polygons
            if len_polygons > client_config.limits.max_polygon_points:
                raise ValueError(
                    f"Number of points {len_polygons} exceeds the maximum of {client_config.limits.max_polygon_points}"  # noqa: E501
                )

        if "axes" not in feature_config:
            self.axes = ["latitude", "longitude"]
        else:
            self.axes = feature_config.pop("axes")

        assert len(feature_config) == 0, f"Unexpected keys in config: {feature_config.keys()}"

    def get_shapes(self):
        # NOTE: Polygons share the cyclic-longitude datacube walker with
        # BoundingBox and therefore have the same meridian/antimeridian-crossing
        # failure mode (a shape whose longitudes straddle the 0/360 seam can
        # over-select). Unlike BoundingBox, this cannot be fixed by a simple
        # west/east split because it depends on vertex winding; it is
        # intentionally out of scope here and handled by the caller for now.
        polygons = []
        for polygon in self.shape:
            points = []
            for point in polygon:
                points.append([point[0], point[1]])
            polygons.append(shapes.Polygon([self.axes[0], self.axes[1]], points))
        return [shapes.Union([self.axes[0], self.axes[1]], *polygons)]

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
        if "axes" in request:
            if len(request["axes"]) != 2:
                raise ValueError("Polygon feature must have two axes, latitude and longitude")

        return request
