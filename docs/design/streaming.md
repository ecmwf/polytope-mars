# Streaming pipeline: developer guide

How `PolytopeMars.extract_stream` turns a request into bytes, how to add an output format, and how the pipeline is
tested. For the user-facing description see [Streaming](../user_guide/streaming.md); for the settings see the
[configuration reference](../user_guide/configuration.md); the numbers behind the design are in
[measurements](measurements.md).

## Overview

```
request ──► api.py ───────────────► RequestHeader ─► encoder.begin()      (held until first data)
 (parse, validate, estimates)
            extract.py: slice ─► prepare ─► coverage_plan ─► units ─► get_iter
                                                                         │ fields, one at a time
                                      field_stream.GroupAssembler ◄──────┘
                                                 │ complete group
                                                 ▼
                    CoordsBlock, ValuesBlock…, GroupEnd ─► encoder.encode_iter() ─► bytes (fragments)
                                                                          encoder.end() ─► last bytes
```

**Scope of the memory bounds.** Only the area features (`MultiPoint` domains, and `Trajectory` over `hdate`) are planned
against `limits.memory_budget_bytes` in extraction units. The other features (time series, position, vertical
profile, other trajectories) take the whole-tree path (`BlockExtractor._whole_tree_blocks`): one `datacube.get` of the
whole prepared tree, all its fields held at once, its size estimated for `timings` only and neither budgeted nor
split. On the writing side the covjson encoder streams `MultiPoint` and `Trajectory` over `hdate` and buffers the
other domains until `end()`; the tensogram encoder never buffers. See
[Streaming](../user_guide/streaming.md#what-is-bounded-and-what-is-not) for the user-facing statement.

The extraction loop knows nothing about output formats and the encoders know nothing about polytope. They meet
at the **block IR** (`polytope_mars/blocks.py`): plain data objects, so that an encoder in another package
(covjsonkit) can consume them structurally without importing polytope-mars.

## Output policy

The API resolves the server's `encoders.covjson.layout` once into an immutable `OutputPolicy` and
passes it in `RequestHeader.output_policy` to the planner, with the same layout explicitly passed to
covjsonkit. The server default is `spec`; historical producers without a policy retain `legacy`.
`RequestHeader.include_z` records actual vertical presence, not the number of levels. The header's
`layout` property exposes the resolved selection structurally without a covjsonkit import of PM.
Tensogram always selects the historical physical/time plan, independently of this CovJSON option.

The legacy Plan classes and `legacy_format.py` retain their formatting/grouping contract. Spec Plan
variants share physical group enumeration but use the scalar helpers in `spec_format.py`, valid UTC
times, normalized anoffset metadata, and distinct hdate+time run references. Spec hindcasts use
request-local independent date/hdate/time axis options; legacy slicing options do not change.

Spec area planning lives separately in `area_series.py`: one physical group per instant, with
explicit run/member series identity. CovJSON spec area headers set `extra.series_kind = "area"`
and domain `MultiPointSeries`; extraction dispatch uses that marker, never MPS domain type alone.
Groups are ordered run/member/time, finishing each active spill as soon as possible; the writer
replays polygons in request order.

Spec timeseries selects point `MultiPointSeries` from the requested identity count, not unique snapped
cells, and sets `extra.series_kind = "point"`. Its plan keeps levels together on the whole-tree point
extraction route. Covjsonkit assembles each logical member/run with a canonical lat/lon-sorted cell
dictionary, point-major levels, per-request mappings and typed labels. PointSeries/position/vertical-
profile tags expand in request order, including duplicates and null cells. Longitude remains compressed;
the shared tag reader and nearest-query retagging preserve exact request membership.

Spec point buffering is uncapped by default, like legacy collection buffering. Operators may set
`max_point_buffer_bytes` as a positive modeled-byte safeguard; unset/null disables refusal while
retaining the high-water estimate and cleanup on failure/abandonment. This does not make the producer's
earlier whole-tree get budget-bounded. Incrementally flushing each completed point coverage instead
of holding all coverages until `end()` is the follow-up needed to bound point encoder memory.
Combined cleanup releases both point buffers and area spill files. Tensogram adds minimal point
schema-2 identity metadata while retaining field-major grouping; area and trajectory messages
retain schema 1.

Final v3 golden bytes are imported from the independent non-streaming oracle for all 52 cases.
See `tests/golden/README.md`; never generate spec expected bytes from the stream.


## The block IR (`polytope_mars/blocks.py`)

All classes are frozen dataclasses.

**`RequestHeader`** — one per request, built from the parsed request alone (no datacube access), passed to
`encoder.begin`:

| field | meaning |
| --- | --- |
| `feature_type` | the request's feature type (`boundingbox`, `polygon`, `timeseries`, ...) |
| `domain_type` | `"MultiPoint"`, point/area `"MultiPointSeries"`, `"PointSeries"`, `"VerticalProfile"` or `"Trajectory"` |
| `time_axis` | which group-path key feeds the `t` axis: `"date"`, `"hdate"`, `"step"` or `"month"` |
| `parameters` | tuple of `ParamInfo(id, shortname, name, unit, description)` in emission order |
| `mars_metadata` | request keys common to all coverages, insertion order kept |
| `referencing_coordinates` | coordinate names of the collection's reference system and of every coverage's composite axis |
| `extra` | encoder-specific knobs (e.g. `{"pointseries_order": "series_major"}` for EFAS timeseries) |
| `request_inventory` | optional tuple of `(request index, label or None)` for point features and polygons, including unlabelled requests |
| `tag_sets` | request-local append-only list of immutable tag sets; coordinate blocks index entries already present, but the table need not be complete at `begin()` |

**`FieldGroup`** — one output coverage (for MultiPoint domains): `index` (0-based emission order), `path` (group-fixed
MARS keys), `t` (ISO-8601 `Z` datetimes for the coverage `t` axis, computed by polytope-mars), `params` (param ids of
the group in emission order), `levels` (levelist values, `()` when none), `n_points` (points per (param, level)) and
`mars_metadata` (per-coverage metadata exactly as the legacy encoders produced it).
For area series, additive defaults `coverage_key=None`, `series_times=()`, `time_index=0` preserve
historical producers. The spec plan supplies an explicit raw run/member key, a shared immutable
planned time tuple and each group's index in it. Instant `t` remains separate. Metadata omits step,
and sparse groups do not shorten the planned axis. `area_series.area_plan` wraps the existing spec
MultiPoint plan rather than changing any point writer or the Tensogram plan.
Point series separately carry `series_key=()` by default: the spec point plan supplies raw run/member/
extra-axis identity without consulting serialized metadata. These point and area fields are not
interchangeable. The combined encoder routes area blocks before any point-buffer accounting.

**`CoordsBlock(group, lat, lon, tag_ids=None)`** — the group's coordinates, two float64 arrays of `n_points`.
Optional int32 `tag_ids` has exactly one entry per coordinate pair and indexes `header.tag_sets`. It is read in
prepared coordinate order, concatenated/remapped across spatial nodes. Uniform ids are broadcast views rather
than a Python tag object per point. The spec area writer partitions by these ids, including overlaps.
Spec point writers use them for request identity/mapping. Tensogram schema 2 serializes point tags;
area Tensogram and legacy CovJSON retain their union output.

**`ValuesBlock(group, param, level, values)`** — one field: float64 array of `n_points`, NaN where missing; `level`
is one of `group.levels`, or `None` when `levels == ()`.

**`GroupEnd(group)`** — the group is complete.

**Ordering contract** (module docstring of `blocks.py`). Per field group:

```
CoordsBlock
for param in group.params, if it has data at one level at least:
    for level in group.levels (or [None] when group.levels == ()):
        ValuesBlock          (NaN at a level without data)
GroupEnd
```

A field is fetched whole and never split, so a group is one block of points per (param, level). A group with no data
at all emits no block. Groups are emitted in coverage order, and a group's blocks are consecutive (a group never
interleaves with another). Exception: a group fetched one field per call (it does not fit one call) lists every
*planned* param in `FieldGroup.params` and writes no `ValuesBlock` for a param without data; encoders must write
what they receive, not what `params` lists. Consecutive groups with equal `mars_metadata` and `levels` form one
coverage series for point features.

The tag reader (`spatial_node.point_tags`) uses per-point tables/accessors, never the node's union of tags.
Nearest queries are registered with their individual tags, matching `Polytope.retrieve`, so the backend can
retag the resolved cells correctly. Compression parity tests cover same-cell duplicates, neighbouring cells
on one latitude row, both HEALPix and octahedral grids, and overlapping/holed polygon selections. Longitude
compression is retained; `feature.uncompressed_axes()` is not needed for these cases with current polytope.
Prepared-tree accounting includes tag-id arrays, non-empty tag tables/labels and the request's remapped ids,
deduplicating shared backing buffers and table objects. It remains a storage measure, not total process RSS.

The CK `stream_area.AreaSeriesWriter` keeps only one run/member union, with a globally capped RAM
spill and fragmented temporary-file fallback. There is no mmap or composite text cache. PM reserves
the configured RAM cap, row descriptors, coordinates/tag/mask working storage and fragment buffers
in `UnitSizing`. Reordered area units conservatively price every Python field in the unit, avoiding
the old one-complete-group assumption under adversarial branch order. `end_iter()` finalizes the last
series without a whole-coverage join. The extraction generator owns `close()` in `finally`, including
on cancellation; encoders lacking these optional capabilities retain the old protocol.

## The encoder interface (`polytope_mars/encoders/base.py`)

`Encoder` is a `runtime_checkable` `Protocol`; encoders are implemented structurally, no subclassing:

```python
class Encoder(Protocol):
    content_type: str       # MIME type, e.g. "application/prs.coverage+json"
    file_extension: str     # without the dot, e.g. "covjson"
    def begin(self, header: RequestHeader) -> bytes: ...
    def encode_iter(self, block: Block) -> Iterator[bytes]: ...
    def end(self) -> bytes: ...
```

* One encoder instance encodes **one request**: `begin` once, `encode_iter` per block, `end` once. Any of them may
  yield or return `b""`.
* `encode_iter` returns the block's bytes as fragments, and an encoder should bound them so that its memory does not
  grow with the block. What an encoder actually bounds is its own to define: covjsonkit bounds the array text of
  the streamed domains (not its structural fragments, and not the buffered domains, which `end()` writes whole);
  `TensogramEncoder` bounds the raw value bytes behind one message. The iterator must be consumed completely and in
  order before the next block is encoded, because the encoder's state advances with it (`extract.py`
  does this in `BlockExtractor.stream`).
* Optional attributes the extraction loop reads: `max_fragment_bytes` (the fragment size; the unit sizing charges
  twice this value against the memory budget, `BlockExtractor._sizing`, default 8 MiB) and `n_coverages` (reported
  in `timings`).
* The opening bytes of `begin` are held back by `BlockExtractor.stream` and yielded with the first non-empty
  fragment.

Implementations: covjsonkit's `CovjsonStreamEncoder` (`covjsonkit.stream`; streams `MultiPoint` and `Trajectory`
over `hdate`, and buffers `PointSeries`, `VerticalProfile` and other `Trajectory` collections, arrays included, until
`end()`, because the legacy layout transposes them across field groups) and `polytope_mars/encoders/tensogram.py` (`TensogramEncoder`, its message layout is
specified in the module docstring).

## Adding an encoder

1. **Write the class** in `polytope_mars/encoders/<name>.py` (or in another package) satisfying `Encoder`. Take the
   settings as a dict in `__init__(self, config=None)`; read blocks by attribute (as `TensogramEncoder.encode_iter`
   does) rather than importing `polytope_mars.blocks` types. Bound every fragment.
2. **Register it** in `polytope_mars/encoders/__init__.py`: add a factory `_<name>(config) -> Encoder` and an entry
   in `_REGISTRY`. Import the encoder (and any optional dependency) *inside* the factory so that the extra package
   is needed only for that format; `get_encoder` raises `ValueError("Unsupported output format ...")` for names not
   in the registry and `supported_formats()` lists them. `get_encoder(format, config)` hands the factory the
   `encoders.<format>` section of the config as a dict (`_format_config`).
3. **Add its config** (if it has settings): a `ConfigModel` in `polytope_mars/config.py` and a field of
   `EncodersConfig`, with defaults; document the keys in the [configuration reference](../user_guide/configuration.md)
   and add the block to `example_config.json`. A key not declared in the model is dropped by validation, so it never reaches the encoder: declare
   every setting the encoder reads (as `max_fragment_bytes` is for covjson and tensogram).
4. **Optional dependency**: add an extra in `setup.py` (`extras_require`, as for `tensogram`) and raise an
   `ImportError` that says how to install it when the factory/encoder cannot import it.
5. **Test it**: run every golden case through it and compare records (see `tests/test_tensogram.py`, which decodes
   each case of the corpus and compares it with the CovJSON of the same request), and check the memory bound
   (fragment sizes) as `tests/test_streaming.py` does.
6. **Document** the format in the [user guide](../user_guide/streaming.md) (content type, extension, extra).

## The extraction loop

Modules in `polytope_mars/` and their role:

| module | role |
| --- | --- |
| `api.py` | `PolytopeMars`: `extract` (buffers the stream into a dict), `extract_stream` (parse, validate, choose the encoder, build the `RequestHeader`, run the pre-slice limit checks `_check_points_per_field` and `_check_tree_bytes`, return `BlockExtractor.stream`). Also builds the base shapes, sets `content_type`, `file_extension` and `timings`, and accepts a `datacube_factory` (a zero-argument callable returning the gribjump handle; default `pygribjump.GribJump()`), which is how tests inject the fake. |
| `extract.py` | `BlockExtractor`: the loop. `stream` yields encoder bytes; `_slice`, `_prepare` (also the exact tree-size check), `_plan`, `_multipoint_source` (units, `_refuse_field`), `_multipoint_blocks`/`_multi_group_unit`/`_single_unit`/`_field_units` (the three ways to fetch a group), `_whole_tree_blocks` (point features), `_group_blocks` (the block order contract), the `DataNotFound` fallbacks (`is_data_not_found`, `matched_no_field`), and the `timings` counters. The module docstring is the best entry point. |
| `coverage_plan.py` | Structural view of a prepared tree (`analyse_tree` -> `TreeInfo`, `Branch`) and one `Plan` subclass per legacy encoder method (`time_axis_role` picks it): enumerates the field groups (`GroupPlan`) in the legacy coverage order and computes each group's `t` and `mars_metadata`, without fetching data. |
| `spatial_node.py` | The only place that knows the array-backed spatial nodes of a prepared tree (`coordinates`, `indexes`, one result array per field): coordinates, point counts, gribjump range counts (`RangeCounts`), `tree_summary` (exact tree bytes). |
| `tree_units.py` | `plan_units`: greedy planning of extraction units (runs of consecutive groups of equal shape whose group-axis values form a cartesian product, within `GroupSpec.max_groups`); `unit_select` builds the `tree.prune(select=...)` argument. |
| `field_stream.py` | Consumption of a unit's fields one at a time: `lazy_unit_fields` over `datacube.get_iter` (keys rebuilt from the tree, item count checked), `GroupAssembler` (holds only incomplete groups and releases complete ones in plan order), `require_per_field_consumption` (refuses a datacube without `get_iter`). |
| `legacy_format.py` | Ports of covjsonkit 0.2.26's value formatting (datetime strings, step strings, referencing coordinates, metadata walkers), so output stays byte-identical to the legacy layout. Odd results are kept on purpose. |
| `limits.py` | Pre-slice estimates: `estimate_points_per_field` (area x grid density), `estimate_tree_bytes` (branching axes x points x `bytes_per_point_tree`), `tree_byte_limit` (explicit or half the budget), `format_bytes`. |
| `sizing.py` | `UnitSizing`: the memory model of one unit (gribjump buffer x safety factor, Python values of one group, twice the encoder's fragment size); `max_unit_groups`, `field_bytes`, `fits_field`. A pure function of request, config and tree: it never reads process memory. |
| `param_db.py` | Parameter metadata lookup (id, shortname, name, unit) from covjsonkit's `data/<param_db>/` files, giving `ParamInfo`. |
| `blocks.py`, `encoders/` | The IR and the encoders, above. |
| `config.py` | `PolytopeMarsConfig` with `encoders` and `limits`. |

Per request, `BlockExtractor.stream`:

1. builds nothing but `encoder.begin(header)` before any datacube work, and holds those bytes;
2. `_slice`: creates the datacube (`datacube_init_ms`), slices the request **once** (`slice_ms`);
3. area features (`MultiPoint`, and `Trajectory` over `hdate`): `_multipoint_source` -> `require_per_field_consumption`,
   `_prepare`, `_plan`, `_group_specs` (points and range counts per group, `max_groups` from `UnitSizing`), refuses a
   field that cannot fit (`_refuse_field`), then `_multipoint_blocks` runs `plan_units` and, per unit, one
   `get_iter` pass over the pruned tree (`tree.prune(select=unit_select(...))`); the assembler turns fields into
   groups; `_group_blocks` writes the blocks. A group that does not fit one call is fetched per (param, level)
   (`_field_units`). Other features (time series, position, vertical profile, other trajectories): `_prepare` and `_plan`
   without `require_per_field_consumption`, then one `datacube.get` of the whole prepared tree, cut into groups afterwards
   (`_whole_tree_blocks`); the budget is not applied and the call's estimate is only recorded;
4. feeds every block to `encoder.encode_iter` and yields each non-empty fragment (releasing the held opening bytes
   first), then `encoder.end()`, then fills `timings` and logs one INFO line.

When gribjump reports a whole call as `DataNotFound`, the unit is re-fetched in smaller pieces (see the module
docstring of `extract.py`), counted in `timings["n_fallbacks"]`.

### Invariants to keep

* **Output bytes do not depend on how the request is cut into units.** The planner may change unit sizes freely;
  the golden corpus and `tests/test_streaming.py` check this by running the same request with different limits.
* **No decision reads the process memory.** Estimates are pure functions of (request, config, tree); `max_rss_bytes`
  is reported, never used.
* **A field is never split**; for area features a field that cannot fit the budget is refused before any call. The
  whole-tree path of the point features has no such check.
* **Nothing is yielded before data**, except through the held-back `begin()` bytes, which are released with the first
  fragment: errors before the first data raise before any output.

## The testing kit (`polytope_mars/testing`)

Shipped with the package so that downstream code can reuse it; nothing in it runs at request time.

* **`fake_gribjump.py`** — `FakeGribJump`, an in-memory stand-in for `pygribjump.GribJump` that drives the real
  `FDBDatacube`. Axes come from a declared table (one dict or a list of sub-cubes); `extract` returns values that are
  a deterministic function of the path and grid index (`expected_values`: `field_id(path) * 1e5 + 1e-3 * index`;
  `decode_value` inverts it), so a value in the wrong place is detectable. Options: `missing` (partial MARS paths with
  no GRIB message), `missing_mode` (`"raise"`: like the remote gribjump, the whole call raises a `GribJumpException`
  with `DataNotFound`; `"empty"`: empty results), `nan_indices` (bitmap-missing points), `data` (override).
  Counters: `n_extract_calls`, `n_requests`, `n_values`, `fields`.
* **`configs.py`** — deployment-faithful configs: `GRIDS` (`efas_local_regular`, `octahedral_1280`, `healpix_1024`,
  `on_demand_extremes_dt`), `deployment_options(grid)`, `default_axes(grid)`, `fake_gribjump_config_dict(grid, request)`
  (the per-request config the fe-worker builds: `pre_path` from the request, date/time un-merged for climate-dt,
  class=ng and stream=efcl), `fake_gribjump_config`, `make_fake_gribjump`.
* **`golden.py`** — the golden-case runner: `load_case`, `build_fake`, `make_polytope_mars(case, fake, config_update)`
  (returns `(PolytopeMars, request)`, wired to the fake through `datacube_factory`), `run_case` (the buffered path),
  `run_case_dict` and `run_case_stream` (`b"".join(extract_stream(...))`).

Wiring a test by hand:

```python
from polytope_mars.api import PolytopeMars
from polytope_mars.testing import fake_gribjump_config_dict, make_fake_gribjump

fake = make_fake_gribjump("octahedral_1280")
config = fake_gribjump_config_dict("octahedral_1280", request)
config["limits"] = {"memory_budget_bytes": 200_000_000}
data = b"".join(PolytopeMars(config, datacube_factory=lambda: fake).extract_stream(request))
```

Tests of the pipeline (`tests/`): `golden/test_golden.py` (byte identity with the oracle), `test_streaming.py` (unit
invariance, format selection, limits), `test_tensogram.py` (tensogram vs CovJSON records), `test_missing_fields.py`
(`DataNotFound` handling), `test_tree_units.py`, `test_unit_sizing.py`, `test_tree_limits.py`, `test_field_stream.py`,
`test_fake_gribjump.py`, `test_stream_memory.py` (peak RSS of a large request, needs `tools/measure_memory.py`). The
streaming and golden tests need polytope-python >= 2.1.23 (`prepare`, `get_iter`, `prune(select=)`).
`tools/audit_golden.py` checks that every emitted value sits under the right param, time and step;
`tools/measure_memory.py` produces the numbers in [measurements](measurements.md).

### Adding a golden case

The golden corpus (`tests/golden/`) holds one YAML per request in `cases/` and the exact expected bytes in
`expected/` (the legacy oracle, never rewritten by tests) or `expected_fixed/` (cases that deliberately differ from
the oracle: `fixes: [n]`, regenerated with `pytest tests/golden --golden-regen`). **`tests/golden/README.md`
describes the case file format, how the oracle was generated and verified, the table of legacy defects fixed and
the legacy quirks kept; read it before adding or changing a case.** A deliberate change to the bytes is a fix: add
`fixes:`, regenerate `expected_fixed/`, and add it to the defect table in that README.
