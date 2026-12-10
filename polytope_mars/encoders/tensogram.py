"""Tensogram encoder for the polytope-mars block stream (``format: tensogram``).

Tensogram (https://github.com/ecmwf/tensogram, package ``tensogram``) is a binary N-tensor message
format with CBOR metadata attached to each tensor and its own per-tensor compression.  A ``.tgm``
stream is a concatenation of self-describing messages, which is what makes it usable here: the
extraction loop hands this encoder one block at a time and every message can be written and released
before the next block arrives.

This module is a thin adapter: it reads the block IR structurally (:mod:`polytope_mars.blocks`) and
calls ``tensogram.encode`` once per message.  Nothing in tensogram is changed or subclassed.

Format definition
=================

One request is one message stream.  Messages are emitted in this order:

1. a **header message** with no data objects, carrying the request-level metadata;
2. per coverage (one field group), one or more **coverage messages** carrying the coverage's
   coordinates and values as data objects (several coverages with ``share_coordinates``, below);
3. a **trailer message** with no data objects, carrying the coverage and message counts.

Reading it back::

    for meta, objects in tensogram.iter_messages(open("result.tgm", "rb").read()):
        ...                       # or tensogram.TensogramFile.open("result.tgm")

Message-level metadata (``_extra_``, i.e. ``tensogram.decode(msg).metadata.extra``) is flat, as in
ecmwf/polytope-mars#100, which first described a tensogram layout for feature extraction:

=========================== ===============================================================
``source``                  always ``"polytope-mars"``
``schema``                  always ``"polytope-feature-extraction"``
``schema_version``          this definition's version: 1, or 2 with ``share_coordinates``
``feature_type``            the request's feature type ("boundingbox", "timeseries", ...)
``domain_type``             "MultiPoint" | "PointSeries" | "VerticalProfile" | "Trajectory"
``time_axis``               the request key the ``time_values`` come from: date/hdate/step/month
``missing_value``           always ``"nan"``: a missing value is NaN in the values tensor
=========================== ===============================================================

The header message adds ``parameters``, a list of ``{id, shortname, name, unit, description}`` in
emission order (every requested parameter, including ones no coverage has data for), and ``mars``, the
request keys common to every coverage.  The trailer message adds ``end_of_stream: true``,
``n_coverages``, ``n_messages`` (the whole stream, header and trailer included) and ``parameters``, the
header's list restricted to the parameters some coverage holds a tensor for -- the same list CovJSON's
``parameters`` gives, which can only be known once every coverage is written.

A coverage message adds:

=========================== ===============================================================
``coverage``                0-based coverage index in the stream
``mars``                    the coverage's MARS keys (CovJSON's ``mars:metadata``), plus the keys
                            that fix its field group where CovJSON puts them on ``t`` (``step``,
                            ``time``, ``hdate``, ...)
``time_values``             the coverage's time axis, as CovJSON's ``t``: ISO-8601 'Z' datetimes,
                            or the forecast steps of a trajectory
``levels``                  the coverage's ``levelist`` values, ``[]`` when it has none
``n_points``                points per (parameter, level) of the coverage
=========================== ===============================================================

Per-object metadata (``base[i]``) describes one tensor, 1-D ``float64`` unless stacked (below):

=========================== ===============================================================
``name``                    ``"latitude"``, ``"longitude"``, or the parameter's shortname
``role``                    ``"coordinate"`` or ``"data"``
``units``                   ``"degrees_north"`` / ``"degrees_east"`` / the parameter's unit
``description``             the parameter's description (``"data"`` objects only)
``mars``                    ``{"param": id}`` plus ``{"levelist": level}`` when the coverage
                            has levels (``"data"`` objects only)
``dim_names``               ``["point"]``: the tensor's axes
``chunk_offset``            ``[index]``: index, within the coverage's points, of the tensor's first
                            value
=========================== ===============================================================

A consumer rebuilds a coverage by collecting the messages with one ``coverage`` value, which are
consecutive, and, per ``(name, mars.levelist)``, concatenating the tensors in ``chunk_offset`` order.
``chunk_offset`` is ``[0]`` unless the coverage is larger than ``max_fragment_bytes`` (below).
``dim_names`` and ``chunk_offset`` are tensogram-xarray's hints: ``open_datasets`` puts lat, lon and
every field on ``point``, joins split tensors and stacks the coverages along the MARS keys that vary.

Why this shape
==============

* **One values tensor per (parameter, level)** by default, not one ``(n_levels, n_points)`` tensor per
  parameter: the block stream delivers one ``(param, level)`` field at a time, so a tensor per parameter
  has to buffer its levels (``stack_levels``, below, does).
* **Separate ``latitude`` and ``longitude`` tensors**, not one ``(n_points, 2)`` tensor: the blocks
  carry two arrays and tensogram encodes them without a copy, while stacking them would duplicate
  every coordinate in memory.
* **Coverages keep the order the extraction produces them in**, for every domain type.  CovJSON's
  PointSeries, VerticalProfile and Trajectory layouts are point-major across field groups, so
  covjsonkit buffers a whole collection to transpose it; this encoder does not, because the block
  order is already a complete description (each tensor carries its point offset, level and datetimes)
  and a consumer can group by point without the producer holding the request in memory.
* **Compression is tensogram's own** (``zstd`` by default, per data object); the result is therefore
  served without HTTP content encoding.

Bounded fragments
=================

``encode_iter`` yields one complete message per fragment.  A message is closed before writing an
object that would take its raw payload over ``max_fragment_bytes`` (8 MiB by default, as covjsonkit),
and a tensor longer than that is written as several point-slices, so the raw bytes behind one message
never exceed ``max_fragment_bytes`` and the encoder holds one message at a time.  Coverages below that
size -- all but the largest single fields -- are therefore exactly one message each.

Configuration (``encoders.tensogram`` in the polytope-mars config): ``max_fragment_bytes``,
``compression`` (any codec tensogram accepts, or ``none``), ``compression_level``, ``hash``,
``coordinate_packing``, ``share_coordinates``, ``stack_levels`` and ``stack_steps`` (below).

Quantised coordinates
=====================

With ``coordinate_packing`` (off by default), latitude and longitude of at least ``min_points`` (32)
finite values are written with ``simple_packing`` at ``bits`` (24) and ``szip``, as GRIB 2 CCSDS packing
(77,120 points: 1.11 MB to 0.34 MB).  The error is at most the coordinate range / 2**bits, about 3 cm
for a 5 degree box; the values are never quantised.

Shared coordinates and stacked tensors
======================================

Three more options, all off by default.  tensogram-xarray reads each as one Dataset, as the default
layout; stacked levels and steps are the dimensions ``level`` and ``step``.

* ``share_coordinates`` (schema version 2): consecutive coverages with the same points go into one
  message, their coordinates written once (a box over 4 steps: 5.4 MB to 2.0 MB).  The coverage keys
  then move from ``_extra_`` to each data object, its ``mars`` merged with the coverage's; coordinate
  objects hold for every data object of their message.  A full message is closed and the next repeats
  the coordinates.  A coverage whose coordinates take over half of ``max_fragment_bytes`` is written
  alone, split as in version 1, and its coordinate objects name their ``coverage``.
* ``stack_levels``: a parameter's levels in a coverage are one ``(level, point)`` tensor, and each
  message holding such tensors has a ``level`` coordinate object.  Only for numeric levels whose tensor
  fits a message with its coordinates; a parameter missing a level is written one tensor per level.
* ``stack_steps`` (needs ``share_coordinates``): in a message with shared coordinates, the data objects
  that differ only in their ``step`` become one ``(step, ...)`` tensor per run of consecutive steps,
  without ``coverage`` and ``time_values``.  ``chunk_offset`` places it along the stream's steps, in
  the order they first come, and the message has a ``step`` coordinate object (in hours) per step.  A
  requested field missing from a coverage is written as NaN, so that every series has every step.
  Steps that are not a number of hours or minutes are not stacked.

``_extra_`` has ``stacked_levels: true`` or ``stacked_steps: true`` when those are on.

Media type
==========

Tensogram registers no media type and reserves no extension of its own in its documentation, its CLI
or its wire format, but names its files ``.tgm`` throughout.  This encoder reports
``application/vnd.ecmwf.tensogram`` and the extension ``tgm``; replace the media type if tensogram
ever registers one.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import numpy as np
import pandas as pd

from ..config import CoordinatePackingConfig, TensogramEncoderConfig
from ..legacy_format import normalize_step_value

__all__ = [
    "DEFAULT_COORDINATE_PACKING",
    "DEFAULT_MAX_FRAGMENT_BYTES",
    "SCHEMA",
    "SCHEMA_VERSION",
    "SHARED_COORDINATES_SCHEMA_VERSION",
    "TensogramEncoder",
]

#: Default upper bound on the raw bytes behind one message of :meth:`TensogramEncoder.encode_iter`.
DEFAULT_MAX_FRAGMENT_BYTES = 8 * 1024 * 1024

#: Settings of ``coordinate_packing`` it does not give (see "Quantised coordinates" above).
DEFAULT_COORDINATE_PACKING = CoordinatePackingConfig().model_dump()

#: settings validated by :class:`TensogramEncoderConfig` (the others are read as given)
_OPTIONS = ("share_coordinates", "stack_levels", "stack_steps", "coordinate_packing")

#: szip parameters of GRIB 2 CCSDS packing; tensogram needs all three
_SZIP_PARAMS = {"szip_rsi": 128, "szip_block_size": 16, "szip_flags": 8}

#: Name of the message layout documented above, in every message's ``_extra_``.
SCHEMA = "polytope-feature-extraction"

#: Version of that layout.  Bump it when the meaning of a documented key changes.
SCHEMA_VERSION = 1

#: Version of the layout with ``share_coordinates`` (several coverages per message, coverage keys per object).
SHARED_COORDINATES_SCHEMA_VERSION = 2

#: Produced the stream; recorded in every message so a reader can tell where it came from.
SOURCE = "polytope-mars"

_COORDINATE_UNITS = {"latitude": "degrees_north", "longitude": "degrees_east"}


#: the levels of a coverage whose values are not stacked
_NO_LEVELS = np.empty(0)


def _number(value):
    """``value`` as a float, or None when it is not a number."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _hours(step):
    """A step in hours (``"30m"`` is 0.5, ``"1h30m"`` 1.5), or None when it is not one (a range, say)."""
    hours = _number(step)
    if hours is not None:
        return hours
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?", str(step))
    if match is None or not any(match.groups()):
        return None
    return int(match[1] or 0) + int(match[2] or 0) / 60


def _fragment_limit(value) -> int:
    """``value`` as a positive fragment size in bytes."""
    try:
        limit = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"max_fragment_bytes must be an integer number of bytes, got {value!r}") from None
    if limit <= 0:
        raise ValueError(f"max_fragment_bytes must be positive, got {limit}")
    return limit


def _plain(value) -> Any:
    """``value`` as one of the CBOR types tensogram metadata allows.

    Tensogram rejects byte strings, tags and non-string map keys, and numpy scalars have no CBOR
    equivalent, so anything that is not a string, bool, integer, float or None becomes its ``str``.
    """
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, np.generic):
        return _plain(value.item())
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return str(value)


def _mars_value(key: str, value) -> Any:
    """A field group's path value as MARS spells it: ``step`` in hours, ``time`` as ``HHMM``."""
    if key == "step":
        step = normalize_step_value(value)
        return int(step) if isinstance(step, str) and step.isdigit() else step
    if key == "time":
        try:
            minutes = int(pd.Timedelta(value).total_seconds()) // 60
        except (TypeError, ValueError):
            return _plain(value)
        return f"{minutes // 60:02d}{minutes % 60:02d}"
    return _plain(value)


class TensogramEncoder:
    """Tensogram encoder for the polytope-mars block stream (one instance per request).

    See the module documentation for the message layout this produces.
    """

    content_type = "application/vnd.ecmwf.tensogram"
    file_extension = "tgm"

    def __init__(self, config=None, max_fragment_bytes: int = DEFAULT_MAX_FRAGMENT_BYTES):
        self.config = dict(config or {})
        #: upper bound on the raw bytes behind one message (``config["max_fragment_bytes"]`` wins)
        self.max_fragment_bytes = _fragment_limit(self.config.get("max_fragment_bytes") or max_fragment_bytes)
        #: compression of every data object, applied by tensogram itself
        self.compression = self.config.get("compression") or "zstd"
        self.compression_level = self.config.get("compression_level")
        self.hash = self.config.get("hash", "xxh3")
        options = TensogramEncoderConfig.model_validate({k: v for k, v in self.config.items() if k in _OPTIONS})
        #: settings of the quantised coordinates, ``None`` for float64 coordinates
        packing = options.coordinate_packing
        self.coordinate_packing = None if packing is None else packing.model_dump()
        #: several coverages with the same points per message, their coordinates once (schema version 2)
        self.share_coordinates = options.share_coordinates
        #: one (level, point) tensor per parameter and coverage instead of one tensor per level
        self.stack_levels = options.stack_levels
        #: one (step, ...) tensor per parameter for the steps of a message (needs share_coordinates)
        self.stack_steps = options.stack_steps
        # index of each step along the stream's ``step`` dimension, in the order the steps first come
        self._step_index: dict = {}
        # the tensogram bindings are a compiled extension re-exported with a star import, so the
        # module object is held as Any rather than as a typed module
        self._tensogram: Any = None
        self._header = None
        self.n_coverages = 0
        self.n_messages = 0
        self._group = None
        self._pending: list = []
        self._pending_bytes = 0
        # shared coordinates: the (lat, lon) of the open message and of the open coverage
        self._message_coords = None
        self._group_coords = None
        # stacked levels: the open coverage's levels (float64), and the levels of one parameter so far
        self._group_levels = None
        self._stack: dict = {}
        # stacked steps: the open coverage's step in hours, its (param, level) fields so far, and the
        # steps of the open message
        self._group_step = None
        self._delivered: set = set()
        self._message_steps: set = set()

    # -- protocol ----------------------------------------------------------------------------------------

    def begin(self, header) -> bytes:
        """The header message: the request's parameter table and MARS keys, no data objects."""
        self._header = header
        self._shortname = {p.id: p.shortname for p in header.parameters}
        self._unit = {p.id: p.unit for p in header.parameters}
        self._description = {p.id: p.description for p in header.parameters}
        self._present: set = set()
        self._step_index = {}
        self.n_coverages = 0
        self.n_messages = 0
        self._group = None
        self._group_coords = None
        self._reset_message()
        extra = dict(self._stream_extra())
        extra["mars"] = _plain(dict(header.mars_metadata))
        extra["parameters"] = self._parameter_list(header.parameters)
        return self._message(extra, [])

    @staticmethod
    def _parameter_list(parameters) -> list:
        return [
            {
                "id": p.id,
                "shortname": p.shortname,
                "name": p.name,
                "unit": p.unit,
                "description": p.description,
            }
            for p in parameters
        ]

    def encode(self, block) -> bytes:
        """The whole block as one ``bytes`` (``b"".join(self.encode_iter(block))``)."""
        return b"".join(self.encode_iter(block))

    def encode_iter(self, block) -> Iterator[bytes]:
        """The block's messages, one per yielded fragment.

        The fragments of a block must be consumed completely, in order, before the next block is
        encoded: the encoder's open message advances as they are produced.
        """
        if hasattr(block, "lat"):
            return self._coords(block)
        if hasattr(block, "values") and hasattr(block, "param"):
            return self._values(block)
        return self._group_end(block)

    def end(self) -> bytes:
        """The trailer message: the stream's counts and the parameters it holds data for, no data objects."""
        out = b"".join(self._flush())
        extra = dict(self._stream_extra())
        extra["end_of_stream"] = True
        extra["n_coverages"] = self.n_coverages
        # the trailer counts itself, so that a reader can check it has every message
        extra["n_messages"] = self.n_messages + 1
        extra["parameters"] = self._parameter_list(p for p in self._header.parameters if p.id in self._present)
        return out + self._message(extra, [])

    # -- blocks ------------------------------------------------------------------------------------------

    def _coords(self, block) -> Iterator[bytes]:
        yield from self._open(block.group)
        levels = self._group_levels if self._group_levels is not None else _NO_LEVELS
        if not self.share_coordinates:
            yield from self._write_coords(block.lat, block.lon, levels)
            return
        lat = np.ascontiguousarray(block.lat, dtype=np.float64)
        lon = np.ascontiguousarray(block.lon, dtype=np.float64)
        self._group_coords = (lat, lon, levels) if self._shareable(lat, lon) else None
        if self._group_coords is None or not self._same_coords(self._message_coords, self._group_coords):
            # other points, or too many to share: the coverage starts a message of its own
            yield from self._flush()
            yield from self._write_coords(lat, lon, levels)
            self._message_coords = self._group_coords

    def _values(self, block) -> Iterator[bytes]:
        if self._group is not block.group:
            # a group whose coordinates never arrived: open it so the values are still described
            yield from self._open(block.group)
            if self.share_coordinates and self._message_coords is not None:
                # its values must not be read against another coverage's coordinates
                yield from self._flush()
        self._present.add(block.param)
        self._delivered.add((block.param, block.level))
        if self._group_levels is None:
            yield from self._write_values(block.param, block.level, block.values)
            return
        if self._stack and self._stack["param"] != block.param:
            yield from self._write_stack()
        if not self._stack:
            self._stack = {"param": block.param, "levels": {}}
        level = _number(block.level)
        if level is None or level in self._stack["levels"]:
            # a level the coverage does not list, or twice: write what there is one level at a time
            yield from self._write_stack(force_unstacked=True)
            yield from self._write_values(block.param, block.level, block.values)
            return
        self._stack["levels"][level] = (block.level, block.values)
        if len(self._stack["levels"]) == len(self._group_levels):
            yield from self._write_stack()

    def _write_values(self, param, level, values) -> Iterator[bytes]:
        name = self._shortname.get(param, param)
        yield from self._write(name, "data", param, level, values)

    def _write_stack(self, force_unstacked: bool = False) -> Iterator[bytes]:
        """The open parameter's levels: one (level, point) tensor when it has every level of the coverage,
        else one tensor per level."""
        stack, self._stack = self._stack, {}
        if not stack:
            return
        levels = stack["levels"]
        if force_unstacked or set(levels) != set(self._group_levels.tolist()):
            for level, values in levels.values():
                yield from self._write_values(stack["param"], level, values)
            return
        values = np.stack([np.asarray(levels[lev][1], dtype=np.float64) for lev in self._group_levels.tolist()])
        name = self._shortname.get(stack["param"], stack["param"])
        yield from self._write(name, "data", stack["param"], None, values)

    def _group_end(self, block) -> Iterator[bytes]:
        if self._group is block.group:
            yield from self._end_coverage()
            if not self.share_coordinates or self._group_coords is None:
                yield from self._flush()
            self._group = None
            self._group_coords = None

    # -- messages ----------------------------------------------------------------------------------------

    def _open(self, group) -> Iterator[bytes]:
        """Close the open coverage, if any, and start ``group`` as the next one.

        With shared coordinates the open message stays open: :meth:`_coords` decides whether the coverage
        can join it.
        """
        if self._group is group:
            return
        yield from self._end_coverage()
        if not self.share_coordinates:
            yield from self._flush()
        self._group = group
        self._group_coords = None
        self._group_levels = self._stacked_levels(group)
        self._group_step = _hours(self._coverage_mars(group).get("step")) if self.stack_steps else None
        self._delivered = set()
        self.n_coverages += 1

    def _end_coverage(self) -> Iterator[bytes]:
        """The open coverage's last tensors: its stacked levels, and with stacked steps a NaN tensor for each
        requested field it lacks, so that every series has a row for every step."""
        yield from self._write_stack()
        group = self._group
        if group is None or self._group_step is None or self._group_coords is None:
            return
        levels = list(group.levels) or [None]
        for param in self._shortname:
            missing = [level for level in levels if (param, level) not in self._delivered]
            if self._group_levels is not None and len(missing) == len(levels):
                yield from self._write_values(param, None, np.full((len(levels), group.n_points), np.nan))
                continue
            for level in missing:
                yield from self._write_values(param, level, np.full(group.n_points, np.nan))

    def _stacked_levels(self, group):
        """The coverage's levels as float64 when its values are written as (level, point) tensors, else None:
        with ``stack_levels``, levels that are numbers, and one parameter's tensor small enough to fit a message
        with the coverage's coordinates and a step (so it is never split and the message stays in its bound)."""
        if not self.stack_levels or len(group.levels) < 2:
            return None
        levels = [_number(level) for level in group.levels]
        if None in levels or len(set(levels)) != len(levels):
            return None
        n_points = max(group.n_points, 1)
        if (len(levels) * (n_points + 1) + 2 * n_points + 1) * 8 > self.max_fragment_bytes:
            return None
        return np.asarray(levels, dtype=np.float64)

    def _write_coords(self, lat, lon, levels=None) -> Iterator[bytes]:
        yield from self._write("latitude", "coordinate", None, None, lat)
        yield from self._write("longitude", "coordinate", None, None, lon)
        if levels is not None and levels.size:
            yield from self._write("level", "coordinate", None, None, levels)

    def _shareable(self, lat, lon) -> bool:
        """Whether a coverage's coordinates leave room in a message for values of other coverages."""
        return lat.nbytes + lon.nbytes <= self.max_fragment_bytes // 2

    @staticmethod
    def _same_coords(a, b) -> bool:
        return a is not None and b is not None and all(np.array_equal(x, y) for x, y in zip(a, b))

    def _write(self, name, role, param, level, values) -> Iterator[bytes]:
        """One tensor as objects of at most ``max_fragment_bytes``, closing messages as they fill."""
        values = np.ascontiguousarray(values, dtype=np.float64)
        per_object = max(1, self.max_fragment_bytes // 8)
        # a (level, point) tensor fits a message by construction (_stacked_levels) and is never split
        starts = [0] if values.ndim > 1 else range(0, max(values.size, 1), per_object)
        for start in starts:
            stop = start + per_object
            piece = values if values.ndim > 1 else values[start:stop]
            # with stacked steps, a step new to the message adds a step coordinate of 8 bytes
            step = self._group_step if role == "data" else None
            size = piece.nbytes + (8 if step is not None and step not in self._message_steps else 0)
            if self._pending and self._pending_bytes + size > self.max_fragment_bytes:
                yield from self._flush()
                if role == "data" and self._group_coords is not None:
                    # a shared-coordinates message is full: the next one carries the coordinates again
                    yield from self._write_coords(*self._group_coords)
                    self._message_coords = self._group_coords
                elif role == "data" and self._group_levels is not None:
                    # the levels of the coverage's (level, point) tensors, in each of its messages
                    yield from self._write("level", "coordinate", None, None, self._group_levels)
                size = piece.nbytes + (8 if step is not None else 0)
            if step is not None:
                self._message_steps.add(step)
            base = {
                "name": name,
                "role": role,
                "units": _COORDINATE_UNITS.get(name, self._unit.get(param, "")),
                "dim_names": (
                    ["level", "point"]
                    if piece.ndim > 1
                    else [name if name == "level" and role == "coordinate" else "point"]
                ),
                "chunk_offset": [0, 0] if piece.ndim > 1 else [start],
            }
            if role == "coordinate" and self.share_coordinates and self._group_coords is None:
                # the coordinates of a coverage that does not share its message: name their coverage,
                # as their pieces may be in messages without any of its values
                base["coverage"] = self.n_coverages - 1
            if role == "data":
                base["description"] = self._description.get(param, "")
                mars = {"param": param}
                if level is not None:
                    mars["levelist"] = _plain(level)
                base["mars"] = mars
                if self.share_coordinates:
                    base.update(self._coverage_keys(mars))
            self._pending.append((base, piece))
            self._pending_bytes += size

    def _coverage_keys(self, object_mars: dict) -> dict:
        """The keys of the open coverage, for a data object of a shared-coordinates message."""
        group = self._group
        return {
            "coverage": self.n_coverages - 1,
            "mars": _plain({**self._coverage_mars(group), **object_mars}),
            "time_values": _plain(list(group.t)),
            "levels": _plain(list(group.levels)),
            "n_points": _plain(group.n_points),
        }

    def _flush(self) -> Iterator[bytes]:
        """The open message, if it has any objects."""
        if self.share_coordinates:
            yield from self._flush_shared()
            return
        group = self._group
        if not self._pending or group is None:
            return
        extra = dict(self._stream_extra())
        extra["coverage"] = self.n_coverages - 1
        extra["mars"] = _plain(self._coverage_mars(group))
        extra["time_values"] = _plain(list(group.t))
        extra["levels"] = _plain(list(group.levels))
        extra["n_points"] = _plain(group.n_points)
        objects = self._pending
        self._reset_message()
        yield self._message(extra, objects)

    def _flush_shared(self) -> Iterator[bytes]:
        """The open shared-coordinates message, if it has any objects."""
        if not self._pending:
            return
        extra = dict(self._stream_extra())
        if self._message_coords is not None:
            extra["n_points"] = _plain(self._message_coords[0].size)
        # steps are stacked only along shared coordinates: other data objects name their coverage
        stack = self.stack_steps and self._message_coords is not None
        objects = self._stacked_steps(self._pending) if stack else self._pending
        self._reset_message()
        self._message_coords = None
        yield self._message(extra, objects)

    def _stacked_steps(self, objects: list) -> list:
        """The message's objects with the steps of each series stacked: the data objects that differ only in
        their step become one ``(step, ...)`` tensor per run of consecutive steps, placed along the stream's
        ``step`` dimension by ``chunk_offset``, with a ``step`` coordinate object for each step."""
        kept: list = []
        series: dict = {}
        for base, array in objects:
            step = _hours((base.get("mars") or {}).get("step")) if base["role"] == "data" else None
            if step is None or any(base["chunk_offset"]) or array.shape[-1] != base.get("n_points"):
                # no step, or a piece of a tensor split by the fragment bound
                kept.append((base, array))
                continue
            index = self._step_index.setdefault(step, len(self._step_index))
            stacked = {k: v for k, v in base.items() if k not in ("coverage", "time_values")}
            stacked["mars"] = {k: v for k, v in base["mars"].items() if k != "step"}
            key = repr((sorted(stacked.items()), array.shape))
            series.setdefault(key, (stacked, []))[1].append((index, step, array))
        steps: dict = {}
        stacked_objects: list = []
        for base, entries in series.values():
            entries.sort(key=lambda e: e[0])
            runs: list = []  # runs of consecutive steps; a gap or the same step twice starts a new one
            for entry in entries:
                if runs and entry[0] == runs[-1][-1][0] + 1:
                    runs[-1].append(entry)
                else:
                    runs.append([entry])
            for run in runs:
                dims = {"dim_names": ["step", *base["dim_names"]], "chunk_offset": [run[0][0], *base["chunk_offset"]]}
                stacked_objects.append(({**base, **dims}, np.stack([array for _, _, array in run])))
                steps.update((index, step) for index, step, _ in run)
        # one block per step: the runs of different series and messages overlap, single steps tile
        step_objects = [
            (
                {"name": "step", "role": "coordinate", "units": "h", "dim_names": ["step"], "chunk_offset": [index]},
                np.asarray([step], dtype=np.float64),
            )
            for index, step in sorted(steps.items())
        ]
        return [*kept, *step_objects, *stacked_objects]

    def _coverage_mars(self, group) -> dict:
        """The coverage's MARS keys, with every key that fixes its field group.

        CovJSON's metadata leaves out what varies along a coverage's ``t`` (step, time, hdate, month, ...),
        and the series layouts (time series, position, profile, trajectory) carry that of their first field
        group.  A tensogram coverage is one field group, so it names them all: a reader such as
        tensogram-xarray then stacks the coverages along ``mars.step``, ``mars.time``, ...  Where a
        MultiPoint coverage's ``Forecast date`` names its run, ``date`` is not repeated.
        """
        mars = dict(group.mars_metadata)
        if self._group_levels is not None and group is self._group:
            # the levels are a dimension of the coverage's tensors, not one of its keys
            mars.pop("levelist", None)
        multipoint = self._header is not None and self._header.domain_type == "MultiPoint"
        for key, value in group.path.items():
            if key in mars or (multipoint and key == "date" and "Forecast date" in mars):
                continue
            mars[key] = _mars_value(key, value)
        return mars

    def _reset_message(self) -> None:
        self._pending = []
        self._pending_bytes = 0
        self._message_steps = set()

    def _stream_extra(self) -> dict:
        header = self._header
        if header is None:
            raise RuntimeError("TensogramEncoder.begin() must be called first")
        return {
            "source": SOURCE,
            "schema": SCHEMA,
            "schema_version": SHARED_COORDINATES_SCHEMA_VERSION if self.share_coordinates else SCHEMA_VERSION,
            "feature_type": header.feature_type,
            "domain_type": header.domain_type,
            "time_axis": header.time_axis,
            "missing_value": "nan",
            **({"stacked_levels": True} if self.stack_levels else {}),
            **({"stacked_steps": True} if self.stack_steps else {}),
        }

    def _message(self, extra: dict, objects: list) -> bytes:
        """One tensogram message from ``extra`` and ``[(base entry, array), ...]``."""
        tgm = self._library()
        meta = {"base": [base for base, _ in objects], "_extra_": extra}
        payload = [(self._descriptor(base, array), array) for base, array in objects]
        self.n_messages += 1
        # allow_nan: NaN is this format's missing value, and tensogram rejects non-finite values
        # unless it is told to record their positions in the frame's mask companion.
        return tgm.encode(meta, payload, hash=self.hash, allow_nan=True, allow_inf=True)

    def _descriptor(self, base: dict, array) -> dict:
        desc = {"type": "ntensor", "shape": [_plain(n) for n in array.shape], "dtype": "float64"}
        packing = self.coordinate_packing
        if packing is not None and self._packs(base, array):
            # simple_packing works out the reference value and scale from the data
            desc.update(encoding="simple_packing", sp_bits_per_value=packing["bits"])
            if packing["compression"] == "szip":
                desc.update(compression="szip", **_SZIP_PARAMS)
            elif packing["compression"] != "none":
                desc["compression"] = packing["compression"]
            return desc
        if self.compression and self.compression != "none":
            desc["compression"] = self.compression
            if self.compression_level is not None:
                desc[f"{self.compression}_level"] = self.compression_level
        return desc

    def _packs(self, base: dict, array) -> bool:
        """Whether ``array`` is written quantised: coordinates of enough points, all finite (NaN and inf
        cannot be packed)."""
        if self.coordinate_packing is None or base["role"] != "coordinate" or base.get("name") in ("level", "step"):
            # levels are few and exact: not packed
            return False
        return array.size >= self.coordinate_packing["min_points"] and bool(np.isfinite(array).all())

    def _library(self):
        if self._tensogram is None:
            try:
                import tensogram
            except ImportError as exc:  # pragma: no cover - depends on the environment
                raise ImportError(
                    "The 'tensogram' output format needs the tensogram package: pip install tensogram"
                ) from exc
            self._tensogram = tensogram
        return self._tensogram
