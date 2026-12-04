"""Budgeted area MPS against the immutable v3 non-streaming oracle."""

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from polytope_mars.api import PolytopeMars
from polytope_mars.config import CovjsonEncoderConfig
from polytope_mars.sizing import UnitSizing
from polytope_mars.testing import fake_gribjump_config_dict
from polytope_mars.testing.golden import build_fake, load_case, run_case_stream

HERE = Path(__file__).parent / "golden"
AREA_CASES = [
    path
    for path in sorted((HERE / "cases").glob("*.yaml"))
    if load_case(path)["request"]["feature"]["type"] in ("boundingbox", "polygon", "circle", "frame")
]


@pytest.mark.parametrize("path", AREA_CASES, ids=lambda p: p.stem)
@pytest.mark.parametrize("mode", ["raise", "empty"])
@pytest.mark.parametrize("strategy", ["ram", "disk_units", "disk_fields"])
def test_area_oracle_with_storage_units_and_fragments(path, mode, strategy):
    config = {"encoders": {"covjson": {"layout": "spec", "spill_memory_limit": 1000000}}}
    if strategy != "ram":
        config["encoders"]["covjson"].update(spill_memory_limit=0, max_fragment_bytes=80)
        config["limits"] = {"memory_budget_bytes": 10000000}
        if strategy == "disk_fields":
            config["limits"]["max_fields_per_call"] = 1
    case = load_case(path)
    actual = run_case_stream(case, build_fake(case, mode), config)
    assert actual == (HERE / "expected_spec" / f"{path.stem}.covjson").read_bytes()


def make_pm(case):
    config = fake_gribjump_config_dict(case["grid"], case["request"])
    config["encoders"] = {"covjson": {"layout": "spec", "spill_memory_limit": 0, "max_fragment_bytes": 80}}
    fake = build_fake(case)
    return PolytopeMars(config, datacube_factory=lambda: fake)


@pytest.mark.parametrize("scenario", ["success", "abandon", "encoder_error", "source_error"])
def test_public_generator_closes_spill(monkeypatch, scenario):
    from covjsonkit import stream_area

    from polytope_mars.extract import BlockExtractor

    case = load_case(HERE / "cases" / "efas_bbox_fc_steps.yaml")
    files = []
    factory = stream_area.tempfile.TemporaryFile

    def temporary(*args, **kwargs):
        file = factory(*args, **kwargs)
        files.append(file)
        return file

    monkeypatch.setattr(stream_area.tempfile, "TemporaryFile", temporary)
    if scenario == "encoder_error":
        put = stream_area._Spill.put

        def fail(self, key, values):
            if self.rows:
                raise RuntimeError("injected encoder error")
            return put(self, key, values)

        monkeypatch.setattr(stream_area._Spill, "put", fail)
    elif scenario == "source_error":
        single = BlockExtractor._single_unit

        def fail(self, *args):
            if files:
                raise RuntimeError("injected source error")
            yield from single(self, *args)

        monkeypatch.setattr(BlockExtractor, "_single_unit", fail)
    stream = make_pm(case).extract_stream(copy.deepcopy(case["request"]))
    if scenario == "success":
        assert json.loads(b"".join(stream))["domainType"] == "MultiPointSeries"
    elif scenario == "abandon":
        next(stream)
        assert files and not files[-1].closed
        stream.close()
    else:
        with pytest.raises(RuntimeError, match="injected"):
            list(stream)
    assert files and all(file.closed for file in files)


@pytest.mark.parametrize("bad", [-1, True, 1.5, "1", None])
def test_spill_setting_validation(bad):
    with pytest.raises(ValidationError, match="spill_memory_limit"):
        CovjsonEncoderConfig(spill_memory_limit=bad)


def test_area_reservation_reduces_unit_size_and_refuses_oversized_field():
    base = UnitSizing(budget=1000000, fragment_bytes=160)
    area = UnitSizing(
        budget=1000000,
        fragment_bytes=160,
        encoder_bytes=200000,
        encoder_bytes_per_point=48,
        whole_unit_python=True,
    )
    assert area.max_unit_groups(1000, 2, 1) < base.max_unit_groups(1000, 2, 1)
    count = area.max_unit_groups(1000, 2, 1)
    assert area.estimate_bytes(count * 2, 1000, 1, group_fields=2) <= area.budget
    assert area.estimate_bytes((count + 1) * 2, 1000, 1, group_fields=2) > area.budget
    assert area.field_bytes(1000, 1) - base.field_bytes(1000, 1) == 248000
    assert not area.fits_field(20000, 1)


def test_default_fragment_and_spill_settings():
    config = CovjsonEncoderConfig()
    assert config.max_fragment_bytes == 8 * 1024 * 1024
    assert config.spill_memory_limit == 0


@pytest.mark.parametrize("mode", ["raise", "empty"])
@pytest.mark.parametrize("labels", [True, False])
def test_reforecast_runs_members_polygons_levels_and_missing_rows(mode, labels):
    case = load_case(HERE / "cases" / "spec_polygons_overlap_labels.yaml")
    request = case["request"]
    request.update(
        stream="enfh",
        type="pf",
        date="20240101",
        hdate="20230101/20230102",
        time="0000/1200",
        number="1/2/3",
        step="6/12/18",
        param="130/157",
        levtype="pl",
        levelist="500/850",
    )
    if not labels:
        request["feature"].pop("labels")
    case["fake"] = {
        "axes": {k: str(v).split("/") for k, v in request.items() if k != "feature"},
        "missing": [{"step": "12"}, {"number": "3"}],
    }
    doc = json.loads(
        run_case_stream(
            case,
            build_fake(case, mode),
            {
                "encoders": {"covjson": {"layout": "spec", "spill_memory_limit": 0, "max_fragment_bytes": 80}},
                "limits": {"memory_budget_bytes": 10000000},
            },
        )
    )
    covs = doc["coverages"]
    runs = [f"2023-01-{day:02d}T{hour:02d}:00:00Z" for day in (1, 2) for hour in (0, 12)]
    assert len(covs) == 16
    assert [(c["mars:metadata"]["Forecast date"], c["mars:metadata"]["number"]) for c in covs] == [
        (run, member) for run in runs for member in (1, 2) for _ in range(2)
    ]
    for i, cov in enumerate(covs):
        assert "step" not in cov["mars:metadata"]
        assert "levelist" not in cov["mars:metadata"]
        if labels:
            assert cov["mars:metadata"]["label"] == ("outer" if i % 2 == 0 else "overlap")
        else:
            assert "label" not in cov["mars:metadata"]
        composite = cov["domain"]["axes"]["composite"]["values"]
        n = len(composite) // 2
        assert [p[2] for p in composite] == [500] * n + [850] * n
        assert composite[:n] == [p[:2] + [500] for p in composite[n:]]
        assert len(cov["domain"]["axes"]["t"]["values"]) == 3
        for data in cov["ranges"].values():
            assert data["shape"] == [3, 2 * n]
            rows = data["values"]
            middle, end = 2 * n, 4 * n
            assert all(v is not None for v in rows[:middle] + rows[end:])
            assert rows[middle:end] == [None] * middle
    # Shared cells appear independently in both polygon coverages with identical values.
    for a, b in zip(covs[::2], covs[1::2]):
        ca = [tuple(p) for p in a["domain"]["axes"]["composite"]["values"]]
        cb = [tuple(p) for p in b["domain"]["axes"]["composite"]["values"]]
        shared = set(ca) & set(cb)
        assert shared
        for point in shared:
            for param in a["ranges"]:
                assert a["ranges"][param]["values"][ca.index(point)] == b["ranges"][param]["values"][cb.index(point)]


def test_sparse_previous_series_reserves_largest_coordinate_group():
    from types import SimpleNamespace

    from polytope_mars.config import PolytopeMarsConfig
    from polytope_mars.extract import BlockExtractor

    encoder = SimpleNamespace(max_fragment_bytes=80, memory_reservation=lambda: (1024, 48))
    extractor = SimpleNamespace(
        conf=PolytopeMarsConfig(),
        encoder=encoder,
        _series_max_points=10000,
        _series_descriptor_bytes=512,
    )
    sizing = BlockExtractor._sizing(extractor)
    assert sizing.encoder_bytes == 1024 + 480000 + 512
    assert sizing.encoder_bytes_per_point == 0
    assert sizing.whole_unit_python
    # Even a small next unit pays for the larger previous series' retained geometry.
    assert sizing.call_bytes(1, 0) == 160 + 1024 + 480000 + 512
