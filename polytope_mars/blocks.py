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

MultiPointSeries (area features, experimental).  ``RequestHeader.domain_type`` is ``"MultiPointSeries"`` and a
coverage spans several consecutive groups, one per (run, step, member) as for MultiPoint.  Each group then
carries three more attributes, from the coverage plan and never from the serialised metadata:

* ``coverage_key``: hashable and equal for every group of one coverage: ``(reference datetime, member, ...)``
  where the reference datetime is ``(hdate or date) + time`` as an ISO-8601 string (the run), the member the
  ``number`` and ``...`` the values of any further group axis (other than the one that runs along ``t``);
* ``t``: the coverage's complete ordered list of valid times, the same on every group of the coverage (a
  step without any data has no group, but keeps its place in ``t``);
* ``step_index``: the position of the group's valid time in ``t``.

Groups of one coverage are consecutive and their ``step_index`` strictly increases (plan order: run, member,
step); a group's ``mars_metadata`` has no step-specific key.

MultiPointSeries is only requested for ``format: covjson`` (the only writer that merges groups into coverages
by ``coverage_key``): an encoder that writes one coverage per group (tensogram) gets the ``MultiPoint`` plan, with
one coverage per (run, step, member) and the step in the metadata, as before.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

__all__ = [
    "AREA_DOMAIN_TYPES",
    "CoordsBlock",
    "FieldGroup",
    "GroupEnd",
    "ParamInfo",
    "RequestHeader",
    "ValuesBlock",
]

#: Domain types of the area features: extracted unit by unit, one group per (run, step, member).
AREA_DOMAIN_TYPES = ("MultiPoint", "MultiPointSeries")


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
    #: "MultiPointSeries" (area features) | "MultiPoint" | "PointSeries" | "VerticalProfile" | "Trajectory"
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


@dataclass(frozen=True)
class FieldGroup:
    #: 0-based emission order
    index: int
    #: group-fixed MARS keys (date, time, step, number, hdate, month, year, ...)
    path: dict[str, str]
    #: ISO-8601 'Z' datetimes for the coverage t axis, computed by polytope-mars (MultiPointSeries: the
    #: coverage's complete list of valid times)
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
    #: MultiPointSeries only (None otherwise): identity of the coverage the group belongs to
    coverage_key: Any = None
    #: MultiPointSeries only: index of the group's valid time in ``t``
    step_index: int | None = None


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
