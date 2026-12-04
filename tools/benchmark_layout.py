"""Fake-GribJump layout comparison: independent workers, five timed runs, peak RSS.

Run from the worktree root: python tools/benchmark_layout.py --output results.json.
The final JSON includes raw samples as well as medians; expectations are never written.
"""

import argparse
import copy
import json
import os
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path


def workloads():
    from polytope_mars.testing.golden import load_case

    root = Path("tests/golden/cases")
    # Neither layout can parse polygon holes before the parallel polygon stage;
    # today's legacy routing cannot extract the new non-CE hindcast case.
    omitted = {"spec_polygon_hole_label", "spec_enfh_hindcast"}
    cases = {p.stem: load_case(p) for p in sorted(root.glob("*.yaml")) if p.stem not in omitted}
    for name, base, bounds in [
        ("large_efas", "efas_bbox_fc_steps", [[45, 5], [50, 10]]),
        ("large_o1280", "o1280_bbox_ensemble", [[40, 0], [60, 20]]),
        ("large_healpix", "cdt_bbox_sfc", [[35, -110], [55, -90]]),
    ]:
        case = copy.deepcopy(cases[base])
        case["request"]["feature"] = {"type": "boundingbox", "points": bounds}
        cases[name] = case
    return cases


def worker(name, layout):
    from polytope_mars.testing.golden import make_polytope_mars

    case = workloads()[name]
    samples, sizes = [], []
    config = {"encoders": {"covjson": {"layout": layout}}}
    if name.startswith("large_"):
        config["limits"] = {"memory_budget_bytes": 100_000_000}
    # A fresh request/fake each run, including parse, slice, prepare and encode.
    for _ in range(5):
        pm, request = make_polytope_mars(case, config_update=config)
        start = time.perf_counter()
        size = sum(len(piece) for piece in pm.extract_stream(request))
        samples.append(time.perf_counter() - start)
        sizes.append(size)
    assert len(set(sizes)) == 1
    return {
        "wall_s": statistics.median(samples),
        "samples_s": samples,
        "bytes": sizes[0],
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        "memory_budget_bytes": pm.conf.limits.memory_budget_bytes,
        "estimated_unit_bytes_max": pm.timings.get("estimated_unit_bytes_max"),
        "tree_bytes": pm.timings.get("tree_bytes"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cases", nargs="+", help="Limit the run to named workloads.")
    parser.add_argument("--worker", nargs=2, metavar=("CASE", "LAYOUT"))
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(*args.worker)), flush=True)
        # ecCodes/GribJump on this WSL host segfaults during interpreter teardown.
        # All extraction, measurements and assertions have completed before this exit.
        os._exit(0)
    results = {}
    for name in args.cases or workloads():
        row = {}
        for layout in ("legacy", "spec"):
            process = subprocess.run(
                [sys.executable, __file__, "--worker", name, layout], capture_output=True, text=True, check=True
            )
            row[layout] = json.loads(process.stdout)
        row["ratio"] = row["spec"]["wall_s"] / row["legacy"]["wall_s"]
        results[name] = row
        print(name, f'{row["ratio"]:.3f}', flush=True)
        if args.output:
            args.output.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
