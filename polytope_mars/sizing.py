"""How much memory one extraction unit needs.

An extraction unit is what one ``datacube.get`` (or one ``get_iter`` pass) costs at its peak.  Four
terms, all resident at the same time, so they are added:

**gribjump's own buffer.**  The deployed gribjump (0.12.0.26) is not lazy: ``RemoteGribJump::extract``
decodes the whole TCP reply into a vector before returning and pygribjump's iterator is a cursor
over that vector, so the C++ side holds every value of the call until the call is over.  (Streaming
exists upstream but is unreleased, so sizing is done against what is deployed.)  One
``ExtractionResult`` per field holds ``std::vector<std::vector<double>> values_`` and
``std::vector<std::vector<std::bitset<64>>> mask_``, one inner vector each per index *range*
(``gribjump/src/gribjump/ExtractionData.h``), which makes the term mechanical:

    ``n_fields x (8 x n_points + n_points / 8 + bytes_per_range x n_ranges)``

8 B per value, one mask bit per value, and ``limits.bytes_per_range`` (default 96 B: two vector
headers plus two heap allocations) per range.  ``n_ranges`` is counted from the prepared tree
(:mod:`polytope_mars.spatial_node`), so ``bytes_per_range`` is the only approximation in this term.
``limits.safety_factor`` multiplies it, and nothing else.

**The request side costs nothing per call.**  Each spatial sub-tree of the prepared tree is one
array-backed spatial node (:mod:`polytope_mars.spatial_node`) holding ``coordinates`` (16 B/point) and
``indexes`` (8 B/point).  Those arrays are built by ``prepare`` and are resident for the *whole*
request, not per call, and they are what ``limits.max_tree_bytes`` prices (half the memory budget by
default, :mod:`polytope_mars.limits`); a call adds only the sort its index ranges come from, which the
15 calibration runs of docs/design/measurements.md put at ~0 B/point.  A unit is therefore not charged for them.

**The values the Python side holds**: ``limits.bytes_per_value`` per value (~24 B measured: the
leaf arrays plus the float64 field copy the block walker hands to the encoder).  A unit's fields
arrive one at a time (``FDBDatacube.get_iter``) and each group's blocks are emitted and freed as soon
as that group is complete, so the term covers **one field group** whatever the unit's size
(:mod:`polytope_mars.field_stream`).  A point feature is the exception: it fetches its whole tree with
one ``datacube.get`` and holds every field of it, which is what ``group_fields=None`` prices.

**The encoder's fragments**: ``fragment_bytes``, twice the encoder's ``max_fragment_bytes`` (one
fragment being built while the previous one is still on the wire), independent of the unit.

A unit of ``k`` groups is planned when

    ``buffer_cpp(unit) x safety_factor``
    ``  + bytes_per_value x python_values``
    ``  + fragment_bytes <= memory_budget_bytes``
    ``k x group_fields <= max_fields_per_call``
    ``k x group_fields x n_points <= max_values_per_unit``

where ``python_values`` is one group's values.  Without a budget a unit is a single group: nothing
bounds a larger call.

**A field is never split.**  When the fields of a *single* group do not fit one call, the group is
fetched one (param, level) at a time and each field is written before the next is fetched, so
gribjump's buffer and the Python side each hold one field: :meth:`UnitSizing.field_bytes` (and
:meth:`UnitSizing.fits_field`).  A field that does not fit even on its own is refused, which
``limits.max_points_per_field`` is the explicit, pre-slicing form of.

The sizing is a pure function of (request, config, prepared tree).  Nothing here reads the process
RSS, a cgroup or any other runtime signal; ``timings`` *reports* the estimate and the observed peak
RSS so that production logs can validate the model, but never steers on it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

__all__ = [
    "DEFAULT_FRAGMENT_BYTES",
    "GRIBJUMP_BYTES_PER_VALUE",
    "MAX_FIELDS_PER_CALL",
    "UNLIMITED",
    "UnitSizing",
]

#: Bytes one extracted value costs in gribjump's own buffer: a C++ ``double``, exactly.  Not
#: configurable: a property of the wire format, not of a grid or of a code path.
GRIBJUMP_BYTES_PER_VALUE = 8

#: Fields one call may request (``limits.max_fields_per_call``): keeps the request list gribjump has
#: to parse (and the pruned tree) bounded however large the budget is.  Lower it if the gribjump
#: team reports that the union of a call's requests costs more than linearly on their side.
MAX_FIELDS_PER_CALL = 1024

#: Bytes the encoder's fragments cost while a block is being written: twice covjsonkit's
#: ``max_fragment_bytes`` (8 MiB), i.e. one fragment being built and one still referenced.
DEFAULT_FRAGMENT_BYTES = 2 * 8 * 1024 * 1024

#: Stands in for "no limit" where a number is needed; larger than any request that can be sliced.
UNLIMITED = 1 << 62


def _floor_div(numerator: int, denominator: float) -> int:
    """``numerator // denominator`` for a positive denominator; ``UNLIMITED`` for a useless one."""
    if not isinstance(denominator, (int, float)) or denominator <= 0 or not math.isfinite(denominator):
        return UNLIMITED
    try:
        return int(numerator / denominator)
    except (ArithmeticError, ValueError, TypeError):  # pragma: no cover - guarded above
        return UNLIMITED


def _fragment_bytes(value) -> int:
    """``value`` as a byte count; the default for None and for anything unusable (an encoder that
    reports its fragment limit in some other way must not break the planner)."""
    if value is None:
        return DEFAULT_FRAGMENT_BYTES
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return DEFAULT_FRAGMENT_BYTES
    return limit if limit > 0 else DEFAULT_FRAGMENT_BYTES


@dataclass(frozen=True)
class UnitSizing:
    """The memory model of one extraction unit, built from ``config.limits``."""

    #: bytes one ``datacube.get`` may cost (``limits.memory_budget_bytes``); None: no budget
    budget: Optional[int] = None
    #: measured Python-side peak bytes per extracted value (``limits.bytes_per_value``)
    bytes_per_value: int = 32

    #: bytes one index range costs in gribjump's result (``limits.bytes_per_range``)
    bytes_per_range: int = 96
    #: multiplier on the gribjump buffer term (``limits.safety_factor``)
    safety_factor: float = 1.5
    #: bytes the encoder's fragments cost (twice its ``max_fragment_bytes``)
    fragment_bytes: int = DEFAULT_FRAGMENT_BYTES
    #: hard cap on the values of one unit (``limits.max_values_per_unit``); None: off
    max_values_per_unit: Optional[int] = None
    #: hard cap on the fields of one call (``limits.max_fields_per_call``)
    max_fields_per_call: int = MAX_FIELDS_PER_CALL
    #: retained series spill RAM / descriptors and coordinate/partition working storage
    encoder_bytes: int = 0
    encoder_bytes_per_point: int = 0
    #: adversarial branch order may retain every field of a reordered area unit
    whole_unit_python: bool = False

    @classmethod
    def from_limits(
        cls, limits, fragment_bytes=None, encoder_bytes=0, encoder_bytes_per_point=0, whole_unit_python=False
    ) -> "UnitSizing":
        """The model of ``config.limits``; ``fragment_bytes`` comes from the encoder in use."""
        return cls(
            budget=limits.memory_budget_bytes,
            bytes_per_value=limits.bytes_per_value,
            bytes_per_range=limits.bytes_per_range,
            safety_factor=limits.safety_factor,
            fragment_bytes=_fragment_bytes(fragment_bytes),
            max_values_per_unit=limits.max_values_per_unit,
            max_fields_per_call=limits.max_fields_per_call,
            encoder_bytes=encoder_bytes,
            encoder_bytes_per_point=encoder_bytes_per_point,
            whole_unit_python=whole_unit_python,
        )

    # -- the terms -------------------------------------------------------------------------------

    def field_buffer_bytes(self, n_points: int, n_ranges: int) -> int:
        """Bytes gribjump's ``ExtractionResult`` holds for one field: values, mask, per-range vectors."""
        return GRIBJUMP_BYTES_PER_VALUE * n_points + n_points // 8 + self.bytes_per_range * n_ranges

    def buffer_bytes(self, n_fields: int, n_points: int, n_ranges: int) -> int:
        """Bytes gribjump holds for a whole call (the safety factor included)."""
        per_field = self.field_buffer_bytes(n_points, n_ranges)
        return math.ceil(n_fields * per_field * max(self.safety_factor, 0.0))

    def python_bytes(self, n_values: int) -> int:
        """Bytes the Python side holds for ``n_values`` values (leaf arrays, field copies, blocks)."""
        return n_values * self.bytes_per_value

    def call_bytes(self, n_points: int, python_values: int) -> int:
        """Python-side bytes of one call: its live values and the encoder's fragments.

        The points themselves cost nothing here: they live in the prepared tree's spatial nodes, which are
        resident for the whole request and priced by ``limits.max_tree_bytes`` (see the module doc).
        """
        retained = self.encoder_bytes + n_points * self.encoder_bytes_per_point
        return self.python_bytes(python_values) + self.fragment_bytes + retained

    def python_values(self, n_fields: int, group_fields: Optional[int]) -> int:
        """Values of the call that are live at once, counted in fields: one group of it.

        ``group_fields=None`` means every field of the call instead, which is what a point feature's
        single ``datacube.get`` for its whole tree holds.
        """
        if group_fields is None or self.whole_unit_python:
            return n_fields
        return min(n_fields, max(1, group_fields))

    def estimate_bytes(
        self,
        n_fields: int,
        n_points: int,
        n_ranges: int,
        group_fields: Optional[int] = None,
    ) -> int:
        """Estimated peak bytes of one unit: gribjump's buffer plus the Python side of the call."""
        live_fields = self.python_values(n_fields, group_fields)
        buffer = self.buffer_bytes(n_fields, n_points, n_ranges)
        return buffer + self.call_bytes(n_points, live_fields * n_points)

    # -- what fits -------------------------------------------------------------------------------

    def max_unit_groups(self, n_points: int, group_fields: int, n_ranges: int) -> int:
        """Groups of this shape one ``datacube.get`` may fetch; 0 when one group does not even fit.

        Without a budget every unit is a single group (nothing bounds a larger call), the hard caps
        still applying.  With a budget a unit is bounded by gribjump's buffer, because the Python side
        holds one group's values whatever the unit's size.
        """
        group_fields = max(1, group_fields)
        group_values = group_fields * max(0, n_points)
        if group_values == 0:
            return 1
        limits = [max(0, self.max_fields_per_call // group_fields)]
        if self.max_values_per_unit is not None:
            limits.append(self.max_values_per_unit // group_values)
        if self.budget is None:
            limits.append(1)
        else:
            per_group = max(self.buffer_bytes(group_fields, n_points, n_ranges), 1)
            if self.whole_unit_python:
                per_group += self.python_bytes(group_values)
                room = self.budget - self.call_bytes(n_points, 0)
            else:
                room = self.budget - self.call_bytes(n_points, group_values)
            limits.append(_floor_div(room, per_group))
        return max(0, min(limits))

    def field_bytes(self, n_points: int, n_ranges: int) -> int:
        """Estimated peak of fetching one field on its own, one (param, level) per call.

        gribjump's buffer holds the one field the call asks for, and the field's block is written
        before the next call, so the Python side holds that field too, whatever the number of params
        and levels of its group.  That is the cost of the smallest unit there is -- a field is never
        split -- and what :meth:`fits_field` holds against the budget.
        """
        return self.buffer_bytes(1, n_points, n_ranges) + self.call_bytes(n_points, max(0, n_points))

    def fits_field(self, n_points: int, n_ranges: int) -> bool:
        """True when one field can be fetched at all; False means the request is refused."""
        if self.max_values_per_unit is not None and n_points > self.max_values_per_unit:
            return False
        if self.budget is None:
            return True
        return self.field_bytes(n_points, n_ranges) <= self.budget
