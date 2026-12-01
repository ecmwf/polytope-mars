# Area output: MultiPoint (streaming base) vs MultiPointSeries (experimental branches)

Produced by `tools/measure_area_mps.py`. Experiment, not for merge. It compares the two **streaming** pipelines
(`PolytopeMars.extract_stream` into a file sink) for area features (bounding box, polygon) on the fake gribjump
(`polytope_mars.testing`): the base writes one MultiPoint coverage per (run, step, member); the experimental
branches write one MultiPointSeries coverage per (run, member) with all steps on `t`.

## Setup

| | |
| --- | --- |
| machine | Apple M1 Pro, 8 cores, 16 GiB, macOS 26.5.2 (arm64), APFS |
| Python | 3.11.9 (`/Users/maaw/covjsonkit/.venv311/bin/python`), numpy 2.4.6, orjson 3.11.9, pydantic 2.13.4 |
| BASE | polytope-mars `6e78942` + covjsonkit `0cee1e4`, `git archive` copies under `.../opencode/area-mps-baseline/{polytope-mars,covjsonkit}` (source hashes `446e32ea…` / `75104f9e…`) |
| EXPERIMENTAL | polytope-mars `/Users/maaw/polytope-mars` branch `feature/areamultipointseries` = `6e78942` **+ uncommitted diff** (`polytope_mars/`: 8 files, +231/-13, diff-stat hash `449a9aa2…`, source hash `fad6e9ea…`); covjsonkit `/Users/maaw/covjsonkit` branch `feature/areamultipointseries` = `0cee1e4` **+ uncommitted diff** (7 files, +601/-110, hash `fdb5f1d1…`, source hash `f6f8d506…`) |
| polytope (both sides) | `/Users/maaw/polytope`, `feat/numpy-leaf-values-pruned-get` @ `ee47a80` |

Every run is a fresh child process with `PYTHONPATH=<polytope-mars>:/Users/maaw/polytope:<covjsonkit>`,
`PYTHONHASHSEED=0`; the child asserts the `__file__` of `polytope_mars`, `covjsonkit` and `polytope_feature` lie below
the paths it was given and returns them (stored in the JSON with the commits, dirty flags and source hashes). The
versions that `importlib.metadata` reports for the packages are those of the stale editable-install metadata, not of the
imported code; paths, commits and source hashes are authoritative.

## Method

- **Requests** are identical on both sides (same dict, same fake axes, same seed: the fake's values are a deterministic
  function of path and grid index). Ensemble `type=pf`, `stream=enfo`, octahedral 1280 (`levtype=sfc`, or `pl` with
  levels 500/850), `date=20240101 time=0000`, steps `0,6,12,…` (6-hourly), members `1..n`. The fake's number axis is
  extended to 51 as requested (real `pf` has 1-50). Params: sfc `167` / `165/166/167`; pl `130` / `129/130/131`.
  EFAS scenarios: `local_regular`, `type=fc`, one param, steps `6,12,…`.
- **Sink**: the streamed bytes are written to a file and, in the same pass, fed to a streaming zlib compressor
  (gzip container, level 6) that only counts its output; a running CRC-32 checks that repeats and the two fragment
  sizes produce identical bytes (they did, in all 28 scenarios). Output files are deleted after each run.
- **Wall time**: the interval starts right before the first `next()` on `PolytopeMars.extract_stream` (the fake
  datacube and `PolytopeMars` are already built) and ends right after the sink file has been closed. The time spent
  inside that interval compressing and CRC-ing each chunk is **subtracted**; nothing else is. The compressor's final
  `flush()` happens after the interval ends, so it is in the gzip byte count but in no time. (The first full-matrix run
  subtracted that flush too, which understated its wall times by the few milliseconds of one flush, equally on
  both sides; fixed, see the note under Results.) Median of 3 repeats; the variants are interleaved repeat by repeat.
- **Memory**: `peak` is `ru_maxrss` of the child. It contains the ~180 MiB of imports and datacube set-up, so for
  small workloads it just reads ~190 MiB on both sides. **growth** is (peak of the process's current RSS sampled every
  20 ms during the request) - (RSS just before the request), median of 3; short spikes between samples can be missed,
  so it is a lower bound of the true peak growth.
- **Spill disk** (experimental only): a background thread (20 ms) sums the allocated bytes of the encoder's spill
  directory (`config["spill_dir"]`, set per run, removed after) and keeps the peak. Spill files are fully written, so
  allocated = apparent size. Every run ended with an empty spill directory (all 252 runs and the 24 probe runs).
- **Fragment size**: `max_fragment_bytes` is not a polytope-mars setting for covjson, so the child replaces
  `polytope_mars.api.get_encoder` (as `tests/test_area_mps_streaming.py` does) to build
  `CovjsonStreamEncoder(config, max_fragment_bytes=…)`. `exp` and `base` use the encoder's default (8 MiB); `exp256k` /
  `base256k` use 256 KiB. The output bytes of `exp` and `exp256k` are identical.
- **Scenarios** vary one factor at a time from a base point of 10 steps × 10 members × 1 param × sfc on two
  mid-sized regions, plus full-Europe runs (one member, to keep the output below ~500 MB), "realistic" combined
  cases, and two EFAS runs.

Scenario names are `<region>_<steps>s_<members>m_<params>p_<sfc|2pl>`. Regions (points per field on that grid):
`med_bbox` `[[50,0],[40,15]]` 15,336; `med_polygon` 8 vertices inside it, 13,305; `alps_bbox` `[[48,5],[45,11]]`
1,788; `alps_polygon` 1,560; `europe_bbox` `[[72,-25],[34,45]]` 222,960; `europe_polygon` (8 vertices of
`MEASUREMENTS.md`) 149,312 on O1280; `switzerland_bbox` (EFAS) 32,249.

## Results

> **Status of these numbers.** Final run, 1 Dec 2026: all 28 scenarios × 3 variants × 3 repeats (16.9 min), on the
> code **after** the reviewer fixes (covjsonkit spill-handle cleanup; polytope-mars one shared time-axis tuple per
> coverage, tensogram kept on MultiPoint) and **with** the corrected wall-time boundary described under Method.
> Sizes are identical to the first run; timings agree within noise.
> One-step rows show "1.000" because sizes agree to within 0.0001 % (raw) / 0.015 % (gzip), not because the
> documents are byte-identical.
> **Memory columns are inconclusive for the large coverages** (see Conclusion and Caveats): the base growth for the
> same request varied between 49 and 295 MiB across runs.

### Size and time (ratios are experimental / base)

`cov` = number of coverages. Output sizes are bytes of the document, MiB = 2^20.

| scenario | points | cov base / exp | raw MiB base | raw MiB exp | exp/base | gzip MiB base | gzip MiB exp | exp/base | wall s base | wall s exp | exp/base |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| med_bbox_10s_10m_1p_sfc | 15,336 | 100 / 10 | 79.7 | 30.1 | 0.378 | 12.3 | 3.7 | 0.301 | 0.48 | 0.28 | 0.59 |
| med_bbox_1s_10m_1p_sfc | 15,336 | 10 / 10 | 8.0 | 8.0 | 1.000 | 1.2 | 1.2 | 1.000 | 0.14 | 0.16 | 1.15 |
| med_bbox_40s_10m_1p_sfc | 15,336 | 400 / 10 | 318.7 | 103.8 | 0.326 | 49.4 | 12.0 | 0.243 | 1.71 | 0.82 | 0.48 |
| med_bbox_10s_1m_1p_sfc | 15,336 | 10 / 1 | 8.0 | 3.0 | 0.377 | 1.2 | 0.4 | 0.301 | 0.14 | 0.12 | 0.82 |
| med_bbox_10s_51m_1p_sfc | 15,336 | 510 / 51 | 406.2 | 153.2 | 0.377 | 63.0 | 19.0 | 0.301 | 1.96 | 1.06 | 0.54 |
| med_bbox_10s_10m_3p_sfc | 15,336 | 100 / 10 | 128.9 | 79.3 | 0.615 | 17.9 | 9.3 | 0.517 | 0.63 | 0.48 | 0.77 |
| med_bbox_10s_10m_1p_2pl | 15,336 | 100 / 10 | 165.1 | 60.6 | 0.367 | 24.3 | 7.4 | 0.305 | 0.77 | 0.37 | 0.49 |
| med_polygon_10s_10m_1p_sfc | 13,305 | 100 / 10 | 69.3 | 26.1 | 0.377 | 11.0 | 3.2 | 0.294 | 0.51 | 0.36 | 0.70 |
| med_polygon_1s_10m_1p_sfc | 13,305 | 10 / 10 | 6.9 | 6.9 | 1.000 | 1.1 | 1.1 | 1.000 | 0.21 | 0.22 | 1.06 |
| med_polygon_40s_10m_1p_sfc | 13,305 | 400 / 10 | 277.0 | 90.0 | 0.325 | 44.0 | 10.4 | 0.235 | 1.49 | 0.78 | 0.52 |
| med_polygon_10s_1m_1p_sfc | 13,305 | 10 / 1 | 6.9 | 2.6 | 0.377 | 1.1 | 0.3 | 0.294 | 0.22 | 0.20 | 0.92 |
| med_polygon_10s_51m_1p_sfc | 13,305 | 510 / 51 | 353.1 | 133.0 | 0.377 | 56.2 | 16.5 | 0.294 | 2.06 | 1.19 | 0.58 |
| med_polygon_10s_10m_3p_sfc | 13,305 | 100 / 10 | 112.0 | 68.8 | 0.614 | 15.8 | 8.0 | 0.506 | 0.67 | 0.57 | 0.84 |
| med_polygon_10s_10m_1p_2pl | 13,305 | 100 / 10 | 143.5 | 52.6 | 0.367 | 21.6 | 6.4 | 0.297 | 0.80 | 0.48 | 0.59 |
| europe_bbox_1s_1m_1p_sfc | 222,960 | 1 / 1 | 11.8 | 11.8 | 1.000 | 1.6 | 1.6 | 1.000 | 0.72 | 0.71 | 0.99 |
| europe_bbox_10s_1m_1p_sfc | 222,960 | 10 / 1 | 117.6 | 43.9 | 0.373 | 15.8 | 5.9 | 0.372 | 1.18 | 0.91 | 0.77 |
| europe_bbox_40s_1m_1p_sfc | 222,960 | 40 / 1 | 470.7 | 151.2 | 0.321 | 63.0 | 20.2 | 0.320 | 2.68 | 1.47 | 0.55 |
| europe_bbox_10s_1m_3p_sfc | 222,960 | 10 / 1 | 189.2 | 115.5 | 0.610 | 25.3 | 15.4 | 0.609 | 1.54 | 1.14 | 0.74 |
| europe_polygon_1s_1m_1p_sfc | 149,312 | 1 / 1 | 7.9 | 7.9 | 1.000 | 1.1 | 1.1 | 1.000 | 0.85 | 0.96 | 1.12 |
| europe_polygon_10s_1m_1p_sfc | 149,312 | 10 / 1 | 78.5 | 29.4 | 0.374 | 11.0 | 3.9 | 0.360 | 1.18 | 1.09 | 0.93 |
| europe_polygon_10s_1m_3p_sfc | 149,312 | 10 / 1 | 126.5 | 77.3 | 0.611 | 17.3 | 10.3 | 0.595 | 1.33 | 1.16 | 0.87 |
| alps_bbox_40s_51m_1p_sfc | 1,788 | 2,040 / 51 | 189.7 | 61.7 | 0.325 | 34.6 | 7.2 | 0.207 | 1.80 | 1.01 | 0.56 |
| alps_polygon_40s_51m_1p_sfc | 1,560 | 2,040 / 51 | 165.5 | 53.9 | 0.326 | 30.8 | 6.3 | 0.206 | 1.49 | 1.01 | 0.68 |
| alps_bbox_40s_10m_3p_2pl | 1,788 | 400 / 10 | 122.7 | 70.0 | 0.570 | 18.6 | 7.8 | 0.419 | 0.85 | 0.52 | 0.62 |
| med_bbox_10s_10m_3p_2pl | 15,336 | 100 / 10 | 263.3 | 158.8 | 0.603 | 35.4 | 18.5 | 0.522 | 1.12 | 0.82 | 0.73 |
| med_polygon_10s_10m_3p_2pl | 13,305 | 100 / 10 | 228.7 | 137.8 | 0.603 | 31.2 | 15.9 | 0.511 | 1.20 | 0.81 | 0.68 |
| switzerland_bbox_10s_1m_1p_sfc | 32,249 | 10 / 1 | 16.9 | 6.4 | 0.376 | 1.4 | 0.7 | 0.486 | 0.29 | 0.26 | 0.89 |
| switzerland_bbox_40s_1m_1p_sfc | 32,249 | 40 / 1 | 67.6 | 21.9 | 0.324 | 5.6 | 2.5 | 0.443 | 0.51 | 0.34 | 0.67 |

### Memory and spill disk

growth = sampled RSS peak during the request minus RSS before it (MiB); peak = `ru_maxrss` (MiB, includes ~180 MiB
of imports); spill = peak allocated size of the experimental spill directory (MiB; the same for both fragment
sizes).

| scenario | base growth MiB | exp growth MiB | exp256k growth MiB | exp/base growth | base peak MiB | exp peak MiB | exp256k peak MiB | exp spill MiB (def / 256k) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| med_bbox_10s_10m_1p_sfc | 15 | 18 | 13 | 1.22 | 170 | 175 | 170 | 1.2 / 1.2 |
| med_bbox_1s_10m_1p_sfc | 13 | 13 | 12 | 1.01 | 169 | 170 | 170 | 0.1 / 0.1 |
| med_bbox_40s_10m_1p_sfc | 16 | 25 | 15 | 1.61 | 171 | 189 | 170 | 4.7 / 4.7 |
| med_bbox_10s_1m_1p_sfc | 13 | 16 | 11 | 1.21 | 170 | 173 | 170 | 1.2 / 1.2 |
| med_bbox_10s_51m_1p_sfc | 17 | 19 | 15 | 1.17 | 172 | 177 | 170 | 1.2 / 1.2 |
| med_bbox_10s_10m_3p_sfc | 19 | 22 | 17 | 1.15 | 174 | 180 | 172 | 3.5 / 3.5 |
| med_bbox_10s_10m_1p_2pl | 18 | 25 | 16 | 1.44 | 173 | 185 | 171 | 2.3 / 2.3 |
| med_polygon_10s_10m_1p_sfc | 15 | 18 | 14 | 1.22 | 170 | 175 | 170 | 1.0 / 1.0 |
| med_polygon_1s_10m_1p_sfc | 13 | 13 | 12 | 1.00 | 169 | 170 | 170 | 0.1 / 0.1 |
| med_polygon_40s_10m_1p_sfc | 16 | 24 | 15 | 1.49 | 172 | 187 | 170 | 4.1 / 4.1 |
| med_polygon_10s_1m_1p_sfc | 13 | 15 | 12 | 1.16 | 169 | 173 | 170 | 1.0 / 1.0 |
| med_polygon_10s_51m_1p_sfc | 16 | 20 | 16 | 1.26 | 171 | 178 | 171 | 1.0 / 1.0 |
| med_polygon_10s_10m_3p_sfc | 19 | 22 | 18 | 1.17 | 174 | 179 | 173 | 3.0 / 3.0 |
| med_polygon_10s_10m_1p_2pl | 18 | 24 | 16 | 1.33 | 173 | 183 | 171 | 2.0 / 2.0 |
| europe_bbox_1s_1m_1p_sfc | 38 | 38 | 31 | 0.99 | 206 | 206 | 186 | 1.7 / 1.7 |
| europe_bbox_10s_1m_1p_sfc | 42 | 45 | 36 | 1.08 | 211 | 211 | 192 | 17.0 / 17.0 |
| europe_bbox_40s_1m_1p_sfc | 57 | 58 | 49 | 1.02 | 225 | 224 | 205 | 68.0 / 68.0 |
| europe_bbox_10s_1m_3p_sfc | 58 | 72 | 63 | 1.24 | 222 | 237 | 218 | 51.0 / 51.0 |
| europe_polygon_1s_1m_1p_sfc | 34 | 36 | 29 | 1.03 | 204 | 204 | 184 | 1.1 / 1.1 |
| europe_polygon_10s_1m_1p_sfc | 40 | 41 | 28 | 1.02 | 209 | 207 | 184 | 11.4 / 11.4 |
| europe_polygon_10s_1m_3p_sfc | 59 | 58 | 49 | 0.99 | 228 | 224 | 204 | 34.2 / 34.2 |
| alps_bbox_40s_51m_1p_sfc | 18 | 21 | 19 | 1.19 | 173 | 178 | 174 | 0.5 / 0.5 |
| alps_polygon_40s_51m_1p_sfc | 19 | 21 | 20 | 1.10 | 174 | 176 | 175 | 0.5 / 0.5 |
| alps_bbox_40s_10m_3p_2pl | 15 | 19 | 15 | 1.28 | 170 | 176 | 171 | 3.3 / 3.3 |
| med_bbox_10s_10m_3p_2pl | 26 | 32 | 23 | 1.27 | 181 | 192 | 178 | 7.0 / 7.0 |
| med_polygon_10s_10m_3p_2pl | 21 | 30 | 22 | 1.45 | 176 | 190 | 178 | 6.1 / 6.1 |
| switzerland_bbox_10s_1m_1p_sfc | 15 | 22 | 11 | 1.45 | 174 | 182 | 170 | 2.5 / 2.5 |
| switzerland_bbox_40s_1m_1p_sfc | 17 | 23 | 13 | 1.33 | 176 | 189 | 169 | 9.8 / 9.8 |

### Fragment size on the large coverages (separate probe, same method, 3 repeats)

The 223k-point rows above show large and, for the base, very variable growth (see Caveats: the same base request has
measured 49-295 MiB, so those rows are inconclusive). To see how the fragment size enters, the base was also run at
256 KiB (`--variants base,base256k,exp,exp256k`, 3 repeats):

| scenario | base growth | base256k growth | exp growth | exp256k growth | base peak | base256k peak | exp peak | exp256k peak |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| europe_bbox_10s_1m_1p_sfc | 114 | 34 | 75 | 37 | 284 | 205 | 245 | 207 |
| europe_bbox_40s_1m_1p_sfc | 198 | 42 | 89 | 59 | 381 | 212 | 260 | 229 |

(The base's growth in the 10-step row is 114 here and 168 in the full run: RSS of the base on these 223k-point
coverages varies by tens of MiB from run to run. This probe is not evidence for a base/experimental difference.)

## Conclusion

- **Size.** With one step the two layouts are *not* byte-identical (domain type, range `axisNames`/`shape` and
  metadata differ) but their sizes are equal to within 0.0001 % raw (+10 to +46 bytes in 7-12 MB) and 0.015 % gzip
  (the "1.000" ratios are rounded to three decimals). With ≥ 10 steps, the raw document is
  0.32-0.38× the base for one parameter (surface or two levels), and 0.57-0.62× with three parameters (surface, or
  3 params × 2 levels). Gzip shrinks further, 0.21-0.37× for one parameter (0.44-0.49× for the two EFAS cases, whose
  documents are small) and 0.42-0.61× for three: the repeated
  per-step domain (the composite's lat/lon arrays, ~2.3× the size of one step's values with one parameter, derived
  from the 10- and 40-step ratios) compresses
  well but not to nothing. The saving is independent of the member count (each member is its own coverage on
  both sides), and grows with steps and with fewer parameters: it is "domain once per coverage instead of once per
  step". Small regions with many coverages (alps, 2,040 coverages → 51) gain most in gzip (0.21).
- **Speed.** From 10 steps up the experimental pipeline is faster in every scenario: 0.48-0.93× the base wall time (final run)
  (typically ~0.5-0.6× with one parameter and ≥ 40 steps, ~0.75-0.85× with three parameters; the 0.93 and 0.82
  rows are 0.1-1.2 s runs, i.e. within noise). Extraction (slice, fake gribjump, assembly) is the same on both
  sides, so the gain is in encoding and writing.
  One-step scenarios are equal within noise (0.1-0.9 s runs: 0.94-1.25).
- **Memory.** For regions up to ~16k points the RSS growth is the same as the base within ±10 MiB (exp/base 0.8-1.5;
  runs vary by a few MiB). At the default 8 MiB fragment the experimental side sits 5-9 MiB higher at 40 steps and
  with levels (e.g. 30 vs 22 MiB) – the writer's range serialisation at coverage close (T3 finding, ~2.5× the
  fragment in transient copies); 256 KiB fragments remove it (20 vs 22 MiB, i.e. on par with the base). For the
  large coverages (149-223k points) this run measured the experimental side using *less* memory at the default
  (0.39-0.60× the base growth, 65-105 vs 152-191 MiB), but **that result is not reproducible**: an independent
  rerun of `europe_bbox_40s_1m_1p_sfc` (3 reps, same machine) gave base 49 MiB vs experimental 58 MiB growth
  (1.18×), and the base growth on these cases varies by tens of MiB between repeats (see Caveats). Treat the
  large-coverage memory comparison as **inconclusive** until it is measured on Linux with a reliable RSS reset;
  sizes, wall times and spill-disk figures reproduced (470.7 → 151.2 MiB raw, 63.0 → 20.2 MiB gzip,
  0.54-0.55× wall time). Re-measured with the corrected timing (3 reps): base 295, exp 91, exp256k 53 MiB growth,
  i.e. the base figure alone has now been 49, 191, 198 and 295 MiB for the same request, so no memory
  conclusion about large coverages follows from these runs in either direction.
  With 256 KiB on both sides the probe gave base 34-42 MiB and the experimental side 37-59 MiB, i.e. slightly
  above the base at 40 steps (+17 MiB; not diagnosed – it may be the spill read-back or the larger range), subject
  to the same run-to-run variance. What does hold is that the experimental side's own growth is reduced by the
  smaller fragment (e.g. 91 → 53 MiB at 40 steps), as the T3 diagnosis predicts.
- **Temp disk.** The spill peak is one coverage's values: points × steps × params × levels × 8 B (e.g. 223k × 40 ×
  8 B = 68 MiB; 223k × 10 × 3 × 8 B = 51 MiB), independent of the member count and of the fragment size, and
  zero for the base. At realistic sizes (a few MiB to ~70 MiB) it is small; one coverage at a time lives on disk and
  every run cleaned up fully. A request with a 12M-point whole-world grid × 40 steps × 3 params would need ~11 GB of
  temp space (extrapolated from the formula, not measured).

## Caveats

- The fake gribjump does no I/O, decoding or network: a whole run takes 0.1-3 s, so wall-time ratios
  are those of the CPU-bound pipeline; against real gribjump the speed ratio would move towards 1 (the
  absolute time saved stays).
- The base branch has no MultiPointSeries decoder, so the experimental documents were not decoded here; equality of
  values with the re-arranged base output is covered by T1/T2/T2b tests, not by this script.
- `max_fragment_bytes` is not configurable through the polytope-mars config for covjson (only for tensogram): the
  256 KiB runs replace the encoder factory in the child. The service's behaviour at 256 KiB would need that setting.
- Single machine, macOS (`ru_maxrss` and RSS accounting differ from Linux). The RSS growth of the large-coverage
  runs (149-223k points) is **not reproducible** here: the same base request has measured 49, 191, 198 and 295 MiB,
  so the large-coverage memory columns (and the fragment probe) must not be read as "experimental uses less (or
  more) memory"; only the small-region comparison (±10 MiB) and the spill-disk figures are stable. The 20 ms
  sampling of "growth" can miss short spikes (`peak` is exact but hides workloads below the ~180 MiB import floor).
  Wall times of 0.1-0.3 s scenarios are noisy; compare the larger ones.
- Members go to 51 on a fake `pf` axis (real `pf` has 50); only a few full-Europe cases with one member are run to
  stay under a few hundred MB per output; no multi-run (hindcast) or monthly cases.
- Experimental = the working tree of both repos with uncommitted T1/T2/T3 changes; rerun after committing to record
  clean commit hashes.

## Rerun

Total runtime of the full matrix (28 scenarios × 3 variants × 3 repeats = 252 child runs): **17.0 min** (1,019 s)
on the machine above; the fragment probe took ~1.5 min.

```
cd /Users/maaw/polytope-mars
PY=/Users/maaw/covjsonkit/.venv311/bin/python
$PY tools/measure_area_mps.py --json /tmp/area_mps_results.json            # everything, tables on stdout
$PY tools/measure_area_mps.py --list                                      # scenario names
$PY tools/measure_area_mps.py --only europe_bbox_40s_1m_1p_sfc --reps 3   # one scenario (~25 s)
$PY tools/measure_area_mps.py --only europe_bbox_10s_1m_1p_sfc --variants base,base256k,exp,exp256k
```

The JSON holds the machine, provenance (commits, dirty flags, source hashes), the per-run raw measurements, the
medians and the resolved package paths of every child. Paths of the checkouts are options (`--base-polytope-mars`,
`--base-covjsonkit`, `--exp-polytope-mars`, `--exp-covjsonkit`); `--workdir` is where per-run output and spill
directories are created (and removed).
