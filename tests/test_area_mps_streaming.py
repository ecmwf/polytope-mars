"""Area features as MultiPointSeries (experimental): coverage identity, order, values, memory.

An extraction group is still one (run, step, member); the consecutive groups of one (run, member) are one
coverage whose ``t`` lists every valid time of the run.  The streaming base writes the same request as one
MultiPoint coverage per (run, step, member): ``tests/area_mps_reference.py::mps_from_multipoint`` of covjsonkit
re-arranges that output into the expected MultiPointSeries (planned time axis and coverage identity given
explicitly, as legacy JSON cannot tell a missing step or a hindcast run), and the new bytes must equal it.

The base output comes from a child process that imports the *baseline* copies of polytope-mars and covjsonkit
(``git archive`` of the base commits, ``AREA_MPS_BASELINE``); the tests that need it skip when they are not
there.  The reference helper is imported from the covjsonkit checkout (``AREA_MPS_REFERENCE``).
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import statistics
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Callable

import pandas as pd
import pytest

from polytope_mars.param_db import get_params
from polytope_mars.testing.configs import default_axes
from polytope_mars.testing.golden import build_fake, make_polytope_mars

pytest.importorskip("polytope_feature")

DEFAULT_BASELINE = "/private/var/folders/qy/bx1nc4t15s5ft57ts9vz3rjr0000gn/T/opencode/area-mps-baseline"
BASELINE = Path(os.environ.get("AREA_MPS_BASELINE", DEFAULT_BASELINE))
REFERENCE = Path(os.environ.get("AREA_MPS_REFERENCE", "/Users/maaw/covjsonkit/tests/area_mps_reference.py"))

#: Same knobs as ``tests/test_streaming.py``: a unit's budget is exactly ``n_values x BYTES_PER_VALUE``.
SIZING = {"bytes_per_value": 64, "bytes_per_range": 1, "safety_factor": 1.0}

#: Groups per ``datacube.get``: one, two, six (members and steps share a unit) and as many as fit.
LAYOUTS = (1, 2, 6, "all")

needs_baseline = pytest.mark.skipif(
    not (BASELINE / "polytope-mars").is_dir(), reason=f"no baseline copies in {BASELINE}"
)
needs_reference = pytest.mark.skipif(not REFERENCE.is_file(), reason=f"no reference helper at {REFERENCE}")


def reference():
    spec = importlib.util.spec_from_file_location("area_mps_reference", REFERENCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.mps_from_multipoint


# --- scenarios ----------------------------------------------------------------------------------------------

EFAS = {
    "class": "ce",
    "stream": "efas",
    "levtype": "sfc",
    "expver": "0001",
    "origin": "ecmf",
    "domain": "g",
    "model": "lisflood",
}
EFCL = {**EFAS, "stream": "efcl", "type": "sfo", "date": "20230101"}
O1280 = {"class": "od", "expver": "0001", "domain": "g", "time": "0000"}
CDT = {
    "activity": "projections",
    "class": "d1",
    "dataset": "climate-dt",
    "experiment": "ssp3-7.0",
    "expver": "0001",
    "generation": "1",
    "model": "ifs-nemo",
    "realization": "1",
    "resolution": "high",
    "type": "fc",
    "stream": "clte",
}
BOX_O1280 = {"type": "boundingbox", "points": [[51.6, 0.0], [51.3, 0.3]]}
POLY_O1280 = {"type": "polygon", "shape": [[51.6, 0.0], [51.6, 0.3], [51.3, 0.3], [51.3, 0.0], [51.6, 0.0]]}
BOX_EFAS = {"type": "boundingbox", "points": [[47.0, 8.0], [46.95, 8.05]]}
POLY_EFAS = {"type": "polygon", "shape": [[46.8, 7.9], [46.8, 8.2], [47.0, 8.0], [46.8, 7.9]]}
BOX_EFCL = {"type": "boundingbox", "points": [[50.75, 7.1], [50.7, 7.15]]}
BOX_CDT = {"type": "boundingbox", "points": [[40.0, -105.0], [40.3, -104.7]]}
POLY_CDT = {
    "type": "polygon",
    "shape": [[40.0, -105.0], [40.0, -104.6], [40.4, -104.6], [40.4, -105.0], [40.0, -105.0]],
}


def hours(*values) -> list:
    return [pd.Timedelta(hours=v) for v in values]


def efcl_absent(run, member, offset) -> bool:
    """The whole (20250102, 1200) run has no data, and the first step of (20250103, 0000)."""
    if run == "2025-01-02T12:00:00":
        return True
    return run == "2025-01-03T00:00:00" and offset == pd.Timedelta(hours=6)


@dataclass
class Scenario:
    name: str
    #: the legacy encoder that served the request (``coverage_plan.time_axis_role``): date | hdate | step
    role: str
    grid: str
    request: dict
    #: reference datetimes of the runs (ISO), members (``number``) and offsets from the reference (the steps;
    #: for role ``step`` the times of day), as the plan has them
    runs: list
    members: list
    offsets: list
    fake: dict = field(default_factory=dict)
    #: extra axis values of the (single) fake sub-cube, for requests the default axis table cannot serve
    cube: dict | None = None
    #: ``(run, member, offset) -> True`` when the group has no data at all (so no coverage was written)
    absent: Callable = lambda run, member, offset: False
    #: params and levels per group
    params: int = 1

    def case(self) -> dict:
        case = {"grid": self.grid, "request": copy.deepcopy(self.request)}
        fake = copy.deepcopy(self.fake)
        if self.cube is not None:
            cube = dict(next(c for c in default_axes(self.grid) if "hdate" in c))
            cube.update(self.cube)
            fake["axes"] = [cube]
        if fake:
            case["fake"] = fake
        return case

    def valid(self, run, offset) -> str:
        return (pd.Timestamp(run) + offset).isoformat() + "Z"

    def old_order(self) -> list:
        """``(run, member, offset)`` of the groups in the order the base wrote its coverages."""
        runs, members, offsets = self.runs, self.members, self.offsets
        if self.role == "hdate":  # class=ce: (reference, step, number)
            return [(r, m, o) for r in runs for o in offsets for m in members]
        if self.role == "step":  # climate-dt / ng polygon: (time, number, date)
            return [(r, m, o) for o in offsets for m in members for r in runs]
        return [(r, m, o) for r in runs for m in members for o in offsets]  # (date, number, step)

    def kept(self) -> list:
        return [g for g in self.old_order() if not self.absent(*g)]

    def key(self, run, member) -> tuple:
        return (pd.Timestamp(run).isoformat(), member)

    def n_groups(self) -> int:
        return len(self.kept())

    def n_coverages(self) -> int:
        return len({self.key(r, m) for r, m, _ in self.kept()})

    def param_names(self) -> list:
        ids = sorted(str(self.request["param"]).split("/"))
        return [get_params("ecmwf")[i]["shortname"] for i in ids]


SCENARIOS = [
    Scenario(
        "o1280_levels",
        "date",
        "octahedral_1280",
        {
            **O1280,
            "stream": "oper",
            "type": "fc",
            "levtype": "pl",
            "date": "20240101/20240102",
            "step": "0/6/12",
            "levelist": "500/850",
            "param": "130/157",
            "feature": BOX_O1280,
        },
        ["2024-01-01T00:00:00", "2024-01-02T00:00:00"],
        [0],
        hours(0, 6, 12),
        # 157 has no field at step 6 of the second run: a null row in one range of one coverage
        fake={"missing": [{"param": "157", "step": "6", "date": "20240102"}]},
        params=2,
    ),
    Scenario(
        "o1280_ensemble",
        "date",
        "octahedral_1280",
        {
            **O1280,
            "stream": "enfo",
            "type": "pf",
            "levtype": "sfc",
            "date": "20240101",
            "step": "0/6/12/18",
            "number": "1/2/3",
            "param": "167/228",
            "feature": BOX_O1280,
        },
        ["2024-01-01T00:00:00"],
        [1, 2, 3],
        hours(0, 6, 12, 18),
        params=2,
    ),
    Scenario(
        "o1280_polygon_missing_first_and_middle",
        "date",
        "octahedral_1280",
        {
            **O1280,
            "stream": "enfo",
            "type": "pf",
            "levtype": "sfc",
            "date": "20240101",
            "step": "0/6/12/18",
            "number": "1/2/3",
            "param": "167/228",
            "feature": POLY_O1280,
        },
        ["2024-01-01T00:00:00"],
        [1, 2, 3],
        hours(0, 6, 12, 18),
        # steps 0 and 12 have no data at all; 228 of member 2 at step 6 is a null row
        fake={"missing": [{"step": "0"}, {"step": "12"}, {"param": "228", "step": "6", "number": "2"}]},
        absent=lambda run, member, offset: offset in hours(0, 12),
        params=2,
    ),
    Scenario(
        "efas_polygon_missing_first_and_middle",
        "hdate",
        "efas_local_regular",
        {
            **EFAS,
            "type": "fc",
            "date": "20240101/20240102",
            "time": "0000",
            "step": "6/12/18/24",
            "param": "240023/240024",
            "feature": POLY_EFAS,
        },
        ["2024-01-01T00:00:00", "2024-01-02T00:00:00"],
        [0],
        hours(6, 12, 18, 24),
        fake={"missing": [{"step": "6"}, {"step": "18"}]},
        absent=lambda run, member, offset: offset in hours(6, 18),
        params=2,
    ),
    Scenario(
        "efas_ensemble_reforecast",
        "hdate",
        "efas_local_regular",
        {
            **EFAS,
            "type": "pf",
            "date": "20240101/20240102",
            "time": "0000",
            "step": "6/12/18",
            "number": "1/2/3",
            "param": "240023/240024",
            "feature": BOX_EFAS,
        },
        ["2024-01-01T00:00:00", "2024-01-02T00:00:00"],
        [1, 2, 3],
        hours(6, 12, 18),
        params=2,
    ),
    Scenario(
        "efcl_hdates_times",
        "hdate",
        "efas_local_regular",
        {
            **EFCL,
            "hdate": "20250101/20250102/20250103",
            "time": "0000/1200",
            "step": "6/12",
            "param": "240023",
            "feature": BOX_EFCL,
        },
        [f"2025-01-0{d}T{t}:00:00" for d in (1, 2, 3) for t in ("00", "12")],
        [0],
        hours(6, 12),
        # the whole (20250102, 1200) run, and the first step of (20250103, 0000)
        fake={"missing": [{"hdate": "20250102", "time": "1200"}, {"hdate": "20250103", "time": "0000", "step": "6"}]},
        absent=efcl_absent,
    ),
    Scenario(
        "efcl_members",
        "hdate",
        "efas_local_regular",
        {
            **EFCL,
            "hdate": "20250101/20250102",
            "time": "0000",
            "step": "6/12/18",
            "number": "1/2/3",
            "param": "240023",
            "feature": BOX_EFCL,
        },
        ["2025-01-01T00:00:00", "2025-01-02T00:00:00"],
        [1, 2, 3],
        hours(6, 12, 18),
        cube={"number": ["1", "2", "3"], "step": ["6", "12", "18"]},
    ),
    Scenario(
        "cdt_levels",
        "date",
        "healpix_1024",
        {
            **CDT,
            "levtype": "pl",
            "date": "20200101/20200102",
            "time": "0000/0100",
            "levelist": "500/850",
            "param": "130/157",
            "feature": BOX_CDT,
        },
        [f"2020-01-0{d}T{t}:00:00" for d in (1, 2) for t in ("00", "01")],
        [0],
        [pd.Timedelta(0)],
        params=2,
    ),
    Scenario(
        "cdt_polygon_times",
        "step",
        "healpix_1024",
        {
            **CDT,
            "levtype": "sfc",
            "date": "20200101/20200102",
            "time": "0000/0100/0200",
            "param": "165/167",
            "feature": POLY_CDT,
        },
        ["2020-01-01T00:00:00", "2020-01-02T00:00:00"],
        [0],
        hours(0, 1, 2),
        fake={"missing": [{"date": "20200102", "time": "0100"}]},
        absent=lambda run, member, offset: run == "2020-01-02T00:00:00" and offset == pd.Timedelta(hours=1),
        params=2,
    ),
]
BY_NAME = {s.name: s for s in SCENARIOS}


# --- running the new code and the baseline --------------------------------------------------------------------


def limits_for(layout, group_values: int) -> dict:
    if layout == 1:
        return {"memory_budget_bytes": None, **SIZING}
    cap = 10**12 if layout == "all" else layout * group_values
    return {"memory_budget_bytes": 10**12, **SIZING, "max_values_per_unit": cap}


def run_new(sc: Scenario, limits: dict | None = None):
    case = sc.case()
    fake = build_fake(case)
    pm, request = make_polytope_mars(case, fake, {"limits": limits} if limits else None)
    return b"".join(pm.extract_stream(request)), pm, fake


@lru_cache(maxsize=None)
def group_values(name: str) -> int:
    """Values of one group: points x levels x params, from the output of the single-group run."""
    sc = BY_NAME[name]
    doc = json.loads(run_new(sc)[0])
    return len(doc["coverages"][0]["domain"]["axes"]["composite"]["values"]) * sc.params


CHILD = r"""
import json, resource, sys
spec = json.load(sys.stdin)
import polytope_mars, covjsonkit.stream
from polytope_mars.testing.golden import build_fake, make_polytope_mars
result = {"files": [polytope_mars.__file__, covjsonkit.stream.__file__], "variants": {}}
for label, update in spec["variants"].items():
    case = spec["case"]
    fake = build_fake(case)
    pm, request = make_polytope_mars(case, fake, update or None)
    n = 0
    out = [] if spec.get("keep", True) else None
    for chunk in pm.extract_stream(request):
        n += len(chunk)
        if out is not None:
            out.append(chunk.hex() if spec.get("hex") else chunk.decode())
    result["variants"][label] = {
        "out": "".join(out) if out is not None else None,
        "bytes": n,
        "timings": pm.timings,
    }
result["rss"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print("RESULT" + json.dumps(result))
"""


def baseline_env() -> dict:
    """The environment of a child that imports the baseline polytope-mars and covjsonkit."""
    import polytope_feature

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [
            str(BASELINE / "polytope-mars"),
            str(Path(polytope_feature.__file__).parents[1]),
            str(BASELINE / "covjsonkit"),
        ]
    )
    return env


def run_child(spec: dict, base: bool) -> dict:
    """Run ``spec`` in a fresh interpreter: the baseline copies (``base``) or this checkout's packages.

    The packages the child imported are checked: they are under the baseline directory, or the very
    files this process imported.
    """
    import covjsonkit.stream

    import polytope_mars

    done = subprocess.run(
        [sys.executable, "-c", CHILD],
        input=json.dumps(spec),
        capture_output=True,
        text=True,
        env=baseline_env() if base else dict(os.environ),
        cwd=tempfile.gettempdir(),
        timeout=900,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    result = json.loads(done.stdout[done.stdout.index("RESULT") + len("RESULT") :])  # noqa: E203
    if base:
        for imported in result["files"]:
            assert Path(imported).is_relative_to(BASELINE), f"{imported} is not from the baseline {BASELINE}"
    else:
        assert result["files"] == [polytope_mars.__file__, covjsonkit.stream.__file__]
    return result


@lru_cache(maxsize=None)
def baseline(name: str) -> dict:
    """Base output and timings of scenario ``name`` for every unit layout (one child process)."""
    sc = BY_NAME[name]
    gv = group_values(name)
    variants = {str(layout): {"limits": limits_for(layout, gv)} for layout in LAYOUTS}
    return run_child({"case": sc.case(), "variants": variants}, base=True)["variants"]


# --- expected output from the base output ---------------------------------------------------------------------


def expected_from_base(sc: Scenario, old: dict) -> dict:
    """The MultiPointSeries the base's MultiPoint ``old`` stands for, with the planned axis and the identity."""
    order = sc.kept()
    assert len(order) == len(old["coverages"]), f"{len(old['coverages'])} base coverages, {len(order)} planned"
    identity, planned = [], {}
    for run, member, offset in sc.old_order():
        planned.setdefault(sc.key(run, member), []).append(sc.valid(run, offset))
    for (run, member, offset), cov in zip(order, old["coverages"]):
        meta, valid = cov["mars:metadata"], sc.valid(run, offset)
        assert meta["number"] == member
        if sc.role == "date":  # t holds the run; the step is in the metadata
            assert meta["Forecast date"] == pd.Timestamp(run).isoformat() + "Z"
            assert meta["step"] == offset // pd.Timedelta(hours=1)
            assert cov["domain"]["axes"]["t"]["values"] == [meta["Forecast date"]]
        elif sc.role == "hdate":  # t holds the valid time
            assert cov["domain"]["axes"]["t"]["values"] == [valid]
        else:  # the step path prints "2020-01-01 01:00:00Z"
            assert cov["domain"]["axes"]["t"]["values"] == [valid.replace("T", " ")]
        cov["domain"]["axes"]["t"]["values"] = [valid]
        identity.append(sc.key(run, member))
    expected = reference()(old, planned, identity, param_order=sc.param_names())
    for cov in expected["coverages"]:
        cov["mars:metadata"].pop("step", None)  # the step runs along t
    return expected


# --- tests ------------------------------------------------------------------------------------------------------


@needs_baseline
@needs_reference
@pytest.mark.parametrize("name", [s.name for s in SCENARIOS])
@pytest.mark.parametrize("layout", LAYOUTS, ids=lambda x: f"k{x}")
def test_values_equal_the_rearranged_base_output(name, layout):
    """Same bytes as ``mps_from_multipoint`` of the base output, whatever unit layout fetched the fields."""
    sc = BY_NAME[name]
    old = json.loads(baseline(name)[str(layout)]["out"])
    assert old["domainType"] == "MultiPoint"
    out, pm, fake = run_new(sc, limits_for(layout, group_values(name)))
    doc = json.loads(out)
    assert doc["domainType"] == "MultiPointSeries"
    expected = expected_from_base(sc, old)
    assert doc == expected
    assert out == json.dumps(expected).encode()
    assert pm.timings["n_groups"] == sc.n_groups()
    assert pm.timings["n_coverages"] == sc.n_coverages() == len(doc["coverages"])


#: (scenario, layout) -> fields the new order buffers more than the base did.  The plan order changed
#: (run, member, step) instead of (run, step, member) for class=ce and (date, number, time) instead of (time,
#: number, date) for the climate-dt polygon path, so a unit of two groups is a different pair of groups
#: (one member's two steps, or two steps of a date, instead of two members of a step) and the tree hands its
#: fields over in an order that completes the first group one field later.  Larger units buffer fewer fields
#: (efas ensemble: 12 -> 4 for one unit of all 18 groups).
BUFFERS_MORE = {("efas_ensemble_reforecast", "2"): 1, ("cdt_polygon_times", "2"): 1}


@needs_baseline
@pytest.mark.parametrize("name", [s.name for s in SCENARIOS])
@pytest.mark.parametrize("layout", LAYOUTS, ids=lambda x: f"k{x}")
def test_buffered_fields_do_not_exceed_the_base(name, layout):
    """The producer holds no more fields than the base did for the same request and unit layout.

    Equal for the ``date`` role (same order as the base).  The ``hdate`` and ``step`` roles changed their
    group order, which moves the unit boundaries: not more than the base except for the pairs in
    ``BUFFERS_MORE``, and then by one field.  What bounds the buffer is the unit, not the number of steps
    of a coverage: never more than the fields of the unit's groups.
    """
    sc = BY_NAME[name]
    base = baseline(name)[str(layout)]["timings"]["buffered_fields_max"]
    _, pm, _ = run_new(sc, limits_for(layout, group_values(name)))
    t = pm.timings
    new = t["buffered_fields_max"]
    assert new <= base + BUFFERS_MORE.get((name, str(layout)), 0), f"{new} buffered fields, the base held {base}"
    if sc.role == "date":
        assert new == base
    assert new <= t["groups_per_unit_max"] * sc.params * (2 if name.endswith("levels") else 1)


class Recorder:
    """An encoder that records the groups of the coordinate blocks and passes everything on."""

    def __init__(self, inner, sink):
        self.inner, self.sink = inner, sink
        self.content_type, self.file_extension = inner.content_type, inner.file_extension
        self.max_fragment_bytes = inner.max_fragment_bytes
        self.ended_with = None

    def begin(self, header):
        self.sink["header"] = header
        return self.inner.begin(header)

    def encode_iter(self, block):
        if hasattr(block, "lat"):
            self.sink.setdefault("groups", []).append(block.group)
        return self.inner.encode_iter(block)

    def end(self):  # pragma: no cover - the stream must use end_iter
        self.ended_with = "end"
        return self.inner.end()

    def end_iter(self):
        self.ended_with = "end_iter"
        return self.inner.end_iter()

    def close(self):
        self.inner.close()

    @property
    def n_coverages(self):
        return self.inner.n_coverages


def record(sc: Scenario, layout="all", monkeypatch=None):
    import polytope_mars.api as api

    group_values(sc.name)  # cached before the encoder is replaced: its run must not be recorded
    sink: dict = {}
    original = api.get_encoder
    holder = {}

    def spy(fmt, config=None):
        holder["encoder"] = Recorder(original(fmt, config), sink)
        return holder["encoder"]

    monkeypatch.setattr(api, "get_encoder", spy)
    out, pm, _ = run_new(sc, limits_for(layout, group_values(sc.name)))
    return sink, holder["encoder"], out, pm


@pytest.mark.parametrize("name", [s.name for s in SCENARIOS])
@pytest.mark.parametrize("layout", [1, 6, "all"], ids=lambda x: f"k{x}")
def test_the_blocks_carry_the_coverage_identity(name, layout, monkeypatch):
    """One group per (run, step, member); coverage_key, t and step_index as the IR says; plan order."""
    sc = BY_NAME[name]
    sink, encoder, out, pm = record(sc, layout, monkeypatch)
    assert sink["header"].domain_type == "MultiPointSeries"
    groups = sink["groups"]
    assert len(groups) == sc.n_groups()

    # plan order: (run, member, offset), each coverage's groups consecutive
    want = sorted(sc.kept(), key=lambda g: (pd.Timestamp(g[0]), g[1], g[2]))
    assert [g.coverage_key for g in groups] == [sc.key(r, m) for r, m, _ in want]
    seen, last_step = [], {}
    for g in groups:
        if not seen or seen[-1] != g.coverage_key:
            assert g.coverage_key not in seen, "the groups of a coverage are consecutive"
            seen.append(g.coverage_key)
        assert g.step_index > last_step.get(g.coverage_key, -1), "step_index strictly increases"
        last_step[g.coverage_key] = g.step_index

    first = {}
    for g in groups:
        assert g.t is first.setdefault(g.coverage_key, g.t), "the groups of a coverage share one t tuple"
    for g, (run, member, offset) in zip(groups, want):
        planned = tuple(sc.valid(run, o) for o in sc.offsets)
        assert g.coverage_key == (pd.Timestamp(run).isoformat(), member)
        assert g.t == planned, "t is the coverage's complete list of valid times, missing steps included"
        assert g.t[g.step_index] == sc.valid(run, offset)
        assert "step" not in g.mars_metadata
    assert encoder.ended_with == "end_iter"
    assert pm.timings["n_coverages"] == sc.n_coverages()


def test_efcl_runs_with_the_same_steps_do_not_merge(monkeypatch):
    """Hindcast runs share step indices and have no ``Forecast date``: only the plan tells them apart."""
    sc = BY_NAME["efcl_hdates_times"]
    sink, _, out, _ = record(sc, "all", monkeypatch)
    doc = json.loads(out)
    keys = list(dict.fromkeys(g.coverage_key for g in sink["groups"]))
    assert len(keys) == 5 and len(doc["coverages"]) == 5  # six runs, one has no data
    assert all("Forecast date" not in c["mars:metadata"] for c in doc["coverages"])
    assert len({tuple(c["mars:metadata"].items()) for c in doc["coverages"]}) == 1  # metadata cannot tell them apart
    times = [c["domain"]["axes"]["t"]["values"] for c in doc["coverages"]]
    assert len({tuple(t) for t in times}) == 5 and all(len(t) == 2 for t in times)
    by_key = {}
    for g in sink["groups"]:
        by_key.setdefault(g.coverage_key, []).append(g.step_index)
    assert by_key[("2025-01-03T00:00:00", 0)] == [1]  # first step missing: index 1 of 2
    assert sorted(by_key.values()) == [[0, 1], [0, 1], [0, 1], [0, 1], [1]]  # repeated step indices, separate runs


def test_missing_steps_keep_their_row_as_nulls():
    """Steps 0 and 12 have no group at all, yet they are on ``t`` and null in every range."""
    sc = BY_NAME["o1280_polygon_missing_first_and_middle"]
    doc = json.loads(run_new(sc)[0])
    assert len(doc["coverages"]) == 3
    for cov in doc["coverages"]:
        t = cov["domain"]["axes"]["t"]["values"]
        assert [v[11:13] for v in t] == ["00", "06", "12", "18"]
        n = len(cov["domain"]["axes"]["composite"]["values"])
        number = cov["mars:metadata"]["number"]
        assert set(cov["ranges"]) == {"2t", "tp"}
        for name, rng in cov["ranges"].items():
            assert rng["shape"] == [4, n] and rng["axisNames"] == ["t", "composite"]
            rows = [rng["values"][i * n : (i + 1) * n] for i in range(4)]  # noqa: E203
            assert all(v is None for v in rows[0]) and all(v is None for v in rows[2])  # first and middle step
            assert all(v is not None for v in rows[3])
            # tp of member 2 has no field at step 6 either
            assert all(v is None for v in rows[1]) == (name == "tp" and number == 2)
            assert (rows[1][0] is not None) == (not (name == "tp" and number == 2))


def test_a_param_missing_in_one_step_is_null_in_that_row_only():
    sc = BY_NAME["o1280_levels"]
    doc = json.loads(run_new(sc)[0])
    first, second = doc["coverages"]
    n = len(first["domain"]["axes"]["composite"]["values"])
    names = list(first["ranges"])
    assert len(names) == 2
    for cov, nulls in ((first, ()), (second, (1,))):  # 157 at the second step of the second run
        for name, rng in cov["ranges"].items():
            for row in range(3):
                values = rng["values"][row * n : (row + 1) * n]  # noqa: E203
                missing = name == get_params("ecmwf")["157"]["shortname"] and row in nulls
                assert all(v is None for v in values) == missing, (name, row)
                assert all(v is not None for v in values) != missing


# --- bounded memory ---------------------------------------------------------------------------------------------


def test_the_closing_is_read_with_end_iter_and_spill_files_do_not_outlive_the_stream(monkeypatch, tmp_path):
    """``end_iter`` (not ``end``) closes the stream, and an abandoned stream leaves no spill directory."""
    sc = BY_NAME["o1280_ensemble"]
    sink, encoder, _, _ = record(sc, "all", monkeypatch)
    assert encoder.ended_with == "end_iter"

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    case = sc.case()
    update = {"limits": limits_for(1, 0), "encoders": {"covjson": {"spill_memory_limit": 0}}}  # always files
    pm, request = make_polytope_mars(case, build_fake(case), update)
    stream = pm.extract_stream(request)
    for _ in stream:
        if any(tmp_path.iterdir()):  # values of a group are spilled
            break
    else:  # pragma: no cover
        pytest.fail("no spill file was ever written")
    stream.close()
    assert list(tmp_path.iterdir()) == [], "the abandoned stream left its spill files"

    pm, request = make_polytope_mars(case, build_fake(case), update)
    b"".join(pm.extract_stream(request))
    assert list(tmp_path.iterdir()) == []

    # the default (in-memory spill of coverages that fit ``spill_memory_limit``) writes no file at all
    pm, request = make_polytope_mars(case, build_fake(case), {"limits": limits_for(1, 0)})
    for _ in pm.extract_stream(request):
        assert list(tmp_path.iterdir()) == []


#: A box of a few thousand points on O1280, one param, ``n`` consecutive steps.
RSS_REQUEST = {
    **O1280,
    "stream": "oper",
    "type": "fc",
    "levtype": "sfc",
    "date": "20240101",
    "param": "167",
    "feature": {"type": "boundingbox", "points": [[55.0, 0.0], [45.0, 10.0]]},
}
#: Peak RSS of a fresh process per run (see ``RSS_DIAGNOSIS``).
#:
#: What grows is not per-step state.  The producer holds one group at a time (the heap during extraction is
#: flat from the 20th to the 160th step) and the encoder spills each step's values to a file.  The growth is
#: the writer's *closing* of the coverage: its ranges are read back and serialised in fragments of
#: ``max_fragment_bytes`` (8 MiB when these figures were taken; 1 MiB is the default now), and one fragment
#: costs about 2.5x its size in transient copies
#: (orjson output, the ``[1:-1]`` slice, the ``replace`` of separators) plus the numpy chunk it is made of
#: (tracemalloc, 40 steps: 5.1 MiB output, 12.8 MiB transient inside ``float_list_bytes``, 2.5 MiB chunk).
#: It is reached once one range holds more than a fragment of text (about 322k values: 68 steps of the
#: 4.8k-point box, 17 steps of the 19k-point box) and stays constant after that.  The base never pays it, as
#: its coverages are one step long.  The tests set ``encoders.covjson.max_fragment_bytes`` and
#: ``spill_memory_limit`` (0: every step's values go to a file, as when these figures were taken) explicitly.
RSS_DIAGNOSIS = """
growth of peak RSS over the 1-step run, MiB (median of 3 fresh processes), steps 10 / 40 / 80 / 160
4.8k points  base                    1.9   4.1   3.1   4.9
4.8k points  series, fragment 8 MiB  1.9   4.4  12.0  17.2
4.8k points  series, fragment 1 MiB  1.3   3.5   5.0   5.9
4.8k points  series, fragment 256 KiB 0.1  0.2   0.5   1.2
19k points   base                    5.8   7.8  11.9  13.4
19k points   series, fragment 8 MiB  4.2  16.1  13.0  14.0
19k points   series, fragment 1 MiB  0.7   3.1   4.9   5.4
19k points   series, fragment 256 KiB 2.1  3.4   4.8   5.9
"""
#: With 256 KiB fragments the writer's working set is small, and the peak must not depend on the steps:
#: at most this much over the 1-step run at 10, 40 and 160 steps, and this much more at 160 steps than at 40
#: (a slope tolerance).  The step counts are measured interleaved (one fresh process of each per round, see
#: ``rss_rounds``) and each figure is the median over the rounds of the within-round difference, so slow drift of
#: the machine cancels.  Measured over 8 rounds (MiB, min/median/max of the per-round differences): growth over
#: the 1-step run -0.2/0.8/1.8 (10 steps), 0.0/0.7/1.6 (40), 1.9/2.1/2.6 (160); slope 160 vs 40 steps
#: 0.4/1.6/2.1.  The earlier all-1-step-runs-first version, whose differences mixed drift in, was seen at a
#: slope of 4.25 MiB once.  The tolerances (4 and 3 MiB) are unchanged.
SMALL_FRAGMENT = 256 * 1024
#: ``spill_memory_limit`` 0: every step's values go to a spill file, the layout these figures describe
FILE_SPILL_SMALL_FRAGMENT = {"max_fragment_bytes": SMALL_FRAGMENT, "spill_memory_limit": 0}
FILE_SPILL_PINNED_FRAGMENT = {"max_fragment_bytes": 8 * 1024 * 1024, "spill_memory_limit": 0}
RSS_TOLERANCE = 4 * 1024 * 1024
RSS_SLOPE_TOLERANCE = 3 * 1024 * 1024
#: With the default fragment the series layout may cost this many fragments more than the base from 1 to 160 steps
#: (measured 12 MiB = 1.5 fragments on the 4.8k box, none on the 19k box, where the base grows as much).
FRAGMENTS_OVER_BASE = 3
#: The fragment the figures above were measured with, pinned by the over-the-base test with file spills.
PINNED_FRAGMENT = 8 * 1024 * 1024
#: The default config: 1 MiB fragments, in-memory spill of small coverages.  The 160 steps of the box hold
#: 160 x 4.8k x 8 B = 6 MiB of values in memory (``spill_memory_limit`` applies to the whole coverage, so this
#: is bounded whatever the steps), and that spill costs about twice its size at the peak (the array and the
#: closing's reading of it).
#:
#: The statistic is the median over interleaved rounds (``rss_rounds``) of the within-round
#: ``(series160 - series1) - (base160 - base1)``.  Peaks over 8 rounds, MiB (min/median/max): base 1 step
#: 181.7/181.9/182.1, base 160 steps 186.1/187.4/187.7, series 1 step 181.6/182.3/182.7, default config 160
#: steps 199.4/199.7/200.2, 8 MiB fragments with file spill 160 steps 200.2/200.5/200.8.  The extra over the
#: base per round (min/median/max): defaults 11.4/12.2/13.9, 8 MiB fragments with file spill 12.6/13.1/14.2.
#: Older runs, which did not interleave, had a 1-step peak occasionally 6 MiB low (176 vs 182) and put the
#: defaults' extra at up to 18.7 MiB resampled.  The allowance of the defaults is 24 MiB (3 fragments + 21, i.e.
#: 3.5x the values held), as large as the 8 MiB-fragment one, which the data support equally; it is unchanged.
DEFAULT_FRAGMENT = 1 * 1024 * 1024
DEFAULT_SPILL_ALLOWANCE = 21 * 1024 * 1024


#: Interleaved rounds per measurement (one fresh process per spec and round); the statistics below are
#: medians over the rounds.
RSS_RUNS = 5


def rss_of(steps: int, covjson: dict | None = None, base: bool = False) -> tuple:
    """Peak RSS in bytes (``ru_maxrss``) and the run's figures of a fresh process extracting ``steps`` steps.

    ``covjson`` is the ``encoders.covjson`` section (``None``: the defaults); the baseline ignores it.
    """
    request = {**RSS_REQUEST, "step": "0" if steps == 1 else f"0/to/{steps - 1}"}
    # the fake serves steps 0..199, so that 160 consecutive steps exist
    case = {"grid": "octahedral_1280", "request": request, "fake": {"axes_update": {"step": list(range(200))}}}
    update = {"limits": {"memory_budget_bytes": None, **SIZING}}
    if covjson and not base:
        update["encoders"] = {"covjson": covjson}
    spec = {"case": case, "variants": {"run": update}, "keep": False}
    result = run_child(spec, base=base)
    scale = 1 if sys.platform == "darwin" else 1024  # ru_maxrss is bytes on macOS, KiB on Linux
    return result["rss"] * scale, result["variants"]["run"]


def rss_rounds(specs: dict, rounds: int = RSS_RUNS) -> tuple:
    """Peaks of ``rounds`` interleaved rounds: per round, one fresh process of each spec, in the order given.

    ``specs`` maps a label to ``(steps, covjson, base)``.  Interleaving makes slow drift of the machine (the
    1-step peak alone was seen at 176 and 182 MiB, and varies between minutes) hit every spec of a round alike,
    so a *difference* taken within a round is free of it; the statistic is then the median of the rounds'
    differences.  Returns ``(peaks, info)``: a list of ``{label: peak bytes}`` per round and the run figures
    (``timings``, ``bytes``) of the last round per label.
    """
    peaks, info = [], {}
    for _ in range(rounds):
        peaks.append({})
        for label, (steps, covjson, base) in specs.items():
            peaks[-1][label], info[label] = rss_of(steps, covjson, base=base)
    return peaks, info


def median_of_rounds(peaks: list, difference) -> float:
    """The median over rounds of ``difference(round)``, a function of one round's ``{label: peak}``."""
    return statistics.median(difference(r) for r in peaks)


def test_peak_rss_does_not_grow_with_the_number_of_steps():
    """One fresh process per run, output discarded: with small fragments 10, 40 and 160 steps cost the 1-step run.

    The step counts are measured interleaved (1, 10, 40, 160, 1, 10, ...), and each growth is the median over
    the rounds of the within-round difference.
    """
    step_counts = (1, 10, 40, 160)
    peaks, info = rss_rounds({n: (n, FILE_SPILL_SMALL_FRAGMENT, False) for n in step_counts})
    for steps in step_counts:
        assert info[steps]["timings"]["n_coverages"] == 1 and info[steps]["timings"]["n_groups"] == steps
        assert info[steps]["bytes"] > steps * 1000
    for steps in (10, 40, 160):
        grown = median_of_rounds(peaks, lambda r: r[steps] - r[1])
        assert grown <= RSS_TOLERANCE, f"{steps} steps: peak RSS grew {grown / 2**20:.1f} MiB over 1 step"
    slope = median_of_rounds(peaks, lambda r: r[160] - r[40])
    assert slope <= RSS_SLOPE_TOLERANCE, f"160 steps peak {slope / 2**20:.1f} MiB above 40 steps"


@needs_baseline
@pytest.mark.parametrize(
    "covjson, fragment, allowance",
    [
        # the figures of ``RSS_DIAGNOSIS``: 8 MiB fragments, values spilled to files
        (FILE_SPILL_PINNED_FRAGMENT, PINNED_FRAGMENT, FRAGMENTS_OVER_BASE * PINNED_FRAGMENT),
        # the defaults of ``encoders.covjson``: 1 MiB fragments, small coverages spilled in memory
        (None, DEFAULT_FRAGMENT, FRAGMENTS_OVER_BASE * DEFAULT_FRAGMENT + DEFAULT_SPILL_ALLOWANCE),
    ],
    ids=["file_spill_8MiB", "defaults"],
)
def test_the_writer_overhead_over_the_base_is_bounded_by_the_fragment_size(covjson, fragment, allowance):
    """The series pays a constant working set over the base, not a per-step one.

    From 1 to 160 steps it grows at most ``FRAGMENTS_OVER_BASE`` fragments (plus, for the in-memory spill, an
    allowance for the values of the coverage) more than the base does; peaks are medians of fresh processes.
    """
    specs = {"base1": (1, None, True), "base160": (160, None, True), "series1": (1, None, False)}
    specs["series160"] = (160, covjson, False)
    peaks, info = rss_rounds(specs)
    assert info["series160"]["timings"]["n_groups"] == 160 and info["base160"]["timings"]["n_groups"] == 160

    def grown(r, name):
        return r[name + "160"] - r[name + "1"]

    extra = median_of_rounds(peaks, lambda r: grown(r, "series") - grown(r, "base"))
    series = median_of_rounds(peaks, lambda r: grown(r, "series"))
    base = median_of_rounds(peaks, lambda r: grown(r, "base"))
    assert extra <= allowance, f"series grew {series / 2**20:.1f} MiB, base {base / 2**20:.1f} MiB, fragment {fragment}"


# --- the time axis is shared, not copied per group --------------------------------------------------------------


def synthetic_plan(n_steps: int, n_members: int = 2):
    """A plan over a hand-made tree structure: one run, ``n_members`` members, ``n_steps`` steps."""
    from polytope_mars.coverage_plan import Branch, TreeInfo, make_plan

    date, steps, members = pd.Timestamp("2024-01-01"), tuple(range(n_steps)), tuple(range(1, n_members + 1))
    path = (("date", (date,)), ("number", members), ("step", steps))
    info = TreeInfo(
        branches=[Branch(path, None)],
        nodes=list(path),
        values={"date": [date], "number": list(members), "step": list(steps)},
        node_count={"date": 1, "number": 1, "step": 1},
        axis_order=["date", "number", "step"],
    )
    return make_plan(info, "boundingbox", "MultiPointSeries", "date", {})


def time_axis_bytes(groups) -> int:
    """Bytes of the distinct time-axis tuples the groups reference (each object counted once)."""
    unique = {id(g.t): g.t for g in groups}
    return sum(sys.getsizeof(t) for t in unique.values())


@pytest.mark.parametrize("n_steps", [1000, 3000])
def test_the_groups_of_a_coverage_share_one_time_axis_tuple(n_steps):
    groups = synthetic_plan(n_steps).groups()
    assert len(groups) == 2 * n_steps
    by_key = {}
    for g in groups:
        assert g.t is by_key.setdefault(g.coverage_key, g.t)
        assert isinstance(g.t, tuple) and len(g.t) == n_steps
    assert len(by_key) == 2
    assert [g.step_index for g in groups[:n_steps]] == list(range(n_steps))


def test_the_time_axes_grow_linearly_with_the_steps():
    """One tuple per coverage: bytes of 3000 steps are 3x those of 1000, not 9x (a tuple per group is quadratic)."""
    small, large = (time_axis_bytes(synthetic_plan(n).groups()) for n in (1000, 3000))
    assert large <= 3.1 * small
    # two coverages of n pointers each (+ the tuple headers)
    assert large <= 2 * (8 * 3000 + 100)


# --- tensogram keeps the per-step MultiPoint layout -------------------------------------------------------------


def tensogram_available() -> bool:
    return importlib.util.find_spec("tensogram") is not None


def tensogram_path() -> list:
    spec = importlib.util.find_spec("tensogram")
    return [str(Path(spec.origin).parents[1])] if spec is not None and spec.origin else []


def decoded_messages(data: bytes) -> list:
    """``[(message metadata, per-tensor metadata, tensor bytes), ...]`` of a tensogram stream."""
    import tensogram

    out = []
    for meta, objects in tensogram.iter_messages(data):
        arrays = [o[1] if isinstance(o, tuple) else o for o in objects]
        out.append((meta.extra, [dict(b) for b in meta.base], [a.tobytes() for a in arrays]))
    return out


@needs_baseline
@pytest.mark.skipif(not tensogram_available(), reason="the tensogram package is not installed")
@pytest.mark.parametrize("name", ["o1280_ensemble", "efas_ensemble_reforecast", "cdt_polygon_times"])
def test_tensogram_output_is_what_the_base_wrote(name):
    """``format: tensogram`` is not a MultiPointSeries output: byte for byte what the baseline copy wrote.

    One coverage per (run, step, member) with the step in its metadata, in the plan order of the base, so
    that each field carries its own time.
    """
    sc = BY_NAME[name]
    case = sc.case()
    case["request"]["format"] = "tensogram"
    fake = build_fake(case)
    pm, request = make_polytope_mars(case, fake)
    new = b"".join(pm.extract_stream(request))
    env = baseline_env()
    env["PYTHONPATH"] = os.pathsep.join([env["PYTHONPATH"], *tensogram_path()])
    spec = {"case": case, "variants": {"run": {}}, "hex": True}
    done = subprocess.run(
        [sys.executable, "-c", CHILD],
        input=json.dumps(spec),
        capture_output=True,
        text=True,
        env=env,
        cwd=tempfile.gettempdir(),
        timeout=900,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    result = json.loads(done.stdout[done.stdout.index("RESULT") + len("RESULT") :])  # noqa: E203
    assert all(Path(f).is_relative_to(BASELINE) for f in result["files"])
    # every message carries a creation time and a uuid of its own, so compare what the messages say and hold
    assert decoded_messages(new) == decoded_messages(bytes.fromhex(result["variants"]["run"]["out"]))
    assert len(decoded_messages(new)) > 2
    assert pm.timings["n_coverages"] == sc.n_groups()
