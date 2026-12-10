# Streaming extraction

polytope-mars produces its result as a **stream**: the output document is written piece by piece while the data
is fetched. For **area features** (bounding box, polygon, circle, frame, shapefile, and trajectories over `hdate`
data) this makes the memory a request needs depend on the size of *one extraction unit*, not on the size of the whole
answer, and a deployment can set a budget (`limits.memory_budget_bytes`) that the planner sizes the units against.
**Point features** (time series, position, vertical profile, and trajectories that are not over `hdate`) are fetched
with one call for the whole request and are *not* bounded in this way; see [What is bounded, and what is not](#what-is-bounded-and-what-is-not).

This page explains how the extraction works, what you call, what the errors mean, and what changed in the output
compared with the previous (non-streaming) release. The settings are in the
[configuration reference](configuration.md); the code is described in the
[developer guide](../design/streaming.md).

## Why

Before streaming, polytope-mars built the whole answer as one Python object tree and serialised it. For a request
of 6.3 million values (an EFAS Danube bounding box, ten steps) that peaked at about 5.2 GB; the streaming path
handles the same request with about 160 MB of growth (see [measurements](../design/measurements.md)). For area
features a request is no longer "too big to encode": it is extracted in units sized against the memory budget and
written in pieces, and a request one field of which cannot fit the budget is refused *before* any data is fetched,
with a message saying what to change. What this does and does not guarantee is spelled out below.

## What is bounded, and what is not

The guarantees differ by feature kind (how the data is fetched) and by output (how it is written). "Estimate" below
means the planner's model (`polytope_mars/sizing.py`), which is calibrated on measurements; it is never checked
against the real process memory.

### Fetching: by feature kind

| feature | domain | how it is fetched | what bounds memory |
| --- | --- | --- | --- |
| `boundingbox`, `polygon`, `circle`, `frame`, `shapefile` | `MultiPoint` | extraction units of consecutive coverages, one `get_iter` pass each; a coverage that does not fit one call is fetched one parameter and level at a time (`extract.py:347-350`, `_multipoint_source`) | the planner keeps the **estimated** peak of every unit within `limits.memory_budget_bytes`, within the hard caps `limits.max_fields_per_call` and `limits.max_values_per_unit`; one field is never split, and a request one field of which does not fit is refused before any data call |
| `trajectory` over `hdate` data (`class=ce`) | `Trajectory` | the same as the area features (`extract.py:347-350`) | the same |
| `timeseries`, `position` | `PointSeries` | **one `datacube.get` of the whole prepared tree**, which is then cut into coverages (`extract.py:351-354`, `_whole_tree_blocks` at `:846`) | only the tree and points-per-field limits (below), not the budget |
| `verticalprofile` | `VerticalProfile` | the same single call | the same |
| `trajectory` not over `hdate` | `Trajectory` | the same single call | the same |

For point features the size of the call is estimated, but **only for reporting** (`estimated_unit_bytes_max`,
`extract.py:815-844`): `memory_budget_bytes`, `max_fields_per_call` and `max_values_per_unit` are not applied, the
call is never split by size and a request is never refused because of it. All the fields of the call (parameters ×
levels × dates, steps, members × points) are held in memory at once, together with the tree. What does apply to
point features, as to every feature: `limits.max_tree_bytes` (estimated before slicing and measured after
`prepare`), and `limits.max_points_per_field` where the points can be counted (time series, position, vertical
profile). Keep the number of dates, steps, members, parameters and levels of such requests reasonable (they are
expected to be small); there is no limit on that number.

For area features, in addition:

* the budget is an input to the **estimate** of one unit (gribjump's buffer times `limits.safety_factor`, the values
  of one coverage on the Python side, and twice the encoder's fragment size); it is a share of the process memory,
  not a cap on it: the sliced tree (bounded by `limits.max_tree_bytes`, which defaults to half the budget when the
  budget is set and is otherwise off), the encoder and the interpreter are beside it;
* without a budget a unit is one coverage and nothing is refused on memory grounds; only the hard caps apply
  (`max_values_per_unit`: a single field with more points than the cap is refused);
* gribjump holds the whole result of a call until the call ends, which the estimate includes.

### Writing: by output format

| output | which domains are written as the blocks arrive | which are held until the end |
| --- | --- | --- |
| `covjson` | `MultiPoint` and `Trajectory` over `hdate` | `PointSeries`, `VerticalProfile` and `Trajectory` not over `hdate`: covjsonkit keeps every coverage, arrays included, and writes the whole collection in its `end()` call. Their memory grows with the whole output, and the output arrives in one piece at the end |
| `tensogram` | every domain: coverages are written in extraction order, one message at a time | nothing |

For a streamed covjson domain, `encoders.covjson.max_fragment_bytes` bounds the **array text** (coordinates and
values) of each yielded piece, with at least one point per piece. It does **not** cap the structural pieces (the
opening of the collection, the opening of a coverage with its metadata and `t` axis, range headers and closers, the
closing `referencing` and `parameters`), and a coverage with several levels keeps the coordinates of its group until
its values start. For tensogram, `encoders.tensogram.max_fragment_bytes` bounds the raw (uncompressed) value bytes
behind one message; see the [configuration reference](configuration.md#encoderscovjson).

In short: **area features** are planned against the budget and written in bounded pieces; **point features** are
fetched in one call and, as CovJSON, written at the end; as tensogram they are fetched in one call and written
message by message. Everything else about memory (the tree, the interpreter, gribjump) is outside these bounds.

## `extract()` and `extract_stream()`

```python
from polytope_mars.api import PolytopeMars

pm = PolytopeMars(config)

# 1. Streaming: yields bytes, one fragment at a time
with open("result.covjson", "wb") as out:
    for fragment in pm.extract_stream(request):
        out.write(fragment)
print(pm.content_type, pm.file_extension)   # application/prs.coverage+json covjson

# 2. Buffered: the whole document as a dict (CoverageJSON only)
coverage = pm.extract(request)
```

* `extract_stream(request)` returns an iterator of `bytes`. The request is parsed and validated before it
  returns, so a malformed request raises immediately. After the call, `pm.content_type` and `pm.file_extension`
  describe the output (they are `None` before the first `extract_stream`).
* `extract(request)` is the compatibility API: it reads the whole stream and returns it as a dict, so it holds
  the entire document in memory. It gives the same bytes:
  `json.dumps(pm.extract(r)).encode() == b"".join(pm.extract_stream(r))`. It only works for the `covjson` format;
  a binary format such as `tensogram` must be read with `extract_stream`.
* Use `extract_stream` wherever the result can be written, sent or spooled in pieces. Use `extract` only for
  small results or interactive use.

An exception raised **after** the first bytes were yielded leaves a truncated document: treat any exception from
the iterator as a failed request and discard what was written. The checks listed under [Errors](#errors) all
raise before the first byte.

## Output format: the `format` key

The top-level `format` key of the request selects the encoder. It is optional.

| `format` | output | content type | file extension | needs |
| --- | --- | --- | --- | --- |
| `covjson` (default) | CoverageJSON | `application/prs.coverage+json` | `covjson` | nothing extra |
| `tensogram` | a stream of [tensogram](https://github.com/ecmwf/tensogram) messages (binary, zstd-compressed float64) | `application/vnd.ecmwf.tensogram` | `tgm` | `pip install polytope-mars[tensogram]` (tensogram >= 0.24.0) |

```python
request = {
    "class": "od", "stream": "oper", "type": "fc", "date": "20240101", "time": "00:00:00",
    "levtype": "sfc", "expver": "0001", "domain": "g", "param": "167", "step": "0/to/12",
    "format": "tensogram",
    "feature": {"type": "boundingbox", "points": [[-1, -1], [1, 1]]},
}
for message in PolytopeMars(config).extract_stream(request):
    ...                                      # each fragment is one complete tensogram message
```

* Any other value raises `ValueError`: `Unsupported output format 'x'; supported formats: covjson, tensogram`
  (`polytope_mars/encoders/__init__.py:58`). The values are exact; `application/json+covjson` is not accepted.
* Without the `tensogram` package, a `tensogram` request raises `ImportError`: `The 'tensogram' output format needs
  the tensogram package: pip install tensogram` as soon as the stream is first read (before any bytes).
* The tensogram stream is a header message, one or more messages per coverage (coordinates and one values tensor
  per parameter and level) and a trailer message with the counts. Read it with
  `tensogram.iter_messages(data)`; the message layout is specified in the module documentation of
  `polytope_mars/encoders/tensogram.py`. It is typically 8-30 times smaller than the CoverageJSON of the same
  request.
* The tensogram output is already compressed; it should be served without HTTP content encoding.

## How a request is processed

1. **Parse and validate.** The request is checked, the feature is built, the parameter table and the metadata of
   the whole response are worked out from the request alone (`PolytopeMars._prepare_extraction`). Unknown
   formats and requests that are obviously too large (below) are refused here, before the datacube is touched.
2. **One slice.** The request is sliced once into a tree of the points it needs. The tree is what makes the
   memory cost of a request: it is held for the whole request and measured after `prepare`.
3. **Prepare.** The tree is put into its final point order and each spatial sub-tree is folded into one compact
   array-backed node; coordinates, grid indexes and the number of gribjump ranges per field are known exactly
   from here on. The exact tree size is checked against `limits.max_tree_bytes`.
4. **Plan the coverages.** The coverages (field groups) are enumerated in the same order as before streaming.
5. **Extract.** *Area features* (bounding box, polygon, circle, frame, shapefile; and trajectories over `hdate`):
   consecutive coverages are fetched together in one *extraction unit*: the largest run whose estimate fits
   `limits.memory_budget_bytes`, with the hard caps `limits.max_fields_per_call` and `limits.max_values_per_unit`.
   Without a budget a unit is one coverage. A coverage whose fields do not fit one call together is fetched one
   parameter and level at a time. A single **field is never split**: if one does not fit the budget the request is
   refused. *Point features* (time series, position, vertical profile, and trajectory except over `hdate`) are
   fetched with **one call for the whole tree**; the budget does not apply to it (see
   [What is bounded, and what is not](#what-is-bounded-and-what-is-not)).
6. **Write.** For area features the fields arrive one at a time (`get_iter`); a coverage is encoded and written as
   soon as all its fields have arrived, and its memory is released. For point features the coverages are cut from the
   one result afterwards. The encoder yields each block as fragments (CovJSON: array text of at most
   `max_fragment_bytes`; tensogram: one message each); CovJSON holds the point-feature domains until the end.

The opening bytes of the document are handed on **with the first data**, not before. A consumer that opens its
output on the first chunk therefore sees nothing until the slice and the first gribjump call are done, and a
request refused before any data produces no output at all.

**Missing fields.** If gribjump has no message for a field, it is left out: a parameter with no data in a
coverage is not written, a missing level inside a parameter that has data is `null`, and a coverage with no data
is skipped. If gribjump reports missing data for a whole call (`DataNotFound`), the call is retried in smaller
pieces so that the fields that exist are kept; this costs extra gribjump calls only when data is missing. A
request where every field is missing gives an empty CovJSON collection (tensogram: a header and a trailer
message with no coverage).

### What an operator can observe

After a request, `pm.timings` holds the phase durations (milliseconds) and counters of the last extraction
(`polytope_mars/extract.py`, `BlockExtractor.stream`):

| key | meaning |
| --- | --- |
| `datacube_init_ms`, `slice_ms`, `prepare_ms` | time to create the datacube, slice the request, prepare the tree |
| `first_byte_ms` | time from `extract_stream` to the first yielded byte |
| `get_ms`, `get_ms_max`, `encode_ms` | time in gribjump calls (total, slowest unit) and in the encoder |
| `n_groups` | field groups the extraction emitted blocks for (counted as they are emitted, whichever the output domain) |
| `n_coverages` | coverages the encoder wrote, as the encoder counts them (`encoder.n_coverages`; the same as `n_groups` when the encoder has no such count). For the buffered CovJSON domains (`PointSeries`, `VerticalProfile`, `Trajectory` not over `hdate`) the coverages are formed from the groups by the encoder and counted when it writes them, so it can differ from `n_groups`; for tensogram it counts the coverages it opened |
| `n_units`, `groups_per_unit_max`, `fields_per_unit_max` | gribjump calls timed as units (one per `get_iter` pass or `get`), the most groups and the most fields one unit held |
| `n_gribjump_calls`, `n_fallbacks`, `n_missing_fields` | gribjump `extract` calls, retries after `DataNotFound`, fields found missing |
| `tree_bytes` | exact bytes of the prepared tree (what `max_tree_bytes` is checked against) |
| `estimated_unit_bytes_max` | the planner's largest unit estimate (compare with `memory_budget_bytes`); for a point feature it is the estimate of its one whole-tree call, **reported only** |
| `max_rss_bytes` | peak resident memory of the process so far |

The same figures are logged at INFO level in one line per request. The planner never reads the process memory: the
estimate is a pure function of the request, the config and the prepared tree, and `max_rss_bytes` is there so
logs can be held against it.

## Errors

These are the errors added by streaming and the limits, with the exact wording. All are `ValueError` unless noted
and all are raised before any output bytes.

| when | message | what to do |
| --- | --- | --- |
| `limits.max_points_per_field` set; the estimated points of one field (area × grid density, or the number of points of a time series, position or vertical profile) are above it (raised from `extract_stream` itself, `polytope_mars/api.py:248`) | `The requested <feature> covers about <N> grid points per field, more than the limit of <L>; request a smaller area` | Request a smaller area |
| the tree estimated from the branching axes is above `limits.max_tree_bytes` (or half the budget), before slicing (`api.py:278`) | `The request tree alone would need about <size> (<shape>), more than the limit of <limit>; request fewer dates and times per request` (or `...; request a smaller area` when the request has one branch) | Request fewer dates and times per request, or a smaller area |
| the exact tree size after `prepare` is above that limit (`extract.py:477`) | `The request tree holds <N> grid points in <B> separate branches and costs <size>, more than the limit of <limit>; request a smaller area, or fewer dates and times per request` | As above |
| area features only: one field does not fit `memory_budget_bytes` (`extract.py:575`) | `One field of this request covers <N> grid points and needs about <M> MB to extract, more than the memory budget of <budget> bytes; request a smaller area` | A smaller area, or a larger budget |
| unknown `format` (`encoders/__init__.py:58`) | `Unsupported output format 'x'; supported formats: covjson, tensogram` | Use one of the listed formats |
| `tensogram` requested, package missing (`ImportError`, `polytope_mars/encoders/tensogram.py:367`) | `The 'tensogram' output format needs the tensogram package: pip install tensogram` | `pip install polytope-mars[tensogram]` |
| area features only: the datacube cannot deliver fields one at a time (`RuntimeError`, `field_stream.py:56`, checked in `extract.py:557`) | `<DatacubeClass> has no get_iter(): feature extraction needs a polytope-feature that delivers a unit's fields one at a time; upgrade polytope-python` | Install the [required versions](#required-versions) |
| polygon with more vertices than `limits.max_polygon_points` (`features/polygon.py:15`) | `Number of points <N> exceeds the maximum of <M>` | Simplify the polygon |

Sizes in these messages are shown as `8.3 GB`, `412 MB`, `3.4 kB` (`polytope_mars/limits.py:format_bytes`).
`limits.memory_budget_bytes`, `limits.max_points_per_field` and `limits.max_tree_bytes` are `null` by default; a
`null` limit never refuses a request (`max_tree_bytes` then follows the budget when that is set). A single field with
more points than `limits.max_values_per_unit` (256 million by default) is refused by the same "One field of this
request" check, whatever the budget; with no budget its message reads `memory budget of None bytes`.
The estimates only know what the request string and the grid tell them: `ALL` counts as one value, and the points of
a field cannot be estimated for trajectories, frames, shapefiles and irregular grids, so the pre-slice limits do not
apply to those; the exact check after `prepare` is the backstop for the tree.

## What changed in the output

By default the output **keeps the legacy covjsonkit 0.2.26 layout**: the same keys, the same coverage order, the
same quirks (space-separated datetimes on climate-dt/ng polygon and timeseries, integer `realization`, the
`referencing` systems per feature). A golden corpus of 35 cases checks that the stream is byte-identical to what
the previous release produced (`tests/golden/README.md`), except where a legacy defect was fixed on purpose:

* **`NaN` is now `null`.** Values the datacube reports as missing used to be written as bare `NaN` tokens, which
  are not valid JSON; they are now `null`. Nothing else changes.
* **Collection `parameters` lists only the parameters present.** The collection's `parameters` object now lists
  the parameters that some coverage holds data for (in request order), instead of every requested parameter.
  A collection with no coverage has `"parameters": {}`.
* **A request where every field is missing gives an empty collection** instead of `ValueError("No data was
  returned.")` (reforecast data).
* **Fixed defects:**
    * a missing last date no longer empties the collection (`"coverages": []`): the dates that have data are
      returned, and a date with no data has no coverage;
    * a parameter that is missing from a coverage no longer appears there as an all-`null` range, and, on
      climate-dt, a missing field no longer shifts the values of the other parameters;
    * `frame` requests work on EFAS (they raised `TypeError`);
    * climate-dt `position` requests work (they raised `TypeError`): one PointSeries coverage per (point,
      date-time);
    * clmn `verticalprofile`: every coverage holds the three levels of its own month (levels used to come from
      different (year, month) fields);
    * clmn `trajectory`: one coverage of the whole trajectory, instead of the trajectory repeated once per
      (year, month).
* **Ordering of some coverages.** Reforecast MultiPoint coverages with several levels list their composite tuples
  levels-outer like every other MultiPoint coverage; in point features, an instant whose parameters are all
  missing is left out of its series, and a parameter missing at some instants of a series gets `null` there;
  position coverages of multi-level, multi-number requests are ordered (point, date, number, level).

The full table of fixed defects, with the case that pins each, is in
[`tests/golden/README.md`](../../tests/golden/README.md).

### Spec layout

A request can ask for the spec-compliant CovJSON layout with `"layout": "spec"` (or `"legacy"`) **inside its
`feature` dictionary**; a request without the key uses the server option `encoders.covjson.layout`, whose default is
`legacy` (see the [configuration guide](configuration.md)). The key applies to `"format": "covjson"` only (Tensogram
ignores it), and anything but `"spec"` or `"legacy"` is refused with `ValueError: feature.layout must be 'legacy' or
'spec'`. It is not a top-level request key.

```json
{"feature": {"type": "boundingbox", "points": [[50, 7], [51, 8]], "layout": "spec"}, "...": "..."}
```

The spec layout applies to every feature type: longitude-first composite tuples, `x`/`y`(/`z`) axes, split
reference systems, scalar ranges and valid UTC times (see the `layout` option). Area features (`boundingbox`,
`polygon`, `circle`, `frame`, `shapefile`) are written as a plain streamed `MultiPoint`; time series of several
points are written as a `MultiPointSeries`. The vertical axis `z` is present when the request has a `levelist`
or the feature has a `levelist` axis of its own (a 3-D bounding box or circle, a trajectory with levels).

Known difference from covjsonkit's non-streaming encoders: a trajectory whose points carry levels is
written as one coverage per level (each with `z` in its composite tuples), where the non-streaming
encoder writes a single coverage holding every level. That case is therefore not in the spec reference
corpus (`tests/golden/expected_spec/README.md`). Every other spec reference case, including 3-D
bounding boxes, is byte-identical to the non-streaming encoders in both missing-data modes.

### Feature labels

The optional `labels` of `timeseries`, `position` and `verticalprofile` features are validated as before (a list of
unique strings or integers, one per point; `ValueError` otherwise) and the shapes handed to polytope carry them as
tags. Labels are for point features only: every other feature type, `polygon` included, rejects them with
`ValueError: labels are not supported for <type> features`. In the **spec layout** the labels appear in the output of
point features (a `label` in the `mars:metadata` of each coverage of a single point; `mars:pointLabels` and
`mars:pointCompositeIndices` in a time series of several points); the **legacy layout** does not use them: a request with `labels` gives the same legacy output as one without.

## Required versions

| package | version | why |
| --- | --- | --- |
| polytope-python | `>=2.1.23` | the first release with ecmwf/polytope PR #565: `prepare`, `get_iter`, `prune(select=)`, `BulkMergedTensorIndexNode` |
| covjsonkit | `>=0.2.29` | the first release with covjsonkit PR #140: `covjsonkit.stream.CovjsonStreamEncoder` |
| tensogram | `>=0.24.0` | only for `format: tensogram` (the `tensogram` extra) |

`requirements.txt` pins the first two; older versions do not provide the APIs streaming needs. polytope-mars
does not need a particular gribjump version, but the memory model is calibrated against the deployed gribjump,
which holds the result of a call in memory until the call is over.
