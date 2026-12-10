"""Point MultiPointSeries is buffered by the spec encoder; area features stream as plain MultiPoint."""

import json
from pathlib import Path

import pytest

from polytope_mars.config import CovjsonEncoderConfig
from polytope_mars.extract import BlockExtractor
from polytope_mars.testing.golden import load_case, make_polytope_mars

HERE = Path(__file__).parent / "golden"

AREA_CASES = ["efas_bbox_ensemble", "o1280_bbox_ensemble", "efas_polygon_fc", "efas_circle_fc", "efas_frame_fc"]


def test_point_series_takes_the_whole_tree_route_and_is_buffered(monkeypatch):
    calls = []
    original = BlockExtractor._whole_tree_blocks

    def traced(self, *args):
        calls.append("point")
        assert self.header.domain_type == "MultiPointSeries"
        assert self.header.extra["series_kind"] == "point"
        return original(self, *args)

    monkeypatch.setattr(BlockExtractor, "_whole_tree_blocks", traced)
    case = load_case(HERE / "cases" / "o1280_timeseries_steps.yaml")
    pm, request = make_polytope_mars(case, config_update={"encoders": {"covjson": {"layout": "spec"}}})
    actual = b"".join(pm.extract_stream(request))
    assert actual == (HERE / "expected_spec" / "o1280_timeseries_steps.covjson").read_bytes()
    assert calls == ["point"]
    assert pm.timings["point_buffer_estimated_bytes_max"] > 0


@pytest.mark.parametrize("case_name", AREA_CASES)
def test_spec_area_streams_as_plain_multipoint_and_is_not_buffered(monkeypatch, case_name):
    """An area feature is one plain MultiPoint per field group in the spec layout, streamed through the
    multipoint source; the point buffer (and so its cap) is never involved."""
    calls = []
    original = BlockExtractor._multipoint_source

    def traced(self, *args):
        calls.append(self.header.domain_type)
        assert "series_kind" not in self.header.extra
        return original(self, *args)

    monkeypatch.setattr(BlockExtractor, "_multipoint_source", traced)
    case = load_case(HERE / "cases" / f"{case_name}.yaml")
    pm, request = make_polytope_mars(
        case,
        config_update={"encoders": {"covjson": {"layout": "spec", "max_point_buffer_bytes": 1}}},
    )
    document = json.loads(b"".join(pm.extract_stream(request)))
    assert calls == ["MultiPoint"]
    assert document["domainType"] == "MultiPoint"
    assert all("mars:pointCompositeIndices" not in c for c in document["coverages"])
    assert pm.timings["point_buffer_estimated_bytes_max"] == 0


def test_point_cap_default_is_unlimited_and_opt_in_still_refuses():
    assert CovjsonEncoderConfig().max_point_buffer_bytes is None
    case = load_case(HERE / "cases" / "o1280_timeseries_steps.yaml")
    pm, request = make_polytope_mars(
        case,
        config_update={"encoders": {"covjson": {"layout": "spec", "max_point_buffer_bytes": 1}}},
    )
    stream = pm.extract_stream(request)
    with pytest.raises(ValueError, match="max_point_buffer_bytes"):
        next(stream)


def test_spec_corpus_has_a_target_for_every_case_and_no_pending_contracts():
    import yaml

    assert yaml.safe_load((HERE / "spec_pending.yaml").read_text()) == {}
    cases = {p.stem for p in (HERE / "cases").glob("*.yaml")}
    targets = {p.stem for p in (HERE / "expected_spec").glob("*.covjson")}
    assert targets == cases
