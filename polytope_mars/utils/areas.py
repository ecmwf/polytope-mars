import math

import numpy as np
from geographiclib.geodesic import Geodesic
from geographiclib.polygonarea import PolygonArea
from shapely.geometry import LineString, Polygon
from shapely.ops import split

from .datetimes import count_dates, count_steps, count_times


def count_values(value) -> int:
    """
    Count the number of integer values in a MARS string such as "1/2/3",
    "1/to/10" or "1/to/10/by/2" (ranges are inclusive).
    """
    parts = str(value).split("/")
    if "to" not in parts:
        return len(parts)
    to_index = parts.index("to")
    by = int(parts[parts.index("by") + 1]) if "by" in parts else 1
    return len(range(int(parts[to_index - 1]), int(parts[to_index + 1]) + 1, by))


def normalise_lon(lon):
    """
    Normalise a longitude to the signed range [-180, 180].

    :param lon: Longitude in degrees (any convention, e.g. [0, 360) or signed).
    :return: The equivalent longitude in [-180, 180].
    """
    return ((lon + 180) % 360) - 180


# Tolerance (degrees) under which two longitudes are treated as the same meridian.
_SAME_LON_TOL = 1e-9


def bbox_lon_intervals(west, east):
    """
    Longitude interval(s) selected by a bounding box with the given west/east
    edges, applying the same lazy meridian normalisation/splitting as
    ``BoundingBox.get_shapes()``. This is the single source of truth for how a
    (west, east) pair maps onto the cyclic longitude axis, so that the geometry
    handed to polytope and the area/cost estimate always agree.

      * west <= east          -> single interval ``[west, east]`` (also covers a
                                 zero-width box, west == east, and an explicit
                                 full sweep such as west=10, east=370)
      * west > east, w' < e'  -> single interval ``[w', e']`` (signed-normalised
                                 meridian crossing)
      * west > east, w' == e' -> (to within ``_SAME_LON_TOL``) single zero-width interval ``[w', w']``: the two
                                 edges are the same longitude written
                                 differently (e.g. 350 and -10, 370 and 10,
                                 180 and -180), so the "equal" rule applies and
                                 this is NOT a full circle
      * west > east, w' > e'  -> two intervals split at +/-180 (antimeridian)

    where ``w'``/``e'`` are the signed-normalised longitudes. A full circle is
    only requested as ``east = west + 360`` (the ``west <= east`` case).

    :param west: West edge longitude in degrees (any convention).
    :param east: East edge longitude in degrees (any convention).
    :return: A list of ``(lon_lower, lon_upper)`` tuples.
    """
    if west <= east:
        return [(west, east)]
    w_signed = normalise_lon(west)
    # Same longitude written differently? Test this on the raw difference BEFORE
    # comparing the normalised values: normalising two spellings of one longitude
    # (e.g. 350.1 and -9.9) can leave them differing by a few ulps, so exact
    # equality (or ordering) of w'/e' is unreliable. The raw difference is
    # congruent to 0 mod 360, and floating-point rounding can land it just above
    # or just below a multiple of 360, so check both sides. 1e-9 degrees (~0.1 mm
    # on the ground) is far above float64 rounding error for longitudes of
    # magnitude up to ~1e5 (~1e-11) yet far below any meaningful box width.
    diff = (west - east) % 360
    if math.isclose(diff, 0, rel_tol=0, abs_tol=_SAME_LON_TOL) or math.isclose(
        diff, 360, rel_tol=0, abs_tol=_SAME_LON_TOL
    ):
        return [(w_signed, w_signed)]
    e_signed = normalise_lon(east)
    if w_signed < e_signed:
        return [(w_signed, e_signed)]
    return [(w_signed, 180), (-180, e_signed)]


def haversine_distance(lat1, lon1, lat2, lon2):
    """
    Calculate the great-circle distance between two points on the Earth's surface.

    :param lat1: Latitude of the first point in degrees
    :param lon1: Longitude of the first point in degrees
    :param lat2: Latitude of the second point in degrees
    :param lon2: Longitude of the second point in degrees
    :return: Distance between the two points in kilometers
    """
    R = 6371  # Radius of the Earth in kilometers
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = math.sin(delta_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return R * c


def get_circle_area(radius_km):
    """
    Calculate the area of a circle on the surface of the Earth in square kilometers.

    :param radius_km: Radius of the circle in kilometers
    :return: Area of the circle in square kilometers
    """
    return math.pi * (radius_km**2)


def get_circle_area_from_coords(lat_center, lon_center, lat_point, lon_point):
    """
    Calculate the area of a circle on the surface of the Earth in square kilometers
    given the coordinates of the center and a point on the circumference.

    :param lat_center: Latitude of the circle's center in degrees
    :param lon_center: Longitude of the circle's center in degrees
    :param lat_point: Latitude of a point on the circumference in degrees
    :param lon_point: Longitude of a point on the circumference in degrees
    :return: Area of the circle in square kilometers
    """
    radius_km = haversine_distance(lat_center, lon_center, lat_point, lon_point)
    return get_circle_area(radius_km)


def split_polygon(polygon):
    minx, miny, maxx, maxy = polygon.bounds

    # Determine all multiples of 90 degrees within the longitude range
    # We extend the range slightly to include exact multiples if
    # they coincide with minx or maxx
    start_lon = int(np.floor(minx / 90.0)) * 90
    end_lon = int(np.ceil(maxx / 90.0)) * 90
    split_longitudes = list(range(start_lon, end_lon + 1, 90))

    pieces = [polygon]

    # Split the polygon using the specified meridians
    for lon in split_longitudes:
        new_pieces = []
        splitter = LineString([(lon, -90), (lon, 90)])
        for poly in pieces:
            if not poly.is_empty:
                result = split(poly, splitter)
                for geom in result.geoms:
                    if geom.geom_type in ["Polygon", "MultiPolygon"]:
                        new_pieces.append(geom)
            else:
                continue
        pieces = new_pieces

    return pieces


def get_area_piece(piece):
    geod = Geodesic.WGS84
    polygon = PolygonArea(geod, False)

    if piece.geom_type == "Polygon":
        coords = list(piece.exterior.coords)
    elif piece.geom_type == "MultiPolygon":
        area = 0.0
        for poly in piece:
            area += get_area_piece(poly)
        return area
    else:
        return 0.0

    for lon, lat in coords:
        polygon.AddPoint(lat, lon)

    num, perimeter, area = polygon.Compute(False, True)

    area = abs(area)

    return area  # area in square meters


def get_polygon_area(points):
    polygon = Polygon([(lon, lat) for lat, lon in points])
    pieces = split_polygon(polygon)
    total_area = 0.0
    for piece in pieces:
        area = get_area_piece(piece)
        total_area += area
    return total_area / 1e6  # Convert area from square meters to square kilometers  # noqa: E501


def _lat_lon_rectangle_area(south_lat, north_lat, west_lon, east_lon):
    """
    Geodesic area (in square metres) of a single lat/lon rectangle that does not
    wrap the antimeridian, i.e. ``west_lon <= east_lon``. The rectangle is split
    at 90-degree meridians and each geodesic piece is summed, matching the
    original bounding-box area computation.
    """
    # Coordinates are (lon, lat) pairs; get_area_piece() reads them as (lon, lat)
    polygon_coords = [
        (west_lon, south_lat),  # lower-left
        (east_lon, south_lat),  # lower-right
        (east_lon, north_lat),  # upper-right
        (west_lon, north_lat),  # upper-left
        (west_lon, south_lat),  # close the ring
    ]
    polygon = Polygon(polygon_coords)
    pieces = split_polygon(polygon)
    total_area = 0.0
    for piece in pieces:
        total_area += get_area_piece(piece)
    return total_area  # square metres


def get_boundingbox_area(points):
    # points are [[south_lat, west_lon], [north_lat, east_lon]].
    south_lat, west_lon = points[0][:2]
    north_lat, east_lon = points[1][:2]

    # Degenerate symmetric-latitude nudge preserved from the original impl.
    if south_lat + north_lat == 0:
        south_lat += 0.1

    # Sum over the longitude interval(s) actually selected, so that signed and
    # wrapped representations of the same physical box (and meridian-crossing
    # boxes) yield the same area rather than spuriously spanning the globe.
    total_area = 0.0
    for lon_w, lon_e in bbox_lon_intervals(west_lon, east_lon):
        total_area += _lat_lon_rectangle_area(south_lat, north_lat, lon_w, lon_e)
    return total_area / 1e6  # Convert square metres to square kilometres


def field_area(request, area):
    """
    Calculate the area of a request based on the number of fields and the area of the feature.
    :param request: The request dictionary containing fields and feature dictionary.
    :param area: The area of the feature in square kilometers.
    :return: The total area of the request in square kilometers.
    """

    step_len = 1
    number_len = 1
    levelist_len = 1

    # Check if the request contains a range for the feature instead of a step
    if "feature" in request:
        if "range" in request["feature"]:
            if "start" in request["feature"]["range"] and "end" in request["feature"]["range"]:
                step_len = request["feature"]["range"]["end"] - request["feature"]["range"]["start"] + 1
            elif "start" in request["feature"]["range"]:
                step_len = 1
            elif "end" in request["feature"]["range"]:
                step_len = 1

    if "step" in request:
        step_len = count_steps(request["step"])

    if "number" in request:
        number_len = count_values(request["number"])

    if "levelist" in request:
        levelist_len = count_values(request["levelist"])

    param = request["param"].split("/")
    param_len = len(param)

    # date / time lengths — not present when the time axis is month or year
    date_len = max(count_dates(request["date"]), 1) if "date" in request else 1

    # hdate (reforecast/reanalysis) is an independent date axis alongside date
    hdate_len = max(count_dates(request["hdate"]), 1) if "hdate" in request else 1

    time_len = max(count_times(request["time"]), 1) if "time" in request else 1

    # month / year lengths — contribute to cost when the time axis is month or year
    month_len = count_values(request["month"]) if "month" in request else 1
    year_len = count_values(request["year"]) if "year" in request else 1

    shape_area = area

    lengths = [param_len, step_len, number_len, time_len, date_len, hdate_len, month_len, year_len, levelist_len]
    return math.prod(lengths) * shape_area


def request_cost(request):
    """
    Calculate the cost of a request based on the area and the number of fields.
    Note this is only a heuristic and does not take into account the actual cost of the request.

    :param request: The request dictionary containing fields and feature dictionary.
    :return: The cost of the request.
    """
    if request["feature"]["type"] == "boundingbox":
        area = get_boundingbox_area(request["feature"]["points"])
    elif request["feature"]["type"] == "polygon":
        area = get_polygon_area(request["feature"]["shape"])
    else:
        area = len(request["feature"]["points"])
    field_area_value = field_area(request, area)

    if "dataset" in request:
        field_area_value *= 2

    return field_area_value
