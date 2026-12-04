"""Large-area layout comparison on fake GribJump; median of five per layout.

Run from the repository root. Workers discard fragments and exit only after all
extraction/assertions/measurements, avoiding this WSL host's native teardown crash.
"""

import argparse
import copy
import json
import os
import platform
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path


def workloads():
    from polytope_mars.testing.golden import load_case

    root = Path("tests/golden/cases")
    cases = {}
    for name, base, bounds in [
        ("efas_40x10", "efas_bbox_ensemble", [[45, 5], [50, 10]]),
        ("o1280", "o1280_bbox_ensemble", [[40, 0], [60, 20]]),
        ("healpix", "cdt_bbox_sfc", [[35, -110], [55, -90]]),
    ]:
        case = copy.deepcopy(load_case(root / f"{base}.yaml"))
        case["request"]["feature"] = {"type": "boundingbox", "points": bounds}
        if name == "efas_40x10":
            steps = [str(6 * i) for i in range(40)]
            members = [str(i) for i in range(1, 11)]
            case["request"].update(step="/".join(steps), number="/".join(members), param="240023")
            case["fake"] = {"axes_update": {"step": steps, "number": members}}
        cases[name] = case
    return cases


def worker(name, layout, runs):
    from polytope_mars.testing.golden import make_polytope_mars

    case = workloads()[name]
    config = {
        "encoders": {"covjson": {"layout": layout}},
        "limits": {"memory_budget_bytes": 100000000},
    }
    samples = []
    for _ in range(runs):
        pm, request = make_polytope_mars(case, config_update=config)
        start = time.perf_counter()
        size = sum(len(piece) for piece in pm.extract_stream(request))
        elapsed = time.perf_counter() - start
        assert pm.timings["estimated_unit_bytes_max"] <= 100000000
        samples.append(
            {
                "wall_s": elapsed,
                "bytes": size,
                "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
                "spill_bytes": pm.timings["spill_bytes"],
                "spill_bytes_max": pm.timings["spill_bytes_max"],
                "estimated_unit_bytes_max": pm.timings["estimated_unit_bytes_max"],
                "buffered_fields_max": pm.timings["buffered_fields_max"],
                "n_units": pm.timings["n_units"],
                "tree_bytes": pm.timings["tree_bytes"],
            }
        )
    assert len({s["bytes"] for s in samples}) == 1
    return {"samples": samples, "median": {k: statistics.median(s[k] for s in samples) for k in samples[0]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cases", nargs="+", default=["efas_40x10", "o1280", "healpix"])
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--worker", nargs=2)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(*args.worker, args.runs)), flush=True)
        os._exit(0)
    result = {"platform": platform.platform(), "python": platform.python_version(), "cases": {}}
    for name in args.cases:
        samples = {"legacy": [], "spec": []}
        for repeat in range(args.runs):
            # Fresh workers give independent process peak RSS; alternate paired order.
            layouts = ("legacy", "spec") if repeat % 2 == 0 else ("spec", "legacy")
            for layout in layouts:
                proc = subprocess.run(
                    [sys.executable, __file__, "--worker", name, layout, "--runs", "1"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                samples[layout].extend(json.loads(proc.stdout)["samples"])
        row = {
            layout: {
                "samples": values,
                "median": {k: statistics.median(v[k] for v in values) for k in values[0]},
            }
            for layout, values in samples.items()
        }
        row["ratio"] = row["spec"]["median"]["wall_s"] / row["legacy"]["median"]["wall_s"]
        result["cases"][name] = row
        print(name, row["ratio"], flush=True)
        if args.output:
            args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
