"""Point MPS and area MPS must not share extraction routes or budget policies."""

import json
from pathlib import Path

import pytest

from polytope_mars.config import CovjsonEncoderConfig
from polytope_mars.extract import BlockExtractor
from polytope_mars.testing.golden import load_case, make_polytope_mars

HERE = Path(__file__).parent / "golden"


@pytest.mark.parametrize(
    "case_name, kind",
    [
        ("o1280_timeseries_steps", "point"),
        ("o1280_bbox_ensemble", "area"),
    ],
)
def test_same_domain_type_different_extraction_routes(monkeypatch, case_name, kind):
    calls = []
    for name, route in [("_whole_tree_blocks", "point"), ("_multipoint_source", "area")]:
        original = getattr(BlockExtractor, name)

        def traced(self, *args, _original=original, _route=route):
            calls.append(_route)
            assert self.header.domain_type == "MultiPointSeries"
            assert self.header.extra["series_kind"] == _route
            return _original(self, *args)

        monkeypatch.setattr(BlockExtractor, name, traced)
    case = load_case(HERE / "cases" / f"{case_name}.yaml")
    pm, request = make_polytope_mars(
        case,
        config_update={
            "encoders": {"covjson": {"layout": "spec"}},
        },
    )
    actual = b"".join(pm.extract_stream(request))
    assert actual == (HERE / "expected_spec" / f"{case_name}.covjson").read_bytes()
    assert calls == [kind]
    assert (
        pm.timings["point_buffer_estimated_bytes_max"] > 0
        if kind == "point"
        else (pm.timings["point_buffer_estimated_bytes_max"] == 0)
    )
    assert pm.timings["spill_bytes"] == 0 if kind == "point" else pm.timings["spill_bytes"] > 0


@pytest.mark.parametrize("case_name", ["efas_bbox_ensemble", "spec_polygons_overlap_labels"])
def test_point_refusal_bound_never_caps_area(case_name):
    case = load_case(HERE / "cases" / f"{case_name}.yaml")
    pm, request = make_polytope_mars(
        case,
        config_update={
            "encoders": {"covjson": {"layout": "spec", "max_point_buffer_bytes": 1}},
        },
    )
    actual = b"".join(pm.extract_stream(request))
    assert actual == (HERE / "expected_spec" / f"{case_name}.covjson").read_bytes()
    assert pm.timings["point_buffer_estimated_bytes_max"] == 0


def test_point_cap_default_is_unlimited_and_opt_in_still_refuses():
    assert CovjsonEncoderConfig().max_point_buffer_bytes is None
    case = load_case(HERE / "cases" / "o1280_timeseries_steps.yaml")
    pm, request = make_polytope_mars(
        case,
        config_update={
            "encoders": {"covjson": {"layout": "spec", "max_point_buffer_bytes": 1}},
        },
    )
    stream = pm.extract_stream(request)
    with pytest.raises(ValueError, match="max_point_buffer_bytes"):
        next(stream)


def test_v3_spec_corpus_has_no_pending_contracts():
    import yaml

    assert yaml.safe_load((HERE / "spec_pending.yaml").read_text()) == {}
    files = list((HERE / "expected_spec").glob("*.covjson"))
    assert len(files) == 52
    provenance = json.loads((HERE / "expected_spec" / "provenance.json").read_text())
    assert provenance["covjsonkit"]["commit"] == "c834cb8178517903deadabd380ca4f66b6eab921"
