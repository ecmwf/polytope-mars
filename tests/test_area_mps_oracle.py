"""Streamed == non-streamed for area features as MultiPointSeries (experiment ``feature/areamultipointseries``).

Runs ``tools/compare_area_mps_oracle.py`` for a few fast cases: the legacy path (oracle commit bf75a36 with the
experimental covjsonkit encoders) against ``extract_stream()`` of this checkout.  Skipped when the oracle /
baseline copies or the interpreter the tool needs are absent (they live in the session temp directory).
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "compare_area_mps_oracle.py"
spec = importlib.util.spec_from_file_location("compare_area_mps_oracle", TOOL)
tool = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tool
spec.loader.exec_module(tool)

PATHS = {k: Path(v) for k, v in tool.DEFAULTS.items() if k != "python"}
PATHS["python"] = tool.DEFAULTS["python"]
tool.ensure_legacy_polytope(PATHS)
MISSING = tool.missing_inputs(PATHS)

pytestmark = pytest.mark.skipif(bool(MISSING), reason=f"oracle/baseline copies absent: {MISSING}")

#: byte-identical A and B expected
EQUAL = [
    "efas_bbox_fc_steps",
    "efas_circle_fc",
    "efas_polygon_fc",
    "efcl_bbox_hdate",
    "x_efas_bbox_missing_first_middle_step",  # a step without data for every member stays on t
]
#: A differs from B only by documented legacy fixes (NaN -> null)
PRE_EXISTING = ["efas_bbox_nan_points"]


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    out = tmp_path_factory.mktemp("area_mps_oracle")
    status = tool.main(["--cases", ",".join(EQUAL + PRE_EXISTING), "--report-dir", str(out)])
    data = json.loads((out / "report.json").read_text())
    return status, {row["case"]: row for row in data["rows"]}, data["packages"]


def test_children_import_the_expected_packages(report):
    _, _, packages = report
    assert packages["A"]["polytope_mars"].startswith(str(PATHS["oracle"]))
    assert packages["B"]["polytope_mars"].startswith(str(tool.REPO))
    assert packages["B0"]["polytope_mars"].startswith(str(PATHS["baseline_pm"]))
    for name in ("A", "B"):
        assert packages[name]["covjsonkit"].startswith(str(PATHS["covjsonkit"]))
    for name in ("A0", "B0"):
        assert packages[name]["covjsonkit"].startswith(str(PATHS["baseline_ck"]))


@pytest.mark.parametrize("case", EQUAL)
def test_legacy_and_streaming_are_byte_equal(report, case):
    _, rows, _ = report
    row = rows[case]
    assert row["A_vs_B"]["status"] == "byte-equal", row["A_vs_B"]
    assert row["B_variants_identical"]


@pytest.mark.parametrize("case", PRE_EXISTING)
def test_remaining_differences_are_pre_existing(report, case):
    _, rows, _ = report
    row = rows[case]
    assert row["classification"].startswith("pre-existing"), row["classification"]
    assert row["A_nan_to_null_equals_B"]


def test_no_new_difference(report):
    status, _, _ = report
    assert status == 0
