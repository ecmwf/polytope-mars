# Polygon

## Basic Example

<!-- ### Polytope-mars

A basic example of requesting a polygon using polytope-mars:

```python
from polytope_mars.api import PolytopeMars

request = {
    "class" : "od",
    "stream" : "enfo",
    "type" : "pf",
    "date" : "20240930",
    "time" : "0000",
    "levtype" : "sfc",
    "expver" : "0079",
    "domain" : "g",
    "param" : "164/167/169",
    "number" : "1",
    "step": "0",
    "feature" : {
        "type" : "polygon",
        "shape" : [[-1, 1], [-1, 0], [0, 1], [-1, 1]],
	},
    "format" : "covjson",
}

result = PolytopeMars().extract(request)
```

This request will return all points contained in `shape` for with forecast date of `20240930T000000` for `step` `0`, ensemble `number` `1` and the three prvoided parameters.

Notes:
* The data has to exist in the data source pointed to in the config.
* No config is provided via the PolytopeMars interface so a config will be loaded from the default locations. The config can also be passed directly via the interface.

### Earthkit-data -->

An example polygon requested via Earthkit-data:

```python
from polytope_mars.api import PolytopeMars

request = {
    "class" : "od",
    "stream" : "enfo",
    "type" : "pf",
    "date" : "20240930",
    "time" : "0000",
    "levtype" : "sfc",
    "expver" : "0079",
    "domain" : "g",
    "param" : "164/167/169",
    "number" : "1",
    "step": "0",
    "feature" : {
        "type" : "polygon",
        "shape" : [[-1, 1], [-1, 0], [0, 1], [-1, 1]],
	},
    "format" : "covjson",
}

result = PolytopeMars().extract(request)
```

This request will return all points contained in `shape` for with forecast date of `20240930T000000` for `step` `0`, ensemble `number` `1` and the three prvoided parameters.

`"polytope"` refers to the underlying service being used to return the data. `"emcwf-mars"` is the dataset we are looking to retrieve from. Setting `stream=False` returns all the requested data to us once it is available. `address` points to the endpoint for the polytope server.

Notes:
* The data has to exist in the fdb on the polytope server.
* No config is required to be passed when using this method, it is generated on the server side.
* Further details on the `from_source` method can be found here: https://earthkit-data.readthedocs.io/en/latest/guide/sources.html

## Required Fields

For a polygon within the `feature` dictionary two fields are required

* `type`
* `shape`

For a polygon `type` must be `polygon`.

Vertices in `shape` follow `axes`, which defaults to `["latitude", "longitude"]`.
Set `axes` to `["longitude", "latitude"]` for longitude-first coordinates.
Repeating the first vertex at the end of a ring is optional. Each ring needs at
least three distinct vertices, tracing its boundary without crossing edges.

Three structures are accepted:

* **A list of points**: one filled polygon, in either direction.
* **A list of rings**: several separate filled polygons, in either direction.
  An inner ring in this form is another filled polygon, **not a hole**.
* **A list of polygons, each a list of rings**: the first ring is the outer
  boundary and subsequent rings are holes. A polygon containing only an outer
  ring is direction-free. For a polygon with holes, the outer ring must be
  **anticlockwise** and each hole **clockwise**, judged in `(longitude, latitude)`
  regardless of `axes` (the GeoJSON right-hand rule). Wrong winding is rejected,
  never silently reversed; errors identify the polygon and ring by zero-based index.
  Each hole must be covered by its outer ring. Points inside holes are excluded.

For example, several filled polygons:

```python
"shape" : [[[-1, 1], [-1, 0], [0, 1], [-1, 1]], [[-2, 2], [-2, 1], [1, 2], [-2, 2]]],
```

One polygon with a hole (default latitude-first coordinates, closing vertices omitted):

```json
{
    "type": "polygon",
    "shape": [[
        [[50, 7], [50, 8], [51, 8], [51, 7]],
        [[50.4, 7.4], [50.6, 7.4], [50.6, 7.6], [50.4, 7.6]]
    ]],
    "labels": ["lake-shore"]
}
```

Optional `labels` must contain one unique string or integer per polygon, **not
per ring**: one for a list of points, one per ring for separate filled polygons,
or one per outer ring together with all its holes in the last form. Labels are
validated and attached as selection tags; streaming label output depends on the
encoder's label support.

Empty rings, mixed nesting and extra wrappers around the last form are rejected
with an error showing the accepted structures. The total vertex count across
**all** rings (including repeated closing vertices) is constrained by
`limits.max_polygon_points`. Area-based sizing uses outer area minus hole areas
for polygons in the last form. Existing filled-polygon area estimates are unchanged.

User can also request ranges for other keys such as `number`. In this case the polygon cutout will be returned for each of the values requested.

```python
from polytope_mars.api import PolytopeMars

request = {
    "class" : "od",
    "stream" : "enfo",
    "type" : "pf",
    "date" : "20240930",
    "time" : "0000",
    "levtype" : "sfc",
    "expver" : "0079",
    "domain" : "g",
    "param" : "164/167/169",
    "number" : "1/2",
    "step": "0/1",
    "feature" : {
        "type" : "polygon",
        "shape" : [[-1, 1], [-1, 0], [0, 1], [-1, 1]],
	},
    "format" : "covjson",
}

result = PolytopeMars().extract(request)
```

The returned values will be:

* `number: 1, step: 0, Points within shape`
* `number: 1, step: 1, Points within shape`
* `number: 2, step: 0, Points within shape`
* `number: 2, step: 1, Points within shape`


## Optional Fields
