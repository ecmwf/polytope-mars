import os
from pathlib import Path

import pytest


def pytest_addoption(parser):
    parser.addoption(
        "--golden-regen",
        action="store_true",
        default=False,
        help="Rewrite tests/golden/expected/*.covjson from the current code instead of comparing "
        "(same as GOLDEN_REGEN=1).",
    )
    parser.addoption(
        "--golden-spec-import",
        metavar="ORACLE_DIR",
        help="Import checksummed non-streaming oracle files into expected_spec only (no regeneration).",
    )


def pytest_sessionstart(session):
    source = session.config.getoption("--golden-spec-import")
    if source:
        from polytope_mars.testing.golden import import_spec_oracle

        import_spec_oracle(source, Path(__file__).parent / "golden" / "expected_spec")


@pytest.fixture
def golden_regen(request):
    return request.config.getoption("--golden-regen") or os.environ.get("GOLDEN_REGEN", "") not in ("", "0")
