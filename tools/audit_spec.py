"""Validate saved spec oracle layout, request identity, geometry, and case checks."""

import argparse
import json
import math
from pathlib import Path

from shapely.geometry import Point, Polygon

from polytope_mars.testing.golden import load_case


def reject_constant(value):
    raise ValueError(f"Non-JSON numeric constant {value}")


def validate(case, document):
    coverages = document["coverages"]
    domain_type = document["domainType"]
    parameters = list(document["parameters"])
    checks = case.get("checks", {})
    if "domainType" in checks:
        assert domain_type == checks["domainType"]
    if "coverages" in checks:
        assert len(coverages) == checks["coverages"]
    if "parameters" in checks:
        assert parameters == checks["parameters"]
    if "labels" in checks:
        assert [coverage["mars:metadata"].get("label") for coverage in coverages] == checks["labels"]
    if "runs" in checks:
        assert sorted({coverage["mars:metadata"]["Forecast date"] for coverage in coverages}) == checks["runs"]
    used = set()
    feature = case["request"]["feature"]
    requested_labels = feature.get("labels")
    point_feature = feature["type"] in ("timeseries", "position", "verticalprofile")
    for coverage in coverages:
        axes = coverage["domain"]["axes"]
        assert not set(axes) & {"latitude", "longitude", "levelist"}
        composite = axes.get("composite", {})
        coordinates = composite.get("coordinates", [])
        if composite:
            assert coordinates in (["x", "y"], ["x", "y", "z"], ["t", "x", "y"], ["t", "x", "y", "z"])
        times = axes.get("t", {}).get("values", [])
        if "times" in checks:
            assert times == checks["times"]
        if "t" in coordinates:
            times = [point[coordinates.index("t")] for point in composite["values"]]
        for stamp in times:
            assert len(stamp) >= 20 and stamp[10] == "T" and stamp.endswith("Z"), stamp
        for name, array in coverage["ranges"].items():
            used.add(name)
            assert math.prod(array["shape"]) == len(array["values"])
            assert len(array["shape"]) == len(array["axisNames"])
        if domain_type == "MultiPointSeries":
            points = composite["values"]
            assert len({tuple(point) for point in points}) == len(points)
            spatial = list(dict.fromkeys((point[1], point[0]) for point in points))
            assert spatial == sorted(spatial), spatial
            for array in coverage["ranges"].values():
                assert array["axisNames"] == ["t", "composite"]
                assert array["shape"] == [len(times), len(points)]
            mapping = coverage.get("mars:pointCompositeIndices")
            if point_feature:
                assert mapping is not None and len(mapping) == len(feature["points"])
            if mapping is not None:
                for entry in mapping:
                    indices = entry if isinstance(entry, list) else [entry]
                    assert indices and all(isinstance(index, int) and 0 <= index < len(points) for index in indices)
                    if "z" in coordinates:
                        assert len({tuple(points[index][:2]) for index in indices}) == 1
                assert coverage.get("mars:pointLabels") == requested_labels
            if "mapping" in checks:
                assert mapping == checks["mapping"], mapping
            if "null_label" in checks:
                requested = coverage["mars:pointLabels"].index(checks["null_label"])
                indices = mapping[requested] if isinstance(mapping[requested], list) else [mapping[requested]]
                for array in coverage["ranges"].values():
                    assert all(
                        array["values"][time * len(points) + index] is None
                        for time in range(len(times))
                        for index in indices
                    )
        elif point_feature and requested_labels:
            assert coverage["mars:metadata"].get("label") in requested_labels
        if "hole" in checks:
            hole = Polygon([(longitude, latitude) for latitude, longitude in checks["hole"]])
            assert composite["values"]
            assert all(not hole.contains(Point(point[:2])) for point in composite["values"])
        if checks.get("antimeridian"):
            longitudes = [(point[0] + 180) % 360 - 180 for point in composite["values"]]
            assert min(longitudes) < 0 < max(longitudes)
            assert all(abs(longitude) >= 179.8 - 1e-10 for longitude in longitudes)
    assert used == set(parameters)
    if checks.get("overlap"):
        first, second = [
            set(tuple(point) for point in coverage["domain"]["axes"]["composite"]["values"]) for coverage in coverages
        ]
        assert first & second
    return {
        "domainType": domain_type,
        "coverages": len(coverages),
        "parameters": parameters,
        "labels": [coverage["mars:metadata"].get("label") for coverage in coverages],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("outdir", type=Path)
    args = parser.parse_args()
    records = []
    cases = Path(__file__).resolve().parents[1] / "tests" / "golden" / "cases"
    for path in sorted(cases.glob("*.yaml")):
        record = {"case": path.stem}
        try:
            output = args.outdir / f"{path.stem}.covjson"
            document = json.loads(output.read_text(), parse_constant=reject_constant)
            record.update(validate(load_case(path), document), status="ok")
        except Exception as exc:
            record.update(status="error", reason=f"{type(exc).__name__}: {exc}")
        records.append(record)
        print(json.dumps(record), flush=True)
    (args.outdir / "case-summary.json").write_text(json.dumps(records, indent=2) + "\n")
    bad = sum(record["status"] != "ok" for record in records)
    print(f"Spec audit: {len(records) - bad}/{len(records)} cases passed")
    raise SystemExit(bool(bad))


if __name__ == "__main__":
    main()
