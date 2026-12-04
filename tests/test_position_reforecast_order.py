"""Position reforecast coverage order: the legacy stack wrote coverages in the tree's first-seen order.

``Position.from_polytope_reforecast`` (covjsonkit 0.2.26) keeps one coverage per (point, level, number, reference
datetime) in the order its tree walk first met them, without sorting.  So a multi-member, multi-run-time request
gives member 1 @00, member 1 @12, member 2 @00, ... for each point, not every member @00 and then every member @12.
"""

import itertools

import pytest

from polytope_mars.testing.configs import default_axes
from polytope_mars.testing.golden import run_case_dict

pytest.importorskip("polytope_feature")

NUMBERS = ["1", "2", "3"]
HDATES = ["20250101", "20250102"]
TIMES = ["0000", "1200"]


def _case(request_update, extra_axes=None):
    case = {
        "grid": "efas_local_regular",
        "request": {
            "class": "ce",
            "stream": "efcl",
            "type": "sfo",
            "levtype": "sfc",
            "expver": "0001",
            "origin": "ecmf",
            "domain": "g",
            "model": "lisflood",
            "date": "20230101",
            "param": "240023",
            "step": "6/12",
            "feature": {"type": "position", "points": [[50.75, 7.1], [50.7, 7.15]]},
        },
    }
    case["request"].update(request_update)
    cube = dict(next(c for c in default_axes(case["grid"]) if "hdate" in c))
    cube["number"] = NUMBERS
    cube.update(extra_axes or {})
    case["fake"] = {"axes": [cube]}
    return case


def _order(coverage):
    """``[(point, number, level, forecast date), ...]`` in coverage order."""
    out = []
    for cov in coverage["coverages"]:
        axes = cov["domain"]["axes"]
        meta = cov["mars:metadata"]
        point = (axes["latitude"]["values"][0], axes["longitude"]["values"][0])
        out.append((point, meta["number"], axes["levelist"]["values"][0], meta["Forecast date"]))
    return out


def _runs(coverage):
    return [(number, date[:13]) for _, number, _, date in _order(coverage)]


def test_position_reforecast_members_stay_with_their_run_times():
    case = _case({"number": "1/2/3", "hdate": "20250101", "time": "0000/1200"})
    coverage, _ = run_case_dict(case)
    per_point = _runs(coverage)
    n = len(NUMBERS) * len(TIMES)
    assert len(per_point) == 2 * n
    expected = [(int(number), f"2025-01-01T{hour}") for number in NUMBERS for hour in ("00", "12")]
    assert per_point[:n] == expected
    assert per_point[n:] == expected
    assert per_point[:4] == [(1, "2025-01-01T00"), (1, "2025-01-01T12"), (2, "2025-01-01T00"), (2, "2025-01-01T12")]


def test_position_reforecast_order_follows_the_tree_for_several_hdates():
    case = _case({"number": "3/1/2", "hdate": "20250102/20250101", "time": "1200/0000", "step": "12/6/18"})
    coverage, _ = run_case_dict(case)
    order = _order(coverage)
    # the tree is hdate > number > time; each point is a block, the steps are the t axis of a coverage
    per_point = [(int(n), f"{d[:4]}-{d[4:6]}-{d[6:]}T{t[:2]}") for d, n, t in itertools.product(HDATES, NUMBERS, TIMES)]
    assert len(order) == 2 * len(per_point)
    n_first = len(per_point)
    assert [(n, date[:13]) for _, n, _, date in order[:n_first]] == per_point
    assert [(n, date[:13]) for _, n, _, date in order[n_first:]] == per_point
    for cov in coverage["coverages"]:
        times = cov["domain"]["axes"]["t"]["values"]
        assert times == sorted(times) and len(times) == 3


def test_position_reforecast_levels_keep_the_tree_order():
    case = _case(
        {"number": "3/1", "hdate": "20250101", "time": "1200/0000", "levtype": "pl", "levelist": "850/500"},
        {"levtype": ["pl"], "levelist": ["500", "850"]},
    )
    coverage, _ = run_case_dict(case)
    order = _order(coverage)
    # the tree is levelist > number > hdate > time (same as the legacy stack's coverage order)
    expected = [
        (level, number, f"2025-01-01T{hour}") for level in (500, 850) for number in (1, 3) for hour in ("00", "12")
    ]
    assert len(order) == 2 * len(expected)
    n_exp = len(expected)
    for block in (order[:n_exp], order[n_exp:]):
        assert [(lev, n, date[:13]) for _, n, lev, date in block] == expected
