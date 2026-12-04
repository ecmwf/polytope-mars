"""Compare additive tag plumbing with a baseline checkout using the fake GribJump.

Run with the task venv; each sample is a fresh child with one one-point warmup.
Wall time covers PM construction + streaming (not imports). RSS is the sampled
whole-process peak, including imports/warmup; WSL high-water accounting is noisy.
--profile records extraction/stream consumption only, after PM construction.
--counts/--compressed-only select cases; each round interleaves adjacent checkout pairs.
"""

import argparse
import copy
import hashlib
import json
import logging
import os
import platform
import random
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path


def worker(args):
    sys.path.insert(0, str(args.repo))
    from polytope_mars.testing.configs import fake_gribjump_config_dict
    from polytope_mars.testing.golden import load_case, make_polytope_mars

    logging.disable(logging.CRITICAL)
    c = load_case(args.repo / "tests/golden/cases/o1280_timeseries_steps.yaml")
    c["request"]["param"] = "167"
    c["request"]["feature"] = {
        "type": "timeseries",
        "time_axis": "step",
        "points": [[40 + (i // 100) * 0.2, 10 + (i % 100) * 0.2] for i in range(args.points)],
    }
    if args.labelled:
        c["request"]["feature"]["labels"] = [f"p{i}" for i in range(args.points)]
    options = fake_gribjump_config_dict(c["grid"], c["request"])["options"]
    if args.uncompressed:
        options["compressed_axes_config"] = [a for a in options["compressed_axes_config"] if a != "longitude"]
    warm = copy.deepcopy(c)
    warm["request"]["feature"]["points"] = warm["request"]["feature"]["points"][:1]
    if args.labelled:
        warm["request"]["feature"]["labels"] = warm["request"]["feature"]["labels"][:1]
    pm, request = make_polytope_mars(warm, config_update={"options": options})
    for _ in pm.extract_stream(request):
        pass
    digest, size = hashlib.sha256(), 0
    profiler = None
    if args.profile is not None:
        import cProfile

        profiler = cProfile.Profile()
    cpu_start = time.process_time()
    start = time.perf_counter()
    pm, request = make_polytope_mars(c, config_update={"options": options})
    if profiler is not None:
        profiler.enable()
    for chunk in pm.extract_stream(request):
        digest.update(chunk)
        size += len(chunk)
    elapsed = time.perf_counter() - start
    cpu_elapsed = time.process_time() - cpu_start
    if profiler is not None:
        profiler.disable()
        profiler.dump_stats(str(args.profile))
    print(
        json.dumps(
            {
                "seconds": elapsed,
                "cpu_seconds": cpu_elapsed,
                "ru_maxrss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
                "sha256": digest.hexdigest(),
                "bytes": size,
                "timings": pm.timings,
            }
        ),
        flush=True,
    )
    # Native FDB/gribjump imports can crash during interpreter finalization under WSL.
    # The stream is fully consumed; exit after the measurement/result rather than finalizing extensions.
    os._exit(0)


def sample(command, cwd):
    import psutil

    with subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        observed = psutil.Process(proc.pid)
        peak = 0
        while proc.poll() is None:
            try:
                peak = max(peak, observed.memory_info().rss)
            except psutil.NoSuchProcess:
                break
            try:
                proc.wait(timeout=0.005)
            except subprocess.TimeoutExpired:
                pass
        stdout, stderr = proc.communicate()
        if proc.returncode:
            raise RuntimeError(f"Benchmark child failed ({proc.returncode}): {stderr}\n{stdout}")
    result = json.loads(stdout.strip().splitlines()[-1])
    result["sampled_rss_bytes"] = peak
    return result


def main(args):
    jobs = []
    modes = (False,) if args.compressed_only else (False, True)
    randomizer = random.Random(124)
    for repeat in range(args.runs):
        round_jobs = []
        for n in args.counts:
            for labelled in (False, True):
                paired = [
                    (name, repo, n, labelled, mode, repeat)
                    for mode in modes
                    for name, repo in (("baseline", args.baseline), ("tags", args.repo))
                ]
                randomizer.shuffle(paired)
                round_jobs.extend(paired)
        jobs.extend(round_jobs)
    results = []
    for name, repo, n, labelled, uncompressed, repeat in jobs:
        cmd = [sys.executable, str(Path(__file__).resolve()), "--worker", "--repo", str(repo), "--points", str(n)]
        if labelled:
            cmd.append("--labelled")
        if uncompressed:
            cmd.append("--uncompressed")
        result = sample(cmd, repo)
        result.update(repo=name, points=n, labelled=labelled, uncompressed=uncompressed, repeat=repeat)
        results.append(result)
        print(
            f"{len(results)}/{len(jobs)} {name} n={n} labels={labelled} plain={uncompressed}: {result['seconds']:.3f}s",
            flush=True,
        )
    summaries = []
    for name in ("baseline", "tags"):
        for n in args.counts:
            for labelled in (False, True):
                for uncompressed in modes:
                    key = (name, n, labelled, uncompressed)
                    selected = [
                        r for r in results if tuple(r[k] for k in ("repo", "points", "labelled", "uncompressed")) == key
                    ]
                    summaries.append(
                        {
                            "repo": name,
                            "points": n,
                            "labelled": labelled,
                            "uncompressed": uncompressed,
                            "seconds": statistics.median(r["seconds"] for r in selected),
                            "seconds_q1": statistics.quantiles(
                                [r["seconds"] for r in selected], n=4, method="inclusive"
                            )[0],
                            "seconds_q3": statistics.quantiles(
                                [r["seconds"] for r in selected], n=4, method="inclusive"
                            )[2],
                            "cpu_seconds": statistics.median(r["cpu_seconds"] for r in selected),
                            "rss_bytes": statistics.median(r["sampled_rss_bytes"] for r in selected),
                            "ru_maxrss_bytes": statistics.median(r["ru_maxrss_bytes"] for r in selected),
                            "hashes": sorted({r["sha256"] for r in selected}),
                        }
                    )
    document = json.dumps(
        {
            "machine": platform.platform(),
            "cpu_affinity": sorted(os.sched_getaffinity(0)),
            "cpu_model": next(
                line.split(":", 1)[1].strip()
                for line in Path("/proc/cpuinfo").read_text().splitlines()
                if line.startswith("model name")
            ),
            "python": sys.version,
            "runs": args.runs,
            "baseline": str(args.baseline),
            "candidate": str(args.repo),
            "summaries": summaries,
            "samples": results,
        },
        indent=2,
    )
    args.output.write_text(document + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--counts", type=int, nargs="+", default=[1, 10, 100, 1000])
    parser.add_argument("--compressed-only", action="store_true")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--points", type=int)
    parser.add_argument("--labelled", action="store_true")
    parser.add_argument("--uncompressed", action="store_true")
    args = parser.parse_args()
    if args.worker:
        worker(args)
    else:
        if args.baseline is None or args.output is None:
            parser.error("--baseline and --output are required")
        main(args)
