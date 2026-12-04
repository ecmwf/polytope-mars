# Configuration reference: `encoders` and `limits`

polytope-mars is configured with a `PolytopeMarsConfig` (a dictionary, or a JSON/YAML file in the default
locations, see the [README](../../README.md#example)). It has four sections: `datacube`, `options`, `encoders` and
`limits`. `datacube` and `options` are described in the README and in the polytope documentation; this page
documents every key of `encoders` and `limits`, which control how a request is encoded and how much memory it may
cost. The schema is `polytope_mars/config.py`; [example_config.json](../../example_config.json) is a complete example.

Every key has a default, so a config may leave any of them out. Sizes are **bytes** (not MB), counts are plain
integers, `null` means "off" or "use the derived value" where stated.

```json
{
    "encoders": {
        "covjson": {"param_db": "ecmwf", "layout": "spec", "max_fragment_bytes": 8388608,
                    "spill_memory_limit": 0, "max_point_buffer_bytes": null},
        "tensogram": {"max_fragment_bytes": 8388608, "compression": "zstd", "compression_level": null, "hash": "xxh3"}
    },
    "limits": {
        "max_polygon_points": 3600,
        "memory_budget_bytes": 1610612736
    }
}
```

For what the limits do to a request, and the error messages they give, see [Streaming](streaming.md).

## `encoders`

The section is named after the request's `format`: `encoders.covjson` configures `"format": "covjson"` (the
default), `encoders.tensogram` configures `"format": "tensogram"` (`polytope_mars/config.py:14-55`).

### `encoders.covjson`

| key | type | default | unit | what it does | when to change it |
| --- | --- | --- | --- | --- | --- |
| `param_db` | string | `"ecmwf"` | name | The parameter database that parameter ids, short names, long names and units are read from (covjsonkit's `data/<param_db>/`). `"ecmwf"` and `"dwd"` exist. An unknown name raises `Invalid param_db name` or `Unknown param_db`. | When serving DWD data. Note that `param_db` is also used to resolve parameter names for every format, not only CovJSON. |
| `layout` | `"legacy"` or `"spec"` | `"spec"` | policy | Full CovJSON compatibility switch, applied once to both coverage planning and serialization. `spec` uses longitude-first tuples, x/y/(z) axes, split reference systems, scalar ranges and valid UTC times (reference + step − anoffset for classes ce/ef/gf). Non-EFAS hindcasts use hdate + time as their run reference. `legacy` preserves the previous streaming bytes, including its time/metadata and grouping rules. Never a request key. | Use `legacy` only while migrating clients. It is planned for retirement after one release; the precise retirement release remains to be confirmed. Tensogram planning and output are unaffected. |
| `max_fragment_bytes` | integer, > 0 | `8388608` (8 MiB, covjsonkit's `DEFAULT_MAX_FRAGMENT_BYTES`) | bytes | Upper bound on the **array text** (coordinates and values) of each piece of a streamed domain (`MultiPoint`, area `MultiPointSeries`, and `Trajectory` over `hdate`); a piece always holds at least one point. The planner reserves **twice** this value for fragments. | Lower for smaller fragments and more extraction headroom; raise for fewer pieces. Rarely needed. |
| `spill_memory_limit` | integer, >= 0 | `0` (disk-only) | bytes | Total RAM cap for pending area-series values across all parameters/levels. On exceeding it the entire active run/member spill migrates to an unnamed temporary file. No memory mapping or composite text cache. Booleans, negative values, non-integers and `null` are rejected. Ignored by legacy layout and Tensogram. The whole configured cap is reserved before extraction-unit sizing. | Raise only with measured memory headroom to avoid disk for small series; zero is the safest setting for large requests. |
| `max_point_buffer_bytes` | integer, > 0, or `null` | `null` (unlimited) | modeled bytes | Optional refusal bound on the conservative retained-array/output model for spec point `PointSeries`, `VerticalProfile` and point `MultiPointSeries`. Includes coordinate/tag/index state, per-request scaffolding, retained values and Python/JSON expansion. Legacy, area CovJSON and Tensogram are not capped by this setting. | Set a measured deployment limit to refuse oversize point buffers before first output. The earlier whole-tree extraction allocation is **not** budget-bounded by it; it is not an RSS limit. |

In spec mode all area features use one MultiPointSeries per run/member/polygon, with level-major
composite coordinates and all planned valid times (missing steps are null rows). Coverage order is
run, member, then polygon request order; shared cells are duplicated per polygon and holes are excluded.
Labels are added only when supplied. The switch is a full compatibility policy, not a cosmetic
coordinate-order override.

Area values may need temporary disk: at most the selected **union** for one run/member, approximately
`8 × points × levels × times × present parameters` bytes. Overlap polygons replay the same spill, not
separate copies. Disk exhaustion propagates as an extraction error, never silently drops values.
Temporary storage uses the system temporary directory (`TMPDIR` if set); provision free disk and monitor
it. Files close on success, extraction/encoder errors and generator `close()`/finalization. A consumer
that stops reading must close the generator (for example with `contextlib.closing`).
The first output bytes wait until the first run/member is ready; remote service inactivity timeouts
must allow that extraction interval. `spill_bytes` reports total disk writes, `spill_bytes_max` the
largest active spill, in `PolytopeMars.timings`.

Spec point timeseries automatically use MultiPointSeries for more than one **requested identity**, even
when queries snap to one cell. Levels are point-major within one coverage per member/run. Coverage-level
`mars:pointCompositeIndices` preserves request order and duplicates; `mars:pointLabels` appears only with labels.
Single-point series, position and vertical profiles expand point tags in request order and retain null cells.

The point buffer model is reported as `timings.point_buffer_estimated_bytes_max` even with no limit; arrays
are released on completion/failure/consumer abandonment. No point disk spill is currently used. Only an
explicit operator limit enables refusal. The area-unit `limits.memory_budget_bytes` budget is not a
whole-request point budget. Incrementally flushing each completed point coverage, rather than holding
all coverages until `end()`, is the follow-up needed to bound point encoder memory.

What `max_fragment_bytes` does **not** bound (covjsonkit, `covjsonkit/stream.py` module docstring):

* the *structural* pieces are written whole whatever the value: the opening of the collection, the opening of a
  coverage with its metadata and `t` axis, range headers and closers, and the closing `referencing` and
  `parameters` (typically a few hundred bytes, more with long metadata);
* a streamed coverage with several levels keeps the coordinates of its group until its values start;
* the **buffered domains** (`PointSeries`, point `MultiPointSeries`, `VerticalProfile` and `Trajectory` other than over `hdate`: i.e.
  time series, position, vertical profile and most trajectories) keep every coverage, arrays included, and are
  written whole by the encoder's `end()` call, so the value has no effect on them;
* a value smaller than the text of one point is exceeded by one point per piece, and the arrays of the blocks
  themselves are held by polytope-mars, not by the encoder.

A smaller value therefore does not make the CovJSON output of those domains smaller in memory; use `tensogram` for
that. The value must be a positive integer: `0`, a negative number, a boolean or a non-integer is refused when the
configuration is validated (`encoders.covjson.max_fragment_bytes must be a positive number of bytes, got 0`).

### `encoders.tensogram`

Used only when the request has `"format": "tensogram"`; the `tensogram` package must be installed
(`pip install polytope-mars[tensogram]`).

| key | type | default | unit | what it does | when to change it |
| --- | --- | --- | --- | --- | --- |
| `max_fragment_bytes` | integer | `8388608` (8 MiB) | bytes | Upper bound on the **raw (uncompressed) value bytes** behind one tensogram message: an object (one tensor, or a slice of one) holds at most this many bytes, at least one value (8 bytes), and a message is closed before an object would take its raw data over the bound, so a tensor larger than that is written as several slices. Every domain is written this way, one message at a time. What the bound does **not** cover: the messages' metadata, framing and compression (the bytes actually yielded differ from the raw payload, and an incompressible payload plus its metadata can exceed the value), and the header and trailer messages, which hold no data objects and whose size follows the request (the parameter list, the MARS keys) and are never split. Each yielded fragment of `extract_stream` is one complete message. It is also the `fragment_bytes` term of the memory sizing: the planner reserves **twice** this value out of `limits.memory_budget_bytes`. Must be a positive integer (`max_fragment_bytes must be positive, got -5`; `max_fragment_bytes must be an integer number of bytes, got 'x'`; `0` falls back to the default). | Lower it to bound the encoder's memory more tightly (it buys the planner back room for larger extraction units); raise it for fewer, larger messages. Rarely needed. |
| `compression` | string | `"zstd"` | codec name | Compression tensogram applies to every data object. Any codec tensogram accepts, or `"none"` to store the float64 values raw. | `"none"` when the consumer cannot decompress, or to trade size for CPU. |
| `compression_level` | integer or `null` | `null` | codec level | Level for codecs that take one; `null` uses the codec's own default. | When tuning size against CPU. |
| `hash` | string or `null` | `"xxh3"` | algorithm | Integrity hash tensogram stores per data object. `null` skips hashing. | `null` to save a little CPU if the transport already guarantees integrity. |

Point features use Tensogram schema 2: typed `point_inventory` in the header, compact `point_tag_ids`
parallel to each latitude tensor fragment (using `point_offset`), and `point_tag_sets` in the trailer.
Numeric fields remain field-major float64 and labels are never float tensors. Identity metadata and
the inventory/table are not bounded by the numeric fragment limit. This schema is independent of
the CovJSON layout option; trajectories and areas retain schema 1.

Area Tensogram output remains field-major MultiPoint, independent of the CovJSON layout setting.
The internal coordinate blocks carry compact per-point polygon tags, but the existing Tensogram wire
schema does **not** serialize those identities. Overlaps therefore remain a union and labels cannot be
reconstructed from Tensogram alone. A versioned typed identity-table/decoder contract is a separate
follow-up; this change does not silently add float-valued identifiers or alter historical messages.

## `limits`

`limits` bounds what one request may cost (`polytope_mars/config.py:58-130`). Only `memory_budget_bytes` has to be
set per deployment; the other numbers are measured constants
([measurements](../design/measurements.md)) that you normally leave alone.

The memory limits apply by feature kind (see [Streaming](streaming.md#what-is-bounded-and-what-is-not)): the budget,
`max_fields_per_call` and `max_values_per_unit` plan the extraction units of **area features** (bounding box,
polygon, circle, frame, shapefile, and trajectories over `hdate`). **Point features** (time series, position, vertical
profile, other trajectories) are fetched with one call for the whole tree that these three do not apply to or split;
`max_tree_bytes` and `max_points_per_field` apply to every feature.

Without `memory_budget_bytes` an area-feature extraction still streams (one field group per `datacube.get`) but its
units are not sized against memory and no request is refused for not fitting. It is not "no limits": an explicit
`max_tree_bytes` or `max_points_per_field` still refuses requests, `max_values_per_unit` still refuses a single field
with more points than it (with the message `... more than the memory budget of None bytes`), and the other hard caps
still apply. The budget is what turns the planner's estimate of an extraction unit into a limit it plans against; the
estimate is a calibrated model, not a measurement of the process.

The pre-slicing estimates (`max_points_per_field`, the first check of `max_tree_bytes`) take the area of a bounding
box over the longitude interval(s) it actually selects, so a box that crosses the antimeridian (`west 170`,
`east -170`) is sized as the 20 degree wide box it is, and `axes` order does not matter. A box whose west and east
edges are the same longitude written differently (`west 350`, `east -10`) is a zero-width box: its area is 0, so it
has **no** estimate and neither limit refuses it before slicing (only the exact check after `prepare` applies).

### What a deployment sets

| key | type | default | unit | what it does | when to change it |
| --- | --- | --- | --- | --- | --- |
| `memory_budget_bytes` | integer or `null` | `null` | bytes | Memory one extraction unit (one `get_iter` pass or `datacube.get`) may cost, **as the planner estimates it**; area features only. The planner puts as many field groups into one call as fit; a request one *field* of which does not fit is refused (`One field of this request covers …`). When set, it also sets the default for `max_tree_bytes` (half of it), for every feature. `null`: one field group per call, no unit sized against memory. Point features ignore it (one whole-tree call, estimate reported only). | **Set it in every deployment.** Make it a *share* of the process memory, not all of it: the sliced tree, the encoder and the interpreter sit beside the unit it covers (measured: 1.5 GiB budget in a 3 GiB pod, peaks of 0.35-1.4 GB). `example_config.json` uses `1610612736` (1.5 GiB). Raise it for fewer gribjump calls, lower it if pods are killed for memory. |
| `max_points_per_field` | integer or `null` | `null` | grid points | Largest number of points one field of the request may cover, **estimated before slicing** from the feature's area (or its point count) and the grid density; bigger requests are refused at once. `null`: off. Not enforced where the estimate is unknown (trajectory, frame, shapefile, irregular grids, a pole-to-pole box); for a time series, position or vertical profile it counts the points requested. | To refuse oversized areas with a clear message up front, rather than after slicing. |
| `max_tree_bytes` | integer or `null` | `null` | bytes | Bytes the request tree itself may cost (it is resident for the whole request). Checked twice: estimated before slicing from the branching axes, and measured exactly after `prepare`. `null`: **half of `memory_budget_bytes`** when that is set, otherwise off. | Rarely; set it explicitly to change the tree/extraction split of the budget. Requests with many separate dates and times on a merged date/time axis are the ones it refuses. |
| `max_polygon_points` | integer | `3600` | vertices | Maximum number of vertices over all polygons of a polygon request (`Number of points N exceeds the maximum of M`). | To allow more detailed polygons. |

### Sizing constants

For area features, the unit sizing (`polytope_mars/sizing.py`) plans a unit of `k` field groups when

```
buffer_gribjump(unit) x safety_factor
  + bytes_per_value x live Python values
  + 2 x max_fragment_bytes of the encoder
  + area-series live storage (spec only)        <=  memory_budget_bytes
```

with `buffer_gribjump = n_fields x (8 x n_points + n_points / 8 + bytes_per_range x n_ranges)`. These keys tune
that arithmetic. They are measurements, not policy: change them only after re-measuring
(`python tools/measure_memory.py calibrate`).

For spec area series, live storage reserves `spill_memory_limit`, 48 bytes per horizontal point
(retained coordinates/tag ids, polygon masks and working copies), and 256 bytes per planned field row
of the largest active run/member (spill descriptors). There is no composite cache. Reordered series
units conservatively price **all fields in the unit** as live Python values, rather than assuming one
complete group: adversarial branch order can keep several incomplete groups in `GroupAssembler`.
The request tree has its separate limit, as before. The model is not a total-process RSS cap; interpreter,
native libraries and allocator overhead still require deployment headroom.

| key | type | default | unit | what it does | when to change it |
| --- | --- | --- | --- | --- | --- |
| `bytes_per_value` | integer, > 0 | `32` | bytes per value | Measured Python-side peak per value held at once (the result arrays plus the float64 copy handed to the encoder). | After re-calibrating with a different polytope-feature or covjsonkit. |
| `bytes_per_range` | integer, > 0 | `96` | bytes per range | What one gribjump index range costs in an `ExtractionResult` (two vector headers plus two allocations). | After a gribjump change to its result layout. |
| `bytes_per_point_tree` | integer, > 0 | `40` | bytes per point | Per point cost of one spatial sub-tree used to estimate `max_tree_bytes` before slicing (24 B/point resident after `prepare` plus slicer transients). | Only with new measurements. |
| `safety_factor` | number, > 0 | `1.5` | multiplier | Applied to the estimated gribjump buffer of a unit, and to nothing else. | Raise for more headroom (smaller units, more calls); lower once real-gribjump measurements allow. |
| `max_values_per_unit` | integer > 0 or `null` | `256000000` | values | Hard cap on the values of one extraction unit of an area feature, independent of the budget (~2 GB of gribjump buffer at 8 B/value). A backstop, not a planner. A single field with more points than this is refused. `null`: off. Not applied to point features. | Lower it if gribjump struggles with very large calls. |
| `max_fields_per_call` | integer, > 0 | `1024` | fields | Hard cap on the fields of one extraction unit of an area feature (a coverage with more fields than this is fetched one field per call); keeps the request list gribjump has to parse (and the pruned tree) bounded however large the budget is. Not applied to point features. | Lower it if gribjump's cost per call grows faster than linearly with its request list. |

Validation (`polytope_mars/config.py:113-130`): the four `bytes_*`/`safety_factor` keys must be positive numbers
(`limits.bytes_per_value must be positive, got 0`), `max_values_per_unit` and `max_tree_bytes` positive or `null`,
`max_fields_per_call` positive. An invalid config raises when `PolytopeMars` is created.

## Choosing a budget

1. Take the memory of the process that runs polytope-mars and leave a share for the sliced tree, the encoder, the
   interpreter and gribjump's client libraries (the measured deployment sets a 1.5 GiB budget in a 3 GiB pod). Set
   `memory_budget_bytes` to the rest.
2. Leave `max_tree_bytes` at `null`: it then follows the budget (half of it).
3. Run representative requests and read `PolytopeMars.timings` afterwards
   (`max_rss_bytes`, `estimated_unit_bytes_max`, `tree_bytes`, `n_units`; see [Streaming](streaming.md)). The peak RSS
   should stay well under the process limit; for area features `estimated_unit_bytes_max` stays under the budget by
   construction. For point features it is only a report of the one whole-tree call: watch it, and `max_rss_bytes`,
   to see whether such requests fit the process.
4. If requests are refused with `One field of this request covers …`, the budget cannot hold one field: raise
   it, or ask users for smaller areas.
