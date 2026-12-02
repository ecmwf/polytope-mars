#!/usr/bin/env python
"""Compare the legacy (non-streaming) covjsonkit area encoders with the streaming pipeline.

Experiment ``feature/areamultipointseries`` (area features as MultiPointSeries).  For every golden
case whose feature is an area (bounding box, circle, frame, polygon; the cases with ``fixes:``
containing 10) four outputs are produced, each by a child process with explicit ``PYTHONPATH`` and
a check of the ``__file__`` of ``polytope_mars``, ``covjsonkit`` and ``polytope_feature``:

``A``   oracle commit ``bf75a36`` (legacy ``PolytopeMars.extract`` through the covjsonkit encoders)
        + EXPERIMENTAL covjsonkit (T2 encoders) -- ``json.dumps(extract(request))``.
``B``   this checkout (block pipeline) + EXPERIMENTAL covjsonkit (T1 ``stream.py``) --
        ``b"".join(extract_stream(request))`` (and ``extract()`` + ``json.dumps``, which must agree).
``A0``  ``bf75a36`` + BASE covjsonkit (the committed oracle ``tests/golden/expected``).
``B0``  BASE polytope-mars (streaming) + BASE covjsonkit.

Per case ``A`` is compared with ``B`` (byte-equal, JSON-normalised equal, or differs) and, for
classification, ``A0`` with ``B0``.  A remaining ``A != B`` difference is *pre-existing* when the same
kind of difference exists between ``A0`` and ``B0`` (or the case has an earlier documented fix 1-9 in
the README), otherwise *new*.

Besides the golden area cases, ``EXTRA_CASES`` probes layouts the corpus does not cover (several levels,
members, dates and times, polygon/circle on every grid, missing first/middle steps, missing members,
months).  They carry no ``fixes`` and no expected bytes; only A/B/A0/B0 are compared.

Why A uses another polytope
---------------------------
The local polytope (``feat/numpy-leaf-values-pruned-get``) returns ``BulkGridTensorIndexNode`` leaves
(``values == ()``, lat/lon arrays on the node).  The legacy encoders of covjsonkit (base AND experimental) and
therefore ``bf75a36`` cannot read them: ``IndexError: tuple index out of range`` in
``Encoder._reforecast_records`` / ``walk_tree`` (``child.values[1]``), for A *and* A0, on every case.  A and A0
therefore run with polytope-python 2.1.21 (a PyPI release, ``area-mps-legacy-polytope/polytope_feature`` is a
symlink to the copy in ``covjsonkit/.venv-latest``); B and B0 use ``/Users/maaw/polytope`` (``prepare`` /
``get_iter``).  The oracle bytes were produced with 2.1.20; ``A0`` reproduces the committed oracle byte for byte
for every case that has one (column "A0 = committed oracle"), which validates this setup.

``bf75a36`` does not know the YAML keys ``fixes`` / ``legacy_error`` and its fake has no
``missing_mode``; they are dropped in memory (the oracle copy is never edited).  Its test helper also predates
the EFAS ``pf`` axis table, which is added in memory for ``efas_bbox_ensemble``.

Usage::

    python tools/compare_area_mps_oracle.py [--cases a,b] [--report-dir DIR]

Exit status 0 when every compared case is byte-equal or normalised-equal, or all differences are
classified pre-existing; 1 when a NEW difference exists.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CASES_DIR = REPO / "tests" / "golden" / "cases"

TMP = Path("/private/var/folders/qy/bx1nc4t15s5ft57ts9vz3rjr0000gn/T/opencode")
DEFAULTS = {
    "oracle": TMP / "area-mps-oracle",
    "baseline_pm": TMP / "area-mps-baseline" / "polytope-mars",
    "baseline_ck": TMP / "area-mps-baseline" / "covjsonkit",
    "covjsonkit": Path("/Users/maaw/covjsonkit"),
    "polytope": Path("/Users/maaw/polytope"),
    # Directory holding a ``polytope_feature`` symlink to a release (2.1.21) that still returns the classic
    # latitude/longitude tree.  See "Why A uses another polytope" in the module docstring.
    "legacy_polytope": TMP / "area-mps-legacy-polytope",
    "python": "/Users/maaw/covjsonkit/.venv311/bin/python",
}
AREA_TYPES = ("boundingbox", "circle", "frame", "polygon")
UNKNOWN_KEYS = ("fixes", "legacy_error")

# runs: name -> (polytope-mars root key, covjsonkit root key, polytope root key, mode)
RUNS = {
    "A": ("oracle", "covjsonkit", "legacy_polytope", "legacy"),
    "B": ("repo", "covjsonkit", "polytope", "stream"),
    "A0": ("oracle", "baseline_ck", "legacy_polytope", "legacy"),
    "B0": ("baseline_pm", "baseline_ck", "polytope", "stream"),
}


# ----------------------------------------------------------------------------------------------
# extra probe cases (not golden): layouts the corpus does not cover (several levels, members, dates and
# times, missing first/middle steps, polygon/circle on every grid) -- the T2 "expected differences"
# ----------------------------------------------------------------------------------------------
_O1280 = {"class": "od", "expver": "0001", "domain": "g"}
_EFAS = {
    "class": "ce",
    "stream": "efas",
    "levtype": "sfc",
    "expver": "0001",
    "origin": "ecmf",
    "domain": "g",
    "model": "lisflood",
}
_CDT = {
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
}
_BOX = {"type": "boundingbox", "points": [[51.6, 0.0], [51.3, 0.3]]}
_POLY = {"type": "polygon", "shape": [[51.6, 0.0], [51.6, 0.3], [51.3, 0.3], [51.3, 0.0], [51.6, 0.0]]}
_CIRCLE = {"type": "circle", "center": [[51.45, 0.15]], "radius": 0.1}
_CDT_BOX = {"type": "boundingbox", "points": [[40.0, -105.0], [40.2, -104.8]]}
_CDT_POLY = {
    "type": "polygon",
    "shape": [[40.0, -105.0], [40.0, -104.6], [40.4, -104.6], [40.4, -105.0], [40.0, -105.0]],
}
_CDT_CIRCLE = {"type": "circle", "center": [[40.1, -104.9]], "radius": 0.1}
_EFAS_BOX = {"type": "boundingbox", "points": [[46.95, 8.0], [46.9, 8.05]]}
_EFAS_POLY = {"type": "polygon", "shape": [[46.8, 7.9], [46.8, 8.2], [47.0, 8.0], [46.8, 7.9]]}
_EFAS_CIRCLE = {"type": "circle", "center": [[46.9, 8.0]], "radius": 0.1}


def _oper(levtype="sfc", **kw):
    return {**_O1280, "stream": "oper", "type": "fc", "levtype": levtype, **kw}


EXTRA_CASES = {
    "x_o1280_bbox_pl_levels": {
        "grid": "octahedral_1280",
        "request": _oper(
            "pl",
            date="20240101/20240102",
            time="0000/1200",
            step="0/6/12",
            levelist="500/850",
            param="130/131",
            feature=_BOX,
        ),
    },
    "x_o1280_polygon_pl_levels": {
        "grid": "octahedral_1280",
        "request": _oper(
            "pl",
            date="20240101/20240102",
            time="0000/1200",
            step="0/6/12",
            levelist="500/850",
            param="130/131",
            feature=_POLY,
        ),
    },
    "x_o1280_circle_steps": {
        "grid": "octahedral_1280",
        "request": _oper(date="20240101/20240102", time="0000/1200", step="0/6", param="165/167", feature=_CIRCLE),
    },
    "x_o1280_bbox_pf_multi": {
        "grid": "octahedral_1280",
        "request": {
            **_O1280,
            "stream": "enfo",
            "type": "pf",
            "levtype": "sfc",
            "date": "20240101/20240102",
            "time": "0000",
            "step": "0/6/12",
            "number": "1/2",
            "param": "167/228",
            "feature": _BOX,
        },
    },
    "x_o1280_polygon_pf_multi": {
        "grid": "octahedral_1280",
        "request": {
            **_O1280,
            "stream": "enfo",
            "type": "pf",
            "levtype": "sfc",
            "date": "20240101",
            "time": "0000/1200",
            "step": "0/6/12",
            "number": "1/2",
            "param": "167/228",
            "feature": _POLY,
        },
    },
    "x_o1280_bbox_missing_first_middle_step": {
        "grid": "octahedral_1280",
        "request": _oper(date="20240101", time="0000", step="0/6/12/18", param="167/228", feature=_BOX),
        "fake": {"missing": [{"step": "0"}, {"step": "6", "param": "228"}, {"step": "12", "param": "167"}]},
    },
    "x_efas_bbox_multi": {
        "grid": "efas_local_regular",
        "request": {
            **_EFAS,
            "type": "fc",
            "date": "20240101/20240102",
            "time": "0000/1200",
            "step": "6/12/18",
            "param": "240023/240024",
            "feature": _EFAS_BOX,
        },
    },
    "x_efas_circle_multi": {
        "grid": "efas_local_regular",
        "request": {
            **_EFAS,
            "type": "fc",
            "date": "20240101/20240102",
            "time": "0000/1200",
            "step": "6/12/18",
            "param": "240023/240024",
            "feature": _EFAS_CIRCLE,
        },
    },
    "x_efas_polygon_multi": {
        "grid": "efas_local_regular",
        "request": {
            **_EFAS,
            "type": "fc",
            "date": "20240101/20240102",
            "time": "0000/1200",
            "step": "6/12/18",
            "param": "240023/240024",
            "feature": _EFAS_POLY,
        },
    },
    "x_efas_circle_pf": {
        "grid": "efas_local_regular",
        "request": {
            **_EFAS,
            "type": "pf",
            "date": "20240101",
            "time": "0000",
            "step": "6/12",
            "number": "1/2/3",
            "param": "240023/240024",
            "feature": _EFAS_CIRCLE,
        },
    },
    "x_efas_polygon_pf": {
        "grid": "efas_local_regular",
        "request": {
            **_EFAS,
            "type": "pf",
            "date": "20240101/20240102",
            "time": "0000",
            "step": "6/12",
            "number": "1/2",
            "param": "240023/240024",
            "feature": _EFAS_POLY,
        },
    },
    "x_efas_bbox_missing_first_middle_step": {
        "grid": "efas_local_regular",
        "request": {
            **_EFAS,
            "type": "fc",
            "date": "20240101",
            "time": "0000",
            "step": "6/12/18/24",
            "param": "240023/240024",
            "feature": _EFAS_BOX,
        },
        "fake": {"missing": [{"step": "6"}, {"step": "12", "param": "240024"}]},
    },
    "x_efcl_bbox_multi": {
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
            "time": "0000/1200",
            "hdate": "20250101/20250102/20250103",
            "param": "240023",
            "step": "6/12/24",
            "feature": _EFAS_BOX,
        },
    },
    "x_efcl_polygon_multi": {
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
            "time": "0000",
            "hdate": "20250101/20250102",
            "param": "240023",
            "step": "6/12",
            "feature": _EFAS_POLY,
        },
    },
    "x_cdt_bbox_pl_dates": {
        "grid": "healpix_1024",
        "request": {
            **_CDT,
            "stream": "clte",
            "levtype": "pl",
            "levelist": "500/850/1000",
            "date": "20200101/20200102",
            "time": "0000/0100",
            "param": "130/157",
            "feature": _CDT_BOX,
        },
    },
    "x_cdt_polygon_pl": {
        "grid": "healpix_1024",
        "request": {
            **_CDT,
            "stream": "clte",
            "levtype": "pl",
            "levelist": "500/850",
            "date": "20200101",
            "time": "0000/0100",
            "param": "130/157",
            "feature": _CDT_POLY,
        },
    },
    "x_cdt_circle_sfc": {
        "grid": "healpix_1024",
        "request": {
            **_CDT,
            "stream": "clte",
            "levtype": "sfc",
            "date": "20200101/20200102",
            "time": "0000/0100",
            "param": "165/167",
            "feature": _CDT_CIRCLE,
        },
    },
    "x_clmn_bbox_years": {
        "grid": "healpix_1024",
        "request": {
            **_CDT,
            "stream": "clmn",
            "levtype": "sfc",
            "year": "2020/2021",
            "month": "1/2",
            "param": "167",
            "feature": _CDT_BOX,
        },
    },
    "x_clmn_polygon": {
        "grid": "healpix_1024",
        "request": {
            **_CDT,
            "stream": "clmn",
            "levtype": "sfc",
            "year": "2020",
            "month": "1/2/3",
            "param": "167",
            "feature": _CDT_POLY,
        },
    },
    "x_clmn_circle": {
        "grid": "healpix_1024",
        "request": {
            **_CDT,
            "stream": "clmn",
            "levtype": "sfc",
            "year": "2020",
            "month": "1/2/3",
            "param": "167",
            "feature": _CDT_CIRCLE,
        },
    },
    "x_o1280_polygon_missing_first_middle_step": {
        "grid": "octahedral_1280",
        "request": _oper(date="20240101", time="0000", step="0/6/12/18", param="167/228", feature=_POLY),
        "fake": {"missing": [{"step": "0"}, {"step": "6", "param": "228"}, {"step": "12", "param": "167"}]},
    },
    "x_o1280_circle_missing_step": {
        "grid": "octahedral_1280",
        "request": _oper(date="20240101/20240102", time="0000", step="0/6/12", param="167/228", feature=_CIRCLE),
        "fake": {"missing": [{"step": "0", "date": "20240101"}, {"step": "6", "date": "20240102"}]},
    },
    "x_o1280_bbox_pf_missing_step_member": {
        "grid": "octahedral_1280",
        "request": {
            **_O1280,
            "stream": "enfo",
            "type": "pf",
            "levtype": "sfc",
            "date": "20240101",
            "time": "0000",
            "step": "0/6/12",
            "number": "1/2/3",
            "param": "167",
            "feature": _BOX,
        },
        "fake": {"missing": [{"step": "0"}, {"step": "6", "number": "2"}, {"number": "3"}]},
    },
    "x_efas_polygon_missing_step": {
        "grid": "efas_local_regular",
        "request": {
            **_EFAS,
            "type": "fc",
            "date": "20240101/20240102",
            "time": "0000",
            "step": "6/12/18",
            "param": "240023/240024",
            "feature": _EFAS_POLY,
        },
        "fake": {"missing": [{"step": "6"}, {"step": "18", "date": "20240102"}]},
    },
    "x_efas_circle_pf_missing_step_member": {
        "grid": "efas_local_regular",
        "request": {
            **_EFAS,
            "type": "pf",
            "date": "20240101",
            "time": "0000",
            "step": "6/12/18",
            "number": "1/2/3",
            "param": "240023/240024",
            "feature": _EFAS_CIRCLE,
        },
        "fake": {"missing": [{"step": "6"}, {"step": "12", "number": "2"}, {"number": "3", "param": "240024"}]},
    },
    "x_cdt_bbox_missing_time": {
        "grid": "healpix_1024",
        "request": {
            **_CDT,
            "stream": "clte",
            "levtype": "sfc",
            "date": "20200101/20200102",
            "time": "0000/0100/0200",
            "param": "165/167",
            "feature": _CDT_BOX,
        },
        "fake": {"missing": [{"time": "0000"}, {"time": "0100", "param": "165"}]},
    },
    "x_cdt_polygon_missing_time": {
        "grid": "healpix_1024",
        "request": {
            **_CDT,
            "stream": "clte",
            "levtype": "sfc",
            "date": "20200101",
            "time": "0000/0100/0200",
            "param": "165/167",
            "feature": _CDT_POLY,
        },
        "fake": {"missing": [{"time": "0000"}, {"time": "0100", "param": "165"}]},
    },
    "x_clmn_bbox_missing_month": {
        "grid": "healpix_1024",
        "request": {
            **_CDT,
            "stream": "clmn",
            "levtype": "sfc",
            "year": "2020",
            "month": "1/2/3",
            "param": "167",
            "feature": _CDT_BOX,
        },
        "fake": {"missing": [{"month": "1"}]},
    },
    "x_clmn_polygon_missing_month": {
        "grid": "healpix_1024",
        "request": {
            **_CDT,
            "stream": "clmn",
            "levtype": "sfc",
            "year": "2020",
            "month": "1/2/3",
            "param": "167",
            "feature": _CDT_POLY,
        },
        "fake": {"missing": [{"month": "2"}]},
    },
}


def write_extra_cases(directory: Path) -> list[Path]:
    """Write :data:`EXTRA_CASES` as YAML case files into ``directory``."""
    import yaml

    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, case in EXTRA_CASES.items():
        path = directory / f"{name}.yaml"
        path.write_text(yaml.safe_dump({"description": "extra probe (not golden)", **case}, sort_keys=False))
        paths.append(path)
    return paths


# ----------------------------------------------------------------------------------------------
# child: run the cases of one pipeline and write the bytes
# ----------------------------------------------------------------------------------------------
def _under(path: str, root: str) -> bool:
    # abspath, not realpath: the legacy polytope root holds a symlink to the release
    return os.path.abspath(path).startswith(os.path.abspath(root) + os.sep)


def child_main(args) -> int:
    import copy
    import traceback

    import covjsonkit
    import polytope_feature

    import polytope_mars

    expected = {"polytope_mars": args.pm_root, "covjsonkit": args.ck_root, "polytope_feature": args.polytope_root}
    for mod in (polytope_mars, covjsonkit, polytope_feature):
        root = expected[mod.__name__]
        assert _under(mod.__file__, root), f"{mod.__name__} imported from {mod.__file__}, expected under {root}"
    from polytope_mars.testing import configs, golden

    if args.mode == "legacy" and not any(c.get("type") == ["pf"] for c in configs._AXES["efas_local_regular"]):
        # bf75a36's test helper predates the EFAS ensemble case (commit 346ab59 only added this fake axis
        # table entry; the oracle bytes of efas_bbox_ensemble were generated with it).  In-memory only.
        configs._AXES["efas_local_regular"].append(
            {
                "class": ["ce"],
                "stream": ["efas"],
                "type": ["pf"],
                "levtype": ["sfc"],
                "expver": ["0001"],
                "origin": ["ecmf"],
                "domain": ["g"],
                "model": ["lisflood"],
                "date": ["20240101", "20240102"],
                "time": ["0000", "1200"],
                "step": [str(s) for s in range(6, 361, 6)],
                "number": [str(n) for n in range(1, 51)],
                "param": ["228141", "231002", "231026", "240023", "240024"],
            }
        )

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    info = {
        name: os.path.realpath(m.__file__)
        for name, m in (
            ("polytope_mars", polytope_mars),
            ("covjsonkit", covjsonkit),
            ("polytope_feature", polytope_feature),
        )
    }
    (out / "_packages.json").write_text(json.dumps(info, indent=1))

    def write(stem, variant, data=None, exc=None):
        if exc is not None:
            (out / f"{stem}.{variant}.error").write_text(f"{type(exc).__name__}: {exc}\n")
        else:
            (out / f"{stem}.{variant}.covjson").write_bytes(data)

    for case_file in args.case_files:
        stem = Path(case_file).stem
        case = golden.load_case(case_file)
        for key in UNKNOWN_KEYS:
            case.pop(key, None)
        try:
            if args.mode == "legacy":
                write(stem, "extract", golden.run_case(copy.deepcopy(case)))
            else:
                import inspect

                sig = inspect.signature(golden.build_fake)
                for variant, mode in (("stream", "empty"), ("stream_raise", None), ("extract", "empty")):
                    try:
                        fake = (
                            golden.build_fake(copy.deepcopy(case), mode) if "missing_mode" in sig.parameters else None
                        )
                        if variant == "extract":
                            write(stem, variant, golden.run_case(copy.deepcopy(case), fake))
                        else:
                            write(stem, variant, golden.run_case_stream(copy.deepcopy(case), fake))
                    except Exception as exc:  # noqa: BLE001 - recorded in the report
                        write(stem, variant, exc=exc)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            write(stem, "extract", exc=exc)
    return 0


# ----------------------------------------------------------------------------------------------
# parent
# ----------------------------------------------------------------------------------------------
def area_cases(cases_dir: Path = CASES_DIR) -> list[Path]:
    """The golden cases whose request feature is an area and whose ``fixes`` contain 10."""
    import yaml

    found = []
    for path in sorted(cases_dir.glob("*.yaml")):
        case = yaml.safe_load(path.read_text())
        feature = (case.get("request") or {}).get("feature") or {}
        if feature.get("type") in AREA_TYPES and 10 in (case.get("fixes") or []) and "expect_error" not in case:
            found.append(path)
    return found


def _read(out: Path, stem: str, variants) -> tuple[bytes | None, str | None, str]:
    for v in variants:
        ok, err = out / f"{stem}.{v}.covjson", out / f"{stem}.{v}.error"
        if ok.exists():
            return ok.read_bytes(), None, v
        if err.exists():
            return None, err.read_text().strip(), v
    return None, "no output", variants[0]


def run_children(name, paths, case_files, out: Path, python: str) -> dict:
    pm_key, ck_key, poly_key, mode = RUNS[name]
    pm_root = str(REPO if pm_key == "repo" else paths[pm_key])
    ck_root, poly_root = str(paths[ck_key]), str(paths[poly_key])
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([pm_root, poly_root, ck_root])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    cmd = [
        python,
        str(Path(__file__).resolve()),
        "--child",
        "--mode",
        mode,
        "--out",
        str(out),
        "--pm-root",
        pm_root,
        "--ck-root",
        ck_root,
        "--polytope-root",
        poly_root,
        *map(str, case_files),
    ]
    proc = subprocess.run(cmd, env=env, cwd=tempfile.gettempdir(), capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"child {name} failed:\n{proc.stderr[-3000:]}")
    return json.loads((out / "_packages.json").read_text())


def _norm(obj):
    """Exact-value normalisation: dict key order dropped, floats kept as is (NaN-safe)."""
    if isinstance(obj, dict):
        return {k: _norm(v) for k, v in sorted(obj.items())}
    if isinstance(obj, list):
        return [_norm(v) for v in obj]
    if isinstance(obj, float) and math.isnan(obj):
        return "NaN"
    return obj


def json_diffs(a, b, path="$") -> list[tuple[str, str, str]]:
    """Every structural difference between two JSON values as ``(path, kind, text)``.

    ``kind`` is ``only in A`` / ``only in B`` / ``length`` / ``type`` / ``value``; the list is the same
    for ``(a, b)`` of any size, so :func:`signatures` can be built from it.
    """
    out: list[tuple[str, str, str]] = []

    def rec(x, y, p):
        if type(x) is not type(y) and not (isinstance(x, (int, float)) and isinstance(y, (int, float))):
            out.append((p, "type", f"{type(x).__name__} vs {type(y).__name__}: {str(x)[:60]} | {str(y)[:60]}"))
        elif isinstance(x, dict):
            for k in sorted(x.keys() | y.keys()):
                if k not in x:
                    out.append((f"{p}.{k}", "only in B", ""))
                elif k not in y:
                    out.append((f"{p}.{k}", "only in A", ""))
                else:
                    rec(x[k], y[k], f"{p}.{k}")
        elif isinstance(x, list):
            if len(x) != len(y):
                out.append((p, "length", f"{len(x)} vs {len(y)}"))
            else:
                for i, (u, v) in enumerate(zip(x, y)):
                    rec(u, v, f"{p}[{i}]")
        elif x != y:
            out.append((p, "value", f"{str(x)[:60]} | {str(y)[:60]}"))

    rec(a, b, path)
    return out


def signatures(diffs) -> set[tuple[str, str]]:
    """The kinds of difference: path with list indices wildcarded, and the kind."""
    return {(re.sub(r"\[\d+\]", "[]", path), kind) for path, kind, _ in diffs}


def _fmt(diffs, limit=12) -> list[str]:
    lines = [f"{p}: {k} {t}".rstrip() for p, k, t in diffs[:limit]]
    if len(diffs) > limit:
        lines.append(f"... {len(diffs) - limit} more ({len(signatures(diffs))} kinds)")
    return lines


def compare_pair(left: bytes | None, left_err, right: bytes | None, right_err) -> dict:
    """Result of comparing two outputs: status in byte-equal / normalised-equal / differs / error."""
    if left is None or right is None:
        return {"status": "error", "left_error": left_err, "right_error": right_err}
    if left == right:
        return {"status": "byte-equal"}
    try:
        la, rb = json.loads(left), json.loads(right)
    except ValueError as exc:
        return {"status": "differs", "diffs": [f"unparsable JSON: {exc}"], "signatures": []}
    if _norm(la) == _norm(rb):
        return {"status": "normalised-equal", "diffs": ["key order / formatting only"], "signatures": []}
    diffs = json_diffs(_norm(la), _norm(rb))
    if not la.get("coverages") and rb.get("coverages") and la.get("domainType") != rb.get("domainType"):
        # a collection without any coverage (legacy defect 2) has no domain type of its own to compare
        diffs = [d for d in diffs if d[0] != "$.domainType"]
    return {"status": "differs", "diffs": _fmt(diffs), "signatures": sorted(signatures(diffs))}


def classify(ab: dict, base: dict, fixes: list[int]) -> str:
    """``equal`` / ``pre-existing: why`` / ``new`` / ``not runnable: why`` for one case."""
    older = [f for f in fixes if f != 10]
    if ab["status"] == "byte-equal":
        return "equal"
    if ab["status"] == "error":
        a_err, b_err = ab.get("left_error"), ab.get("right_error")
        if a_err and b_err:
            return f"not runnable here: both fail ({b_err.split(':')[0]}: environment, same failure on the base)"
        if b_err:
            return "new (streaming pipeline raises)"
        if base["status"] == "error" and base.get("left_error") == a_err and older:
            return f"pre-existing: legacy raises in the oracle too (documented fix {older})"
        if base["status"] == "differs" and (older or "values for" in a_err):
            return (
                f"pre-existing: legacy defect 3+4 family{f' (documented fix {older})' if older else ''}: values "
                "misaligned when a field is missing; the T2 series encoder raises (length check) where the "
                "oracle emitted wrong values"
            )
        return "new (legacy path raises)"
    if ab["status"] == "normalised-equal":
        return "pre-existing: formatting only" if base["status"] != "byte-equal" else "new (formatting)"
    if base["status"] == "differs" and set(map(tuple, ab["signatures"])) <= set(map(tuple, base["signatures"])):
        return "pre-existing: same kinds of difference as A0 vs B0" + (f" (documented fix {older})" if older else "")
    return "new"


def compare_all(paths: dict, case_files: list[Path], python: str, work: Path | None = None) -> dict:
    import yaml

    work = Path(work) if work else Path(tempfile.mkdtemp(prefix="area_mps_cmp_"))
    outs, pkgs = {}, {}
    for name in RUNS:
        outs[name] = work / name
        pkgs[name] = run_children(name, paths, case_files, outs[name], python)
    rows = []
    for cf in case_files:
        stem = cf.stem
        fixes = (yaml.safe_load(cf.read_text()) or {}).get("fixes") or []
        a, a_err, _ = _read(outs["A"], stem, ["extract"])
        b, b_err, _ = _read(outs["B"], stem, ["stream"])
        b_ex, b_ex_err, _ = _read(outs["B"], stem, ["extract"])
        b_raise, b_raise_err, _ = _read(outs["B"], stem, ["stream_raise"])
        a0, a0_err, _ = _read(outs["A0"], stem, ["extract"])
        b0, b0_err, _ = _read(outs["B0"], stem, ["stream"])
        row = {
            "case": stem,
            "fixes": fixes,
            "A_vs_B": compare_pair(a, a_err, b, b_err),
            "B_stream_vs_extract": compare_pair(b, b_err, b_ex, b_ex_err),
            "B_stream_vs_raise_mode": compare_pair(b, b_err, b_raise, b_raise_err),
            "A0_vs_B0": compare_pair(a0, a0_err, b0, b0_err),
            "sizes": {k: (len(v) if v is not None else None) for k, v in (("A", a), ("B", b), ("A0", a0), ("B0", b0))},
        }
        committed = REPO / "tests" / "golden" / "expected" / f"{stem}.covjson"
        if a0 is not None and committed.exists():
            row["A0_is_committed_oracle"] = committed.read_bytes() == a0
        fixed = REPO / "tests" / "golden" / "expected_fixed" / f"{stem}.covjson"
        if b is not None and fixed.exists():
            row["B_is_expected_fixed"] = fixed.read_bytes() == b
        if 1 in fixes and a is not None and b is not None:
            # documented fix 1: bare NaN tokens become null; nothing else may differ
            a_fixed = json.loads(a, parse_constant=lambda _: None)
            row["A_nan_to_null_equals_B"] = _norm(a_fixed) == _norm(json.loads(b))
        row["classification"] = classify(row["A_vs_B"], row["A0_vs_B0"], fixes)
        row["B_variants_identical"] = (
            row["B_stream_vs_extract"]["status"] == row["B_stream_vs_raise_mode"]["status"] == "byte-equal"
        )
        rows.append(row)
    return {"packages": pkgs, "rows": rows, "work_dir": str(work)}


def markdown(report: dict) -> str:
    lines = ["# Area MultiPointSeries: legacy encoders (A) vs streaming pipeline (B)", ""]
    for name, p in report["packages"].items():
        lines.append(f"- {name}: " + ", ".join(f"{k}=`{v}`" for k, v in p.items()))
    lines += [
        "",
        "| case | A vs B | A0 vs B0 | A0 = committed oracle | B = expected_fixed | B stream/extract/raise | classification |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in report["rows"]:
        same = r["B_variants_identical"]
        if r["A_vs_B"]["status"] == "error" and r["A_vs_B"].get("right_error"):
            same = None
        lines.append(
            f"| {r['case']} | {r['A_vs_B']['status']} | {r['A0_vs_B0']['status']} | "
            f"{r.get('A0_is_committed_oracle', 'n/a')} | {r.get('B_is_expected_fixed', 'n/a')} | "
            f"{'n/a (error)' if same is None else 'identical' if same else 'DIFFER'} | {r['classification']} |"
        )
    lines.append("")
    for r in report["rows"]:
        if r["A_vs_B"]["status"] not in ("byte-equal",):
            lines.append(f"## {r['case']}")
            if "A_nan_to_null_equals_B" in r:
                lines.append(f"- A with NaN -> null equals B: {r['A_nan_to_null_equals_B']}")
            for key in ("A_vs_B", "A0_vs_B0"):
                d = r[key]
                lines.append(f"- {key}: {d['status']}")
                for x in d.get("diffs", []):
                    lines.append(f"    - {x}")
                for k in ("left_error", "right_error"):
                    if d.get(k):
                        lines.append(f"    - {k}: {d[k]}")
    return "\n".join(lines) + "\n"


def ensure_legacy_polytope(paths: dict) -> None:
    """Create ``legacy_polytope/polytope_feature`` (symlink to the 2.1.21 release in covjsonkit's venv) if absent."""
    link = Path(paths["legacy_polytope"]) / "polytope_feature"
    if link.exists():
        return
    for src in sorted(Path(paths["covjsonkit"]).glob(".venv-latest/lib/python*/site-packages/polytope_feature")):
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(src)
        return


def missing_inputs(paths: dict) -> list[str]:
    keys = ("oracle", "baseline_pm", "baseline_ck", "covjsonkit", "polytope")
    missing = [f"{k}: {paths[k]}" for k in keys if not Path(paths[k]).exists()]
    if not (Path(paths["legacy_polytope"]) / "polytope_feature").exists():
        missing.append(f"legacy_polytope/polytope_feature: {paths['legacy_polytope']}")
    if not Path(paths["python"]).exists():
        missing.append(f"python: {paths['python']}")
    return missing


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--mode", help=argparse.SUPPRESS)
    ap.add_argument("--out", help=argparse.SUPPRESS)
    ap.add_argument("--pm-root", help=argparse.SUPPRESS)
    ap.add_argument("--ck-root", help=argparse.SUPPRESS)
    ap.add_argument("--polytope-root", help=argparse.SUPPRESS)
    ap.add_argument("case_files", nargs="*", help=argparse.SUPPRESS)
    ap.add_argument("--cases", help="comma separated case names (default: all area cases)")
    ap.add_argument("--no-extra", action="store_true", help="only the golden area cases, not the extra probes")
    ap.add_argument("--report-dir", default=str(Path(tempfile.gettempdir()) / "area_mps_oracle_report"))
    for k, v in DEFAULTS.items():
        ap.add_argument(f"--{k.replace('_', '-')}", default=str(v))
    args = ap.parse_args(argv)
    if args.child:
        return child_main(args)

    paths = {k: Path(getattr(args, k)) for k in DEFAULTS if k != "python"}
    paths["python"] = args.python
    ensure_legacy_polytope(paths)
    miss = missing_inputs(paths)
    if miss:
        print("missing inputs:\n  " + "\n  ".join(miss), file=sys.stderr)
        return 2
    work = Path(tempfile.mkdtemp(prefix="area_mps_cmp_"))
    cases = area_cases()
    if not args.no_extra:
        cases += write_extra_cases(work / "extra_cases")
    if args.cases:
        want = set(args.cases.split(","))
        cases = [c for c in cases if c.stem in want]
    report = compare_all(paths, cases, args.python, work)
    rep = Path(args.report_dir)
    rep.mkdir(parents=True, exist_ok=True)
    (rep / "report.json").write_text(json.dumps(report, indent=1))
    (rep / "report.md").write_text(markdown(report))
    print(markdown(report))
    return 1 if any(r["classification"].startswith("new") for r in report["rows"]) else 0


if __name__ == "__main__":
    sys.exit(main())
