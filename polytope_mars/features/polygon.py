from polytope_feature import shapes

from ..feature import Feature
from ..utils.areas import field_area, get_polygon_area
from ..utils.labels import validate_labels


class Polygons(Feature):
    def __init__(self, feature_config, client_config):
        assert feature_config.pop("type") == "polygon"
        self.shape = feature_config.pop("shape")
        self.labels = feature_config.pop("labels", None)
        self.max_area = client_config.polygonrules.max_area
        self.area = 0
        self.field_area = 0
        if type(self.shape[0][0]) is not list:
            self.area = get_polygon_area(self.shape)
            if len(self.shape) > client_config.polygonrules.max_points:
                raise ValueError(
                    f"Number of points {len(self.shape)} exceeds the maximum of {client_config.polygonrules.max_points}"  # noqa: E501
                )
            # if self.area > client_config.polygonrules.max_area:
            #    raise ValueError(
            #        f"Area of polygon {self.area} km\u00b2 exceeds the maximum of size of {client_config.polygonrules.max_area} km\u00b2"  # noqa: E501
            #    )
            self.shape = [self.shape]
        else:
            len_polygons = 0
            area_polygons = 0
            for polygon in self.shape:
                len_polygons += len(polygon)
                area_polygons += get_polygon_area(polygon)
            self.area = area_polygons
            if len_polygons > client_config.polygonrules.max_points:
                raise ValueError(
                    f"Number of points {len_polygons} exceeds the maximum of {client_config.polygonrules.max_points}"  # noqa: E501
                )
            # if area_polygons > client_config.polygonrules.max_area:
            #    raise ValueError(
            #        f"Area of polygon {area_polygons} exceeds the maximum of size of {client_config.polygonrules.max_area} degrees\u00b2"  # noqa: E501
            #    )

        validate_labels(self.labels, len(self.shape), "Polygon", "polygons")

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
        # Each polygon is tagged (index, label) so its points can be grouped per polygon downstream.
        # Output is the same with or without labels; labels only add metadata.
        labels = self.labels if self.labels is not None else [None] * len(self.shape)
        tags = list(enumerate(labels))
        polygons = []
        for polygon, tag in zip(self.shape, tags):
            points = []
            for point in polygon:
                points.append([point[0], point[1]])
            polygons.append(shapes.Polygon([self.axes[0], self.axes[1]], points, tag=tag))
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
        self.field_area = field_area(request, self.area)
        if "axes" in request:
            if len(request["axes"]) != 2:
                raise ValueError("Polygon feature must have two axes, latitude and longitude")
        # if field_area(request, self.area) > self.max_area:
        #    raise ValueError(
        #        f"The total request size is too large, area of request shape {self.area} * total number of fields = {field_area(request, self.area)} km\u00b2, must be below {self.max_area} km\u00b2 for total size request. "  # noqa: E501
        #    )

        return request
