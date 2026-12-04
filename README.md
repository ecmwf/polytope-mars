<!-- | :warning: This project is BETA and will be experimental for the foreseeable future. Interfaces and functionality are likely to change. DO NOT use this software in any project/software that is operational. |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -->

<h3 align="center">
<img src="./docs/images/ECMWF_logo.svg.png" width=60%>
</br>

# Polytope-mars

<p align="center">
  <a href="https://github.com/ecmwf/polytope-mars/actions/workflows/ci.yaml">
  <img src="https://github.com/ecmwf/polytope-mars/actions/workflows/ci.yaml/badge.svg" alt="ci">
</a>
  <a href="https://codecov.io/gh/ecmwf/polytope-mars"><img src="https://codecov.io/gh/ecmwf/polytope-mars/branch/develop/graph/badge.svg"></a>
  <a href="https://opensource.org/licenses/Apache-2.0"><img src="https://img.shields.io/badge/License-Apache%202.0-blue.svg"></a>
  <a href="https://github.com/ecmwf/polytope-mars/releases"><img src="https://img.shields.io/github/v/release/ecmwf/polytope-mars?color=blue&label=Release&style=flat-square"></a>
  <a href="https://github.com/ecmwf/codex/raw/refs/heads/main/Project%20Maturity">
    <img src="https://github.com/ecmwf/codex/raw/refs/heads/main/Project%20Maturity/incubating_badge.svg" alt="Project Maturity">
  </a>
</p>
<p align="center">
  <a href="#concept">Concept</a> •
  <a href="#installation">Installation</a> •
  <a href="#example">Example</a> •
  <a href="#features">Features</a> •
  <a href="#testing">Testing</a>
</p>

## Concept

Repository for high level API of polytope feature extraction such as vertical profile and time series.

Current features include:

* [Time Series](docs/user_guide/timeseries.md)
* [Vertical Profile](docs/user_guide/vertical_profile.md)
* [Bounding Box](docs/user_guide/boundingbox.md)
* [Trajectory](docs/user_guide/trajectory.md)
* [Polygon](docs/user_guide/polygon.md)
* Frame
* [Circle](#circle)
* [Position](#position)
* [Shapefile](#shapefile)

See [Features](#features) below for a request example of each.

> \[!IMPORTANT\]
> This software is **Incubating** and subject to ECMWF's guidelines on [Software Maturity](https://github.com/ecmwf/codex/raw/refs/heads/main/Project%20Maturity).

## Installation

```bash
pip install polytope-mars
```

Or clone the repo and install locally

```bash
git clone git@github.com:ecmwf/polytope-mars.git
cd polytope-mars

pip install -e .
```


## Example

**Create time series request**: Create a request for a time series request using the time series feature, set options for use by polytope feature extraction. "gribjump" indicates the type of data in this case. NB: Assumes data is in a local FDB or or environment variables have been set up to point to a gribjump server.

```python
from polytope_mars.api import PolytopeMars

request = {
    "class": "od",
    "stream" : "enfo",
    "type" : "pf",
    "date" : "20231205",
    "time" : "00:00:00",
    "levtype" : "sfc",
    "expver" : "0001",
    "domain" : "g",
    "param" : "228/49/164/165/166/167",
    "number" : "1/to/5",
    "step" : "0/1",
    "feature" : {
        "type" : "timeseries",
        "points" : [[51.5073219, 2.1]],
        "axes" : "step",
    },
}

result = PolytopeMars().extract(request)

```

If the user provides no arguments to PolytopeMars then a config is loaded from the default locations:

1. System-wide configuration in /etc/polytope_mars/config.json (and yaml)
2. User configuration in ~/.polytope_mars.json (and yaml)

The user can also pass in a config as a python dictionary to PolytopeMars for a custom config at runtime.

```python
from polytope_mars.api import PolytopeMars
from conflator import Conflator
from polytope_mars.config import PolytopeMarsConfig

conf = Conflator(app_name="polytope_mars", model=PolytopeMarsConfig).load()
cf = conf.model_dump()
cf["options"] = options

request = {
    "class": "od",
    "stream" : "enfo",
    "type" : "pf",
    "date" : "20231205",
    "time" : "00:00:00",
    "levtype" : "sfc",
    "expver" : "0001",
    "domain" : "g",
    "param" : "228/49/164/165/166/167",
    "number" : "1/to/5",
    "step" : "0/1",
    "feature" : {
        "type" : "timeseries",
        "points" : [[51.5073219, 2.1]],
        "axes" : "step",
    },
}

result = PolytopeMars(cf).extract(request)

```

A context dictionary can also be passed to PolytopeMars for logging.

Result will be a coverageJSON file with the requested data if it is available, further manipulation of the coverage can be made using [covjsonkit](https://github.com/ecmwf/covjsonkit).

### Config

An example config can be found here [example_config.json](example_config.json). This can be edited to change any of the fields. The config is made up of four main components.

1. **datacube:** This option is used to set up what type of datacube is being used at the moment, currently only gribjump is supported.
2. **options** These are the options used by polytope for interpreting the data available.
3. **encoders** Settings of the output encoders: `covjson.param_db`, the parameter database names and units come from, `covjson.max_fragment_bytes`, and `tensogram` (fragment size, compression). See the [configuration reference](docs/user_guide/configuration.md#encoders).
4. **limits** What a request may cost: `max_polygon_points`, and the memory bounds of an extraction (`memory_budget_bytes`, which plans the units of area features, and `max_tree_bytes`, `max_points_per_field`, which refuse requests). See the [configuration reference](docs/user_guide/configuration.md#limits).

### Streaming

Results are produced as a stream. For area features (bounding box, polygon, circle, frame, shapefile) the memory a request needs then depends on the size of one extraction unit, planned against `limits.memory_budget_bytes`, and not on the size of the answer; the same holds for trajectories over `hdate`; point features (time series, position, vertical profile, other trajectories) are fetched with one call that the budget does not split, and CovJSON holds those collections until the end. Use `PolytopeMars.extract_stream(request)` to get the output as `bytes` fragments (`extract(request)` still returns the whole CoverageJSON as a dict), and the `format` key (`covjson`, the default, or `tensogram` with `pip install polytope-mars[tensogram]`) to choose the output format. See [Streaming](docs/user_guide/streaming.md) for how it works, the errors and the output changes, and the [developer guide](docs/design/streaming.md).


## Features

Every request contains a `feature` dictionary describing the geometry to
extract, alongside the usual MARS keywords (`class`, `stream`, `param`, `date`,
`step`, ...). The examples below show only the `feature` block; drop it into the
base request shown in the [Example](#example) section above.

By default the coordinate axes are `["latitude", "longitude"]`, so each point is
given as `[latitude, longitude]`. Many features accept an optional `axes` key to
add `levelist` and/or `step`.

### Time Series

A single point extracted over a range of steps (or dates). See the
[Time Series docs](docs/user_guide/timeseries.md).

```python
"feature": {
    "type": "timeseries",
    "points": [[-9.10, 38.78]],   # [latitude, longitude]
    "axes": "step",
}
```

### Vertical Profile

A single point extracted over all levels. Requires an upper-air `levtype`
(e.g. `pl`). See the [Vertical Profile docs](docs/user_guide/vertical_profile.md).

```python
"feature": {
    "type": "verticalprofile",
    "points": [[-9.10, 38.78]],   # [latitude, longitude]
    "axes": "levelist",
}
```

### Bounding Box

All grid points inside a latitude/longitude rectangle. See the
[Bounding Box docs](docs/user_guide/boundingbox.md).

```python
"feature": {
    "type": "boundingbox",
    "points": [[-1, -1], [1, 1]],   # [[south, west], [north, east]]
}
```

**Point semantics (important):** the two points are the box corners in the fixed
order `[[south, west], [north, east]]` — the lower-left (south-west) corner
first, then the upper-right (north-east) corner. This matches the OGC EDR
lower-left / upper-right corner convention.

* Latitude must satisfy `south <= north` and lie within `[-90, 90]`.
* Longitudes may be supplied signed (`[-180, 180]`) or wrapped (`[0, 360)`);
  they are normalised internally, so the same box can be given either way.
* The box is always the arc swept **eastward** from the west edge to the east
  edge, so the order of the two longitudes selects the region.
* Meridian- and antimeridian-crossing boxes are handled automatically — no need
  to split the request:

```python
# ordinary box (west < east)
"points": [[0, 10], [1, 20]]
# crosses the prime meridian, signed longitudes (west < east)
"points": [[-1, -0.1], [1, 0.1]]
# same box using wrapped longitudes (west = 359.9 > east = 0.1, normalised internally)
"points": [[-1, 359.9], [1, 0.1]]
# crosses the antimeridian (split internally at ±180)
"points": [[-1, 179.9], [1, -179.9]]
```

An optional third axis adds a level range, with corners
`[[south, west, level_1], [north, east, level_2]]`:

```python
"feature": {
    "type": "boundingbox",
    "points": [[-1, -1, 1000], [1, 1, 500]],
    "axes": ["latitude", "longitude", "levelist"],
}
```

### Trajectory

Points along a path, each inflated by a `Box` (or disk/ellipsoid) of the given
`inflation`. Points are `[latitude, longitude, levelist, step]` by default. See
the [Trajectory docs](docs/user_guide/trajectory.md).

```python
"feature": {
    "type": "trajectory",
    "points": [[-1, -1, 1000, 0], [0, 0, 1000, 12], [1, 1, 250, 24]],
    "inflation": 0.1,
    "inflate": "box",
}
```

### Polygon

All grid points inside one or more polygons. Each vertex is
`[latitude, longitude]`; the ring should be closed (first vertex repeated). See
the [Polygon docs](docs/user_guide/polygon.md).

```python
"feature": {
    "type": "polygon",
    "shape": [[-1, 1], [-1, 0], [0, 1], [-1, 1]],
}
```

Multiple polygons can be requested by nesting a list of rings:

```python
"shape": [[[-1, 1], [-1, 0], [0, 1], [-1, 1]], [[-2, 2], [-2, 1], [1, 2], [-2, 2]]]
```

### Frame

A hollow rectangular band between an inner and an outer box. Each corner is
`[latitude, longitude]`.

```python
"feature": {
    "type": "frame",
    "outer_box": [[-2, -2], [2, 2]],   # [[south, west], [north, east]]
    "inner_box": [[-1, -1], [1, 1]],
}
```

### Circle

All grid points within a `radius` (in degrees) of a `center` point.

```python
"feature": {
    "type": "circle",
    "center": [[0, 0]],   # [[latitude, longitude]]
    "radius": 1,
}
```

### Position

The nearest grid point to each requested point, returned as a point series.

```python
"feature": {
    "type": "position",
    "points": [[-9.10, 38.78], [51.5, 0.1]],   # [latitude, longitude]
}
```

### Shapefile

> \[!WARNING\]
> The `shapefile` feature is not currently usable: the `Shapefile` class is
> abstract (it does not implement `required_keys` and `required_axes`), so a
> `shapefile` request cannot be built through the API yet. The request below
> shows the intended format only.

All grid points inside the geometry of a shapefile on disk.

```python
"feature": {
    "type": "shapefile",
    "file": "path/to/shape.shp",
}
```

## Acknowledgements

Past and current funding and support is listed in the adjoining [Acknowledgements](./ACKNOWLEDGEMENTS.rst).
