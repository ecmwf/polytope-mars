"""Reading the spatial node of a prepared request tree.

polytope-feature's ``prepare`` replaces the spatial layers of every branch -- latitude -> longitude,
one layer per grid row -- by a single array-backed node, so a branch has one spatial child per
sub-tree rather than a row per latitude:

* ``BulkGridTensorIndexNode`` for structured grids (the hullslicer tree's rows, folded in
  ``FDBDatacube.prepare``);
* ``BulkMergedTensorIndexNode`` for point clouds (the quadtree slicer builds it while slicing).

Both expose the whole sub-tree as arrays -- ``coordinates`` (N, 2) of ``(latitude, longitude)`` in
output order, ``indexes`` (N,) of canonical grid indexes, one ``result`` array per field of the call --
so every per-point walk of the tree is an array read.  This module is the only place that knows
their attribute names; everything else in polytope-mars goes through it.

The gribjump index ranges a field costs come from the same arrays: ``FDBDatacube`` derives them from
one sort of the node's indexes (``get_spatial_node_values``), so the count is the number of gaps in
those indexes plus one -- exact, not estimated, and the only input the memory model
(:mod:`polytope_mars.sizing`) needs besides the point count.
"""

from __future__ import annotations

import sys

import numpy as np
from polytope_feature.datacube.tensor_index_tree import BulkMergedTensorIndexNode

__all__ = [
    "RangeCounts",
    "coordinates",
    "field_results",
    "is_spatial_node",
    "node_bytes",
    "point_count",
    "point_tags",
    "range_count",
    "tree_summary",
]


def is_spatial_node(node) -> bool:
    """True for the array-backed spatial node of a prepared sub-tree (either kind)."""
    return isinstance(node, BulkMergedTensorIndexNode)


def coordinates(node) -> tuple:
    """``(lat, lon)`` of a spatial sub-tree, in output order: two views on ``node.coordinates``."""
    coords = node.coordinates
    return coords[:, 0], coords[:, 1]


def point_count(node) -> int:
    """Points of a spatial sub-tree (the points of one field of its branch)."""
    count: int = node.point_count
    return count


def range_count(node) -> int:
    """gribjump index ranges one field of ``node`` asks for: the gaps in its sorted grid indexes.

    Mirrors ``FDBDatacube.get_spatial_node_values``, including its shortcut: on a grid a request
    covers in ascending index order (anything but HEALPix nested, in practice) the node's indexes are
    already sorted, so the count needs no sort at all.
    """
    stored = node.indexes
    if stored is None or len(stored) == 0:
        return 0
    indexes = np.asarray(stored, dtype=np.int64)
    diff = np.diff(indexes)
    if diff.size == 0:
        return 1
    if not bool(np.all(diff > 0)):
        diff = np.diff(np.sort(indexes))
    return 1 + len(np.flatnonzero(diff > 1))


def field_results(node, n_fields: int) -> list:
    """The ``result`` arrays of a filled spatial node: one per field of the call, in product order.

    ``FDBDatacube.get`` appends one array of ``point_count`` values per field, the fields in the
    ``itertools.product`` order of the compressed axes above the node (outermost first), which is the
    order :func:`polytope_mars.extract.collect_field_values` splits a unit's fields into.  A field
    gribjump had no message for is an object array of ``None``.
    """
    result = node.result
    if len(result) != n_fields:
        raise RuntimeError(f"Spatial node holds {len(result)} fields, expected {n_fields}")
    return result


class RangeCounts:
    """:func:`range_count` per spatial node, counted once per node.

    The groups of one request share their spatial sub-trees (a MultiPoint box has one per branch and
    the group axes are compressed inside a branch), so a request walks a node's indexes once.
    """

    def __init__(self):
        self._cache: dict = {}

    def of(self, node) -> int:
        key = id(node)
        count = self._cache.get(key)
        if count is None:
            count = self._cache[key] = range_count(node)
        return count


def node_bytes(node, seen=None) -> int:
    """Owned coordinate/index/tag storage, excluding results; optionally deduplicate shared objects.

    Empty tag tables are ignored. Non-empty tables include their Python containers and labels;
    array views are charged to their backing buffer once across a prepared tree.
    """
    seen = set() if seen is None else seen
    total = sum(_array_bytes(getattr(node, name, None), seen) for name in ("coordinates", "indexes", "tag_ids"))
    table = getattr(node, "tag_sets", None)
    if table and any(table):
        total += _object_bytes(table, seen)
    return total


def _array_bytes(array, seen):
    if not isinstance(array, np.ndarray):
        return 0
    while isinstance(array.base, np.ndarray):
        array = array.base
    if id(array) in seen:
        return 0
    seen.add(id(array))
    return array.nbytes


def _object_bytes(value, seen):
    # Iterative traversal avoids a Python frame and generator per tag/table member.
    # Preserve identity-based deduplication, including shared labels and cyclic containers.
    total = 0
    pending = [value]
    while pending:
        item = pending.pop()
        key = id(item)
        if key in seen:
            continue
        seen.add(key)
        total += sys.getsizeof(item)
        if isinstance(item, (list, tuple, set, frozenset)):
            pending.extend(item)
    return total


def tree_summary(tree, tag_arrays=(), tag_sets=()) -> tuple[int, int, int]:
    """``(spatial sub-trees, points, bytes)`` of a prepared tree, counting every spatial node once.

    The bytes are the measured form of what :func:`polytope_mars.limits.estimate_tree_bytes` predicts
    before slicing: with one node per sub-tree it is what the request's points cost as arrays.  A
    leaf that is not a spatial node means the tree was not prepared by polytope-feature's
    ``FDBDatacube`` and nothing in polytope-mars can read it.
    """
    nodes, points, total, seen = 0, 0, 0, set()
    storage_seen = set()
    stack = [tree]
    while stack:
        node = stack.pop()
        if is_spatial_node(node):
            if id(node) not in seen:
                seen.add(id(node))
                nodes += 1
                points += point_count(node)
                total += node_bytes(node, storage_seen)
            continue
        if not node.children and node is not tree:
            raise RuntimeError(f"Leaf {node!r} is not an array-backed spatial node; the tree was not prepared")
        stack.extend(node.children)
    total += sum(_array_bytes(array, storage_seen) for array in tag_arrays)
    if tag_sets and any(tag_sets):
        total += _object_bytes(tag_sets, storage_seen)
    return nodes, points, total


def point_tags(node):
    """``(tag_sets, int32 ids)`` in coordinate/value order, never the union in ``node.tags``.

    Bulk and per-value longitude nodes share the table interface. Uniform tables use a
    broadcast view (one int32, not one Python object per point). The method-only fallback
    supports per-point interfaces without consulting node-level tags.
    """
    count = getattr(node, "point_count", None)
    if count is None:
        count = len(node.values)
    table = getattr(node, "tag_sets", None)
    ids = getattr(node, "tag_ids", None)
    if table is not None:
        table = tuple(frozenset(tags) for tags in table)
        if not table:
            raise ValueError("Spatial tag table must contain at least one tag set")
        if ids is None:
            if len(table) != 1:
                raise ValueError("Spatial tag table without ids must be uniform")
            ids = np.broadcast_to(np.zeros(1, dtype=np.int32), (count,))
    else:
        read = getattr(node, "tags_of_point", None)
        table, lookup, ids = [], {}, np.empty(count, dtype=np.int32)
        for i in range(count):
            tags = frozenset(read(i)) if callable(read) else frozenset()
            if tags not in lookup:
                lookup[tags] = len(table)
                table.append(tags)
            ids[i] = lookup[tags]
        table = tuple(table) or (frozenset(),)
    ids = np.asarray(ids)
    if ids.ndim != 1 or len(ids) != count:
        raise ValueError(f"Spatial tag ids must have one entry per point ({count})")
    if not np.issubdtype(ids.dtype, np.integer):
        raise ValueError("Spatial tag ids must be integers")
    if ids.size and (ids.min() < 0 or ids.max() >= len(table)):
        raise ValueError("Spatial tag id outside its tag table")
    return table, ids.astype(np.int32, copy=False)
