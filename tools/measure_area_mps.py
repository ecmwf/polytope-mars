"""Benchmark: area output as MultiPoint (streaming base) against MultiPointSeries (experimental branches).

Not a test.  Every measurement runs in its own child process (clean imports, own peak RSS) with an explicit
``PYTHONPATH``; the child asserts where ``polytope_mars``, ``covjsonkit`` and ``polytope_feature`` were imported
from and reports it.  Both sides run the same request against the same deterministic fake gribjump
(``polytope_mars.testing``) and the same sink: the streamed bytes go to a file and, in the same pass, through a
streaming gzip compressor (level 6) that only counts its output.  Wall time is taken from the request start (just
before ``PolytopeMars.extract_stream`` is iterated) to the closing of the sink file, minus the time spent in the
gzip/CRC accounting of the chunks inside that interval (the final gzip flush comes after the sink is closed, is
outside the interval and is not subtracted).  The spill directory of the experimental encoder is polled
by a background thread (20 ms) and its peak size reported; the same thread samples the process's current RSS, so
"growth" is (sampled peak RSS during the request) - (RSS just before it) and "peak" is ``ru_maxrss`` (which also
contains the ~180 MiB of the imports, so small workloads hide below it).

    python tools/measure_area_mps.py --list
    python tools/measure_area_mps.py                          # every scenario, 3 repeats, JSON in --json
    python tools/measure_area_mps.py --only alps_bbox_10s_10m_1p_sfc --reps 1
    python tools/measure_area_mps.py --only europe_bbox_1s_1m_1p_sfc --variants base,exp

Variants: ``base`` (baseline checkouts, default 8 MiB fragments), ``exp`` (experimental, default fragments),
``exp256k`` / ``base256k`` (the same with ``max_fragment_bytes`` = 256 KiB).  The covjson fragment size is not a
polytope-mars setting, so the child builds the encoder itself (as ``tests/test_area_mps_streaming.py`` does).

Paths of the two sides are the ``--base-*`` / ``--exp-*`` options (defaults: the layout of the experiment).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

MiB = 1024 * 1024

HERE = Path(__file__).resolve().parent
OPENCODE_TMP = "/private/var/folders/qy/bx1nc4t15s5ft57ts9vz3rjr0000gn/T/opencode"
SIDES = {
    "base": {
        "polytope_mars": f"{OPENCODE_TMP}/area-mps-baseline/polytope-mars",
        "covjsonkit": f"{OPENCODE_TMP}/area-mps-baseline/covjsonkit",
        "commits": {"polytope_mars": "6e78942", "covjsonkit": "0cee1e4"},
    },
    "exp": {
        "polytope_mars": str(HERE.parent),
        "covjsonkit": "/Users/maaw/covjsonkit",
        "commits": None,  # read from git
    },
}
POLYTOPE = "/Users/maaw/polytope"
DEFAULT_PYTHON = "/Users/maaw/covjsonkit/.venv311/bin/python"

#: name -> (side, max_fragment_bytes or None for the encoder's default)
VARIANTS = {
    "base": ("base", None),
    "exp": ("exp", None),
    "exp256k": ("exp", 256 * 1024),
    "base256k": ("base", 256 * 1024),
}

# -- requests ---------------------------------------------------------------------------------------------------

EUROPE_POLYGON = [[35, -10], [35, 30], [45, 40], [60, 40], [71, 30], [71, -10], [60, -15], [35, -10]]
#: name -> feature (``polygon`` shapes are [lat, lon] vertices like the rest of polytope-mars)
REGIONS: dict[str, dict] = {
    "europe_bbox": {"type": "boundingbox", "points": [[72, -25], [34, 45]]},
    "europe_polygon": {"type": "polygon", "shape": EUROPE_POLYGON},
    # ~10 x 15 degrees of western/central Europe (~16k points on O1280): the matrix region
    "med_bbox": {"type": "boundingbox", "points": [[50.0, 0.0], [40.0, 15.0]]},
    "med_polygon": {
        "type": "polygon",
        "shape": [[40, 2], [40, 12], [42, 15], [47, 15], [50, 12], [50, 3], [46, 0], [40, 2]],
    },
    # ~3 x 6 degrees over the Alps (~1.8k points): the many-coverage "realistic" cases
    "alps_bbox": {"type": "boundingbox", "points": [[48.0, 5.0], [45.0, 11.0]]},
    "alps_polygon": {
        "type": "polygon",
        "shape": [[45, 6], [45, 10], [46, 11], [47.5, 11], [48, 10], [48, 6], [47, 5], [45, 6]],
    },
    "switzerland_bbox": {"type": "boundingbox", "points": [[47.80, 5.95], [45.82, 10.47]]},
}

O1280_COMMON = {"class": "od", "expver": "0001", "domain": "g", "stream": "enfo", "type": "pf"}
EFAS_COMMON = {
    "class": "ce",
    "stream": "efas",
    "expver": "0001",
    "origin": "ecmf",
    "domain": "g",
    "model": "lisflood",
    "levtype": "sfc",
}
SFC_PARAMS = {1: "167", 3: "165/166/167"}
PL_PARAMS = {1: "130", 3: "129/130/131"}
PL_LEVELS = ["500", "850"]


def o1280_axes() -> list:
    """The fake's axis table of the benchmark: ensemble (pf) sfc and pl sub-cubes, 40 six-hourly steps, 51 members."""
    steps = [str(6 * i) for i in range(40)]
    common = {
        "class": ["od"],
        "stream": ["enfo"],
        "type": ["pf"],
        "expver": ["0001"],
        "domain": ["g"],
        "date": ["20240101"],
        "time": ["0000"],
        "step": steps,
        "number": [str(n) for n in range(1, 52)],
    }
    return [
        {**common, "levtype": ["sfc"], "param": ["165", "166", "167"]},
        {**common, "levtype": ["pl"], "levelist": ["500", "850", "1000"], "param": ["129", "130", "131"]},
    ]


class Scenario:
    """One request: ``grid`` + region + steps x members x params x levels."""

    def __init__(self, region, steps, members, params, levels, grid="octahedral_1280", note=""):
        self.region, self.steps, self.members, self.params, self.levels = region, steps, members, params, levels
        self.grid, self.note = grid, note
        lev = "sfc" if levels == 0 else f"{levels}pl"
        self.name = f"{region}_{steps}s_{members}m_{params}p_{lev}"

    @property
    def fields(self) -> int:
        """Fields (params x levels x steps x members) requested."""
        return self.steps * self.members * self.params * max(1, self.levels)

    def request(self) -> dict:
        feature = json.loads(json.dumps(REGIONS[self.region]))
        if self.grid == "efas_local_regular":
            return {
                **EFAS_COMMON,
                "type": "fc",
                "date": "20240101",
                "time": "0000",
                "step": "/".join(str(6 * (i + 1)) for i in range(self.steps)),
                "param": "240023",
                "feature": feature,
            }
        req = {
            **O1280_COMMON,
            "levtype": "sfc" if self.levels == 0 else "pl",
            "date": "20240101",
            "time": "0000",
            "step": "/".join(str(6 * i) for i in range(self.steps)),
            "number": "/".join(str(n) for n in range(1, self.members + 1)),
            "param": SFC_PARAMS[self.params] if self.levels == 0 else PL_PARAMS[self.params],
            "feature": feature,
        }
        if self.levels:
            req["levelist"] = "/".join(PL_LEVELS[: self.levels])
        return req

    def case(self) -> dict:
        case: dict = {"grid": self.grid, "request": self.request()}
        if self.grid == "octahedral_1280":
            case["fake"] = {"axes": o1280_axes()}
        return case


def build_scenarios() -> dict[str, Scenario]:
    out: list[Scenario] = []

    def factors(region):
        """One factor at a time from 10 steps x 10 members x 1 param x sfc."""
        return [
            Scenario(region, 10, 10, 1, 0),
            Scenario(region, 1, 10, 1, 0),
            Scenario(region, 40, 10, 1, 0),
            Scenario(region, 10, 1, 1, 0),
            Scenario(region, 10, 51, 1, 0),
            Scenario(region, 10, 10, 3, 0),
            Scenario(region, 10, 10, 1, 2),
        ]

    out += factors("med_bbox")
    out += factors("med_polygon")
    # full Europe: one member, as 223k-320k points x fields is the output budget
    out += [
        Scenario("europe_bbox", 1, 1, 1, 0),
        Scenario("europe_bbox", 10, 1, 1, 0),
        Scenario("europe_bbox", 40, 1, 1, 0),
        Scenario("europe_bbox", 10, 1, 3, 0),
        Scenario("europe_polygon", 1, 1, 1, 0),
        Scenario("europe_polygon", 10, 1, 1, 0),
        Scenario("europe_polygon", 10, 1, 3, 0),
    ]
    # realistic: many coverages of a small region; combined factors
    out += [
        Scenario("alps_bbox", 40, 51, 1, 0),
        Scenario("alps_polygon", 40, 51, 1, 0),
        Scenario("alps_bbox", 40, 10, 3, 2),
        Scenario("med_bbox", 10, 10, 3, 2),
        Scenario("med_polygon", 10, 10, 3, 2),
    ]
    # EFAS (local_regular, fc, 1 param): the MEASUREMENTS.md Switzerland case
    out += [
        Scenario("switzerland_bbox", 10, 1, 1, 0, grid="efas_local_regular"),
        Scenario("switzerland_bbox", 40, 1, 1, 0, grid="efas_local_regular"),
    ]
    return {s.name: s for s in out}


SCENARIOS = build_scenarios()


# -- the child ---------------------------------------------------------------------------------------------------


def _make_rss_now():
    """A cheap ``() -> current RSS in bytes`` (psutil is not installed in the benchmark environment).

    macOS: ``proc_pidinfo(PROC_PIDTASKINFO)`` through ctypes; Linux: ``/proc/self/statm``; else ``ps``.
    """
    if sys.platform == "darwin":
        import ctypes
        import ctypes.util

        class TaskInfo(ctypes.Structure):
            _fields_ = [
                ("virtual_size", ctypes.c_uint64),
                ("resident_size", ctypes.c_uint64),
                ("total_user", ctypes.c_uint64),
                ("total_system", ctypes.c_uint64),
                ("threads_user", ctypes.c_uint64),
                ("threads_system", ctypes.c_uint64),
            ] + [(f"i{n}", ctypes.c_int32) for n in range(12)]

        libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib")
        pid = os.getpid()

        def rss_darwin() -> int:
            info = TaskInfo()
            if libproc.proc_pidinfo(pid, 4, 0, ctypes.byref(info), ctypes.sizeof(info)) <= 0:
                raise OSError("proc_pidinfo failed")
            return int(info.resident_size)

        rss_darwin()
        return rss_darwin
    if os.path.exists("/proc/self/statm"):

        def rss_linux() -> int:
            with open("/proc/self/statm") as f:
                return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")

        return rss_linux

    def rss_ps() -> int:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True).stdout
        return int(out.strip() or 0) * 1024

    return rss_ps


_rss_now = _make_rss_now()


def _peak_rss() -> int:
    """Peak RSS in bytes (``ru_maxrss`` is bytes on macOS, KiB on Linux)."""
    scale = 1 if sys.platform == "darwin" else 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale


class SpillPoller(threading.Thread):
    """Polls the total size of every file below ``root`` (keeps the peak, apparent and allocated bytes) and the
    process's current RSS (keeps the peak since :meth:`reset_rss`)."""

    def __init__(self, root: str, interval: float = 0.02):
        super().__init__(daemon=True)
        self.root, self.interval = root, interval
        self.peak_apparent = self.peak_allocated = self.polls = 0
        self.peak_rss_sampled = 0
        self._stop_event = threading.Event()

    def reset_rss(self):
        self.peak_rss_sampled = _rss_now()

    def sample(self):
        apparent = allocated = 0
        for dirpath, _, files in os.walk(self.root):
            for name in files:
                try:
                    st = os.stat(os.path.join(dirpath, name))
                except OSError:
                    continue
                apparent += st.st_size
                allocated += st.st_blocks * 512
        self.peak_apparent = max(self.peak_apparent, apparent)
        self.peak_allocated = max(self.peak_allocated, allocated)
        self.peak_rss_sampled = max(self.peak_rss_sampled, _rss_now())
        self.polls += 1

    def run(self):
        while not self._stop_event.is_set():
            self.sample()
            self._stop_event.wait(self.interval)

    def finish(self):
        self._stop_event.set()
        self.join()
        self.sample()


def _tree_hash(root: str, package: str) -> str:
    """SHA-256 over the relative names and contents of the ``*.py`` files of ``root/package``."""
    digest = hashlib.sha256()
    base = Path(root) / package
    for path in sorted(base.rglob("*.py")):
        digest.update(str(path.relative_to(base)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def run_child(spec: dict) -> dict:
    """Run one measurement in this process; ``spec`` comes from the parent (see :func:`run_variant`)."""
    import zlib

    import covjsonkit
    import covjsonkit.stream
    import polytope_feature

    import polytope_mars
    import polytope_mars.api

    # -- provenance: the packages are the ones the parent asked for
    files = {
        "polytope_mars": polytope_mars.__file__,
        "covjsonkit": covjsonkit.__file__,
        "polytope_feature": polytope_feature.__file__,
    }
    for name, expected_root in spec["expect"].items():
        real, root = os.path.realpath(files[name]), os.path.realpath(expected_root)
        if not real.startswith(root + os.sep):
            raise SystemExit(f"{name} imported from {files[name]}, expected below {expected_root}")
    from importlib import metadata

    versions = {}
    for dist in ("numpy", "polytope-python", "covjsonkit", "polytope-mars", "pydantic", "orjson", "scipy"):
        try:
            versions[dist] = metadata.version(dist)
        except metadata.PackageNotFoundError:
            pass

    from polytope_mars.testing.golden import build_fake, make_polytope_mars

    workdir = spec["workdir"]
    spill_parent = os.path.join(workdir, "spill")
    os.makedirs(spill_parent)
    out_path = os.path.join(workdir, "out.covjson")
    fragment = spec["fragment"]
    holder: dict[str, Any] = {}

    def get_encoder(fmt, conf=None):
        kwargs = {} if fragment is None else {"max_fragment_bytes": fragment}
        config = {"spill_dir": spill_parent} if spec["side"] == "exp" else {}
        enc = covjsonkit.stream.CovjsonStreamEncoder(config, **kwargs)
        holder["encoder"] = enc
        return enc

    polytope_mars.api.get_encoder = get_encoder

    case = spec["case"]
    fake = build_fake(case)
    pm, request = make_polytope_mars(case, fake)
    poller = SpillPoller(spill_parent)
    poller.start()
    rss_start, peak_start = _rss_now(), _peak_rss()
    poller.reset_rss()

    raw = gz_bytes = chunks = 0
    crc = 0
    side_time = 0.0  # gzip + crc accounting, not part of the pipeline
    comp = zlib.compressobj(6, zlib.DEFLATED, 31)
    t0 = time.perf_counter()
    with open(out_path, "wb") as sink:
        for chunk in pm.extract_stream(request):
            sink.write(chunk)
            raw += len(chunk)
            chunks += 1
            s0 = time.perf_counter()
            gz_bytes += len(comp.compress(chunk))
            crc = zlib.crc32(chunk, crc)
            side_time += time.perf_counter() - s0
    t1 = time.perf_counter()  # the sink file is closed: end of the measured interval
    measured_side_time = side_time  # accounting inside [t0, t1], the only part to subtract from the wall time
    s0 = time.perf_counter()
    gz_bytes += len(comp.flush())  # after the interval: counted in the gzip size, not in any time
    gz_flush_s = time.perf_counter() - s0
    peak_end = _peak_rss()
    poller.finish()

    on_disk = os.path.getsize(out_path)
    os.remove(out_path)
    leftover = [str(p) for p in Path(spill_parent).rglob("*")]
    shutil.rmtree(spill_parent, ignore_errors=True)
    encoder = holder["encoder"]
    n_points, rem = divmod(fake.n_values, spec["fields"])
    return {
        "files": files,
        "versions": versions,
        "python": sys.version.split()[0],
        "raw_bytes": raw,
        "file_bytes": on_disk,
        "gzip_bytes": gz_bytes,
        "crc32": crc,
        "chunks": chunks,
        "coverages": pm.timings.get("n_coverages", encoder.n_coverages),
        "values": fake.n_values,
        "points": n_points if rem == 0 else None,
        "fields_requested": spec["fields"],
        "groups": pm.timings.get("n_groups"),
        "units": pm.timings.get("n_units"),
        "wall_s": (t1 - t0) - measured_side_time,
        "wall_with_accounting_s": t1 - t0,
        "gzip_accounting_s": measured_side_time,
        "gzip_flush_after_interval_s": gz_flush_s,
        "rss_start_bytes": rss_start,
        "peak_start_bytes": peak_start,
        "peak_rss_bytes": peak_end,
        "rss_sampled_peak_bytes": poller.peak_rss_sampled,
        "spill_peak_apparent_bytes": poller.peak_apparent,
        "spill_peak_allocated_bytes": poller.peak_allocated,
        "spill_polls": poller.polls,
        "spill_leftover": leftover,
        "max_fragment_bytes": getattr(encoder, "max_fragment_bytes", None),
    }


# -- the parent --------------------------------------------------------------------------------------------------


def _git(args: list[str], cwd: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def provenance(sides: dict) -> dict:
    """Commits, dirty state and source hashes of each side's two checkouts."""
    info: dict[str, Any] = {}
    for side, spec in sides.items():
        entry: dict[str, Any] = {}
        for pkg, root in (("polytope_mars", spec["polytope_mars"]), ("covjsonkit", spec["covjsonkit"])):
            commit = _git(["rev-parse", "--short=7", "HEAD"], root) if (Path(root) / ".git").exists() else ""
            item: dict[str, Any] = {"path": root, "source_sha256_16": _tree_hash(root, pkg)}
            if commit:
                item["commit"] = commit
                item["branch"] = _git(["rev-parse", "--abbrev-ref", "HEAD"], root)
                stat = _git(["diff", "--stat", "HEAD", "--", pkg], root)
                item["dirty"] = bool(stat)
                item["diff_stat_sha256_16"] = hashlib.sha256(stat.encode()).hexdigest()[:16]
                item["diff_stat_last_line"] = stat.splitlines()[-1].strip() if stat else ""
                untracked = _git(["ls-files", "--others", "--exclude-standard", "--", pkg], root)
                item["untracked_files"] = [f for f in untracked.splitlines() if f.endswith(".py")]
            else:
                item["commit"] = (spec.get("commits") or {}).get(pkg, "unknown")
                item["note"] = "git archive of that commit (no .git)"
            entry[pkg] = item
        info[side] = entry
    poly = {"path": POLYTOPE, "commit": _git(["rev-parse", "--short=7", "HEAD"], POLYTOPE)}
    poly["branch"] = _git(["rev-parse", "--abbrev-ref", "HEAD"], POLYTOPE)
    info["polytope"] = poly
    return info


def machine() -> dict:
    def sysctl(key):
        out = subprocess.run(["sysctl", "-n", key], capture_output=True, text=True).stdout.strip()
        return out

    info = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu": sysctl("machdep.cpu.brand_string") or platform.processor(),
        "cores": os.cpu_count(),
    }
    mem = sysctl("hw.memsize")
    if mem.isdigit():
        info["memory_gib"] = round(int(mem) / 1024**3, 1)
    return info


def run_variant(scenario: Scenario, variant: str, args, sides: dict) -> dict:
    side, fragment = VARIANTS[variant]
    paths = sides[side]
    workdir = tempfile.mkdtemp(prefix="area-mps-", dir=args.workdir)
    spec = {
        "side": side,
        "fragment": fragment,
        "case": scenario.case(),
        "fields": scenario.fields,
        "workdir": workdir,
        "expect": {
            "polytope_mars": paths["polytope_mars"],
            "covjsonkit": paths["covjsonkit"],
            "polytope_feature": POLYTOPE,
        },
    }
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = os.pathsep.join([paths["polytope_mars"], POLYTOPE, paths["covjsonkit"]])
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["TMPDIR"] = workdir  # anything that falls back to the default temp dir lands in (and leaves with) workdir
    try:
        proc = subprocess.run(
            [args.python, str(Path(__file__).resolve()), "--child", json.dumps(spec)],
            capture_output=True,
            text=True,
            env=env,
            cwd=workdir,
            timeout=args.timeout,
        )
        lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT")]
        if not lines:
            return {"error": f"exit {proc.returncode}: {proc.stderr.strip().splitlines()[-3:]}"}
        return json.loads(lines[-1].removeprefix("RESULT"))
    except subprocess.TimeoutExpired:
        return {"error": f"timeout after {args.timeout}s"}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def median(runs: list[dict], key: str):
    values = [r[key] for r in runs if r.get(key) is not None]
    return statistics.median(values) if values else None


def summarise(runs: list[dict]) -> dict:
    ok = [r for r in runs if "error" not in r]
    if not ok:
        return {"error": runs[0].get("error", "no runs")}
    first = ok[0]
    deterministic = all(r["crc32"] == first["crc32"] and r["raw_bytes"] == first["raw_bytes"] for r in ok)
    growth = [r["peak_rss_bytes"] - r["peak_start_bytes"] for r in ok]
    return {
        "reps": len(ok),
        "points": first["points"],
        "values": first["values"],
        "raw_bytes": first["raw_bytes"],
        "gzip_bytes": first["gzip_bytes"],
        "coverages": first["coverages"],
        "groups": first["groups"],
        "units": first["units"],
        "output_identical_across_reps": deterministic,
        "wall_s": median(ok, "wall_s"),
        "wall_s_all": [round(r["wall_s"], 3) for r in ok],
        "peak_rss_bytes": median(ok, "peak_rss_bytes"),
        "peak_rss_max_bytes": max(r["peak_rss_bytes"] for r in ok),
        "peak_growth_bytes": statistics.median(growth),
        "rss_sampled_growth_bytes": statistics.median([r["rss_sampled_peak_bytes"] - r["rss_start_bytes"] for r in ok]),
        "rss_start_bytes": median(ok, "rss_start_bytes"),
        "spill_peak_allocated_bytes": median(ok, "spill_peak_allocated_bytes"),
        "spill_peak_max_allocated_bytes": max(r["spill_peak_allocated_bytes"] for r in ok),
        "spill_peak_apparent_bytes": median(ok, "spill_peak_apparent_bytes"),
        "spill_leftover": sorted({p for r in ok for p in r["spill_leftover"]}),
        "max_fragment_bytes": first["max_fragment_bytes"],
        "files": first["files"],
        "versions": first["versions"],
        "python": first["python"],
    }


def _ratio(a, b):
    return None if not a or not b else a / b


def fmt_table(results: dict, variants: list[str]) -> str:
    """Markdown tables (the source of MEASUREMENTS_AREA_MPS.md)."""
    lines = []
    head = (
        "| scenario | points | cov base / exp | raw MiB base | raw MiB exp | exp/base | gzip MiB base | gzip MiB exp |"
        " exp/base | wall s base | wall s exp | exp/base |"
    )
    lines += [head, "|" + " --- |" + " ---: |" * 11]
    for name, res in results.items():
        b, e = res.get("base", {}), res.get("exp", {})
        if "raw_bytes" not in b or "raw_bytes" not in e:
            lines.append(f"| {name} | (failed: {b.get('error') or e.get('error')}) |" + " |" * 10)
            continue
        lines.append(
            f"| {name} | {b['points']:,} | {b['coverages']:,} / {e['coverages']:,} | {b['raw_bytes'] / MiB:.1f} |"
            f" {e['raw_bytes'] / MiB:.1f} | {_ratio(e['raw_bytes'], b['raw_bytes']):.3f} |"
            f" {b['gzip_bytes'] / MiB:.1f} | {e['gzip_bytes'] / MiB:.1f} |"
            f" {_ratio(e['gzip_bytes'], b['gzip_bytes']):.3f} | {b['wall_s']:.2f} | {e['wall_s']:.2f} |"
            f" {_ratio(e['wall_s'], b['wall_s']):.2f} |"
        )
    lines.append("")
    columns = ["scenario"]
    columns += [f"{v} growth MiB" for v in variants]
    columns += ["exp/base growth"]
    columns += [f"{v} peak MiB" for v in variants]
    columns += ["exp spill MiB (def / 256k)"]
    head = "| " + " | ".join(columns) + " |"
    lines += [head, "|" + " --- |" + " ---: |" * (2 * len(variants) + 2)]
    for name, res in results.items():
        growth = [
            f"{res[v]['rss_sampled_growth_bytes'] / MiB:.0f}" if "wall_s" in res.get(v, {}) else "-" for v in variants
        ]
        peaks = [f"{res[v]['peak_rss_bytes'] / MiB:.0f}" if "wall_s" in res.get(v, {}) else "-" for v in variants]
        b, e = res.get("base", {}), res.get("exp", {})
        ratio = _ratio(e.get("rss_sampled_growth_bytes"), b.get("rss_sampled_growth_bytes"))
        spills = [
            f"{res[v]['spill_peak_allocated_bytes'] / MiB:.1f}" for v in variants if v.startswith("exp") and v in res
        ]
        ratio_cell = "" if ratio is None else f"{ratio:.2f}"
        lines.append(f"| {name} | {' | '.join(growth)} | {ratio_cell} | {' | '.join(peaks)} | {' / '.join(spills)} |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--child", help=argparse.SUPPRESS)
    parser.add_argument("--list", action="store_true", help="list the scenarios and exit")
    parser.add_argument("--only", help="comma-separated scenario names (default: all)")
    parser.add_argument("--variants", default="base,exp,exp256k", help=f"of {','.join(VARIANTS)}")
    parser.add_argument("--reps", type=int, default=3, help="timing repeats per variant (median reported)")
    parser.add_argument("--json", help="write the results (provenance, raw runs, summaries) to this file")
    parser.add_argument("--python", default=DEFAULT_PYTHON)
    parser.add_argument("--workdir", default=OPENCODE_TMP, help="parent of the per-run output/spill directories")
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per child")
    for side in ("base", "exp"):
        parser.add_argument(f"--{side}-polytope-mars", default=SIDES[side]["polytope_mars"])
        parser.add_argument(f"--{side}-covjsonkit", default=SIDES[side]["covjsonkit"])
    args = parser.parse_args(argv)

    if args.child:
        print("RESULT" + json.dumps(run_child(json.loads(args.child))), flush=True)
        # skip interpreter teardown: native libraries can crash at exit after the result is out
        os._exit(0)

    if args.list:
        for s in SCENARIOS.values():
            print(f"{s.name:44s} {s.grid:20s} fields={s.fields:6d}")
        return
    names = args.only.split(",") if args.only else list(SCENARIOS)
    unknown = [n for n in names if n not in SCENARIOS]
    if unknown:
        raise SystemExit(f"unknown scenarios: {unknown} (see --list)")
    variants = args.variants.split(",")
    sides = {
        s: {
            **SIDES[s],
            "polytope_mars": getattr(args, f"{s}_polytope_mars"),
            "covjsonkit": getattr(args, f"{s}_covjsonkit"),
        }
        for s in SIDES
    }
    os.makedirs(args.workdir, exist_ok=True)

    started = time.time()
    prov = provenance(sides)
    results: dict[str, dict] = {}
    raw: dict[str, dict] = {}
    for name in names:
        scenario = SCENARIOS[name]
        runs: dict[str, list] = {v: [] for v in variants}
        for rep in range(args.reps):  # interleaved, so slow drift hits every variant alike
            for v in variants:
                runs[v].append(run_variant(scenario, v, args, sides))
        raw[name] = runs
        results[name] = {v: summarise(r) for v, r in runs.items()}
        line = " | ".join(
            f"{v}: {r['wall_s']:.1f}s {r['raw_bytes'] / MiB:.1f}MiB peak {r['peak_rss_bytes'] / MiB:.0f}MiB"
            if "wall_s" in r
            else f"{v}: {r['error']}"
            for v, r in results[name].items()
        )
        print(f"[{time.time() - started:6.0f}s] {name}: {line}", file=sys.stderr, flush=True)
    total = time.time() - started

    out = {
        "machine": machine(),
        "provenance": prov,
        "python_executable": args.python,
        "reps": args.reps,
        "total_runtime_s": round(total, 1),
        "scenarios": {n: {**vars(SCENARIOS[n]), "fields": SCENARIOS[n].fields} for n in names},
        "results": results,
        "runs": raw,
    }
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=1))
        print(f"results written to {args.json}", file=sys.stderr)
    print(fmt_table(results, variants))
    print(f"\ntotal runtime {total / 60:.1f} min", file=sys.stderr)


if __name__ == "__main__":
    main()
