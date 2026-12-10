"""Stage 1 policy/time contract, including cases whose final labels/MPS are pending."""

import json
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

from polytope_mars.config import CovjsonEncoderConfig
from polytope_mars.coverage_plan import time_axis_role
from polytope_mars.spec_format import (
    LEGACY,
    SPEC,
    anoffset_value,
    include_vertical,
    iso_utc,
    resolve_policy,
    step_delta,
    valid_time,
)
from polytope_mars.testing.golden import (
    build_fake,
    import_spec_oracle,
    load_case,
    make_polytope_mars,
    run_case_stream,
)

GOLDEN = Path(__file__).parent / "golden"


@pytest.mark.parametrize("bad", ["", "SPEC", "old", None, 1, True])
def test_layout_validation(bad):
    with pytest.raises(ValidationError):
        CovjsonEncoderConfig(layout=bad)


def test_default_and_format_isolation():
    assert CovjsonEncoderConfig().layout == "legacy"
    assert resolve_policy("spec", "covjson") is SPEC
    assert resolve_policy("legacy", "covjson") is LEGACY
    assert resolve_policy("spec", "tensogram") is LEGACY


@pytest.mark.parametrize(
    "step,hours", [(6, 6), ("6", 6), ("0-6", 6), ("13h30m", 13.5), ("30m", 0.5), (pd.Timedelta(minutes=45), 0.75)]
)
def test_step_forms(step, hours):
    assert step_delta(step) == pd.Timedelta(hours=hours)


@pytest.mark.parametrize(
    "cls,expected",
    [
        ("ce", "2023-12-31T12:30:00Z"),
        ("ef", "2023-12-31T12:30:00Z"),
        ("gf", "2023-12-31T12:30:00Z"),
        ("od", "2024-01-01T06:30:00Z"),
    ],
)
def test_anoffset_sign_and_class_scope(cls, expected):
    assert valid_time({"class": cls, "date": "2024-01-01", "time": "0600", "step": "30m", "anoffset": "18"}) == expected


def test_utc_and_anoffset_validation():
    assert iso_utc("2024-01-01T01:00:00+01:00") == "2024-01-01T00:00:00Z"
    assert anoffset_value(["18"]) == 18
    assert anoffset_value("30m") == 0.5
    for bad in ([1, 2], "1/2"):
        with pytest.raises(ValueError, match="single anoffset"):
            anoffset_value(bad)


@pytest.mark.parametrize("missing_mode", ["raise", "empty"])
def test_non_ce_hindcast_runs_match_oracle_with_label(missing_mode):
    case = load_case(GOLDEN / "cases/spec_enfh_hindcast.yaml")
    assert time_axis_role(case["request"], "timeseries", SPEC) == "hdate"
    assert time_axis_role(case["request"], "timeseries", LEGACY) == "date"
    raw = run_case_stream(case, build_fake(case, missing_mode), {"encoders": {"covjson": {"layout": "spec"}}})
    target = json.loads((GOLDEN / "expected_spec/spec_enfh_hindcast.covjson").read_bytes())
    assert raw == json.dumps(target).encode()
    assert [c["mars:metadata"]["Forecast date"] for c in target["coverages"]] == [
        "2020-01-01T00:00:00Z",
        "2020-01-01T12:00:00Z",
        "2021-01-01T00:00:00Z",
        "2021-01-01T12:00:00Z",
    ]


@pytest.mark.parametrize("cls", ["ce", "ef", "gf"])
def test_offsets_on_single_point_before_mps_stage(cls):
    case = load_case(GOLDEN / f"cases/spec_anoffset_{cls}.yaml")
    case["request"]["feature"]["points"] = case["request"]["feature"]["points"][:1]
    doc = json.loads(run_case_stream(case, config_update={"encoders": {"covjson": {"layout": "spec"}}}))
    cov = doc["coverages"][0]
    assert cov["mars:metadata"]["anoffset"] == 18
    assert cov["domain"]["axes"]["t"]["values"][0] == (
        "2023-12-31T12:00:00Z" if cls == "ce" else "2023-12-31T06:00:00Z"
    )


def test_resolved_header_and_no_top_level_request_knob():
    case = load_case(GOLDEN / "cases/o1280_position_steps.yaml")
    pm, request = make_polytope_mars(case, config_update={"encoders": {"covjson": {"layout": "spec"}}})
    header = pm._prepare_extraction(request).header
    assert header.output_policy is SPEC
    assert header.referencing_coordinates == ("x", "y")
    assert not header.include_z
    request["layout"] = "legacy"
    with pytest.raises(ValueError, match="not a top-level request key"):
        pm.extract_stream(request)


def test_tensogram_content_does_not_depend_on_covjson_layout():
    tensogram = pytest.importorskip("tensogram")
    case = load_case(GOLDEN / "cases/efas_bbox_fc_steps.yaml")
    case["request"]["format"] = "tensogram"
    outputs = [
        run_case_stream(case, config_update={"encoders": {"covjson": {"layout": layout}}})
        for layout in ("legacy", "spec")
    ]

    # Tensogram itself stamps a UUID and clock time into reserved metadata.
    def content(raw):
        return [
            (
                dict(meta.extra),
                list(meta.base),
                [(array[1] if isinstance(array, tuple) else array).tolist() for array in arrays],
            )
            for meta, arrays in tensogram.iter_messages(raw)
        ]

    assert content(outputs[0]) == content(outputs[1])


@pytest.mark.parametrize("folder", ["expected", "expected_fixed", "other"])
def test_import_refuses_historical_targets(tmp_path, folder):
    with pytest.raises(ValueError, match="expected_spec"):
        import_spec_oracle(tmp_path, tmp_path / folder)


def test_import_checksums_and_provenance(tmp_path):
    source = GOLDEN / "expected_spec"
    dest = tmp_path / "expected_spec"
    import_spec_oracle(source, dest)
    assert (dest / "provenance.json").read_bytes() == (source / "provenance.json").read_bytes()
    assert sorted(p.name for p in dest.glob("*.covjson")) == sorted(p.name for p in source.glob("*.covjson"))


@pytest.mark.parametrize("name", ["efas_bbox_multiparam", "cdt_bbox_levelist", "cdt_polygon_sfc", "efcl_bbox_hdate"])
@pytest.mark.parametrize("max_fields", [1, 1024])
@pytest.mark.parametrize("fragment_bytes", [128, 8 * 1024 * 1024])
def test_spec_bytes_independent_of_units_and_fragments(name, max_fields, fragment_bytes):
    case = load_case(GOLDEN / f"cases/{name}.yaml")
    config = {
        "encoders": {"covjson": {"layout": "spec", "max_fragment_bytes": fragment_bytes}},
        "limits": {"max_fields_per_call": max_fields, "memory_budget_bytes": 100_000_000},
    }
    assert run_case_stream(case, config_update=config) == (GOLDEN / f"expected_spec/{name}.covjson").read_bytes()


def test_all_missing_spec_collection():
    from polytope_mars.api import PolytopeMars
    from polytope_mars.testing.configs import fake_gribjump_config_dict

    case = load_case(GOLDEN / "cases/o1280_bbox_missing_field.yaml")
    fake = build_fake(case)
    # Every requested field is absent, not just bitmap-missing cells.
    fake.missing = [{}]
    config = fake_gribjump_config_dict(case["grid"], case["request"])
    config["encoders"] = {"covjson": {"layout": "spec"}}
    pm = PolytopeMars(config, datacube_factory=lambda: fake)
    assert pm.conf.encoders.covjson.layout == "spec"
    assert pm._prepare_extraction(case["request"]).header.layout == "spec"
    doc = pm.extract(case["request"])
    assert doc["coverages"] == []
    assert doc["parameters"] == {}
    assert [r["coordinates"] for r in doc["referencing"]] == [["x", "y"], ["t"]]


# -- the vertical axis: requested at the top level or as one of the feature's own axes ---------------------


class _Feature:
    def __init__(self, axes=None):
        if axes is not None:
            self.axes = axes


@pytest.mark.parametrize(
    "request_,feature,expected",
    [
        ({"levelist": "500"}, None, True),
        ({"levelist": "500"}, _Feature(["latitude", "longitude"]), True),
        ({}, None, False),
        ({}, _Feature(), False),  # features without axes (polygon, position)
        ({}, _Feature(["latitude", "longitude"]), False),
        ({}, _Feature(["latitude", "longitude", "levelist"]), True),
        ({}, _Feature(["latitude", "longitude", "levelist", "step"]), True),
        # a vertical profile names its axis as a string; its levelist is in the request
        ({}, _Feature("levelist"), False),
        ({}, _Feature(["latitude", "longitude", "step"]), False),
    ],
)
def test_include_vertical(request_, feature, expected):
    assert include_vertical(request_, feature) is expected


def _o1280_pressure_levels_case():
    case = load_case(GOLDEN / "cases/spec_mps_levels_members.yaml")
    request = case["request"]
    request.pop("levelist")
    request["step"] = "0"
    request["number"] = "1"
    return case, request


def _output(case, layout):
    pm, request = make_polytope_mars(case, config_update={"encoders": {"covjson": {"layout": layout}}})
    return pm.extract(request)


def test_spec_3d_bbox_with_levelist_only_in_the_feature_axes_keeps_z():
    case, request = _o1280_pressure_levels_case()
    request["feature"] = {
        "type": "boundingbox",
        "points": [[51.0, 0.0, 500], [51.5, 0.5, 850]],
        "axes": ["latitude", "longitude", "levelist"],
    }
    assert "levelist" not in request
    document = _output(case, "spec")
    assert document["domainType"] == "MultiPoint"
    assert [r["coordinates"] for r in document["referencing"]] == [["x", "y"], ["t"], ["z"]]
    composite = document["coverages"][0]["domain"]["axes"]["composite"]
    assert composite["coordinates"] == ["x", "y", "z"]
    assert all(len(value) == 3 for value in composite["values"])
    assert {value[2] for value in composite["values"]} == {500, 850}
    # three values per tuple, so the values array is exactly as long as the tuple list: no duplicated cells
    assert len({tuple(value) for value in composite["values"]}) == len(composite["values"])
    (values,) = (r["values"] for r in document["coverages"][0]["ranges"].values())
    assert len(values) == len(composite["values"])


def test_spec_3d_bbox_header_carries_the_vertical_axis():
    case, request = _o1280_pressure_levels_case()
    request["feature"] = {
        "type": "boundingbox",
        "points": [[51.0, 0.0, 500], [51.5, 0.5, 850]],
        "axes": ["latitude", "longitude", "levelist"],
    }
    pm, request = make_polytope_mars(case, config_update={"encoders": {"covjson": {"layout": "spec"}}})
    header = pm._prepare_extraction(request).header
    assert header.include_z is True
    assert header.referencing_coordinates == ("x", "y", "z")


def test_spec_2d_bbox_has_no_z():
    case, request = _o1280_pressure_levels_case()
    request["levtype"] = "sfc"
    request["feature"] = {"type": "boundingbox", "points": [[51.0, 0.0], [51.5, 0.5]]}
    pm, request = make_polytope_mars(case, config_update={"encoders": {"covjson": {"layout": "spec"}}})
    header = pm._prepare_extraction(request).header
    assert header.include_z is False
    assert header.referencing_coordinates == ("x", "y")


def test_spec_trajectory_with_levels_keeps_z():
    case, request = _o1280_pressure_levels_case()
    request.pop("step")
    request["feature"] = {
        "type": "trajectory",
        "points": [[51.0, 0.0, 500, 0], [51.2, 0.2, 850, 0]],
        "inflation": [0.5, 0.5, 10, 0],
        "inflate": "box",
    }
    document = _output(case, "spec")
    assert document["domainType"] == "Trajectory"
    assert [r["coordinates"] for r in document["referencing"]] == [["x", "y"], ["t"], ["z"]]
    for coverage in document["coverages"]:
        composite = coverage["domain"]["axes"]["composite"]
        assert composite["coordinates"] == ["t", "x", "y", "z"]
        assert all(len(value) == 4 for value in composite["values"])
