"""``encoders.covjson`` settings reach covjsonkit's streaming encoder, and never change the bytes."""

import tempfile
from pathlib import Path

import pytest

from polytope_mars.config import PolytopeMarsConfig
from polytope_mars.encoders import get_encoder
from polytope_mars.testing.golden import load_case, make_polytope_mars

GOLDEN = Path(__file__).parent / "golden"

MIB = 1024 * 1024


def case(name):
    return load_case(GOLDEN / "cases" / f"{name}.yaml")


def expected(name):
    c = case(name)
    folder = "expected_fixed" if c.get("fixes") else "expected"
    return (GOLDEN / folder / f"{name}.covjson").read_bytes()


def test_defaults():
    covjson = PolytopeMarsConfig().encoders.covjson
    assert covjson.max_fragment_bytes == 1 * MIB
    assert covjson.spill_memory_limit is None
    assert get_encoder("covjson", PolytopeMarsConfig()).max_fragment_bytes == 1 * MIB


def test_max_fragment_bytes_reaches_the_encoder():
    conf = PolytopeMarsConfig(**{"encoders": {"covjson": {"max_fragment_bytes": 4096}}})
    assert conf.encoders.covjson.max_fragment_bytes == 4096
    assert get_encoder("covjson", conf).max_fragment_bytes == 4096
    assert get_encoder("covjson", {"covjson": {"max_fragment_bytes": 8 * MIB}}).max_fragment_bytes == 8 * MIB


def covjson_config(**section):
    return PolytopeMarsConfig(**{"encoders": {"covjson": section}})


@pytest.mark.parametrize("bad", [0, -1, -4096, 1.5, 4096.0, True, "many"])
def test_a_bad_max_fragment_bytes_is_refused_early(bad):
    with pytest.raises(ValueError, match="max_fragment_bytes"):
        covjson_config(max_fragment_bytes=bad)


@pytest.mark.parametrize("bad", [-1, -4096, 1.5, 0.0, 4096.0, True, "many"])
def test_a_bad_spill_memory_limit_is_refused_early(bad):
    with pytest.raises(ValueError, match="spill_memory_limit"):
        covjson_config(spill_memory_limit=bad)


def test_the_error_names_the_setting_and_the_value():
    with pytest.raises(ValueError, match=r"encoders.covjson.max_fragment_bytes must be positive, got -1"):
        covjson_config(max_fragment_bytes=-1)
    with pytest.raises(ValueError, match=r"encoders.covjson.spill_memory_limit must not be negative, got -5"):
        covjson_config(spill_memory_limit=-5)


@pytest.mark.parametrize("limit", [0, 1, 32 * MIB, None])
def test_a_valid_spill_memory_limit_is_accepted(limit):
    assert covjson_config(spill_memory_limit=limit).encoders.covjson.spill_memory_limit == limit


def test_a_minimal_fragment_is_accepted():
    assert covjson_config(max_fragment_bytes=1).encoders.covjson.max_fragment_bytes == 1


def test_spill_memory_limit_is_passed_by_name_only_when_set(monkeypatch):
    import covjsonkit.stream

    seen = []

    class Spy:
        def __init__(self, config=None, **kwargs):
            seen.append((dict(config), kwargs))

    monkeypatch.setattr(covjsonkit.stream, "CovjsonStreamEncoder", Spy)
    get_encoder("covjson", PolytopeMarsConfig())
    assert "spill_memory_limit" not in seen[-1][0]
    assert seen[-1][0]["max_fragment_bytes"] == 1 * MIB
    for limit in (0, 64 * MIB):
        conf = PolytopeMarsConfig(**{"encoders": {"covjson": {"spill_memory_limit": limit}}})
        get_encoder("covjson", conf)
        assert seen[-1][0]["spill_memory_limit"] == limit


@pytest.mark.parametrize("fragment", [256 * 1024, 1 * MIB, 8 * MIB])
def test_sizing_uses_the_configured_fragment(fragment):
    """The unit sizing's fragment term is twice the encoder's ``max_fragment_bytes``."""
    update = {"encoders": {"covjson": {"max_fragment_bytes": fragment}}}
    pm, request = make_polytope_mars(case("efas_bbox_multiparam"), config_update=update)
    extractor = pm._prepare_extraction(request)
    assert extractor.encoder.max_fragment_bytes == fragment
    assert extractor._sizing().fragment_bytes == 2 * fragment


@pytest.mark.parametrize("name", ["efas_bbox_multiparam", "efas_bbox_fc_steps", "cdt_position", "o1280_position_steps"])
def test_output_is_identical_whatever_the_fragment(name):
    """Fragment size only cuts the stream differently: 8 MiB, 1 MiB, 256 KiB and 4 KiB give the same bytes."""
    c = case(name)
    outputs = {}
    for fragment in (8 * MIB, 1 * MIB, 256 * 1024, 4096):
        update = {"encoders": {"covjson": {"max_fragment_bytes": fragment}}}
        pm, request = make_polytope_mars(c, config_update=update)
        outputs[fragment] = b"".join(pm.extract_stream(request))
    assert len(set(outputs.values())) == 1
    assert outputs[1 * MIB] == expected(name)


def stream_and_count_spill_entries(c, update, tmp_path, monkeypatch):
    """The bytes of a case, and the most entries the temporary directory held while it streamed."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pm, request = make_polytope_mars(c, config_update=update)
    chunks, most = [], 0
    for chunk in pm.extract_stream(request):
        chunks.append(chunk)
        most = max(most, sum(1 for _ in tmp_path.rglob("*.f64")))
    return b"".join(chunks), most


def test_the_spill_memory_limit_switches_between_files_and_memory(tmp_path, monkeypatch):
    """0 spills every coverage to files, a limit the whole coverage fits (or the default) keeps it in memory;
    the document is the golden one either way."""
    name = "efas_bbox_multiparam"
    c = case(name)
    seen = {}
    for label, limit in (("files", 0), ("memory", 64 * MIB), ("default", None)):
        update = {"encoders": {"covjson": {"spill_memory_limit": limit}}}
        out, most = stream_and_count_spill_entries(c, update, tmp_path, monkeypatch)
        assert out == expected(name), label
        seen[label] = most
    assert seen["files"] > 0, "spill_memory_limit 0 must spill to files"
    assert seen["memory"] == 0 and seen["default"] == 0, "a small coverage must stay in memory"


@pytest.mark.parametrize("name", ["efas_bbox_multiparam", "efas_polygon_fc"])
def test_the_default_config_streams_an_area_case_as_the_golden_file(name):
    """1 MiB fragments and in-memory spill (nothing configured) give the ``expected_fixed`` bytes."""
    c = case(name)
    assert c.get("fixes"), "an area case with fixes: its golden file is in expected_fixed"
    pm, request = make_polytope_mars(c)
    assert pm.conf.encoders.covjson.max_fragment_bytes == 1 * MIB
    assert pm.conf.encoders.covjson.spill_memory_limit is None
    data = b"".join(pm.extract_stream(request))
    assert data == (GOLDEN / "expected_fixed" / f"{name}.covjson").read_bytes()
