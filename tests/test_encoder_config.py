"""``encoders.<format>.max_fragment_bytes``: the config default, validation, and what reaches the encoder.

None of this needs a datacube, so it runs without FDB and without the polytope-feature APIs the streaming
extraction needs.
"""

from types import SimpleNamespace

import pytest

from polytope_mars.config import PolytopeMarsConfig
from polytope_mars.encoders import get_encoder

DEFAULT = 8 * 1024 * 1024


def test_covjson_default_is_covjsonkits_default():
    from covjsonkit.stream import DEFAULT_MAX_FRAGMENT_BYTES

    assert DEFAULT == DEFAULT_MAX_FRAGMENT_BYTES
    assert PolytopeMarsConfig().encoders.covjson.max_fragment_bytes == DEFAULT
    assert PolytopeMarsConfig.model_validate({}).encoders.covjson.max_fragment_bytes == DEFAULT
    assert get_encoder("covjson", PolytopeMarsConfig()).max_fragment_bytes == DEFAULT


def test_covjson_configured_value_reaches_the_encoder():
    conf = PolytopeMarsConfig.model_validate({"encoders": {"covjson": {"max_fragment_bytes": 1_000_000}}})
    assert conf.encoders.covjson.max_fragment_bytes == 1_000_000
    assert conf.encoders.covjson.param_db == "ecmwf"
    assert get_encoder("covjson", conf).max_fragment_bytes == 1_000_000
    # the encoders section as a plain dict, as get_encoder also accepts it
    assert get_encoder("covjson", {"covjson": {"max_fragment_bytes": 2_000_000}}).max_fragment_bytes == 2_000_000


def test_tensogram_configured_value_is_unchanged():
    conf = PolytopeMarsConfig.model_validate({"encoders": {"tensogram": {"max_fragment_bytes": 1_000_000}}})
    assert conf.encoders.tensogram.max_fragment_bytes == 1_000_000
    assert conf.encoders.covjson.max_fragment_bytes == DEFAULT


@pytest.mark.parametrize("value", [0, -1, -8_388_608, True, "x", 1.5, None])
def test_covjson_invalid_max_fragment_bytes_is_rejected(value):
    with pytest.raises(ValueError, match="max_fragment_bytes"):
        PolytopeMarsConfig.model_validate({"encoders": {"covjson": {"max_fragment_bytes": value}}})


def test_covjson_fragment_size_is_charged_to_the_unit_sizing():
    """The memory budget reserves twice the encoder's fragment size, whatever the format's default."""
    extract = pytest.importorskip("polytope_mars.extract")  # needs the polytope-feature release streaming requires
    conf = PolytopeMarsConfig.model_validate(
        {
            "encoders": {"covjson": {"max_fragment_bytes": 1_000_000}},
            "limits": {"memory_budget_bytes": 100_000_000},
        }
    )
    extractor = SimpleNamespace(conf=conf, encoder=get_encoder("covjson", conf))
    assert extract.BlockExtractor._sizing(extractor).fragment_bytes == 2_000_000
