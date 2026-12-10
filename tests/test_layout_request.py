"""The CovJSON layout: server default (``encoders.covjson.layout``) and the per-request ``feature.layout``."""

import copy
import json
from pathlib import Path

import pytest

from polytope_mars.api import PolytopeMars
from polytope_mars.config import CovjsonEncoderConfig
from polytope_mars.encoders import get_encoder
from polytope_mars.testing.configs import fake_gribjump_config_dict
from polytope_mars.testing.golden import build_fake, load_case

GOLDEN = Path(__file__).parent / "golden"

#: one case per feature class that parses a feature dict (every one must ignore the layout key)
FEATURE_CASES = [
    "o1280_timeseries_steps",
    "o1280_position_steps",
    "o1280_verticalprofile",
    "o1280_trajectory",
    "o1280_bbox_ensemble",
    "efas_polygon_fc",
    "efas_circle_fc",
    "efas_frame_fc",
]


def make_pm(case, server_layout=None):
    """A PolytopeMars over the fake; ``server_layout=None`` leaves the server option at its default."""
    request = copy.deepcopy(case["request"])
    config = fake_gribjump_config_dict(case["grid"], request)
    if server_layout is not None:
        config["encoders"] = {"covjson": {"layout": server_layout}}
    fake = build_fake(case)
    return PolytopeMars(config, datacube_factory=lambda: fake), request


def with_layout(request, layout):
    request = copy.deepcopy(request)
    request["feature"]["layout"] = layout
    return request


def stream(case, server_layout, request_layout="omitted"):
    pm, request = make_pm(case, server_layout)
    if request_layout != "omitted":
        request = with_layout(request, request_layout)
    return b"".join(pm.extract_stream(request))


@pytest.fixture(scope="module")
def timeseries_case():
    return load_case(GOLDEN / "cases/o1280_timeseries_steps.yaml")


@pytest.fixture(scope="module")
def reference_bytes(timeseries_case):
    """The output of each layout, selected by the server option alone."""
    return {layout: stream(timeseries_case, layout) for layout in ("legacy", "spec")}


def test_the_two_layouts_differ(reference_bytes):
    assert reference_bytes["legacy"] != reference_bytes["spec"]


def test_server_default_is_legacy():
    assert CovjsonEncoderConfig().layout == "legacy"
    case = load_case(GOLDEN / "cases/o1280_timeseries_steps.yaml")
    pm, request = make_pm(case)
    assert pm.conf.encoders.covjson.layout == "legacy"
    assert pm._prepare_extraction(request).header.layout == "legacy"


def test_get_encoder_without_config_is_legacy():
    assert get_encoder("covjson").layout == "legacy"
    assert get_encoder("covjson", layout="spec").layout == "spec"


@pytest.mark.parametrize("server", [None, "legacy", "spec"])
@pytest.mark.parametrize("requested", ["omitted", "legacy", "spec"])
def test_layout_matrix(timeseries_case, reference_bytes, server, requested):
    """Omitted key: server option (legacy when unset). A key overrides the server in both directions."""
    effective = (server or "legacy") if requested == "omitted" else requested
    pm, request = make_pm(timeseries_case, server)
    if requested != "omitted":
        request = with_layout(request, requested)
    assert pm._prepare_extraction(request).header.layout == effective
    assert b"".join(pm.extract_stream(request)) == reference_bytes[effective]


@pytest.mark.parametrize("requested", ["legacy", "spec"])
def test_layout_key_in_a_json_string_request(timeseries_case, reference_bytes, requested):
    pm, request = make_pm(timeseries_case, "legacy" if requested == "spec" else "spec")
    text = json.dumps(with_layout(request, requested))
    assert b"".join(pm.extract_stream(text)) == reference_bytes[requested]


@pytest.mark.parametrize("name", FEATURE_CASES)
@pytest.mark.parametrize("requested", ["legacy", "spec"])
def test_every_feature_ignores_the_key(name, requested):
    """The key is taken out before the feature parses its dict (their unexpected-key asserts never see it)."""
    case = load_case(GOLDEN / f"cases/{name}.yaml")
    pm, request = make_pm(case, "spec" if requested == "legacy" else "legacy")
    extraction = pm._prepare_extraction(with_layout(request, requested))
    assert extraction.header.layout == requested


def test_the_callers_request_is_not_modified(timeseries_case):
    pm, request = make_pm(timeseries_case)
    request = with_layout(request, "spec")
    before = copy.deepcopy(request)
    pm._prepare_extraction(request)
    assert request == before


@pytest.mark.parametrize("bad", ["SPEC", "Legacy", "", "v2", 1, True, None, ["spec"], {"layout": "spec"}])
def test_invalid_layout_is_a_clear_value_error(timeseries_case, bad):
    pm, request = make_pm(timeseries_case, "legacy")
    with pytest.raises(ValueError, match="feature.layout must be 'legacy' or 'spec'"):
        pm._prepare_extraction(with_layout(request, bad))


def test_layout_is_not_a_top_level_request_key(timeseries_case):
    pm, request = make_pm(timeseries_case)
    request["layout"] = "spec"
    with pytest.raises(ValueError, match="feature.layout"):
        pm._prepare_extraction(request)


@pytest.mark.parametrize("server", ["legacy", "spec"])
@pytest.mark.parametrize("requested", ["omitted", "legacy", "spec"])
def test_tensogram_ignores_the_layout(timeseries_case, server, requested):
    pytest.importorskip("tensogram")
    from polytope_mars.encoders.tensogram import (  # type: ignore[import-not-found]
        TensogramEncoder,
    )

    case = copy.deepcopy(timeseries_case)
    case["request"]["format"] = "tensogram"
    pm, request = make_pm(case, server)
    if requested != "omitted":
        request = with_layout(request, requested)
    extraction = pm._prepare_extraction(request)
    assert extraction.header.layout == "legacy"
    assert isinstance(extraction.encoder, TensogramEncoder)
