"""``format: tensogram`` carries the same data as the CovJSON of the same request.

Each case of the golden corpus is extracted twice: once as CovJSON, whose bytes are the corpus'
``expected``/``expected_fixed`` file, and once as tensogram, which is decoded again with the
``tensogram`` package.  The two are compared as records -- one per (datetime, parameter, level,
latitude, longitude, ensemble member) -- because the two layouts differ by design: CovJSON transposes
point features into point-major coverages while the tensogram stream keeps the field-group order it
is produced in (:mod:`polytope_mars.encoders.tensogram`).  For MultiPoint domains, where the layouts
do agree, the coverages are also compared in order, coordinate by coordinate.

Tensogram stamps a timestamp and a UUID into every message's ``_reserved_`` section, so tensogram
output is never byte-reproducible; everything here is asserted on the decoded content.

The comparisons with CovJSON match points by exact coordinates, so they run with the encoder's default
float64 coordinates; the optional quantisation (``coordinate_packing``) has its own tests below.
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from polytope_mars.blocks import CoordsBlock, FieldGroup, GroupEnd, ParamInfo, RequestHeader, ValuesBlock
from polytope_mars.encoders import get_encoder
from polytope_mars.encoders.tensogram import (  # type: ignore[import-not-found]
    DEFAULT_COORDINATE_PACKING,
    SCHEMA,
    SCHEMA_VERSION,
    SHARED_COORDINATES_SCHEMA_VERSION,
    TensogramEncoder,
)
from polytope_mars.testing.golden import load_case, make_polytope_mars

tensogram = pytest.importorskip("tensogram")  # the output format under test

GOLDEN = Path(__file__).parent / "golden"

#: One case per layout the encoder has to cover: MultiPoint box and polygon, an ensemble, levels,
#: bitmap-missing points, a missing field, a time series on both coverage plans, a vertical profile
#: and a trajectory.
CASES = [
    "efas_bbox_multiparam",
    "efas_polygon_fc",
    "efas_bbox_ensemble",
    "cdt_bbox_levelist",
    "o1280_bbox_nan_points",
    "o1280_bbox_missing_field",
    "o1280_timeseries_steps",
    "cdt_timeseries",
    "o1280_verticalprofile",
    "o1280_trajectory",
]

#: keys of the coordinate tensors in the reassembled form below (they carry no level)
LATITUDE = ("latitude", "0")
LONGITUDE = ("longitude", "0")

MULTIPOINT_CASES = [
    "efas_bbox_multiparam",
    "efas_polygon_fc",
    "efas_bbox_ensemble",
    "cdt_bbox_levelist",
    "o1280_bbox_nan_points",
    "o1280_bbox_missing_field",
]


# -- running a case ---------------------------------------------------------------------------------


def case_of(name: str) -> dict:
    return load_case(GOLDEN / "cases" / f"{name}.yaml")


def covjson_of(name: str) -> dict:
    """The corpus' CovJSON document for ``name`` (the bytes the covjson encoder ships)."""
    case = case_of(name)
    folder = "expected_fixed" if case.get("fixes") else "expected"
    raw = (GOLDEN / folder / f"{name}.covjson").read_bytes()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AssertionError(f"{folder}/{name}.covjson is not valid JSON: {exc}") from exc


#: The two layouts: one coverage per message (schema version 1, the default) and coverages sharing their
#: coordinates (``share_coordinates``, schema version 2).  The tests marked with ``layout`` run on both.
SHARED = {"encoders": {"tensogram": {"share_coordinates": True}}}
#: one (level, point) tensor per parameter and coverage (``stack_levels``), alone and with shared coordinates
STACKED = {"encoders": {"tensogram": {"stack_levels": True}}}
SHARED_STACKED = {"encoders": {"tensogram": {"share_coordinates": True, "stack_levels": True}}}
LAYOUTS = pytest.mark.parametrize(
    "layout",
    [None, SHARED, STACKED, SHARED_STACKED],
    ids=["per_coverage", "shared", "stacked", "shared_stacked"],
)

#: keys of a coverage, in ``_extra_`` (version 1) or in each data object (version 2)
COVERAGE_KEYS = ("coverage", "mars", "time_values", "levels", "n_points")


def with_layout(layout: dict | None, config_update: dict | None = None) -> dict:
    """``config_update`` merged with a layout's encoder settings."""
    update = copy.deepcopy(config_update or {})
    for key, value in ((layout or {}).get("encoders", {}).get("tensogram", {})).items():
        update.setdefault("encoders", {}).setdefault("tensogram", {})[key] = value
    return update


def packed(config_update: dict | None = None, **packing) -> dict:
    """``config_update`` with ``encoders.tensogram.coordinate_packing`` set to ``packing``."""
    update = copy.deepcopy(config_update or {})
    update.setdefault("encoders", {}).setdefault("tensogram", {})["coordinate_packing"] = packing
    return update


def tensogram_bytes(name: str, config_update: dict | None = None) -> bytes:
    """``b"".join(extract_stream(request))`` for ``name`` with ``format: tensogram``."""
    case = copy.deepcopy(case_of(name))
    case["request"]["format"] = "tensogram"
    pm, request = make_polytope_mars(case, config_update=config_update)
    data = b"".join(pm.extract_stream(request))
    assert pm.content_type == "application/vnd.ecmwf.tensogram"
    assert pm.file_extension == "tgm"
    return data


def messages(data: bytes) -> list:
    """``[(metadata, objects), ...]`` of a tensogram stream, as a reader of the result file sees it."""
    return [(meta, objects) for meta, objects in tensogram.iter_messages(data)]


def decode(name: str, config_update: dict | None = None) -> list:
    return messages(tensogram_bytes(name, config_update))


# -- comparable records -----------------------------------------------------------------------------


def _level(value) -> str:
    """A level as both layouts spell it: no level is level 0 (as the legacy encoders wrote it)."""
    return "0" if value is None or value == () else str(value)


def _number(value) -> str:
    """A value of the range axis, or ``"null"`` where CovJSON has no value and tensogram has NaN."""
    if value is None:
        return "null"
    value = value + 0.0
    return "null" if math.isnan(value) else repr(value)


def _record(t, name, level, lat, lon, discriminator, value) -> str:
    """One data point in a form both layouts produce identically and a diff can be read."""
    axis = ",".join(str(v) for v in t)
    return "|".join([axis, name, level, repr(lat), repr(lon), discriminator, _number(value)])


def covjson_records(doc: dict) -> list:
    """The data points of a CovJSON collection, sorted, as :func:`_record` strings.

    The four domain layouts the legacy encoders produce are read back into one flat form: a
    MultiPoint or Trajectory coverage carries its points in composite tuples, a PointSeries coverage
    one point and a ``t`` axis, a VerticalProfile coverage one point and a ``levelist`` axis.
    """
    domain = doc["domainType"]
    out = []
    for coverage in doc["coverages"]:
        axes = coverage["domain"]["axes"]
        discriminator = _discriminator(domain, coverage["mars:metadata"])
        t = tuple(axes["t"]["values"]) if "t" in axes else ()
        if domain == "MultiPoint":
            points = [(t, lat, lon, _level(lev)) for lat, lon, lev in axes["composite"]["values"]]
        elif domain == "Trajectory":
            points = [((ti,), lat, lon, _level(lev)) for ti, lat, lon, lev in axes["composite"]["values"]]
        elif domain == "PointSeries":
            lat = axes["latitude"]["values"][0]
            lon = axes["longitude"]["values"][0]
            level = _level(axes["levelist"]["values"][0])
            points = [((ti,), lat, lon, level) for ti in t]
        elif domain == "VerticalProfile":
            lat = axes["latitude"]["values"][0]
            lon = axes["longitude"]["values"][0]
            points = [(t, lat, lon, _level(lev)) for lev in axes["levelist"]["values"]]
        else:
            raise AssertionError(f"unsupported domain type {domain!r}")
        for name, rng in coverage["ranges"].items():
            assert len(rng["values"]) == len(points), f"{name}: {len(rng['values'])} values, {len(points)} points"
            for (ti, lat, lon, level), value in zip(points, rng["values"]):
                out.append(_record(ti, name, level, lat, lon, discriminator, value))
    return sorted(out)


def _discriminator(domain: str, mars: dict) -> str:
    """What tells two coverages with the same point and datetime apart.

    A MultiPoint coverage keeps keys such as ``step`` out of its ``t`` axis, so its whole MARS
    metadata is needed; the point-feature layouts put every such key on the ``t`` axis of a series
    and carry the metadata of the series' first field group, so only the ensemble member is left.
    """
    if domain == "MultiPoint":
        return repr(sorted((k, str(v)) for k, v in mars.items()))
    return str(mars.get("number"))


def per_coverage(msgs: list) -> list:
    """A stream in the version 1 form: a version 2 message becomes one message per coverage it holds.

    The coverage keys move from the data objects to ``_extra_``, and each coverage gets the coordinate
    objects of its message (those without ``coverage``) or those naming it.  Version 1 messages are
    returned as they are.
    """
    shared = [m for m in msgs if m[0].extra.get("schema_version") == SHARED_COORDINATES_SCHEMA_VERSION and m[1]]
    # the coverage's keys: every data object of a coverage carries the same, its ``param`` and level aside
    keys: dict = {}
    for meta, _ in shared:
        for base in meta.base:
            if base["role"] != "data":
                continue
            assert all(key in base for key in COVERAGE_KEYS), f"{base['name']} lacks coverage keys"
            if base["levels"] and "levelist" in base["mars"]:
                assert base["mars"]["levelist"] in base["levels"], base["mars"]
            entry = {k: base[k] for k in COVERAGE_KEYS}
            entry["mars"] = {k: v for k, v in base["mars"].items() if k not in ("param", "levelist")}
            if entry["levels"]:
                # each object names its own level; CovJSON's ``mars:metadata`` names the first one
                entry["mars"]["levelist"] = entry["levels"][0]
            elif "levelist" in base["mars"]:
                entry["mars"]["levelist"] = base["mars"]["levelist"]
            assert keys.setdefault(base["coverage"], entry) == entry, f"coverage {base['coverage']}: {entry}"

    shared_ids = {id(meta) for meta, _ in shared}
    out = []
    for meta, objects in msgs:
        if id(meta) not in shared_ids:
            out.append((meta, objects))
            continue
        stream = {k: v for k, v in meta.extra.items() if k not in COVERAGE_KEYS}
        pairs = list(zip(meta.base, objects))
        common = [(b, o) for b, o in pairs if b["role"] == "coordinate" and "coverage" not in b]
        coverages: dict = {}
        for base, obj in pairs:
            if base["role"] == "coordinate" and "coverage" not in base:
                continue
            index = base["coverage"]
            coverages.setdefault(index, list(common))
            entry = {k: v for k, v in base.items() if k not in COVERAGE_KEYS}
            if base["role"] == "data":
                mars = {"param": base["mars"]["param"]}
                if base["levels"]:
                    if "levelist" in base["mars"]:
                        mars["levelist"] = base["mars"]["levelist"]
                entry["mars"] = mars
            coverages[index].append((entry, obj))
        for index, items in coverages.items():
            extra = {**stream, **keys[index]}
            out.append((SimpleNamespace(extra=extra, base=[b for b, _ in items]), [o for _, o in items]))
    return out


def tensogram_coverages(msgs: list) -> list:
    """Per coverage, ``{"extra": ..., "tensors": {(name, level): array}}``, parts concatenated.

    This is the reassembly the format definition asks a consumer for: collect the messages of one
    ``coverage``, which are consecutive, then concatenate each tensor's pieces in ``chunk_offset``
    order.  A version 2 stream is first put in the version 1 form (:func:`per_coverage`).
    """
    body = [(meta, objects) for meta, objects in per_coverage(msgs) if "coverage" in meta.extra]
    out: list = []
    pieces: dict = {}
    seen: set = set()
    for meta, objects in body:
        index = meta.extra["coverage"]
        if not out or out[-1]["extra"]["coverage"] != index:
            assert index not in seen, f"the messages of coverage {index} are not consecutive"
            seen.add(index)
            extra = dict(meta.extra)
            if extra["levels"] and "levelist" not in extra["mars"]:
                # stacked levels name no level; CovJSON's ``mars:metadata`` names the first one
                extra["mars"] = {**extra["mars"], "levelist": extra["levels"][0]}
            out.append({"extra": extra, "tensors": {}, "parts": 0})
            pieces = {}
        out[-1]["parts"] += 1
        for base, array in zip(meta.base, objects):
            _, values = array if isinstance(array, tuple) else (None, array)
            if base["name"] == "level":  # the levels of the (level, point) tensors, in the coverage's order
                assert base["dim_names"] == ["level"]
                assert [float(lev) for lev in meta.extra["levels"]] == list(values)
                continue
            if base["dim_names"] == ["level", "point"]:  # one row per level of the coverage
                assert base["chunk_offset"] == [0, 0] and "levelist" not in base["mars"]
                assert len(values) == len(meta.extra["levels"])
                for level, row in zip(meta.extra["levels"], values):
                    pieces.setdefault((base["name"], _level(level)), []).append((0, row))
                continue
            assert base["dim_names"] == ["point"]
            key = (base["name"], _level((base.get("mars") or {}).get("levelist")))
            pieces.setdefault(key, []).append((base["chunk_offset"][0], values))
        for key, parts in pieces.items():
            parts.sort(key=lambda p: p[0])
            offset = 0
            for start, values in parts:
                assert start == offset, f"{key}: piece at {start} follows {offset} values"
                offset += len(values)
            out[-1]["tensors"][key] = np.concatenate([values for _, values in parts])
    for coverage in out:
        for key, values in coverage["tensors"].items():
            assert len(values) == coverage["extra"]["n_points"], f"{key}: {len(values)} points"
    return out


def tensogram_records(msgs: list) -> list:
    """The data points of a tensogram stream, sorted, as :func:`_record` strings."""
    out = []
    for coverage in tensogram_coverages(msgs):
        extra = coverage["extra"]
        t = tuple(extra["time_values"])
        discriminator = _discriminator(extra["domain_type"], extra["mars"])
        lat = coverage["tensors"][LATITUDE]
        lon = coverage["tensors"][LONGITUDE]
        for name, level, values in data_tensors(coverage):
            assert len(values) == len(lat), f"{name}: {len(values)} values for {len(lat)} points"
            for i, value in enumerate(values):
                out.append(_record(t, name, level, lat[i].item(), lon[i].item(), discriminator, value.item()))
    return sorted(out)


def data_tensors(coverage: dict) -> list:
    """The coverage's value tensors as ``[(shortname, level, array), ...]``, the coordinates aside."""
    return [
        (name, level, values)
        for (name, level), values in coverage["tensors"].items()
        if name not in ("latitude", "longitude")
    ]


def assert_same_records(expected: list, actual: list) -> None:
    if expected == actual:
        return
    only_actual = sorted(set(actual) - set(expected))
    only_expected = sorted(set(expected) - set(actual))
    raise AssertionError(
        f"{len(only_actual)} records only in tensogram, e.g. {only_actual[:2]}; "
        f"{len(only_expected)} only in covjson, e.g. {only_expected[:2]}"
    )


# -- the stream's shape -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", CASES)
@LAYOUTS
def test_the_header_message_describes_the_request_and_its_parameters(name, layout):
    doc = covjson_of(name)
    meta, objects = decode(name, layout)[0]
    assert objects == []
    extra = meta.extra
    assert extra["source"] == "polytope-mars"
    assert extra["schema"] == SCHEMA
    settings = (layout or {}).get("encoders", {}).get("tensogram", {})
    shared = settings.get("share_coordinates", False)
    assert extra["schema_version"] == (SHARED_COORDINATES_SCHEMA_VERSION if shared else SCHEMA_VERSION)
    assert extra.get("stacked_levels", False) == settings.get("stack_levels", False)
    assert extra["missing_value"] == "nan"
    assert extra["domain_type"] == doc["domainType"]
    assert extra["feature_type"] == case_of(name)["request"]["feature"]["type"]
    parameters = {p["shortname"]: p for p in extra["parameters"]}
    assert set(doc["parameters"]) <= set(parameters)
    for shortname, expected in doc["parameters"].items():
        got = parameters[shortname]
        assert got["unit"] == expected["unit"]["symbol"]
        assert got["name"] == expected["observedProperty"]["label"]["en"]
        assert got["description"] == expected["description"]["en"]
        assert got["id"].isdigit()


@pytest.mark.parametrize("name", CASES)
@LAYOUTS
def test_the_trailer_message_lists_the_parameters_the_coverages_hold(name, layout):
    doc = covjson_of(name)
    meta, objects = decode(name, layout)[-1]
    assert objects == []
    assert [p["shortname"] for p in meta.extra["parameters"]] == list(doc["parameters"])


@pytest.mark.parametrize("name", CASES)
@LAYOUTS
def test_the_trailer_message_counts_the_coverages_and_the_messages(name, layout):
    doc = covjson_of(name)
    msgs = decode(name, layout)
    meta, objects = msgs[-1]
    assert objects == []
    assert meta.extra["end_of_stream"]
    assert meta.extra["n_messages"] == len(msgs)
    assert meta.extra["n_coverages"] == len(tensogram_coverages(msgs))
    if doc["domainType"] == "MultiPoint":
        assert meta.extra["n_coverages"] == len(doc["coverages"])


@pytest.mark.parametrize("name", CASES)
@LAYOUTS
def test_every_coverage_message_names_its_tensors_and_their_place(name, layout):
    for coverage in tensogram_coverages(decode(name, layout)):
        extra = coverage["extra"]
        assert extra["n_points"] == len(coverage["tensors"][LATITUDE])
        assert isinstance(extra["time_values"], list)
        assert extra["mars"]


# -- the data ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", CASES)
@LAYOUTS
def test_the_values_are_those_of_the_covjson_of_the_same_request(name, layout):
    assert_same_records(covjson_records(covjson_of(name)), tensogram_records(decode(name, layout)))


@pytest.mark.parametrize("name", MULTIPOINT_CASES)
@LAYOUTS
def test_a_multipoint_coverage_matches_the_covjson_coverage_in_order(name, layout):
    doc = covjson_of(name)
    coverages = tensogram_coverages(decode(name, layout))
    assert len(coverages) == len(doc["coverages"])
    for coverage, expected in zip(coverages, doc["coverages"]):
        extra = coverage["extra"]
        assert extra["mars"] == expected["mars:metadata"]
        assert extra["time_values"] == expected["domain"]["axes"]["t"]["values"]
        composite = expected["domain"]["axes"]["composite"]["values"]
        n_points = extra["n_points"]
        points = composite[:n_points]
        assert np.array_equal(coverage["tensors"][LATITUDE], [c[0] for c in points])
        assert np.array_equal(coverage["tensors"][LONGITUDE], [c[1] for c in points])
        levels = [_level(lev) for lev in extra["levels"]] or ["0"]
        assert sorted({lev for _, lev, _ in data_tensors(coverage)}) == sorted(set(levels))
        for shortname, rng in expected["ranges"].items():
            for i, level in enumerate(levels):
                lo, hi = i * n_points, (i + 1) * n_points
                piece = rng["values"][lo:hi]
                got = coverage["tensors"][(shortname, level)]
                assert len(got) == len(piece)
                assert [_number(e) for e in piece] == [_number(a.item()) for a in got]


@LAYOUTS
def test_a_bitmap_missing_point_is_nan_where_the_covjson_is_null(layout):
    doc = covjson_of("o1280_bbox_nan_points")
    nulls = sum(v is None for c in doc["coverages"] for r in c["ranges"].values() for v in r["values"])
    assert nulls > 0
    nans = sum(
        np.isnan(values).sum()
        for coverage in tensogram_coverages(decode("o1280_bbox_nan_points", layout))
        for _, _, values in data_tensors(coverage)
    )
    assert nans == nulls


@LAYOUTS
def test_a_missing_field_leaves_its_parameter_out_of_the_coverage(layout):
    doc = covjson_of("o1280_bbox_missing_field")
    coverages = tensogram_coverages(decode("o1280_bbox_missing_field", layout))
    expected = [sorted(c["ranges"]) for c in doc["coverages"]]
    actual = [sorted({name for name, _, _ in data_tensors(c)}) for c in coverages]
    assert actual == expected
    assert min(len(names) for names in expected) < max(len(names) for names in expected)


# -- bounded fragments ------------------------------------------------------------------------------


def test_the_encoder_reports_the_fragment_bound_the_unit_sizing_reads():
    assert isinstance(get_encoder("tensogram"), TensogramEncoder)
    assert TensogramEncoder().max_fragment_bytes == 8 * 1024 * 1024
    configured = get_encoder("tensogram", {"tensogram": {"max_fragment_bytes": 4096}})
    assert getattr(configured, "max_fragment_bytes") == 4096
    with pytest.raises(ValueError, match="max_fragment_bytes must be positive"):
        get_encoder("tensogram", {"tensogram": {"max_fragment_bytes": -1}})


@LAYOUTS
@pytest.mark.parametrize("bound", [512, 2048])
def test_a_fragment_bound_splits_the_tensors_without_changing_the_data(bound, layout):
    """A coverage larger than the bound becomes several messages, each within it."""
    name = "efas_frame_fc"  # 360 points per coverage, i.e. 2.8 kB of coordinates
    update = with_layout(layout, {"encoders": {"tensogram": {"max_fragment_bytes": bound}}})
    fragments = []
    case = copy.deepcopy(case_of(name))
    case["request"]["format"] = "tensogram"
    pm, request = make_polytope_mars(case, config_update=update)
    for fragment in pm.extract_stream(request):
        fragments.append(fragment)
    data = b"".join(fragments)
    msgs = messages(data)

    assert len(fragments) == len(msgs), "every fragment is one complete message"
    for meta, objects in msgs:
        payload = sum(array.nbytes for _, array in objects)
        assert payload <= bound, f"message payload {payload} over the bound {bound}"
        for base, (_, array) in zip(meta.base, objects):
            assert array.size <= bound // 8

    coverages = tensogram_coverages(msgs)
    assert max(c["parts"] for c in coverages) > 1, "the bound did not split anything"
    assert_same_records(covjson_records(covjson_of(name)), tensogram_records(msgs))


def test_the_default_bound_gives_one_message_per_coverage():
    msgs = decode("efas_frame_fc")
    assert [c["parts"] for c in tensogram_coverages(msgs)] == [1]
    assert len(msgs) == 3  # header, the one coverage, trailer


# -- shared coordinates -----------------------------------------------------------------------------


def _coordinate_names(meta) -> list:
    return [base["name"] for base in meta.base if base["role"] == "coordinate"]


def test_coverages_have_messages_of_their_own_by_default():
    assert TensogramEncoder().share_coordinates is False
    msgs = decode("efas_bbox_ensemble")
    assert {meta.extra["schema_version"] for meta, _ in msgs} == {SCHEMA_VERSION}
    assert len(msgs) == 2 + len(tensogram_coverages(msgs))


@pytest.mark.parametrize("name", ["efas_bbox_ensemble", "o1280_timeseries_steps", "cdt_timeseries", "efcl_bbox_hdate"])
def test_coverages_with_the_same_points_share_one_message_and_its_coordinates(name):
    own = tensogram_bytes(name)
    shared = tensogram_bytes(name, SHARED)
    msgs = messages(shared)
    body = [(meta, objects) for meta, objects in msgs if objects]
    assert len(body) == 1, "every coverage of these requests has the same points"
    meta, _ = body[0]
    assert _coordinate_names(meta) == ["latitude", "longitude"]
    assert meta.extra["n_points"] == len(tensogram_coverages(msgs)[0]["tensors"][LATITUDE])
    assert len({base["coverage"] for base in meta.base if base["role"] == "data"}) == len(tensogram_coverages(msgs))
    assert "coverage" not in meta.extra
    assert len(shared) < len(own)


def test_a_full_message_is_closed_and_the_next_one_repeats_the_coordinates():
    """25 coverages of 2 points: the bound fits the coordinates and 12 tensors per message."""
    bound = 2 * 16 + 12 * 16
    msgs = decode(
        "o1280_timeseries_steps", with_layout(SHARED, {"encoders": {"tensogram": {"max_fragment_bytes": bound}}})
    )
    body = [(meta, objects) for meta, objects in msgs if objects]
    assert len(body) > 1
    for meta, objects in body:
        assert _coordinate_names(meta) == ["latitude", "longitude"]
        assert sum(array.nbytes for _, array in objects) <= bound
    assert_same_records(covjson_records(covjson_of("o1280_timeseries_steps")), tensogram_records(msgs))


def _blocks(points_per_group: list) -> tuple:
    """A request header and the blocks of one field group per entry of ``points_per_group``."""
    header = RequestHeader(
        feature_type="timeseries",
        domain_type="PointSeries",
        time_axis="step",
        parameters=(ParamInfo("167", "2t", "2 metre temperature", "K", ""),),
        mars_metadata={},
        referencing_coordinates=("x", "y", "z"),
    )
    blocks = []
    for index, points in enumerate(points_per_group):
        lat = np.asarray([p[0] for p in points], dtype=np.float64)
        lon = np.asarray([p[1] for p in points], dtype=np.float64)
        group = FieldGroup(index, {"step": str(index)}, (), ("167",), (), len(points), {"type": "fc"})
        blocks += [CoordsBlock(group, lat, lon), ValuesBlock(group, "167", None, lat + lon), GroupEnd(group)]
    return header, blocks


def test_a_coverage_with_other_points_starts_a_new_message():
    a, b = [(46.0, 7.0), (46.5, 7.5)], [(47.0, 8.0), (47.5, 8.5)]
    header, blocks = _blocks([a, a, b, b, a])
    encoder = get_encoder("tensogram", SHARED["encoders"])
    data = encoder.begin(header) + b"".join(encoder.encode(block) for block in blocks) + encoder.end()
    body = [(meta, objects) for meta, objects in messages(data) if objects]
    assert [[base.get("coverage") for base in meta.base if base["role"] == "data"] for meta, _ in body] == [
        [0, 1],
        [2, 3],
        [4],
    ]
    for (meta, objects), points in zip(body, (a, b, a)):
        assert _coordinate_names(meta) == ["latitude", "longitude"]
        np.testing.assert_array_equal(objects[0][1], [p[0] for p in points])


@pytest.mark.parametrize("name", ["efas_bbox_ensemble", "cdt_timeseries", "cdt_bbox_levelist", "o1280_verticalprofile"])
def test_tensogram_xarray_reads_both_layouts_into_the_same_dataset(name, tmp_path):
    tensogram_xarray = pytest.importorskip("tensogram_xarray")
    datasets = []
    for layout, version in ((None, SCHEMA_VERSION), (SHARED, SHARED_COORDINATES_SCHEMA_VERSION)):
        data = tensogram_bytes(name, layout)
        assert {meta.extra["schema_version"] for meta, _ in messages(data)} == {version}
        path = tmp_path / f"{bool(layout)}.tgm"
        path.write_bytes(data)
        datasets.append(tensogram_xarray.open_datasets(str(path)))
    own, shared = datasets
    assert len(own) == len(shared)
    for a, b in zip(own, shared):
        assert a.equals(b)


# -- stacked levels -----------------------------------------------------------------------------------


def _data_objects(msgs: list) -> list:
    return [
        (base, array)
        for meta, objects in msgs
        for base, (_, array) in zip(meta.base, objects)
        if base["role"] == "data"
    ]


@pytest.mark.parametrize("layout", [STACKED, SHARED_STACKED], ids=["stacked", "shared_stacked"])
def test_stacked_levels_give_one_tensor_per_parameter_and_coverage(layout):
    own, stacked = decode("o1280_verticalprofile"), decode("o1280_verticalprofile", layout)
    levels = tensogram_coverages(own)[0]["extra"]["levels"]
    objects = _data_objects(stacked)
    assert len(objects) * len(levels) == len(_data_objects(own))
    for base, array in objects:
        assert base["dim_names"] == ["level", "point"]
        assert array.shape == (len(levels), 1)
    level_objects = [
        array for meta, objs in stacked for base, (_, array) in zip(meta.base, objs) if base["name"] == "level"
    ]
    assert level_objects and all(list(a) == [float(lev) for lev in levels] for a in level_objects)


def test_tensogram_xarray_reads_stacked_levels_as_a_level_dimension(tmp_path):
    tensogram_xarray = pytest.importorskip("tensogram_xarray")
    datasets = []
    for layout in (None, STACKED):
        path = tmp_path / f"{bool(layout)}.tgm"
        path.write_bytes(tensogram_bytes("o1280_verticalprofile", layout))
        (ds,) = tensogram_xarray.open_datasets(str(path))
        datasets.append(ds)
    own, stacked = datasets
    assert [float(lev) for lev in own["mars.levelist"].values] == list(stacked["level"].values)
    for name in own.data_vars:
        expected = own[name].transpose("mars.levelist", "point").values
        np.testing.assert_array_equal(stacked[name].transpose("level", "point").values, expected)


def test_levels_too_large_to_stack_are_written_one_tensor_per_level():
    bound = 9 * 8 * 2  # below two levels of the 9-point coverage x 2
    update = with_layout(STACKED, {"encoders": {"tensogram": {"max_fragment_bytes": bound}}})
    msgs = decode("cdt_bbox_levelist", update)
    assert {tuple(base["dim_names"]) for base, _ in _data_objects(msgs)} == {("point",)}
    assert_same_records(covjson_records(covjson_of("cdt_bbox_levelist")), tensogram_records(msgs))


def test_every_message_with_stacked_levels_has_the_levels():
    update = with_layout(STACKED, {"encoders": {"tensogram": {"max_fragment_bytes": 400}}})
    msgs = decode("cdt_bbox_levelist", update)
    stacked = [meta for meta, _ in msgs if any(b["dim_names"] == ["level", "point"] for b in meta.base)]
    assert len(stacked) > 1
    assert all(any(b["name"] == "level" and b["role"] == "coordinate" for b in meta.base) for meta in stacked)


def test_a_parameter_missing_a_level_is_written_one_tensor_per_level():
    header, _ = _blocks([])
    group = FieldGroup(0, {"step": "0"}, (), ("167",), (500, 850), 2, {"type": "fc"})
    lat, lon = np.array([46.0, 47.0]), np.array([7.0, 8.0])
    blocks = [
        CoordsBlock(group, lat, lon),
        ValuesBlock(group, "167", 500, np.array([1.0, 2.0])),
        GroupEnd(group),
    ]
    encoder = get_encoder("tensogram", STACKED["encoders"])
    data = encoder.begin(header) + b"".join(encoder.encode(block) for block in blocks) + encoder.end()
    objects = _data_objects(messages(data))
    assert [(base["dim_names"], base["mars"]["levelist"]) for base, _ in objects] == [(["point"], 500)]


# -- stacked steps ------------------------------------------------------------------------------------

#: shared coordinates with the steps of each series stacked (``stack_steps``)
STEPS = {"encoders": {"tensogram": {"share_coordinates": True, "stack_steps": True}}}


def test_stacked_steps_need_shared_coordinates():
    with pytest.raises(ValueError, match="stack_steps needs encoders.tensogram.share_coordinates"):
        decode("o1280_timeseries_steps", {"encoders": {"tensogram": {"stack_steps": True}}})
    with pytest.raises(ValueError, match="stack_steps needs encoders.tensogram.share_coordinates"):
        get_encoder("tensogram", {"tensogram": {"stack_steps": True}})


def _hours(step):
    """A step in hours, as the ``step`` coordinate of stacked steps gives it."""
    if step is None or isinstance(step, (int, float)):
        return step if step is None else float(step)
    return pd.Timedelta(step) / pd.Timedelta("1h")


def fields(msgs: list) -> dict:
    """``{(name, MARS keys, point offset): (latitude, longitude, values)}`` of every data object, steps unstacked.

    Read from the raw messages: a stacked tensor's rows get their step from the message's ``step``
    coordinates, and every data object the coordinates of its message, or those naming its coverage.
    """
    named: dict = {}
    for meta, objects in msgs:
        for base, (_, array) in zip(meta.base, objects):
            if base["role"] == "coordinate" and "coverage" in base:
                named.setdefault((base["coverage"], base["name"]), []).append((base["chunk_offset"][0], array))
    named = {key: np.concatenate([a for _, a in sorted(pieces, key=lambda p: p[0])]) for key, pieces in named.items()}
    out: dict = {}
    for meta, objects in msgs:
        pairs = [(base, array) for base, (_, array) in zip(meta.base, objects)]
        own = {b["name"]: a for b, a in pairs if b["role"] == "coordinate" and "coverage" not in b}
        steps = {b["chunk_offset"][0]: a[0] for b, a in pairs if b["role"] == "coordinate" and b["name"] == "step"}
        for base, array in pairs:
            if base["role"] != "data":
                continue
            coverage = base.get("coverage")
            if (coverage, "latitude") in named:
                lat, lon = named[(coverage, "latitude")], named[(coverage, "longitude")]
            else:
                lat, lon = own["latitude"], own["longitude"]
            mars = dict(base["mars"])
            rows = [(_hours(mars.pop("step", None)), array)]
            if base["dim_names"][0] == "step":
                assert "step" not in base["mars"]
                rows = [(float(steps[base["chunk_offset"][0] + i]), row) for i, row in enumerate(array)]
            start = base["chunk_offset"][-1]
            for step, values in rows:
                key = (base["name"], repr(sorted({**mars, "step": step}.items())), start)
                assert key not in out, f"{key} twice"
                stop = start + values.shape[-1]
                out[key] = (lat[start:stop], lon[start:stop], values)
    return out


def assert_same_fields(expected: dict, actual: dict) -> None:
    """``actual`` holds every field of ``expected`` at the same points, and NaN in any other field."""
    assert expected.keys() <= actual.keys(), sorted(expected.keys() - actual.keys())[:2]
    for key, got in actual.items():
        if key not in expected:
            assert np.isnan(got[2]).all(), key
            continue
        for a, b in zip(expected[key], got):
            np.testing.assert_array_equal(a, b, err_msg=str(key))


@pytest.mark.parametrize("bound", [None, 200, 512, 4096])
@pytest.mark.parametrize("name", [*CASES, "efas_bbox_missing_field", "ode_bbox_subhourly", "efcl_bbox_hdate"])
@pytest.mark.parametrize(
    "options", [{}, {"stack_levels": True}, {"coordinate_packing": {}}], ids=["", "levels", "packed"]
)
def test_stacked_steps_hold_the_fields_of_shared_coordinates(name, bound, options):
    """The raw fields of each layout, compared without a reader: those of ``share_coordinates`` are checked
    against the CovJSON above."""
    update = {"encoders": {"tensogram": {**options, **({"max_fragment_bytes": bound} if bound else {})}}}
    assert_same_fields(
        fields(decode(name, with_layout(SHARED, update))), fields(decode(name, with_layout(STEPS, update)))
    )


@pytest.mark.parametrize("name", ["efas_frame_fc", "efas_bbox_ensemble", "o1280_timeseries_steps"])
@pytest.mark.parametrize("bound", [200, 512, 2048])
def test_stacked_steps_keep_messages_within_the_fragment_bound(name, bound):
    for meta, objects in decode(name, with_layout(STEPS, {"encoders": {"tensogram": {"max_fragment_bytes": bound}}})):
        assert sum(array.nbytes for _, array in objects) <= bound


def test_steps_of_coverages_too_large_to_share_a_message_are_not_stacked():
    bound = 200  # the coordinates of the 9 points take 144 bytes, over half the bound
    msgs = decode("efas_bbox_ensemble", with_layout(STEPS, {"encoders": {"tensogram": {"max_fragment_bytes": bound}}}))
    data = _data_objects(msgs)
    assert data and all(base["dim_names"] == ["point"] and "coverage" in base for base, _ in data)


@pytest.mark.parametrize(
    "name, variable, steps, missing",
    [("ode_bbox_subhourly", "2t", [0, 0.5, 1], 0), ("efas_bbox_missing_field", "dis24", [6, 12], 9)],
)
def test_sub_hourly_steps_and_missing_fields_open_as_one_dataset(name, variable, steps, missing, tmp_path):
    """Sub-hourly steps are stacked in hours; a field missing from a series is a row of NaN."""
    ds = _open(tmp_path, tensogram_bytes(name, STEPS), "steps")
    assert list(ds["step"].values) == steps
    assert int(np.isnan(ds[variable].values).sum()) == missing


def _open(tmp_path, data: bytes, name: str):
    tensogram_xarray = pytest.importorskip("tensogram_xarray")
    path = tmp_path / f"{name}.tgm"
    path.write_bytes(data)
    (ds,) = tensogram_xarray.open_datasets(str(path))
    return ds


def _assert_same_values_along_steps(unstacked, stacked) -> None:
    """The stacked Dataset holds the values of the unstacked one, its ``mars.step`` as ``step``."""
    for name in unstacked.data_vars:
        a, b = unstacked[name], stacked[name]
        if "mars.step" in a.dims:
            a = a.rename({"mars.step": "step"})
            assert [float(v) for v in unstacked["mars.step"].values] == list(stacked["step"].values)
        else:
            b = b.squeeze("step", drop=True)
        np.testing.assert_array_equal(b.transpose(*a.dims).values, a.values)


@pytest.mark.parametrize(
    "name", ["o1280_timeseries_steps", "efas_bbox_ensemble", "cdt_bbox_levelist", "efcl_bbox_hdate"]
)
def test_tensogram_xarray_reads_stacked_steps_as_a_step_dimension(name, tmp_path):
    unstacked = _open(tmp_path, tensogram_bytes(name, SHARED), "shared")
    stacked = _open(tmp_path, tensogram_bytes(name, STEPS), "steps")
    assert "step" in stacked.dims
    _assert_same_values_along_steps(unstacked, stacked)


def test_series_without_steps_are_not_stacked():
    msgs = decode("cdt_timeseries", STEPS)  # dates and times, no step
    assert all(base["dim_names"] == ["point"] for meta, _ in msgs for base in meta.base)


def test_stacked_steps_give_one_tensor_per_parameter_and_message():
    msgs = decode("o1280_timeseries_steps", STEPS)  # 25 steps of 2 parameters
    (body,) = [(meta, objects) for meta, objects in msgs if objects]
    meta, objects = body
    assert meta.extra["stacked_steps"]
    data = [(base, array) for base, (_, array) in zip(meta.base, objects) if base["role"] == "data"]
    assert len(data) == 2
    for base, array in data:
        assert base["dim_names"] == ["step", "point"] and base["chunk_offset"] == [0, 0]
        assert array.shape == (25, 2) and "step" not in base["mars"] and "coverage" not in base
    steps = [(base["chunk_offset"], list(a)) for base, (_, a) in zip(meta.base, objects) if base["name"] == "step"]
    assert steps == [([s], [float(s)]) for s in range(25)]


def test_steps_split_across_series_and_messages_join_again(tmp_path):
    """Two members over three steps, a message bound of 3 tensors: series and steps split unevenly."""
    bound = 9 * 16 + 3 * 9 * 8  # the coordinates of 9 points and 3 tensors
    update = with_layout(STEPS, {"encoders": {"tensogram": {"max_fragment_bytes": bound}}})
    msgs = decode("efas_bbox_ensemble", update)
    assert len([m for m, objects in msgs if objects]) > 2
    unstacked = _open(tmp_path, tensogram_bytes("efas_bbox_ensemble", SHARED), "shared")
    stacked = _open(tmp_path, tensogram_bytes("efas_bbox_ensemble", update), "steps")
    _assert_same_values_along_steps(unstacked, stacked)


def test_steps_and_levels_stack_together(tmp_path):
    both = with_layout(STEPS, STACKED)
    unstacked = _open(tmp_path, tensogram_bytes("o1280_verticalprofile", STACKED), "levels")
    stacked = _open(tmp_path, tensogram_bytes("o1280_verticalprofile", both), "both")
    assert {"step", "level", "point"} <= set(stacked.dims)
    _assert_same_values_along_steps(unstacked, stacked)


# -- invariance -------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", MULTIPOINT_CASES)
@LAYOUTS
def test_the_data_does_not_depend_on_how_many_groups_one_call_fetches(name, layout):
    """One field group per gribjump call and all of them in one call give the same records."""
    one = {"limits": {"memory_budget_bytes": 1610612736, "max_fields_per_call": 1}}
    everything = {"limits": {"memory_budget_bytes": 1610612736, "max_fields_per_call": 4096}}
    expected = covjson_records(covjson_of(name))
    for update in (one, everything):
        assert_same_records(expected, tensogram_records(decode(name, with_layout(layout, update))))


# -- quantised coordinates ----------------------------------------------------------------------------------------


def _coordinate_objects(msgs: list) -> list:
    """``[(base entry, descriptor, array), ...]`` of every coordinate object of a stream."""
    return [
        (base, desc, array)
        for meta, objects in msgs
        for base, (desc, array) in zip(meta.base, objects)
        if base["role"] == "coordinate"
    ]


@pytest.mark.parametrize("name", CASES)
@LAYOUTS
def test_quantised_coordinates_are_within_the_packing_error_and_the_values_are_unchanged(name, layout):
    exact = tensogram_coverages(decode(name, layout))
    quantised = tensogram_coverages(decode(name, with_layout(layout, packed())))
    assert len(quantised) == len(exact)
    for got, expected in zip(quantised, exact):
        assert got["extra"] == expected["extra"]
        assert got["tensors"].keys() == expected["tensors"].keys()
        for key, values in expected["tensors"].items():
            if key in (LATITUDE, LONGITUDE):
                bound = max(float(np.ptp(values)) / 2 ** DEFAULT_COORDINATE_PACKING["bits"], 1e-12)
                assert np.max(np.abs(got["tensors"][key] - values)) <= bound, key
            else:
                np.testing.assert_array_equal(got["tensors"][key], values)


def test_coordinates_are_float64_by_default():
    msgs = decode("efas_polygon_fc")  # 114 points per coverage
    assert {(d.encoding, d.compression) for _, d, _ in _coordinate_objects(msgs)} == {("none", "zstd")}


def test_only_the_coordinates_are_packed():
    msgs = decode("efas_polygon_fc", packed())
    coordinates = _coordinate_objects(msgs)
    assert coordinates
    for _, desc, array in coordinates:
        assert (desc.encoding, desc.compression) == ("simple_packing", "szip")
        assert desc.params["sp_bits_per_value"] == DEFAULT_COORDINATE_PACKING["bits"]
        assert array.dtype == np.float64
    for meta, objects in msgs:
        for base, (desc, _) in zip(meta.base, objects):
            if base["role"] == "data":
                assert (desc.encoding, desc.compression) == ("none", "zstd")


@pytest.mark.parametrize(
    "packing, encoding",
    [
        ({"bits": 16}, (16, "szip")),
        ({"bits": 32}, (32, "szip")),
        ({"bits": 20, "compression": "zstd"}, (20, "zstd")),
        ({"bits": 20, "compression": "none"}, (20, "none")),
    ],
)
def test_the_coordinate_packing_is_configurable(packing, encoding):
    msgs = decode("efas_polygon_fc", packed(**packing))
    assert {(d.params["sp_bits_per_value"], d.compression) for _, d, _ in _coordinate_objects(msgs)} == {encoding}


@pytest.mark.parametrize("min_points, encoding", [(114, "simple_packing"), (115, "none")])
def test_tensors_below_min_points_are_not_packed(min_points, encoding):
    msgs = decode("efas_polygon_fc", packed(min_points=min_points))  # 114 points per coverage
    assert {d.encoding for _, d, _ in _coordinate_objects(msgs)} == {encoding}


@pytest.mark.parametrize(
    "packing, message",
    [
        ({"bits": 20}, "must be 8, 16, 24 or 32 with szip"),
        ({"bits": 7, "compression": "zstd"}, "must be 8 to 52"),
        ({"bits": 53, "compression": "zstd"}, "must be 8 to 52"),
        ({"min_points": 0}, "min_points must be positive"),
    ],
)
def test_invalid_coordinate_packing_is_refused(packing, message):
    with pytest.raises(ValueError, match=message):
        decode("efas_bbox_multiparam", packed(**packing))
    with pytest.raises(ValueError, match=message):
        get_encoder("tensogram", {"tensogram": {"coordinate_packing": packing}})


@pytest.mark.parametrize(
    "values",
    [
        np.array([]),
        np.array([46.0]),
        np.linspace(46, 47, DEFAULT_COORDINATE_PACKING["min_points"] - 1),
        np.full(40, np.nan),
        np.full(40, np.inf),
    ],
    ids=["empty", "one point", "too few points", "nan", "inf"],
)
def test_coordinates_that_cannot_be_packed_are_written_as_float64(values):
    desc = TensogramEncoder({"coordinate_packing": {}})._descriptor({"role": "coordinate"}, values)
    assert "encoding" not in desc
    assert desc["compression"] == "zstd"


def test_identical_coordinates_are_packed_exactly():
    """A constant tensor (a trajectory along a meridian, say) packs to its reference value."""
    values = np.full(DEFAULT_COORDINATE_PACKING["min_points"], 47.123456789)
    desc = TensogramEncoder({"coordinate_packing": {}})._descriptor({"role": "coordinate"}, values)
    assert desc["encoding"] == "simple_packing"
    meta, objects = tensogram.decode(tensogram.encode({"base": [{}]}, [(desc, values)]))
    np.testing.assert_allclose(objects[0][1], values, rtol=0, atol=1e-12)


def test_small_coordinate_tensors_are_not_made_larger_by_packing():
    """The default ``min_points`` is where packing pays off: below it the packing parameters cost more."""
    rng = np.random.default_rng(0)

    def size(values, packing):
        desc = TensogramEncoder({"coordinate_packing": packing})._descriptor({"role": "coordinate"}, values)
        return len(tensogram.encode({"base": [{}]}, [(desc, values)], hash="xxh3"))

    n_min = DEFAULT_COORDINATE_PACKING["min_points"]
    for n in (n_min, 4 * n_min):
        values = np.sort(46 + 2 * rng.random(n))
        assert size(values, {}) <= size(values, None), n


# -- every coverage names its field group ---------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["o1280_timeseries_steps", "cdt_timeseries", "efcl_timeseries_hdate", "clmn_timeseries", "cdt_position"],
)
@LAYOUTS
def test_a_time_series_coverage_names_its_own_time(name, layout):
    """A tensogram coverage is one field group: its ``mars`` holds the step, time, hdate or month CovJSON puts on ``t``."""
    coverages = tensogram_coverages(decode(name, layout))
    identities = [repr(sorted(c["extra"]["mars"].items())) for c in coverages]
    assert len(set(identities)) == len(coverages), "two coverages carry the same MARS keys"


@LAYOUTS
def test_the_step_is_in_hours_and_the_time_in_hhmm(layout):
    coverages = tensogram_coverages(decode("o1280_timeseries_steps", layout))
    assert [c["extra"]["mars"]["step"] for c in coverages][:3] == [0, 1, 2]
    times = {c["extra"]["mars"]["time"] for c in tensogram_coverages(decode("cdt_position", layout))}
    assert times == {"0000", "0600", "1200"}


@pytest.mark.parametrize(
    "name, dims",
    [
        ("o1280_timeseries_steps", {"mars.step", "point"}),
        ("cdt_timeseries", {"mars.date", "mars.time", "point"}),
        ("clmn_timeseries", {"mars.year", "mars.month", "point"}),
        ("o1280_verticalprofile", {"mars.levelist", "point"}),
        ("o1280_trajectory", {"point"}),
        ("cdt_polygon_single_param", {"mars.date", "mars.time", "point"}),
        ("efcl_bbox_hdate", {"mars.hdate", "mars.step", "point"}),
    ],
)
@LAYOUTS
def test_tensogram_xarray_stacks_the_coverages_along_their_mars_keys(name, dims, tmp_path, layout):
    tensogram_xarray = pytest.importorskip("tensogram_xarray")
    path = tmp_path / "result.tgm"
    path.write_bytes(tensogram_bytes(name, layout))
    (ds,) = tensogram_xarray.open_datasets(str(path))
    if layout and layout["encoders"]["tensogram"].get("stack_levels"):
        # the levels are a dimension of the tensors, with the coordinate ``level``
        dims = {"level" if d == "mars.levelist" else d for d in dims}
    assert set(ds.sizes) == dims
