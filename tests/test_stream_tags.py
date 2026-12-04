"""Compact tags follow prepared coordinates; legacy CovJSON bytes and TGM numeric data stay stable."""

import copy
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from polytope_feature import shapes
from polytope_feature.datacube.tensor_index_tree import BulkMergedTensorIndexNode

from polytope_mars import spatial_node
from polytope_mars.blocks import CoordsBlock, ValuesBlock
from polytope_mars.coverage_plan import analyse_tree
from polytope_mars.extract import spatial_nodes
from polytope_mars.testing.configs import fake_gribjump_config_dict
from polytope_mars.testing.golden import load_case, make_polytope_mars

GOLDEN = Path(__file__).parent / "golden" / "cases"
OUTER = [[40, 10], [40, 12], [42, 12], [42, 10]]
HOLE = [[40.5, 10.5], [41.5, 10.5], [41.5, 11.5], [40.5, 11.5]]
OTHER = [[41, 11], [41, 13], [43, 13], [43, 11]]


def case(grid, feature=None):
    name = "cdt_timeseries" if grid == "healpix_1024" else "o1280_timeseries_steps"
    c = load_case(GOLDEN / f"{name}.yaml")
    c["request"].update({"date": "20200101" if grid == "healpix_1024" else "20240101", "time": "0000", "param": "167"})
    if grid != "healpix_1024":
        c["request"]["step"] = "0/6"
    if feature is not None:
        c["request"]["feature"] = copy.deepcopy(feature)
        if feature["type"] == "timeseries" and "step" not in c["request"]:
            c["request"]["feature"]["time_axis"] = "date"
        if feature["type"] == "verticalprofile":
            c["request"].update({"levtype": "pl", "levelist": "500/850", "param": "130"})
    return c


def extractor(c, uncompressed=False):
    options = fake_gribjump_config_dict(c["grid"], c["request"])["options"]
    compressed = options["compressed_axes_config"]
    if uncompressed:
        options["compressed_axes_config"] = [axis for axis in compressed if axis != "longitude"]
    elif "longitude" not in compressed:
        compressed.append("longitude")
    pm, request = make_polytope_mars(c, config_update={"options": options})
    return pm._prepare_extraction(request)


def prepared(ext):
    api, tree = ext._slice()
    return ext._prepare(api.datacube, tree)


def pairs(tree):
    info = analyse_tree(tree)
    result = {}
    for node in spatial_nodes(info, range(len(info.branches))):
        table, ids = spatial_node.point_tags(node)
        for cell, index in zip(node.coordinates, ids):
            key = tuple(cell)
            if key in result:
                assert result[key] == table[index]
            result[key] = table[index]
    return result


def row_cells(grid):
    c = case(grid, {"type": "boundingbox", "points": [[40, 10], [41, 11]]})
    cells = sorted(pairs(prepared(extractor(c))))
    for first, second in zip(cells, cells[1:]):
        if first[0] == second[0]:
            return first, second
    raise AssertionError("fixture must resolve neighbouring cells on one latitude row")


@pytest.mark.parametrize("grid", ["octahedral_1280", "healpix_1024"])
@pytest.mark.parametrize("labelled", [False, True])
@pytest.mark.parametrize("kind", ["timeseries", "position", "verticalprofile"])
def test_nearest_compression_parity_and_exact_request_tags(grid, labelled, kind):
    first, second = row_cells(grid)
    feature = {"type": kind, "points": [list(first), [first[0] + 1e-8, first[1] + 1e-8], list(second)]}
    if kind == "timeseries":
        feature["time_axis"] = "step"
    if labelled:
        feature["labels"] = ["duplicate-a", "duplicate-b", "neighbour"]
    c = case(grid, feature)
    compressed = pairs(prepared(extractor(c)))
    plain = pairs(prepared(extractor(c, uncompressed=True)))
    assert compressed == plain
    labels = feature.get("labels", [None] * 3)
    assert compressed == {first: frozenset([(0, labels[0]), (1, labels[1])]), second: frozenset([(2, labels[2])])}


@pytest.mark.parametrize("grid", ["octahedral_1280", "healpix_1024"])
@pytest.mark.parametrize("holes", [False, True])
def test_overlapping_polygons_compression_parity(grid, holes):
    c = case(grid, {"type": "polygon", "shape": [OUTER, OTHER], "labels": ["shore", "overlap"]})
    results = []
    for uncompressed in (False, True):
        ext = extractor(c, uncompressed)
        if holes:
            # Native shape fixture only: do not enable #124's unmerged request parser on this branch.
            ext.feature.get_shapes = lambda: [
                shapes.Union(
                    ["latitude", "longitude"],
                    shapes.PolygonWithHoles(["latitude", "longitude"], OUTER, [HOLE], tag=(0, "shore")),
                    shapes.Polygon(["latitude", "longitude"], OTHER, tag=(1, "overlap")),
                )
            ]
        results.append(pairs(prepared(ext)))
    assert results[0] == results[1]
    assert any(tags == {(0, "shore"), (1, "overlap")} for tags in results[0].values())
    if holes:
        assert all(
            (0, "shore") not in tags
            for (lat, lon), tags in results[0].items()
            if 40.5 < lat < 41.5 and 10.5 < lon < 11.5
        )


class Spy:
    def __init__(self, encoder):
        self.encoder = encoder
        self.blocks = []

    def __getattr__(self, key):
        return getattr(self.encoder, key)

    def encode_iter(self, block):
        self.blocks.append(block)
        return self.encoder.encode_iter(block)


@pytest.mark.parametrize("kind", ["timeseries", "position", "verticalprofile", "polygon"])
@pytest.mark.parametrize("output_format", ["covjson", "tensogram"])
def test_inventory_and_tags_flow_to_both_encoders_without_affecting_bytes(kind, output_format):
    feature = {"type": kind, "labels": ["a", 2]}
    if kind == "polygon":
        feature["shape"] = [OUTER, OTHER]
    else:
        feature["points"] = [[40, 10], [40, 11]]
        if kind == "timeseries":
            feature["time_axis"] = "step"
    c = case("octahedral_1280", feature)
    c["request"]["format"] = output_format
    ext = extractor(c)
    spy = ext.encoder = Spy(ext.encoder)
    expected = pairs(prepared(extractor(c)))
    payload = b"".join(ext.stream(time.perf_counter()))
    assert ext.header.request_inventory == ((0, "a"), (1, 2))
    coords = [block for block in spy.blocks if isinstance(block, CoordsBlock)]
    assert coords and all(block.tag_ids is not None for block in coords)
    assert set().union(*ext.header.tag_sets) == {(0, "a"), (1, 2)}
    for block in coords:
        assert len(block.tag_ids) == len(block.lat) == len(block.lon) == block.group.n_points
        assert block.tag_ids.max() < len(ext.header.tag_sets)
        actual = {tuple(cell): ext.header.tag_sets[i] for cell, i in zip(zip(block.lat, block.lon), block.tag_ids)}
        assert actual == expected
    for block in spy.blocks:
        if isinstance(block, ValuesBlock):
            assert len(block.values) == block.group.n_points
    c["request"]["feature"].pop("labels")
    unlabelled = extractor(c)
    other_payload = b"".join(unlabelled.stream(time.perf_counter()))
    if output_format == "covjson":
        assert payload == other_payload
    else:
        # Tensogram adds a UUID/timestamp per message; compare all nonvolatile metadata and tensors.
        tgm = pytest.importorskip("tensogram")
        left, right = list(tgm.iter_messages(payload)), list(tgm.iter_messages(other_payload))
        assert len(left) == len(right)
        for (lm, lo), (rm, ro) in zip(left, right):
            left_meta = copy.deepcopy({k: v for k, v in lm.items() if k != "_reserved_"})
            right_meta = copy.deepcopy({k: v for k, v in rm.items() if k != "_reserved_"})
            if kind != "polygon":
                for key in ("point_inventory", "point_tag_sets"):
                    lv = left_meta.pop(key, None)
                    rv = right_meta.pop(key, None)
                    if key == "point_inventory" and lv is not None:
                        assert lv == [[0, "a"], [1, 2]]
                        assert rv == [[0, None], [1, None]]
                    if key == "point_tag_sets" and lv is not None:
                        assert {tuple(tag) for tags in lv for tag in tags} == {(0, "a"), (1, 2)}
                        assert {tuple(tag) for tags in rv for tag in tags} == {(0, None), (1, None)}
            assert left_meta == right_meta
            assert len(lo) == len(ro)
            for a, b in zip(lo, ro):
                if isinstance(a, tuple):
                    for attr in ("obj_type", "shape", "dtype", "encoding", "compression"):
                        assert getattr(a[0], attr) == getattr(b[0], attr)
                    a, b = a[1], b[1]
                np.testing.assert_array_equal(a, b)
    assert unlabelled.header.request_inventory == ((0, None), (1, None))


def test_group_tag_ids_remap_and_concatenate_in_coordinate_order(monkeypatch):
    ext = extractor(case("octahedral_1280"))
    left = SimpleNamespace(point_count=2, tag_sets=[{(0, "a")}, {(1, "b")}], tag_ids=np.array([1, 0]))
    right = SimpleNamespace(point_count=2, tag_sets=[{(1, "b")}, {(2, "c")}], tag_ids=np.array([1, 0]))
    a, b = ext._node_tag_ids(left), ext._node_tag_ids(right)
    monkeypatch.setattr("polytope_mars.extract.spatial_nodes", lambda info, branches: [left, right])
    ids = ext._group_tag_ids(None, [])
    assert [ext.header.tag_sets[i] for i in ids] == [{(1, "b")}, {(0, "a")}, {(2, "c")}, {(1, "b")}]
    assert ext._node_tag_ids(left) is a
    assert ext._node_tag_ids(right) is b


def test_reader_never_reads_union_tags_and_supports_per_value_and_method_tables():
    class Poisoned:
        point_count = 3
        tag_sets = [{(0, "a")}, {(1, "b")}]
        tag_ids = np.array([1, 0, 1], dtype=np.int32)

        @property
        def tags(self):
            raise AssertionError("union tags must never be read")

    table, ids = spatial_node.point_tags(Poisoned())
    assert [table[i] for i in ids] == [{(1, "b")}, {(0, "a")}, {(1, "b")}]
    per_value = SimpleNamespace(values=[10, 11, 12], tag_sets=table, tag_ids=ids)
    assert np.array_equal(spatial_node.point_tags(per_value)[1], ids)
    method = SimpleNamespace(point_count=3, tags_of_point=lambda i: table[ids[i]])
    other, mapped = spatial_node.point_tags(method)
    assert [other[i] for i in mapped] == [table[i] for i in ids]


@pytest.mark.parametrize("ids", [np.array([0]), np.array([0.0, 0.0]), np.array([-1, 0]), np.array([0, 1])])
def test_invalid_node_tag_ids_rejected(ids):
    node = SimpleNamespace(point_count=2, tag_sets=[{(0, None)}], tag_ids=ids)
    with pytest.raises(ValueError, match="Spatial tag"):
        spatial_node.point_tags(node)


def test_uniform_tags_are_compact_and_ir_lengths_are_checked():
    table, ids = spatial_node.point_tags(SimpleNamespace(point_count=1000, tag_sets=[{(0, None)}], tag_ids=None))
    assert table == (frozenset([(0, None)]),)
    assert ids.base.nbytes == 4
    with pytest.raises(ValueError, match="one entry per latitude/longitude"):
        CoordsBlock(None, np.zeros(2), np.zeros(2), np.zeros(1, dtype=np.int32))


def test_tree_bytes_count_tag_arrays_tables_and_shared_storage_once():
    node = BulkMergedTensorIndexNode(
        ("latitude", "longitude"),
        [[40, 10], [40, 11]],
        np.array([1, 2]),
        tag_sets=[{(0, "a")}, {(1, "b")}],
        tag_ids=np.array([0, 1], dtype=np.int32),
    )
    bare = node.coordinates.nbytes + node.indexes.nbytes
    assert spatial_node.node_bytes(node) > bare + node.tag_ids.nbytes
    shared = node.copy_shared()
    root = SimpleNamespace(children=[node, shared])
    count, points, size = spatial_node.tree_summary(root)
    assert (count, points) == (2, 4)
    # copy_shared shares every array and the table; it must not charge them twice.
    assert size == spatial_node.node_bytes(node)
    assert spatial_node.tree_summary(root, tag_arrays=[node.tag_ids], tag_sets=node.tag_sets)[2] == size


def test_per_field_fallback_keeps_polygon_coordinate_tags(monkeypatch):
    from polytope_mars.sizing import UnitSizing

    c = case("octahedral_1280", {"type": "polygon", "shape": [OUTER, OTHER], "labels": ["a", "b"]})
    expected = pairs(prepared(extractor(c)))
    ext = extractor(c)
    spy = ext.encoder = Spy(ext.encoder)
    monkeypatch.setattr(UnitSizing, "max_unit_groups", lambda *args: 0)
    monkeypatch.setattr(ext, "_group_blocks", lambda *args: pytest.fail("expected per-field extraction path"))
    assert b"".join(ext.stream(time.perf_counter()))
    coords = [block for block in spy.blocks if isinstance(block, CoordsBlock)]
    assert len(coords) == 2
    for block in coords:
        actual = {tuple(cell): ext.header.tag_sets[i] for cell, i in zip(zip(block.lat, block.lon), block.tag_ids)}
        assert actual == expected


def test_object_bytes_preserves_shared_identity_and_cycles():
    import sys

    shared = (1, "shared-label")
    first, second = frozenset([shared]), frozenset([shared])
    table = [first, second, first]
    table.append(table)
    objects = {id(value): value for value in (table, first, second, shared, *shared)}
    expected = sum(sys.getsizeof(value) for value in objects.values())
    assert spatial_node._object_bytes(table, set()) == expected


def test_first_bulk_tag_table_borrows_ids_without_building_remap():
    ext = extractor(case("octahedral_1280"))
    node = SimpleNamespace(point_count=2, tag_sets=[{(0, None)}, {(1, None)}], tag_ids=np.array([1, 0], dtype=np.int32))
    ids = ext._node_tag_ids(node)
    assert ids is node.tag_ids
    assert ext._tag_lookup == {}
    assert [ext.header.tag_sets[i] for i in ids] == [{(1, None)}, {(0, None)}]
