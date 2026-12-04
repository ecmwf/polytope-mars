"""Audit the golden corpus for values delivered to the wrong place by the legacy pipeline.

Every value produced by the fake datacube encodes ``(field_id, grid index)`` (see
``polytope_mars.testing.fake_gribjump``), so for each emitted value we know which MARS
field and which grid point it really came from. Per case this checks:

* ``param``: the source field's param is the range's param;
* ``time``: the source field's datetime matches the coverage ``t`` value at that position
  (PointSeries: one t per value; others: the single t), either as base time
  (date+time / hdate+time / year-month) or as valid time (base + step), and the source step
  equals ``mars:metadata.step`` when present;
* ``align``: all ranges of a coverage carry the same grid indices in the same order, and
  coverages with identical composite coordinates carry identical indices.

Usage: python tools/audit_golden.py [glob]   (default: all cases); add -v for per-range detail.
"""

import argparse
import glob
import json
import math
import multiprocessing
import re
import sys
import warnings
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

warnings.filterwarnings("ignore")

from covjsonkit.param_db import get_params  # noqa: E402

from polytope_mars.testing.fake_gribjump import decode_value  # noqa: E402
from polytope_mars.testing.golden import build_fake, load_case, run_case_dict  # noqa: E402

SHORTNAME = {k: v["shortname"] for k, v in get_params(SimpleNamespace(param_db="ecmwf")).items()}


def _step_delta(step):
    step = str(step)
    if step.isdigit():
        return pd.Timedelta(hours=int(step))
    return pd.Timedelta(step.replace("h", "h ").strip())


def _times(path):
    """(base, valid) datetimes of a source field path."""
    if "month" in path and "year" in path:
        base = pd.Timestamp(year=int(path["year"]), month=int(path["month"]), day=1)
        return base, base
    base = pd.Timestamp(path.get("hdate", path.get("date")))
    if "time" in path:
        base += pd.Timedelta(hours=int(path["time"][:2]), minutes=int(path["time"][2:]))
    valid = base + _step_delta(path["step"]) if "step" in path else base
    if path.get("class") in ("ce", "ef", "gf"):
        valid -= _step_delta(path.get("anoffset", "0"))
    return base, valid


def _t(value):
    return pd.Timestamp(value.replace("Z", "").replace(" ", "T"))


def _step_eq(meta_step, path_step):
    return _step_delta(meta_step if not isinstance(meta_step, int) else str(meta_step)) == _step_delta(path_step)


def audit(path, verbose=False, outdir=None):
    name = path.split("/")[-1]
    case = load_case(path)
    fake = build_fake(case)
    try:
        cov, _ = run_case_dict(case, fake)
    except Exception as exc:
        if outdir is None:
            return f"{name}: ERROR {type(exc).__name__}: {exc}"
    if outdir is not None:
        output = outdir / f"{Path(path).stem}.covjson"
        if not output.exists():
            return f"{name}: no oracle output (see run-log.json)"
        cov = json.loads(output.read_text())
    coverages = cov["coverages"]
    lines = [f"{name}: {len(coverages)} coverages"]
    bad_param = bad_time = bad_step = bad_level = misaligned = 0
    indices_by_domain = {}
    for ci, c in enumerate(coverages):
        t_values = c["domain"]["axes"].get("t", {}).get("values", [])
        composite = c["domain"]["axes"].get("composite", {})
        meta = c.get("mars:metadata", {})
        seqs = []
        for pname, rng in c["ranges"].items():
            seq = []
            sources = set()
            for i, v in enumerate(rng["values"]):
                if v is None or (isinstance(v, float) and math.isnan(v)):
                    seq.append(None)
                    continue
                fid, gi = decode_value(v)
                seq.append(gi)
                src = fake.fields.get(fid)
                if src is None or SHORTNAME.get(str(src.get("param"))) != pname:
                    bad_param += 1
                    continue
                sources.add(tuple(sorted(src.items())))
                if t_values:
                    if rng.get("axisNames") == ["t", "composite"]:
                        ti = i // rng["shape"][1]
                    else:
                        ti = i if len(t_values) == len(rng["values"]) and len(t_values) > 1 else 0
                    t = _t(t_values[ti])
                    if t != _times(src)[1]:
                        bad_time += 1
                elif "t" in composite.get("coordinates", []):
                    value = composite["values"][i][composite["coordinates"].index("t")]
                    if _t(value) != _times(src)[1]:
                        bad_time += 1
                if "step" in meta and "step" in src and not _step_eq(meta["step"], src["step"]):
                    bad_step += 1
                if "levelist" in src:
                    if "z" in composite.get("coordinates", []):
                        point = composite["values"][i % len(composite["values"])]
                        level = point[composite["coordinates"].index("z")]
                    else:
                        levels = c["domain"]["axes"].get("z", {}).get("values", [])
                        level = levels[i % len(levels)] if levels else None
                    if level is None or float(level) != float(src["levelist"]):
                        bad_level += 1
            seqs.append(seq)
            if verbose:
                lines.append(f"  cov{ci} {pname} t={t_values[:2]} meta.step={meta.get('step')} fields={len(sources)}")
        known = [s for s in seqs if any(x is not None for x in s)]
        for s in known[1:]:
            if any(a is not None and b is not None and a != b for a, b in zip(s, known[0])) or len(s) != len(known[0]):
                misaligned += 1
        if known and "composite" in c["domain"]["axes"]:
            key = str(c["domain"]["axes"]["composite"]["values"]) + str(len(known[0]))
            ref = indices_by_domain.setdefault(key, known[0])
            if any(a is not None and b is not None and a != b for a, b in zip(ref, known[0])):
                misaligned += 1
    lines.append(
        f"  param mismatches: {bad_param}; t mismatches: {bad_time}; step mismatches: {bad_step}; "
        f"level mismatches: {bad_level}; misaligned ranges: {misaligned}"
    )
    return "\n".join(lines)


def audit_all(args):
    bad = 0
    for f in sorted(glob.glob(f"tests/golden/cases/{args.pattern}.yaml")):
        result = audit(f, verbose=args.v, outdir=args.outdir)
        print(result, flush=True)
        bad += bool(re.search(r"mismatches: [1-9]|ranges: [1-9]|ERROR|no oracle output", result))
    print(f"Audit: {bad} cases with missing output or mismatches", flush=True)
    if bad:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pattern", nargs="?", default="*")
    parser.add_argument("-v", action="store_true")
    parser.add_argument("--outdir", type=Path, help="audit saved oracle bytes (re-extract to identify fields)")
    args = parser.parse_args()
    # Isolate native static destructors, as in gen_oracle.py.
    worker = multiprocessing.get_context("fork").Process(target=audit_all, args=(args,))
    worker.start()
    worker.join()
    sys.exit(worker.exitcode)
