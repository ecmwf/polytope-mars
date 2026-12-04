"""Block IR between the extraction loop and the output encoders.

The extraction loop (:mod:`polytope_mars.extract`) walks the sliced request tree and emits, per
request, one :class:`RequestHeader` followed by a stream of blocks; an encoder
(:mod:`polytope_mars.encoders`) turns them into bytes.  These are plain data objects: encoders only
read attributes and must not depend on polytope-feature or on this module (covjsonkit consumes them
structurally).

Emission order per field group (one output coverage for MultiPoint domains)::

    CoordsBlock
    for param in group.params, if it has data at one of the levels at least:
        for level in group.levels (or [None] when group.levels == ()):
            ValuesBlock (NaN at a level without data)
    GroupEnd

A group is one block of points per (param, level): a field is fetched whole and never split.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

__all__ = ["CoordsBlock", "FieldGroup", "GroupEnd", "ParamInfo", "RequestHeader", "ValuesBlock"]


@dataclass(frozen=True)
class ParamInfo:
    id: str  # e.g. "167"
    shortname: str  # "2t"
    name: str  # "2 metre temperature"
    unit: str  # "K"
    description: str  # may be ""


@dataclass(frozen=True)
class RequestHeader:
    #: request feature type ("boundingbox", "polygon", "timeseries", ...)
    feature_type: str
    #: "MultiPoint" | "PointSeries" | "VerticalProfile" | "Trajectory"
    domain_type: str
    #: which group-path key feeds the t axis: "date" | "hdate" | "step" | "month"
    time_axis: str
    #: emission order
    parameters: tuple[ParamInfo, ...]
    #: request keys common to all coverages, insertion order preserved
    mars_metadata: dict[str, str]
    #: coordinate names of the collection's reference system, and of every coverage's composite axis
    #: (``polytope_mars.legacy_format.referencing_coordinates``)
    referencing_coordinates: tuple[str, ...]
    #: encoder-specific knobs (e.g. legacy variant selection); see ``polytope_mars.extract``
    extra: dict = field(default_factory=dict)
    #: resolved once by the API; absent on historical block producers
    output_policy: Any = None
    #: actual vertical-axis presence (not the number of levels)
    include_z: bool = False

    @property
    def layout(self):
        return self.output_policy.layout if self.output_policy is not None else "legacy"


@dataclass(frozen=True)
class FieldGroup:
    #: 0-based emission order
    index: int
    #: group-fixed MARS keys (date, time, step, number, hdate, month, year, ...)
    path: dict[str, str]
    #: ISO-8601 'Z' datetimes for the coverage t axis, computed by polytope-mars
    t: tuple[str, ...]
    #: param ids of the group in emission order: those gribjump has a message for, except for a group
    #: fetched one field per call (area features only), which lists its planned params and writes no
    #: ValuesBlock for a param without data
    params: tuple[str, ...]
    #: levelist values, () when none (encoders treat () as one implicit level 0 where legacy did)
    levels: tuple[Any, ...]
    #: points per (param, level)
    n_points: int
    #: per-coverage mars:metadata exactly as legacy produced it (keys + order)
    mars_metadata: dict[str, Any]


@dataclass(frozen=True)
class CoordsBlock:
    group: FieldGroup
    #: float64 [n]
    lat: np.ndarray
    #: float64 [n]
    lon: np.ndarray


@dataclass(frozen=True)
class ValuesBlock:
    group: FieldGroup
    param: str
    #: one of group.levels, or None when levels == ()
    level: Any
    #: float64 [n]; NaN where missing
    values: np.ndarray


@dataclass(frozen=True)
class GroupEnd:
    group: FieldGroup
