"""Point MPS/identity integration and Tensogram schema-3 reconstruction."""

import json
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from polytope_mars.config import CovjsonEncoderConfig
from polytope_mars.testing.golden import (
    build_fake,
    load_case,
    make_polytope_mars,
    run_case_stream,
)

GOLDEN = Path(__file__).parent / "golden"


@pytest.mark.parametrize("name", ["spec_labels_same_cell", "spec_unlabelled_same_cell", "spec_mps_levels_members"])
def test_requested_identities_select_point_mps_without_area_dispatch(name):
    case = load_case(GOLDEN / f"cases/{name}.yaml")
    pm, request = make_polytope_mars(case, config_update={"encoders": {"covjson": {"layout": "spec"}}})
    ext = pm._prepare_extraction(request)
    assert ext.header.domain_type == "MultiPointSeries"
    assert len(ext.header.request_inventory) == len(request["feature"]["points"])
    # A point MPS retains the whole-tree get rather than entering area unit planning.
    result = b"".join(ext.stream(0))
    assert result == (GOLDEN / f"expected_spec/{name}.covjson").read_bytes()
    assert pm.timings["n_units"] == 1


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "32"])
def test_point_buffer_cap_validation(bad):
    with pytest.raises(ValidationError):
        CovjsonEncoderConfig(max_point_buffer_bytes=bad)


def test_cap_refuses_before_first_output_and_releases_encoder_arrays():
    case = load_case(GOLDEN / "cases/spec_mps_surface_members.yaml")
    pm, request = make_polytope_mars(
        case, config_update={"encoders": {"covjson": {"layout": "spec", "max_point_buffer_bytes": 1}}}
    )
    ext = pm._prepare_extraction(request)
    stream = ext.stream(0)
    with pytest.raises(ValueError, match="max_point_buffer_bytes"):
        next(stream)
    assert ext.encoder._buffered == []
    assert ext.encoder.point_buffer_estimated_bytes == 0


def test_all_missing_run_has_no_invented_point_coverage():
    case = load_case(GOLDEN / "cases/spec_mps_surface_members.yaml")
    fake = build_fake(case)
    fake.missing = [{}]
    doc = json.loads(run_case_stream(case, fake, {"encoders": {"covjson": {"layout": "spec"}}}))
    assert doc["coverages"] == []
    assert doc["parameters"] == {}


@pytest.mark.parametrize("name", ["spec_labels_same_cell", "spec_labels_missing_point", "spec_unlabelled_same_cell"])
@pytest.mark.parametrize("limit", [8, 8 * 1024 * 1024])
def test_tensogram_reconstructs_duplicate_label_and_null_series(name, limit):
    tgm = pytest.importorskip("tensogram")
    case = load_case(GOLDEN / f"cases/{name}.yaml")
    case["request"]["format"] = "tensogram"
    raw = run_case_stream(case, config_update={"encoders": {"tensogram": {"max_fragment_bytes": limit}}})
    messages = list(tgm.iter_messages(raw))
    inventory = messages[0][0].extra["point_inventory"]
    assert inventory == [[i, label] for i, label in enumerate(case["request"]["feature"].get("labels", [None] * 2))]
    assert messages[0][0].extra["schema_version"] == 3
    table = messages[0][0].extra["point_tag_sets"]
    assert "point_tag_sets" not in messages[-1][0].extra
    groups = {}
    # Reconstruct without consulting the trailer.
    for meta, arrays in messages[1:-1]:
        if "coverage" not in meta.extra:
            continue
        group = groups.setdefault(meta.extra["coverage"], {"ids": {}, "values": {}})
        for base, array in zip(meta.base, arrays):
            values = array[1] if isinstance(array, tuple) else array
            start = base["point_offset"]
            if base["name"] == "latitude":
                assert len(base["point_tag_ids"]) == len(values)
                group["ids"].update(enumerate(base["point_tag_ids"], start))
            elif base["role"] == "data":
                group["values"].update(enumerate(values.tolist(), start))
    series = [[] for _ in inventory]
    for group in groups.values():
        for cell, tag_id in group["ids"].items():
            assert isinstance(tag_id, int)
            for index, label in table[tag_id]:
                assert inventory[index] == [index, label]
                series[index].append(group["values"][cell])
    oracle = json.loads((GOLDEN / f"expected_spec/{name}.covjson").read_bytes())["coverages"][0]
    rng = next(iter(oracle["ranges"].values()))
    expected = np.array(rng["values"], dtype=float).reshape(rng["shape"])
    for i, composite in enumerate(oracle["mars:pointCompositeIndices"]):
        np.testing.assert_allclose(series[i], expected[:, composite], equal_nan=True)
    assert len(groups) == len(oracle["domain"]["axes"]["t"]["values"])


@pytest.mark.parametrize("setting", [{}, {"max_point_buffer_bytes": None}])
def test_default_or_null_limit_preserves_uncapped_point_behavior(setting):
    config = CovjsonEncoderConfig.model_validate(setting)
    assert config.max_point_buffer_bytes is None
    case = load_case(GOLDEN / "cases/spec_mps_levels_members.yaml")
    pm, request = make_polytope_mars(case, config_update={"encoders": {"covjson": {"layout": "spec", **setting}}})
    ext = pm._prepare_extraction(request)
    assert ext.encoder.max_point_buffer_bytes is None
    assert b"".join(ext.stream(0)) == (GOLDEN / "expected_spec/spec_mps_levels_members.covjson").read_bytes()
    assert pm.timings["point_buffer_estimated_bytes_max"] > 0


@pytest.mark.parametrize(
    "name",
    ["spec_labels_same_cell", "spec_position_labels", "spec_verticalprofile_labels"],
)
@pytest.mark.parametrize("missing", [False, True])
def test_tensogram_first_chunk_has_complete_point_table(name, missing):
    tgm = pytest.importorskip("tensogram")
    case = load_case(GOLDEN / f"cases/{name}.yaml")
    case["request"]["format"] = "tensogram"
    fake = build_fake(case)
    if missing:
        fake.missing = [{}]
    pm, request = make_polytope_mars(case, fake)
    ext = pm._prepare_extraction(request)
    stream = ext.stream(0)
    header, objects = next(tgm.iter_messages(next(stream)))
    assert not objects
    table = header.extra["point_tag_sets"]
    assert table
    assert table == [sorted(map(list, tags)) for tags in ext.header.tag_sets]
    rest = list(tgm.iter_messages(b"".join(stream)))
    assert table == [sorted(map(list, tags)) for tags in ext.header.tag_sets]
    assert "point_tag_sets" not in rest[-1][0].extra
    for meta, _ in rest:
        for base in meta.base:
            for tag_id in base.get("point_tag_ids", []):
                assert 0 <= tag_id < len(table)
    if missing:
        assert len(rest) == 1
        assert rest[0][0].extra["n_coverages"] == 0
