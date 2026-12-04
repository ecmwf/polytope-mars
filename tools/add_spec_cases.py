"""Create the supplementary spec cases once; refuse to overwrite existing YAMLs."""

import copy
import json
from pathlib import Path

import yaml

from polytope_mars.testing.fake_gribjump import decode_value

HERE = Path(__file__).resolve().parents[1] / "tests" / "golden" / "cases"
EFAS = {
    "class": "ce",
    "stream": "efas",
    "type": "fc",
    "levtype": "sfc",
    "expver": "0001",
    "origin": "ecmf",
    "domain": "g",
    "model": "lisflood",
    "date": "20240101",
    "time": "0000",
    "param": "240023",
    "step": "6/12/18",
}
OD = {
    "class": "od",
    "stream": "oper",
    "type": "fc",
    "levtype": "sfc",
    "expver": "0001",
    "domain": "g",
    "date": "20240101",
    "time": "0000",
    "param": "167",
    "step": "0/6/12",
}
POINTS = [[50.75, 7.1], [50.7, 7.15]]
OPOINTS = [[51.5, 0.1], [40.0, 10.0]]


def feature(kind="timeseries", points=None, labels=None):
    result = {"type": kind, "points": copy.deepcopy(points or POINTS)}
    if kind == "timeseries":
        result["time_axis"] = "step"
    if labels is not None:
        result["labels"] = labels
    return result


def axes_for(request):
    return {key: str(value).split("/") for key, value in request.items() if key != "feature"}


def write(name, request, grid="efas_local_regular", fake=None, checks=None):
    path = HERE / f"spec_{name}.yaml"
    if path.exists():
        raise FileExistsError(path)
    case = {"description": name.replace("_", " "), "grid": grid, "request": request}
    if fake:
        case["fake"] = fake
    if checks:
        case["checks"] = checks
    path.write_text(yaml.safe_dump(case, sort_keys=False))


def main():
    request = dict(OD, stream="enfo", type="pf", number="1/2", feature=feature(points=OPOINTS))
    write("mps_surface_members", request, "octahedral_1280", checks={"domainType": "MultiPointSeries", "coverages": 2})
    request = dict(request, levtype="pl", levelist="500/850", param="130")
    write(
        "mps_levels_members",
        request,
        "octahedral_1280",
        {"axes": axes_for(request)},
        {"domainType": "MultiPointSeries", "coverages": 2},
    )

    duplicate = [[50.741666666668, 7.108333333331], [50.741766666668, 7.108433333331]]
    for labelled in (True, False):
        labels = ["first", "second"] if labelled else None
        write(
            "labels_same_cell" if labelled else "unlabelled_same_cell",
            dict(EFAS, feature=feature(points=duplicate, labels=labels)),
            checks={"domainType": "MultiPointSeries", "coverages": 1, "mapping": [0, 0]},
        )
    write(
        "labels_request_order",
        dict(EFAS, feature=feature(labels=["north", "south"])),
        checks={"domainType": "MultiPointSeries", "coverages": 1, "mapping": [1, 0]},
    )
    write(
        "single_labelled_timeseries",
        dict(EFAS, feature=feature(points=POINTS[:1], labels=["single"])),
        checks={"domainType": "PointSeries", "coverages": 1, "labels": ["single"]},
    )
    write(
        "position_labels",
        dict(EFAS, feature=feature("position", labels=["north", "south"])),
        checks={"domainType": "PointSeries", "coverages": 2, "labels": ["north", "south"]},
    )
    request = dict(
        OD,
        levtype="pl",
        levelist="500/700/850",
        param="130",
        step="0",
        feature=feature("verticalprofile", OPOINTS, ["north", "south"]),
    )
    write(
        "verticalprofile_labels",
        request,
        "octahedral_1280",
        checks={"domainType": "VerticalProfile", "coverages": 2, "labels": ["north", "south"]},
    )

    outer = [[50.7, 7.1], [50.7, 7.2], [50.8, 7.2], [50.8, 7.1]]
    other = [[50.75, 7.15], [50.75, 7.25], [50.85, 7.25], [50.85, 7.15]]
    hole = [[50.725, 7.125], [50.775, 7.125], [50.775, 7.175], [50.725, 7.175]]
    write(
        "polygons_overlap_labels",
        dict(EFAS, step="6", feature={"type": "polygon", "shape": [outer, other], "labels": ["outer", "overlap"]}),
        checks={"domainType": "MultiPoint", "coverages": 2, "labels": ["outer", "overlap"], "overlap": True},
    )
    write(
        "polygon_hole_label",
        dict(EFAS, step="6", feature={"type": "polygon", "shape": [[outer, hole]], "labels": ["holed"]}),
        checks={"domainType": "MultiPoint", "coverages": 1, "labels": ["holed"], "hole": hole},
    )

    for cls in ("ce", "ef", "gf"):
        request = dict(
            EFAS if cls == "ce" else OD,
            **{"class": cls},
            anoffset="18",
            feature=feature(points=POINTS if cls == "ce" else OPOINTS),
        )
        write(
            f"anoffset_{cls}",
            request,
            "efas_local_regular" if cls == "ce" else "octahedral_1280",
            {"axes": axes_for(request)},
            {"domainType": "MultiPointSeries", "coverages": 1},
        )
    write(
        "bbox_antimeridian",
        dict(OD, step="0", feature={"type": "boundingbox", "points": [[-1, 179.8], [1, -179.8]]}),
        "octahedral_1280",
        checks={"domainType": "MultiPoint", "coverages": 1, "antimeridian": True},
    )

    request = dict(
        OD,
        stream="enfh",
        type="pf",
        number="1",
        hdate="20200101/20210101",
        time="0000/1200",
        step="0/6",
        feature=feature(points=OPOINTS[:1], labels=["hindcast"]),
    )
    write(
        "enfh_hindcast",
        request,
        "octahedral_1280",
        {"axes": axes_for(request)},
        {
            "domainType": "PointSeries",
            "coverages": 4,
            "runs": [f"{year}-01-01T{hour}:00:00Z" for year in (2020, 2021) for hour in ("00", "12")],
        },
    )

    # The first requested point's actual grid index, decoded from the existing
    # deterministic oracle. Bitmap-missing at every field expresses a no-data point.
    baseline = HERE.parents[5] / "oracle-out" / "v1-fixes" / "efas_timeseries_series_major.covjson"
    data = json.loads(baseline.read_text())
    coverage = data["coverages"][0]
    composite = coverage["domain"]["axes"]["composite"]["values"]
    index = next(i for i, point in enumerate(composite) if point[1] > 50.72)
    _field, grid_index = decode_value(coverage["ranges"]["dis06"]["values"][index])
    request = dict(EFAS, feature=feature(labels=["missing", "available"]))
    write(
        "labels_missing_point",
        request,
        fake={"nan_indices": [grid_index]},
        checks={"domainType": "MultiPointSeries", "coverages": 1, "mapping": [1, 0], "null_label": "missing"},
    )
    request = dict(request, param="240023/240024")
    write(
        "labels_presence_boundary",
        request,
        fake={"nan_indices": [grid_index], "missing": [{"param": "240024"}, {"step": "12"}]},
        checks={
            "domainType": "MultiPointSeries",
            "coverages": 1,
            "mapping": [1, 0],
            "null_label": "missing",
            "parameters": ["dis06"],
            "times": ["2024-01-01T06:00:00Z", "2024-01-01T18:00:00Z"],
        },
    )


if __name__ == "__main__":
    main()
