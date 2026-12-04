"""Generate every golden case with the non-streaming encoders (no FDB)."""

import argparse
import json
import logging
import traceback
from pathlib import Path

from polytope_mars.testing.golden import load_case, run_case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("outdir", type=Path)
    args = parser.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    logging.disable(logging.CRITICAL)
    records = []
    cases = Path(__file__).resolve().parents[1] / "tests" / "golden" / "cases"
    for path in sorted(cases.glob("*.yaml")):
        target = args.outdir / f"{path.stem}.covjson"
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
    (args.outdir / "run-log.json").write_text(json.dumps(records, indent=2) + "\n")
    print(f"{sum(r['status'] == 'ok' for r in records)}/{len(records)} cases generated")


if __name__ == "__main__":
    main()