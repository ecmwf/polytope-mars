"""Generate every golden case with the non-streaming encoders (no FDB)."""

import argparse
import importlib.metadata
import json
import logging
import multiprocessing
import subprocess
import sys
import traceback
from pathlib import Path

from polytope_mars.testing.golden import load_case, run_case


def checkout(path):
    root = subprocess.check_output(["git", "-C", str(path), "rev-parse", "--show-toplevel"], text=True).strip()
    return {
        "path": root,
        "commit": subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip(),
        "dirty": bool(subprocess.check_output(["git", "-C", root, "status", "--porcelain"], text=True)),
    }


def generate(outdir):
    outdir.mkdir(parents=True, exist_ok=True)
    logging.disable(logging.CRITICAL)
    records = []
    cases = Path(__file__).resolve().parents[1] / "tests" / "golden" / "cases"
    for path in sorted(cases.glob("*.yaml")):
        target = outdir / f"{path.stem}.covjson"
        try:
            target.write_bytes(run_case(load_case(path)))
            record = {"case": path.stem, "status": "ok", "bytes": target.stat().st_size}
        except Exception as exc:
            target.unlink(missing_ok=True)
            record = {
                "case": path.stem,
                "status": "error",
                "exception": type(exc).__name__,
                "message": str(exc),
                "traceback": traceback.format_exc(),
            }
        records.append(record)
        print(f"{record['case']}: {record['status']}", flush=True)
    (outdir / "run-log.json").write_text(json.dumps(records, indent=2) + "\n")
    import covjsonkit

    provenance = {
        "python": sys.version,
        "polytope-python": importlib.metadata.version("polytope-python"),
        "covjsonkit": checkout(Path(covjsonkit.__file__).resolve().parent),
        "polytope-mars": checkout(Path(__file__).resolve().parents[1]),
        "serialization": 'json.dumps(coverage).encode("utf-8")',
        "missing_mode": "empty",
    }
    (outdir / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")
    print(f"{sum(r['status'] == 'ok' for r in records)}/{len(records)} cases generated")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("outdir", type=Path)
    args = parser.parse_args()
    # The installed native libraries crash in static destructors after extraction
    # through the real grid mapper. A fork worker finishes all Python writes but
    # avoids those native destructors. Its exit status still propagates to us.
    worker = multiprocessing.get_context("fork").Process(target=generate, args=(args.outdir,))
    worker.start()
    worker.join()
    sys.exit(worker.exitcode)


if __name__ == "__main__":
    main()
