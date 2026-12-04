"""Paired point timeseries benchmark: 10/100/1000 requests, labels and both layouts.

Five fresh workers per configuration, one-point warmup, compressed longitude,
25 hourly steps. Includes PM construction, parse, slice, fetch and serialization.
"""

import argparse
import copy
import hashlib
import json
import os
import random
import statistics
import sys
import time
from pathlib import Path

from bench_stream_tags import sample


def worker(n, labelled, layout):
    from polytope_mars.testing.golden import load_case, make_polytope_mars

    case = load_case("tests/golden/cases/o1280_timeseries_steps.yaml")
    case["request"]["param"] = "167"
    feature = {
        "type": "timeseries",
        "time_axis": "step",
        "points": [[40 + (i // 100) * 0.2, 10 + (i % 100) * 0.2] for i in range(n)],
    }
    if labelled:
        feature["labels"] = [f"p{i}" for i in range(n)]
    case["request"]["feature"] = feature
    config = {"encoders": {"covjson": {"layout": layout}}}
    warm = copy.deepcopy(case)
    warm["request"]["feature"]["points"] = feature["points"][:1]
    if labelled:
        warm["request"]["feature"]["labels"] = feature["labels"][:1]
    pm, request = make_polytope_mars(warm, config_update=config)
    for _ in pm.extract_stream(request):
        pass
    start, cpu = time.perf_counter(), time.process_time()
    pm, request = make_polytope_mars(case, config_update=config)
    size, digest = 0, hashlib.sha256()
    for piece in pm.extract_stream(request):
        size += len(piece)
        digest.update(piece)
    result = {
        "seconds": time.perf_counter() - start,
        "cpu_seconds": time.process_time() - cpu,
        "bytes": size,
        "sha256": digest.hexdigest(),
        "timings": pm.timings,
    }
    print(json.dumps(result), flush=True)
    os._exit(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=3)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.worker:
        n, labelled, layout = args.worker
        worker(int(n), bool(int(labelled)), layout)
    samples = []
    randomizer = random.Random(126)
    for repeat in range(5):
        for n in (10, 100, 1000):
            pairs = [(labelled, layout) for labelled in (False, True) for layout in ("legacy", "spec")]
            randomizer.shuffle(pairs)
            for labelled, layout in pairs:
                row = sample([sys.executable, __file__, "--worker", str(n), str(int(labelled)), layout], Path.cwd())
                row.update(points=n, labelled=labelled, layout=layout, repeat=repeat)
                samples.append(row)
                print(n, labelled, layout, round(row["seconds"], 4), flush=True)
    summaries = []
    for n in (10, 100, 1000):
        for labelled in (False, True):
            for layout in ("legacy", "spec"):
                rows = [r for r in samples if (r["points"], r["labelled"], r["layout"]) == (n, labelled, layout)]
                assert len({r["sha256"] for r in rows}) == 1
                summaries.append(
                    {
                        "points": n,
                        "labelled": labelled,
                        "layout": layout,
                        "seconds": statistics.median(r["seconds"] for r in rows),
                        "cpu_seconds": statistics.median(r["cpu_seconds"] for r in rows),
                        "peak_rss_bytes": statistics.median(r["sampled_rss_bytes"] for r in rows),
                        "bytes": rows[0]["bytes"],
                        "point_buffer_estimated_bytes_max": max(
                            r["timings"].get("point_buffer_estimated_bytes_max", 0) for r in rows
                        ),
                    }
                )
    args.output.write_text(json.dumps({"summaries": summaries, "samples": samples}, indent=2) + "\n")


if __name__ == "__main__":
    main()
