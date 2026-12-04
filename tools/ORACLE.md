# Local non-streaming oracle

This branch (`sa/oracle-harness`) is tooling only: **never merge it into develop**.
It starts at polytope-mars `eb488e8` (labels and SW/NE bounding boxes, before streaming),
copies the fake GribJump and golden runner from `bf75a36`, and uses develop's 35 case YAMLs.
The fake has a `values_flat` compatibility property for polytope develop and the ensemble
axis table needed by the newer EFAS case. Frame's missing abstract feature methods are supplied.

`gen_oracle.py` calls the old `extract -> retrieve_data -> Covjsonkit.from_polytope*` path.
It never calls the streaming encoder and never changes the legacy expectations.
Missing fields use the old oracle's **empty** reporting mode, not remote DataNotFound.
Serialization is exactly `json.dumps(coverage).encode("utf-8")` (default separators, no newline).
Outputs are `<outdir>/<case>.covjson`, `run-log.json` (including exception tracebacks), and
`provenance.json` (installed checkout paths, commit IDs, dirty flags, Python/polytope versions).
Generation is best-effort; inspect the run log, or run the audit, to detect missing cases.

## Run in the streaming-alignment workspace

```sh
source ~/work/code/polytope/streaming-alignment/env.sh
mkdir -p "$SA/venvs"
"$SA/mkvenv.sh" "$SA/venvs/oracle-fixes" \
  "$SA/wt/oracle-fixes/covjsonkit" "$SA/wt/oracle-fixes/oracle-pm"
cd "$SA/wt/oracle-fixes/oracle-pm"
"$SA/venvs/oracle-fixes/bin/python" tools/gen_oracle.py "$SA/oracle-out/v2"
"$SA/venvs/oracle-fixes/bin/python" tools/audit_golden.py --outdir "$SA/oracle-out/v2"
"$SA/venvs/oracle-fixes/bin/python" tools/audit_spec.py "$SA/oracle-out/v2"
```

Skip `mkvenv.sh` when the venv already exists. To select #132 instead (the added
spec/labels cases require integrated encoders and are expected to fail on #132):

```sh
"$SA/venvs/oracle-fixes/bin/python" -m pip install --no-deps -e "$SA/wt/oracle-fixes/covjsonkit-132"
"$SA/venvs/oracle-fixes/bin/python" tools/gen_oracle.py "$SA/oracle-out/v0-132"
"$SA/venvs/oracle-fixes/bin/python" tools/audit_golden.py --outdir "$SA/oracle-out/v0-132"
"$SA/venvs/oracle-fixes/bin/python" -m pip install --no-deps -e "$SA/wt/oracle-fixes/covjsonkit"
```

The audit re-extracts to recover source field IDs but checks the **saved bytes**.
It understands MultiPointSeries time-major rows and trajectory embedded time, and requires
valid time (not merely reference time). Missing files or mismatches give exit status 1.
A pattern may precede `--outdir`, e.g. `clmn_*`; `-v` gives range-level detail.

Both scripts perform extraction inside a Linux `fork` worker. In this environment direct
single-process runs finish writing but segfault during native-library static teardown.
A fork worker avoids that teardown and propagates extraction errors normally; no FDB is used.
The tools are local Linux tooling, not a portable server implementation.

## v2 additions

The original 35 cases are unchanged; 17 `spec_*.yaml` files add labels, MPS members
and levels, anoffset ce/ef/gf, overlap/holes, an antimeridian box and non-EFAS hindcasts.
Case-local `fake.axes` expresses otherwise unavailable field combinations. Bitmap-missing
grid indices express a requested point without data. Native all-None point retention
is separately pinned by covjsonkit unit tests.

`audit_spec.py` checks strict JSON, range cardinality, axes, mapping bounds and duplicate
cells, label order, null requested points, field/instant pruning, polygon overlap/hole
exclusion, and antimeridian locality. It writes `case-summary.json` for every case.

The oracle uses PR #124's polygon geometry (adapted only to pre-streaming polygonrules).
**Non-EFAS hindcast caveat:** the original old API merges time into hdate but its fake
grid configuration has no corresponding hdate merge, and it dispatches non-ce hdates
to plain `from_polytope`, bypassing #153. The local harness now keeps independent
hdate/time axes for timeseries hindcasts and dispatches them to `from_polytope_reforecast`.
This oracle-only routing repair exercises the required new rule, not the obsolete
old worker route. `spec_enfh_hindcast` checks two hdates × two times = four run coverages,
with Forecast date including time. No production streaming dispatch is changed here.