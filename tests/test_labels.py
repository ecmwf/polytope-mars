"""Tests for the optional 'labels' field in the timeseries feature dictionary."""

import copy
import inspect
import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest
from conflator import Conflator
from polytope_feature import shapes
from polytope_feature.polytope import Polytope, Request

import polytope_mars.api as pm_api
from polytope_mars.api import PolytopeMars
from polytope_mars.config import PolytopeMarsConfig

# -- covjsonkit capability: does the installed encoder read (index, label) tags? --
#
# polytope-mars tags each requested point/polygon (index, label). covjsonkit keeps those identities
# in labelled PointSeries coverages or in MultiPointSeries request-to-composite mappings.
# Released encoders ignore tags, so label-output tests are skipped there. Probe behaviour, not version.


def _tree_node(name, values, tags=()):
    """A polytope result-tree node on axis ``name`` holding ``values`` and ``tags``."""
    from polytope_feature.datacube.datacube_axis import IntDatacubeAxis
    from polytope_feature.datacube.tensor_index_tree import TensorIndexTree

    axis = IntDatacubeAxis()
    axis.name = name
    node = TensorIndexTree(axis=axis, values=tuple(values))
    node.tags = set(tags)
    return node


def _under_mars_axes(step_node, extra_axes=(), date=np.datetime64("2025-01-01T00:00:00")):
    """Hang ``step_node`` (and its subtree) under the MARS axes the covjsonkit encoders expect; return the root."""
    from polytope_feature.datacube.tensor_index_tree import TensorIndexTree

    top = _tree_node("class", ("od",))
    parent = top
    for name, values in [
        ("date", (date,)),
        ("domain", ("g",)),
        ("expver", ("0001",)),
        ("levtype", ("sfc",)),
        ("param", ("167",)),
        ("stream", ("oper",)),
        ("type", ("fc",)),
        *extra_axes,
    ]:
        child = _tree_node(name, values)
        parent.add_child(child)
        parent = child
    parent.add_child(step_node)
    root = TensorIndexTree()
    root.add_child(top)
    return root


def _mps_requests(covjson):
    """Validate raw MPS and expand mapping to logical (label, points, values) requests.

    Unique domain cells stay grid-sorted; only this view expands duplicate requests.
    Scalar indices address surface cells; arrays address every z level of one request.
    """
    assert covjson["domainType"] == "MultiPointSeries"
    result = []
    groups = set()
    for coverage in covjson["coverages"]:
        metadata = coverage["mars:metadata"]
        group = (metadata.get("number"), metadata.get("Forecast date"))
        assert group not in groups, "more than one MultiPointSeries coverage per member/run"
        groups.add(group)
        assert "label" not in metadata
        axes = coverage["domain"]["axes"]
        assert set(axes) == {"t", "composite"}
        composite = axes["composite"]
        coordinates = composite["coordinates"]
        assert coordinates in (["x", "y"], ["x", "y", "z"])
        cells = composite["values"]
        assert len(set(map(tuple, cells))) == len(cells), "duplicate composite cell"
        assert cells == sorted(cells, key=lambda cell: (cell[1], cell[0]))
        n_times, width = len(axes["t"]["values"]), len(cells)
        (range_,) = coverage["ranges"].values()
        assert range_["axisNames"] == ["t", "composite"]
        assert range_["shape"] == [n_times, width]
        assert len(range_["values"]) == n_times * width
        mapping = coverage["mars:pointCompositeIndices"]
        labels = coverage.get("mars:pointLabels", [None] * len(mapping))
        assert len(labels) == len(mapping)
        for entry, label in zip(mapping, labels):
            if "z" in coordinates:
                assert isinstance(entry, list) and entry
                indices = entry
            else:
                assert isinstance(entry, int) and not isinstance(entry, bool)
                indices = [entry]
            assert all(isinstance(i, int) and not isinstance(i, bool) and 0 <= i < width for i in indices)
            cell = cells[indices[0]]
            assert all(cells[i][:2] == cell[:2] for i in indices)
            values = [range_["values"][t * width + i] for t in range(n_times) for i in indices]
            result.append((label, [(cell[1], cell[0])], values))
    return result


def _covjsonkit_reads_label_tags():
    """``(supported, error)``: does the encoder preserve two tagged requests in one cell?"""
    try:
        from covjsonkit.api import Covjsonkit

        lon = _tree_node("longitude", (10.7,), tags={(0, "A"), (1, "B")})
        lon.result = [1.0]
        lat = _tree_node("latitude", (47.6,))
        lat.add_child(lon)
        step = _tree_node("step", (0,))
        step.add_child(lat)
        covjson = Covjsonkit().encode("CoverageCollection", "timeseries").from_polytope(_under_mars_axes(step))
        if covjson.get("domainType") == "MultiPointSeries":
            (coverage,) = covjson["coverages"]
            assert coverage["mars:pointCompositeIndices"] == [0, 0]
            assert _mps_requests(covjson) == [("A", [(47.6, 10.7)], [1.0]), ("B", [(47.6, 10.7)], [1.0])]
            return True, None
        labels = [c["mars:metadata"].get("label") for c in covjson["coverages"]]
        if labels == ["A", "B"]:
            return True, None
        return False, f"probe encoding gave coverage labels {labels!r}, expected ['A', 'B']"
    except Exception as e:  # an encoder that cannot even read the probe tree does not read labels either
        return False, f"probe encoding raised {type(e).__name__}: {e}"


COVJSONKIT_READS_LABELS, COVJSONKIT_PROBE_ERROR = _covjsonkit_reads_label_tags()

# Set POLYTOPE_MARS_REQUIRE_LABEL_OUTPUT=1 (e.g. in CI against a label-capable covjsonkit) to make the label-output
# tests FAIL, with the probe's error in the message, instead of skipping when the probe says labels are unsupported.
# That keeps an encoder regression from silently skipping every label-output test.
_REQUIRE_LABEL_OUTPUT = os.environ.get("POLYTOPE_MARS_REQUIRE_LABEL_OUTPUT", "").lower() not in ("", "0", "false", "no")
_NO_LABEL_SUPPORT_REASON = (
    "installed covjsonkit does not read (index, label) tags (per-tag coverages or MPS request mapping); "
    "needs covjsonkit label support (#132/#153/#154)"
)


@pytest.fixture
def label_output_supported():
    if not COVJSONKIT_READS_LABELS:
        pytest.fail(
            f"POLYTOPE_MARS_REQUIRE_LABEL_OUTPUT is set but {_NO_LABEL_SUPPORT_REASON}. {COVJSONKIT_PROBE_ERROR}",
            pytrace=False,
        )


if _REQUIRE_LABEL_OUTPUT:
    requires_label_output = pytest.mark.usefixtures("label_output_supported")
else:
    requires_label_output = pytest.mark.skipif(not COVJSONKIT_READS_LABELS, reason=_NO_LABEL_SUPPORT_REASON)


class TestLabelCapabilityProbe:
    @pytest.mark.parametrize("case", ["pointseries", "multipointseries", "ignored", "no-mapping", "wrong-mapping"])
    def test_probe_accepts_labels_but_not_silent_identity_loss(self, monkeypatch, case):
        from covjsonkit.api import Covjsonkit

        if case in ("pointseries", "ignored"):
            payload = {
                "domainType": "PointSeries",
                "coverages": [{"mars:metadata": {"label": "A"}}, {"mars:metadata": {"label": "B"}}],
            }
            if case == "ignored":
                payload["coverages"] = [{"mars:metadata": {}}]
        else:
            payload = {
                "domainType": "MultiPointSeries",
                "coverages": [
                    {
                        "mars:metadata": {},
                        "domain": {
                            "axes": {
                                "t": {"values": ["2025-01-01T00:00:00Z"]},
                                "composite": {"coordinates": ["x", "y"], "values": [[10.7, 47.6]]},
                            }
                        },
                        "ranges": {"2t": {"axisNames": ["t", "composite"], "shape": [1, 1], "values": [1.0]}},
                        "mars:pointCompositeIndices": [0, 0],
                        "mars:pointLabels": ["A", "B"],
                    }
                ],
            }
            if case == "no-mapping":
                del payload["coverages"][0]["mars:pointCompositeIndices"]
            elif case == "wrong-mapping":
                payload["coverages"][0]["mars:pointCompositeIndices"] = [0, 1]
        monkeypatch.setattr(Covjsonkit, "encode", lambda *args: SimpleNamespace(from_polytope=lambda tree: payload))
        supported, error = _covjsonkit_reads_label_tags()
        assert supported == (case in ("pointseries", "multipointseries"))
        assert (error is None) == supported


class TestLabelsValidation:
    """Unit tests for labels parsing and validation (no data retrieval)."""

    def setup_method(self):
        today = datetime.today()
        yesterday = today - timedelta(days=1)
        self.date = yesterday.strftime("%Y%m%d")

        self.request = {
            "class": "od",
            "stream": "enfo",
            "type": "pf",
            "date": self.date,
            "time": "0000",
            "levtype": "sfc",
            "expver": "0001",
            "domain": "g",
            "param": "167",
            "number": "1",
            "feature": {
                "type": "timeseries",
                "points": [[-9.10, 38.78], [51.5, 6.5]],
                "labels": ["Lisbon", "Dusseldorf"],
                "time_axis": "step",
                "axes": ["latitude", "longitude"],
                "range": {"start": 0, "end": 3},
            },
        }

        self.options = {
            "axis_config": [
                {
                    "axis_name": "date",
                    "transformations": [{"name": "merge", "other_axis": "time", "linkers": ["T", "00"]}],
                },
                {
                    "axis_name": "values",
                    "transformations": [
                        {
                            "name": "mapper",
                            "type": "octahedral",
                            "resolution": 1280,
                            "axes": ["latitude", "longitude"],
                        }
                    ],
                },
                {"axis_name": "levelist", "transformations": [{"name": "type_change", "type": "str"}]},
                {"axis_name": "latitude", "transformations": [{"name": "reverse", "is_reverse": True}]},
                {"axis_name": "longitude", "transformations": [{"name": "cyclic", "range": [0, 360]}]},
                {"axis_name": "step", "transformations": [{"name": "type_change", "type": "int"}]},
                {"axis_name": "number", "transformations": [{"name": "type_change", "type": "int"}]},
            ],
            "compressed_axes_config": [
                "longitude",
                "latitude",
                "levtype",
                "step",
                "date",
                "domain",
                "expver",
                "param",
                "class",
                "stream",
                "type",
                "number",
            ],
            "pre_path": {
                "class": "od",
                "expver": "0001",
                "levtype": "sfc",
                "stream": "enfo",
                "type": "pf",
                "domain": "g",
            },
        }

        conf = Conflator(app_name="polytope_mars", model=PolytopeMarsConfig).load()
        self.cf = conf.model_dump()
        self.cf["options"] = self.options

    def _build_request_shapes(self, request):
        """Build the polytope Request from a polytope-mars request dict (without data retrieval)."""
        pm = PolytopeMars(self.cf)
        request = copy.deepcopy(request)
        feature_config = request.pop("feature")
        feature_config_copy = feature_config.copy()
        feature_type = feature_config["type"]

        # Replicate the time_axis pre-processing from api.py
        if feature_type == "timeseries":
            if "axes" in feature_config:
                if feature_config["axes"] == "step":
                    del feature_config["axes"]
                    del feature_config_copy["axes"]
                    feature_config["time_axis"] = "step"
                    feature_config_copy["time_axis"] = "step"

        feature = pm._feature_factory(feature_type, feature_config, pm.conf)
        feature.validate(request, feature_config_copy)
        request = feature.parse(request, feature_config_copy)
        s = pm._create_base_shapes(request, feature_type)
        s.extend(feature.get_shapes())
        return Request(*s), feature

    # -- Basic acceptance tests --

    def test_labels_accepted_in_feature_config(self):
        """Labels field is accepted without error when count matches points."""
        preq, feature = self._build_request_shapes(self.request)
        assert feature.labels == ["Lisbon", "Dusseldorf"]

    def test_labels_none_when_not_provided(self):
        """When labels is omitted, feature.labels is None."""
        request = copy.deepcopy(self.request)
        del request["feature"]["labels"]
        preq, feature = self._build_request_shapes(request)
        assert feature.labels is None

    def test_labels_single_point(self):
        """Labels works with a single point."""
        request = copy.deepcopy(self.request)
        request["feature"]["points"] = [[48.0, 11.0]]
        request["feature"]["labels"] = ["Munich"]
        preq, feature = self._build_request_shapes(request)
        assert feature.labels == ["Munich"]

    def test_labels_many_points(self):
        """Labels works with many points."""
        request = copy.deepcopy(self.request)
        points = [[-9.10, 38.78], [51.5, 6.5], [48.0, 11.0], [40.4, -3.7]]
        labels = ["Lisbon", "Dusseldorf", "Munich", "Madrid"]
        request["feature"]["points"] = points
        request["feature"]["labels"] = labels
        preq, feature = self._build_request_shapes(request)
        assert feature.labels == labels

    # -- Validation error tests --

    def test_labels_mismatch_too_few(self):
        """Raises ValueError when fewer labels than points."""
        request = copy.deepcopy(self.request)
        request["feature"]["labels"] = ["Lisbon"]  # only 1, but 2 points
        with pytest.raises(ValueError, match="Number of labels"):
            self._build_request_shapes(request)

    def test_labels_mismatch_too_many(self):
        """Raises ValueError when more labels than points."""
        request = copy.deepcopy(self.request)
        request["feature"]["labels"] = ["Lisbon", "Dusseldorf", "Munich"]  # 3, but 2 points
        with pytest.raises(ValueError, match="Number of labels"):
            self._build_request_shapes(request)

    def test_labels_empty_list_with_points(self):
        """Raises ValueError when labels is empty but points exist."""
        request = copy.deepcopy(self.request)
        request["feature"]["labels"] = []
        with pytest.raises(ValueError, match="Number of labels"):
            self._build_request_shapes(request)

    # -- Shape construction tests --

    @staticmethod
    def _point_shapes(preq):
        """The single-point Point shapes inside the lat/lon Union built by the timeseries feature."""
        union = next(s for s in preq.shapes if isinstance(s, shapes.Union))
        return list(union._shapes)

    def _tags(self, preq):
        return [p.tag for p in self._point_shapes(preq)]

    def test_labels_passed_as_tag_to_point_shapes(self):
        """Each point is its own nearest-neighbour Point, tagged (index, label)."""
        request = copy.deepcopy(self.request)
        preq, feature = self._build_request_shapes(request)
        points = self._point_shapes(preq)
        assert [p.values for p in points] == [[[-9.10, 38.78]], [[51.5, 6.5]]]
        assert all(p.method == "nearest" for p in points)
        assert self._tags(preq) == [(0, "Lisbon"), (1, "Dusseldorf")]

    def test_no_labels_tags_with_index_only(self):
        """When labels is not provided, points are still tagged with (index, None)."""
        request = copy.deepcopy(self.request)
        del request["feature"]["labels"]
        preq, feature = self._build_request_shapes(request)
        assert self._tags(preq) == [(0, None), (1, None)]

    def test_single_point_tag(self):
        request = copy.deepcopy(self.request)
        request["feature"]["points"] = [[48.0, 11.0]]
        request["feature"]["labels"] = ["Munich"]
        preq, feature = self._build_request_shapes(request)
        assert self._tags(preq) == [(0, "Munich")]

    def test_labels_with_swapped_axes(self):
        """Labels work correctly when axes are [longitude, latitude]."""
        request = copy.deepcopy(self.request)
        request["feature"]["axes"] = ["longitude", "latitude"]
        request["feature"]["points"] = [[38.78, -9.10], [6.5, 51.5]]
        request["feature"]["labels"] = ["Lisbon", "Dusseldorf"]
        preq, feature = self._build_request_shapes(request)
        assert all(p.axes() == ["longitude", "latitude"] for p in self._point_shapes(preq))
        assert self._tags(preq) == [(0, "Lisbon"), (1, "Dusseldorf")]

    def test_labels_numeric_values(self):
        """Labels can be numeric (e.g. station IDs)."""
        request = copy.deepcopy(self.request)
        request["feature"]["labels"] = [12345, 67890]
        preq, feature = self._build_request_shapes(request)
        assert self._tags(preq) == [(0, 12345), (1, 67890)]

    def test_labels_not_allowed_without_points(self):
        """If points is empty but labels is provided, validation fails."""
        request = copy.deepcopy(self.request)
        request["feature"]["points"] = []
        request["feature"]["labels"] = ["Lisbon"]
        # This should fail because points is empty but labels has values
        # The parse step will fail because points[0] doesn't exist
        with pytest.raises((ValueError, IndexError)):
            self._build_request_shapes(request)

    def test_labels_duplicate_values_rejected(self):
        """The same label may not be used for more than one point."""
        request = copy.deepcopy(self.request)
        request["feature"]["labels"] = ["Airport", "Airport"]
        with pytest.raises(ValueError, match="unique"):
            self._build_request_shapes(request)

    @pytest.mark.data
    def test_per_point_tags_reach_result_tree(self):
        """Every requested point's tag reaches the tree; points snapping to one grid point keep both tags."""
        gj = pytest.importorskip("pygribjump")
        request = copy.deepcopy(self.request)
        request["feature"]["points"] = [[38.78, -9.10], [38.781, -9.101], [51.5, 6.5]]
        request["feature"]["labels"] = ["Lisbon_A", "Lisbon_B", "Dusseldorf"]
        preq, _ = self._build_request_shapes(request)
        try:
            result = Polytope(datacube=gj.GribJump(), options=self.cf["options"]).retrieve(preq)
        except Exception as e:
            if "gribjump" in str(e).lower() or "fdb" in str(e).lower():
                pytest.skip("GribJump/FDB not available for integration test")
            raise

        tag_sets = set()

        def walk(node):
            if node.axis.name == "longitude":
                tag_sets.add(frozenset(node.tags))
            for child in node.children:
                walk(child)

        walk(result)
        assert frozenset({(0, "Lisbon_A"), (1, "Lisbon_B")}) in tag_sets
        assert frozenset({(2, "Dusseldorf")}) in tag_sets

    def test_labels_must_be_list(self):
        """Raises ValueError when labels is not a list."""
        request = copy.deepcopy(self.request)
        request["feature"]["labels"] = "Lisbon"
        with pytest.raises(ValueError, match="must be a list"):
            self._build_request_shapes(request)

    @pytest.mark.parametrize("bad_label", [None, ["a"], {"a": 1}, 1.5, True])
    def test_labels_invalid_type(self, bad_label):
        """Raises ValueError when a label is not a string or integer."""
        request = copy.deepcopy(self.request)
        request["feature"]["labels"] = ["Lisbon", bad_label]
        with pytest.raises(ValueError, match="strings or integers"):
            self._build_request_shapes(request)


@pytest.mark.data
class TestLabelsIntegration:
    """Integration tests that verify the full extract pipeline accepts labels.

    These tests use the PolytopeMars API but may skip actual data retrieval
    if gribjump is not available.
    """

    def setup_method(self):
        today = datetime.today()
        yesterday = today - timedelta(days=1)
        self.date = yesterday.strftime("%Y%m%d")

        self.options = {
            "axis_config": [
                {
                    "axis_name": "date",
                    "transformations": [{"name": "merge", "other_axis": "time", "linkers": ["T", "00"]}],
                },
                {
                    "axis_name": "values",
                    "transformations": [
                        {
                            "name": "mapper",
                            "type": "octahedral",
                            "resolution": 1280,
                            "axes": ["latitude", "longitude"],
                        }
                    ],
                },
                {"axis_name": "levelist", "transformations": [{"name": "type_change", "type": "str"}]},
                {"axis_name": "latitude", "transformations": [{"name": "reverse", "is_reverse": True}]},
                {"axis_name": "longitude", "transformations": [{"name": "cyclic", "range": [0, 360]}]},
                {"axis_name": "step", "transformations": [{"name": "type_change", "type": "int"}]},
                {"axis_name": "number", "transformations": [{"name": "type_change", "type": "int"}]},
            ],
            "compressed_axes_config": [
                "longitude",
                "latitude",
                "levtype",
                "step",
                "date",
                "domain",
                "expver",
                "param",
                "class",
                "stream",
                "type",
                "number",
            ],
            "pre_path": {
                "class": "od",
                "expver": "0001",
                "levtype": "sfc",
                "stream": "enfo",
                "type": "pf",
                "domain": "g",
            },
        }

        conf = Conflator(app_name="polytope_mars", model=PolytopeMarsConfig).load()
        self.cf = conf.model_dump()
        self.cf["options"] = self.options

    def test_extract_with_labels(self):
        """Full extract pipeline accepts labels without error."""
        request = {
            "class": "od",
            "stream": "enfo",
            "type": "pf",
            "date": self.date,
            "time": "0000",
            "levtype": "sfc",
            "expver": "0001",
            "domain": "g",
            "param": "167",
            "number": "1",
            "feature": {
                "type": "timeseries",
                "points": [[-9.10, 38.78], [51.5, 6.5]],
                "labels": ["Lisbon", "Dusseldorf"],
                "time_axis": "step",
                "axes": ["latitude", "longitude"],
                "range": {"start": 0, "end": 3},
            },
        }
        try:
            result = PolytopeMars(self.cf).extract(request)
            assert result is not None
        except Exception as e:
            # If gribjump/FDB is not available, the test should not fail on that
            if "GribJump" in str(type(e).__name__) or "fdb" in str(e).lower() or "gribjump" in str(e).lower():
                pytest.skip("GribJump/FDB not available for integration test")
            raise

    def test_extract_without_labels_still_works(self):
        """Full extract pipeline still works when labels is not provided."""
        request = {
            "class": "od",
            "stream": "enfo",
            "type": "pf",
            "date": self.date,
            "time": "0000",
            "levtype": "sfc",
            "expver": "0001",
            "domain": "g",
            "param": "167",
            "number": "1",
            "feature": {
                "type": "timeseries",
                "points": [[-9.10, 38.78]],
                "time_axis": "step",
                "axes": ["latitude", "longitude"],
                "range": {"start": 0, "end": 3},
            },
        }
        try:
            result = PolytopeMars(self.cf).extract(request)
            assert result is not None
        except Exception as e:
            if "GribJump" in str(type(e).__name__) or "fdb" in str(e).lower() or "gribjump" in str(e).lower():
                pytest.skip("GribJump/FDB not available for integration test")
            raise

    @requires_label_output
    def test_merged_points_duplicate_coverages(self):
        """When two points snap to the same grid cell, each label gets its own coverage."""
        request = {
            "class": "od",
            "stream": "enfo",
            "type": "pf",
            "date": self.date,
            "time": "0000",
            "levtype": "sfc",
            "expver": "0001",
            "domain": "g",
            "param": "167",
            "number": "1",
            "feature": {
                "type": "timeseries",
                # Two points very close together (snap to same grid point) + one distinct
                "points": [[-9.10, 38.78], [-9.11, 38.79], [51.5, 6.5]],
                "labels": ["Lisbon_StationA", "Lisbon_StationB", "Dusseldorf"],
                "time_axis": "step",
                "axes": ["latitude", "longitude"],
                "range": {"start": 0, "end": 3},
            },
        }
        try:
            result = PolytopeMars(self.cf).extract(request)
        except Exception as e:
            if "GribJump" in str(type(e).__name__) or "fdb" in str(e).lower() or "gribjump" in str(e).lower():
                pytest.skip("GribJump/FDB not available for integration test")
            raise

        coverages = result["coverages"]

        # Should get 3 coverages even though only 2 unique grid points
        assert len(coverages) == 3

        # Collect labels from all coverages
        labels = [c["mars:metadata"]["label"] for c in coverages]
        assert "Lisbon_StationA" in labels
        assert "Lisbon_StationB" in labels
        assert "Dusseldorf" in labels

    @requires_label_output
    def test_merged_points_same_data(self):
        """Coverages for merged points have identical data values."""
        request = {
            "class": "od",
            "stream": "enfo",
            "type": "pf",
            "date": self.date,
            "time": "0000",
            "levtype": "sfc",
            "expver": "0001",
            "domain": "g",
            "param": "167",
            "number": "1",
            "feature": {
                "type": "timeseries",
                # Two points that will snap to the same grid point
                "points": [[-9.10, 38.78], [-9.11, 38.79]],
                "labels": ["StationA", "StationB"],
                "time_axis": "step",
                "axes": ["latitude", "longitude"],
                "range": {"start": 0, "end": 3},
            },
        }
        try:
            result = PolytopeMars(self.cf).extract(request)
        except Exception as e:
            if "GribJump" in str(type(e).__name__) or "fdb" in str(e).lower() or "gribjump" in str(e).lower():
                pytest.skip("GribJump/FDB not available for integration test")
            raise

        coverages = result["coverages"]
        assert len(coverages) == 2

        # Both coverages should have the same coordinates (same grid point); covjsonkit PointSeries uses y/x
        lat_a = coverages[0]["domain"]["axes"]["y"]["values"]
        lat_b = coverages[1]["domain"]["axes"]["y"]["values"]
        lon_a = coverages[0]["domain"]["axes"]["x"]["values"]
        lon_b = coverages[1]["domain"]["axes"]["x"]["values"]
        assert lat_a == lat_b
        assert lon_a == lon_b

        # Both coverages should have identical data values
        param_key = list(coverages[0]["ranges"].keys())[0]
        values_a = coverages[0]["ranges"][param_key]["values"]
        values_b = coverages[1]["ranges"][param_key]["values"]
        assert values_a == values_b

        # But different labels
        id_a = coverages[0]["mars:metadata"]["label"]
        id_b = coverages[1]["mars:metadata"]["label"]
        assert id_a != id_b
        assert {id_a, id_b} == {"StationA", "StationB"}

    @requires_label_output
    def test_merged_points_no_labels(self):
        """Without labels, merged points are still returned once per requested point."""
        request = {
            "class": "od",
            "stream": "enfo",
            "type": "pf",
            "date": self.date,
            "time": "0000",
            "levtype": "sfc",
            "expver": "0001",
            "domain": "g",
            "param": "167",
            "number": "1",
            "feature": {
                "type": "timeseries",
                # Two points that snap to same grid point, no labels
                "points": [[-9.10, 38.78], [-9.11, 38.79]],
                "time_axis": "step",
                "axes": ["latitude", "longitude"],
                "range": {"start": 0, "end": 3},
            },
        }
        try:
            result = PolytopeMars(self.cf).extract(request)
        except Exception as e:
            if "GribJump" in str(type(e).__name__) or "fdb" in str(e).lower() or "gribjump" in str(e).lower():
                pytest.skip("GribJump/FDB not available for integration test")
            raise

        coverages = result["coverages"]
        # The number of points returned always matches the number requested
        assert len(coverages) == 2
        for c in coverages:
            assert "label" not in c["mars:metadata"]


# -- Longitude compression guard --
#
# Polytope stamps a tag on a tree node, not on a value. A compressed longitude node holds several
# cells, so the cells of different requested points could end up sharing one combined tag set and
# labels could not be assigned per cell. Point features therefore drop "longitude" from the
# compressed axes (Feature.uncompressed_axes). The in-memory pipeline tests below apply that rule themselves; the
# streaming extraction does not read tags yet and leaves the compressed axes as configured (see
# TestLongitudeCompressionGuard).

_COMMON_REQUEST = {
    "class": "od",
    "stream": "enfo",
    "type": "pf",
    "time": "0000",
    "expver": "0001",
    "domain": "g",
    "number": "1",
}


def _guard_request(feature_name, labelled=True):
    """A minimal valid request for ``feature_name`` (point features and, as controls, area features)."""
    date = (datetime.today() - timedelta(days=1)).strftime("%Y%m%d")
    points = [[-9.10, 38.78], [-9.11, 38.79]]
    labels = {"labels": ["A", "B"]} if labelled else {}
    if feature_name == "timeseries":
        extra = {
            "levtype": "sfc",
            "param": "167",
            "feature": {
                "type": "timeseries",
                "points": points,
                "time_axis": "step",
                "axes": ["latitude", "longitude"],
                "range": {"start": 0, "end": 3},
                **labels,
            },
        }
    elif feature_name == "position":
        extra = {
            "levtype": "sfc",
            "param": "167",
            "step": "0",
            "feature": {"type": "position", "points": points, **labels},
        }
    elif feature_name == "verticalprofile":
        extra = {
            "levtype": "pl",
            "param": "203/133",
            "step": "0",
            "levelist": "0/to/1000",
            "feature": {"type": "verticalprofile", "points": points, "axes": "levelist", **labels},
        }
    elif feature_name == "polygon":
        extra = {
            "levtype": "sfc",
            "param": "167",
            "step": "0",
            "feature": {
                "type": "polygon",
                "shape": [[40.0, -105.0], [40.0, -104.0], [41.0, -104.0], [41.0, -105.0], [40.0, -105.0]],
            },
        }
    elif feature_name == "boundingbox":
        extra = {
            "levtype": "sfc",
            "param": "167",
            "step": "0",
            "feature": {"type": "boundingbox", "points": [[0, 0], [1, 1]]},
        }
    else:
        raise ValueError(feature_name)
    return {**_COMMON_REQUEST, "date": date, **extra}


class _StopRetrieve(Exception):
    """Raised by the fake Polytope to end the extraction right after the Polytope options were built."""


def _options_given_to_polytope(monkeypatch, cf, request):
    """Run ``PolytopeMars.extract`` with Polytope stubbed; return the options Polytope was built with.

    The streaming extraction builds its ``Polytope`` in ``BlockExtractor._slice`` from
    ``polytope_feature.polytope``; no GribJump/FDB is needed because the datacube handle comes from the factory
    and the fake Polytope stops the extraction before it is used.
    """
    import polytope_feature.polytope as polytope_module

    captured = {}

    class FakePolytope:
        def __init__(self, datacube, options, context=None):
            captured["options"] = options
            raise _StopRetrieve

    monkeypatch.setattr(polytope_module, "Polytope", FakePolytope)
    with pytest.raises(_StopRetrieve):
        PolytopeMars(cf, datacube_factory=lambda: object()).extract(request)
    return captured["options"]


class TestLongitudeCompressionGuard:
    """Compressed axes handed to Polytope by the streaming extraction; no FDB needed (Polytope is stubbed).

    On the pre-streaming path (``PolytopeMars.retrieve_data``) point features removed "longitude" from the
    compressed axes, so that the tag of each labelled point stayed on its own longitude node
    (``Feature.uncompressed_axes``). The streaming extraction does not read per-point tags yet (labels are
    validated and tagged, but have no effect on the output), so it does not apply that setting: it gives
    Polytope the configured ``compressed_axes_config`` unchanged for every feature, labelled or not. These tests
    pin that, and that the features still declare the hook for when streaming reads labels.
    """

    @pytest.fixture
    def cf(self):
        validation = TestLabelsValidation()
        validation.setup_method()
        return validation.cf

    @pytest.mark.parametrize("feature_name", ["timeseries", "position", "verticalprofile", "polygon", "boundingbox"])
    @pytest.mark.parametrize("labelled", [True, False])
    def test_streaming_keeps_configured_compressed_axes(self, monkeypatch, cf, feature_name, labelled):
        configured = list(cf["options"]["compressed_axes_config"])
        assert "longitude" in configured  # the shared config does compress longitude

        options = _options_given_to_polytope(monkeypatch, cf, _guard_request(feature_name, labelled))

        assert options["compressed_axes_config"] == configured

    def test_shared_config_is_not_modified(self, monkeypatch, cf):
        pm = PolytopeMars(cf, datacube_factory=lambda: object())
        import polytope_feature.polytope as polytope_module

        class FakePolytope:
            def __init__(self, datacube, options, context=None):
                raise _StopRetrieve

        monkeypatch.setattr(polytope_module, "Polytope", FakePolytope)
        for _ in range(2):  # a second request must see the same, unmodified config
            with pytest.raises(_StopRetrieve):
                pm.extract(_guard_request("timeseries"))
        assert "longitude" in pm.conf.options.compressed_axes_config

    @pytest.mark.parametrize("feature_name", ["timeseries", "position", "verticalprofile"])
    def test_feature_hook(self, cf, feature_name):
        pm = PolytopeMars(cf)
        feature_config = _guard_request(feature_name)["feature"]
        assert pm._feature_factory(feature_name, feature_config, pm.conf).uncompressed_axes() == ["longitude"]

    @pytest.mark.parametrize("feature_name", ["polygon", "boundingbox"])
    def test_feature_hook_default_is_empty(self, cf, feature_name):
        pm = PolytopeMars(cf)
        feature_config = _guard_request(feature_name)["feature"]
        assert pm._feature_factory(feature_name, feature_config, pm.conf).uncompressed_axes() == []


# -- In-memory polytope pipeline (no FDB) --
#
# Real Polytope slicing and tag stamping on a small in-memory octahedral grid (xarray backend), then the
# covjsonkit encoder. Two things differ from production and are emulated:
#   * the xarray backend has no nearest-neighbour search (it is implemented in the FDB backend only), so
#     nearest queries run the FDB backend's own ``nearest_lat_lon_search`` on the sliced tree;
#   * leaf values are synthetic (``lon + 1000 * step_index``) so each cell/step is recognisable.

OCTAHEDRAL_N = 80
# Grid cells of an O80 grid (latitude row 47.66 has two cells at lon 10.71 and 12.86, row 48.78 has lon 10.98)
CELL_1 = (47.663246264843, 10.714285714286)
CELL_2 = (47.663246264843, 12.857142857143)
CELL_3 = (48.784729330535, 10.975609756098)


def _polytope_lacks_nearest_retag():
    try:
        from polytope_feature.datacube.backends.fdb import FDBDatacube
    except ImportError:
        return False
    return not hasattr(FDBDatacube, "_retag_nearest_lons")


_POLYTOPE_LACKS_NEAREST_RETAG = _polytope_lacks_nearest_retag()


def _in_memory_tree(feature, compressed_axes, nearest, steps=(0, 6), levels=None):
    """Slice the feature's shapes on an in-memory O80 grid; returns the polytope result tree.

    The grid has a ``step`` axis and, when ``levels`` is given, a ``levelist`` axis (vertical profiles).
    """
    xr = pytest.importorskip("xarray")
    from polytope_feature.datacube.backends.fdb import FDBDatacube

    n_cells = sum(4 * i + 16 for i in range(1, OCTAHEDRAL_N + 1)) * 2
    steps = list(steps)
    dims = ("step", "values")
    shape = (len(steps), n_cells)
    coords = {"step": steps}
    selects = [shapes.Select("step", steps)]
    if levels is not None:
        dims = ("step", "levelist", "values")
        shape = (len(steps), len(levels), n_cells)
        coords["levelist"] = list(levels)
        selects.append(shapes.Select("levelist", list(levels)))
    coords["values"] = np.arange(n_cells)  # coordinate order is axis order for polytope's xarray backend
    coords["latitude"] = ("values", np.zeros(n_cells))
    coords["longitude"] = ("values", np.zeros(n_cells))
    data = xr.DataArray(np.zeros(shape), dims=dims, coords=coords, name="2t")
    options = {
        "axis_config": [
            {
                "axis_name": "values",
                "transformations": [
                    {
                        "name": "mapper",
                        "type": "octahedral",
                        "resolution": OCTAHEDRAL_N,
                        "axes": ["latitude", "longitude"],
                    }
                ],
            },
            {"axis_name": "latitude", "transformations": [{"name": "reverse", "is_reverse": True}]},
            {"axis_name": "longitude", "transformations": [{"name": "cyclic", "range": [0, 360]}]},
        ],
        "compressed_axes_config": compressed_axes,
    }
    api = Polytope(datacube=data, options=options)
    (union,) = feature.get_shapes()
    if not nearest:
        # Exact grid cells: no nearest-neighbour search needed
        for point in union._shapes:
            point.method = None
    tree = api.retrieve(Request(*selects, union))
    if nearest:
        stub = SimpleNamespace(
            nearest_search=api.datacube.nearest_search, grid_transformation=SimpleNamespace(is_irregular=False)
        )
        # Polytope's own helpers that the search calls on ``self`` (e.g. _retag_nearest_lons, newer releases only)
        for name in ("_retag_nearest_lons",):
            if hasattr(FDBDatacube, name):
                setattr(stub, name, inspect.getattr_static(FDBDatacube, name).__get__(stub, FDBDatacube))
        # The search takes the node whose children are the latitude nodes
        lat_parent = tree
        while lat_parent.children[0].axis.name != "latitude":
            lat_parent = lat_parent.children[0]
        FDBDatacube.nearest_lat_lon_search(stub, lat_parent)
    return tree


def _same_cell(lat, lon, cells):
    return any(np.isclose(lat, c_lat, rtol=1e-9) and np.isclose(lon, c_lon, rtol=1e-9) for c_lat, c_lon in cells)


def _encode_in_memory_tree(tree, feature_type="timeseries", missing_cells=()):
    """Put the polytope tree under the MARS axes the encoder expects, fill synthetic values, encode.

    The value of a cell is ``lon + 1000 * step_index + 100000 * level_index``. Cells listed in
    ``missing_cells`` ((lat, lon) pairs) get ``None`` for every step/level, as FDB data that is missing.
    """
    from covjsonkit.api import Covjsonkit

    step_node = tree.children[0]

    def fill(n, path):
        path = {**path, n.axis.name: n.values}
        if not n.children and n.axis.name == "longitude":
            lat = path["latitude"][0]
            n.result = [
                None if _same_cell(lat, lon, missing_cells) else float(lon) + 1000 * s + 100000 * lev
                for lev in range(len(path.get("levelist", (0,))))
                for s in range(len(path.get("step", (0,))))
                for lon in n.values
            ]
        for child in n.children:
            fill(child, path)

    fill(step_node, {})
    root = _under_mars_axes(step_node)
    return Covjsonkit().encode("CoverageCollection", feature_type).from_polytope(root)


def _coverage_summary(covjson):
    """(label, lat, lon, values) per logical requested point (including MPS mappings)."""
    return [(label, points[0][0], points[0][1], values) for label, points, values in _coverages(covjson)]


@requires_label_output
class TestInMemoryPipeline:
    """Slice -> tag -> encode on an in-memory grid, with the compressed axes the API would use."""

    @pytest.fixture
    def validation(self):
        validation = TestLabelsValidation()
        validation.setup_method()
        return validation

    def _feature(self, validation, points, labels):
        request = copy.deepcopy(validation.request)
        request["feature"]["points"] = [list(p) for p in points]
        if labels is None:
            del request["feature"]["labels"]
        else:
            request["feature"]["labels"] = labels
        return validation._build_request_shapes(request)[1]

    def _run(self, validation, points, labels, nearest):
        feature = self._feature(validation, points, labels)
        # The rule labels need (the pre-streaming PolytopeMars.retrieve_data applied it):
        # the feature decides which axes stay uncompressed
        compressed = [a for a in ["step", "latitude", "longitude"] if a not in feature.uncompressed_axes()]
        tree = _in_memory_tree(feature, compressed, nearest)
        return tree, _encode_in_memory_tree(tree)

    @staticmethod
    def _leaf_tags(tree):
        found = {}

        def walk(n):
            if n.axis.name == "longitude":
                for i, lon in enumerate(n.values):
                    tags = n.tags_of_point(i) if hasattr(n, "tags_of_point") else n.tags
                    found[(n.parent.values[0], (lon,))] = tags
            for child in n.children:
                walk(child)

        walk(tree)
        return found

    def test_exact_cells_each_label_gets_its_own_coverage(self, validation):
        """Four requests become three unique cells, with all four identities in request order."""
        points = [CELL_1, CELL_2, CELL_1, CELL_3]
        tree, covjson = self._run(validation, points, ["A", "B", "C", "D"], nearest=False)

        leaf_tags = self._leaf_tags(tree)
        assert leaf_tags[(CELL_1[0], (CELL_1[1],))] == {(0, "A"), (2, "C")}
        assert leaf_tags[(CELL_2[0], (CELL_2[1],))] == {(1, "B")}
        assert leaf_tags[(CELL_3[0], (CELL_3[1],))] == {(3, "D")}

        summary = _coverage_summary(covjson)
        assert [s[0] for s in summary] == ["A", "B", "C", "D"]
        for (_, lat, lon, values), (want_lat, want_lon) in zip(summary, points):
            assert (lat, lon) == pytest.approx((want_lat, want_lon))
            assert values == pytest.approx([want_lon, want_lon + 1000])
        assert summary[0][1:] == summary[2][1:]  # same cell: same coordinates and data, own label

    def test_exact_cells_unlabelled_still_one_coverage_per_point(self, validation):
        _, covjson = self._run(validation, [CELL_1, CELL_1, CELL_2], None, nearest=False)
        summary = _coverage_summary(covjson)
        assert [s[0] for s in summary] == [None, None, None]
        assert [s[2] for s in summary] == pytest.approx([CELL_1[1], CELL_1[1], CELL_2[1]])
        assert all("label" not in c["mars:metadata"] for c in covjson["coverages"])

    def test_nearest_points_snapping_to_one_cell_keep_their_labels(self, validation):
        """Requested points that snap to the same cell (and a distant one) keep one coverage and label each."""
        points = [(48.0, 11.0), (48.0, 11.2), (50.0, 11.3)]
        _, covjson = self._run(validation, points, ["A", "B", "D"], nearest=True)
        summary = _coverage_summary(covjson)
        assert [s[0] for s in summary] == ["A", "B", "D"]
        assert summary[0][1:] == summary[1][1:]

    @pytest.mark.xfail(
        _POLYTOPE_LACKS_NEAREST_RETAG,
        strict=True,
        reason="polytope's nearest-neighbour search leaves tags on cells it examined but did not choose; "
        "needs retagging in polytope's FDB backend (FDBDatacube._retag_nearest_lons, polytope-python >= 2.1.21; "
        "see TIMESERIES_LABELS.md, Problem 2)",
    )
    @pytest.mark.parametrize(
        "points, want",
        [
            ([(48.0, 11.0), (48.0, 12.5)], [CELL_1, CELL_2]),  # same row, different cells
            ([(48.0, 11.0), (48.5, 11.0)], [CELL_1, CELL_3]),  # neighbouring rows
        ],
        ids=["same-row", "adjacent-rows"],
    )
    def test_nearest_points_on_neighbouring_cells_get_one_cell_each(self, validation, points, want):
        _, covjson = self._run(validation, points, ["A", "B"], nearest=True)
        summary = _coverage_summary(covjson)
        assert len(summary) == 2
        assert [s[0] for s in summary] == ["A", "B"]
        assert [c for s in summary for c in s[1:3]] == pytest.approx([c for cell in want for c in cell])

    @pytest.mark.parametrize("labelled", [True, False], ids=["labels", "no-labels"])
    def test_mapping_round_trip_keeps_duplicate_null_and_request_order(self, validation, labelled):
        from covjsonkit.api import Covjsonkit

        points = [CELL_3, CELL_1, CELL_1, CELL_2]
        labels = ["C", "A", "Duplicate", "Missing"] if labelled else None
        tree, _ = self._run(validation, points, labels, nearest=False)
        covjson = _encode_in_memory_tree(tree, missing_cells=(CELL_2,))
        (coverage,) = covjson["coverages"]
        assert coverage["mars:pointCompositeIndices"] == [2, 0, 0, 1]
        assert len(coverage["domain"]["axes"]["composite"]["values"]) == 3
        assert coverage["ranges"]["2t"]["values"][1::3] == [None, None]
        summary = _coverage_summary(covjson)
        assert [entry[0] for entry in summary] == (labels if labelled else [None] * 4)
        ds = Covjsonkit().decode(covjson).to_xarray()
        assert ds.sizes["points"] == 4
        assert ds.longitude.values.tolist() == pytest.approx([point[1] for point in points])
        assert ds.latitude.values.tolist() == pytest.approx([point[0] for point in points])
        assert np.isnan(ds["2t"].values[:, 3]).all()
        np.testing.assert_array_equal(ds["2t"].values[:, 1], ds["2t"].values[:, 2])
        if labelled:
            assert coverage["mars:pointLabels"] == labels
            assert ds.label.values.tolist() == labels
        else:
            assert "mars:pointLabels" not in coverage and "label" not in ds.coords

    def test_one_mps_coverage_per_member_and_run(self):
        from covjsonkit.api import Covjsonkit

        def run_tree(date, offset):
            step = _tree_node("step", (0, 6))
            for lat, lon, values, tags in [
                (48.0, 11.0, [1, 2, 10, 20], {(1, "West"), (2, "Duplicate")}),
                (50.0, 12.0, [3, 4, 30, 40], {(0, "East")}),
            ]:
                latitude = _tree_node("latitude", (lat,))
                longitude = _tree_node("longitude", (lon,), tags=tags)
                longitude.result = [float(value + offset) for value in values]
                latitude.add_child(longitude)
                step.add_child(latitude)
            return _under_mars_axes(step, extra_axes=(("number", (0, 1)),), date=np.datetime64(date))

        tree = run_tree("2025-01-01T00:00:00", 0)
        second = run_tree("2025-01-02T00:00:00", 100)
        tree.children[0].add_child(second.children[0].children[0])
        covjson = Covjsonkit().encode("CoverageCollection", "timeseries").from_polytope(tree)
        assert len(covjson["coverages"]) == 4
        assert len(_mps_requests(covjson)) == 12
        assert {(c["mars:metadata"]["number"], c["mars:metadata"]["Forecast date"]) for c in covjson["coverages"]} == {
            (number, date) for number in (0, 1) for date in ("2025-01-01T00:00:00Z", "2025-01-02T00:00:00Z")
        }
        for coverage in covjson["coverages"]:
            assert coverage["mars:pointCompositeIndices"] == [1, 0, 0]
            assert coverage["mars:pointLabels"] == ["East", "West", "Duplicate"]
            assert coverage["domain"]["axes"]["composite"]["values"] == [[11.0, 48.0], [12.0, 50.0]]
            meta = coverage["mars:metadata"]
            offset = 100 if meta["Forecast date"].startswith("2025-01-02") else 0
            expected = [1, 3, 2, 4] if meta["number"] == 0 else [10, 30, 20, 40]
            assert coverage["ranges"]["2t"]["values"] == [value + offset for value in expected]

    def test_multilevel_request_mapping(self, validation):
        from covjsonkit.api import Covjsonkit

        points = [CELL_3, CELL_1, CELL_1]
        labels = ["East", "West", "Duplicate"]
        feature = self._feature(validation, points, labels)
        tree = _in_memory_tree(feature, ["step", "latitude", "levelist"], nearest=False, levels=(500, 850))
        covjson = _encode_in_memory_tree(tree)
        (coverage,) = covjson["coverages"]
        assert coverage["mars:pointCompositeIndices"] == [[2, 3], [0, 1], [0, 1]]
        assert coverage["mars:pointLabels"] == labels
        assert len(_mps_requests(covjson)) == 3
        ds = Covjsonkit().decode(covjson).to_xarray()
        # #154's legacy default and #148's canonical default use different axis names/order.
        time_name = "t" if "t" in ds.dims else "step"
        assert dict(ds.sizes) == {time_name: 2, "points": 3, "levelist": 2}
        assert ds.levelist.values.tolist() == [500, 850]
        assert ds.label.values.tolist() == labels
        expected = [
            [[lon + 1000 * step + 100000 * level for level in range(2)] for _, lon in points] for step in range(2)
        ]
        np.testing.assert_allclose(ds["2t"].transpose(time_name, "points", "levelist").values, expected)


# -- Label output of every labelled feature (in-memory pipeline) --
#
# What polytope-mars -> polytope -> covjsonkit must produce (CHANGES_GUIDE sections 3–4):
# point identity/order/value/null semantics are shared across features. MultiPointSeries keeps unique
# cells and a request mapping; other point features use one coverage per requested point, polygons
# one per polygon. Labels are present only when supplied.
# The synthetic cell value is ``lon + 1000 * step_index + 100000 * level_index`` (see _encode_in_memory_tree).

# feature -> output domain type and the shape of the in-memory grid it is run on; ``offsets`` are the
# values of one coverage minus the cell longitude (timeseries: per step, vertical profile: per level)
_POINT_OUTPUT = {
    "timeseries": {"domain_type": "MultiPointSeries", "steps": (0, 6), "levels": None, "offsets": [0, 1000]},
    "position": {"domain_type": "PointSeries", "steps": (0,), "levels": None, "offsets": [0]},
    "verticalprofile": {
        "domain_type": "VerticalProfile",
        "steps": (0,),
        "levels": (500, 850),
        "offsets": [0, 100000],
    },
}
CELL_4 = (49.90621183571102, 11.25)  # nearest cell of (50.0, 11.3)


def _coverages(covjson):
    """(label, [(lat, lon), ...], values) per coverage; label is None when the key is absent."""
    if covjson.get("domainType") == "MultiPointSeries":
        return _mps_requests(covjson)
    result = []
    for c in covjson["coverages"]:
        axes = c["domain"]["axes"]
        if "composite" in axes:  # MultiPoint: x, y tuples
            points = [(lat, lon) for lon, lat in axes["composite"]["values"]]
        else:  # PointSeries / VerticalProfile: single x and y
            points = list(zip(axes["y"]["values"], axes["x"]["values"]))
        (range_,) = c["ranges"].values()
        result.append((c["mars:metadata"].get("label"), points, range_["values"]))
    return result


@requires_label_output
class TestLabelOutputPointFeatures:
    """Point features preserve one logical result per request (MPS uses a unique-cell mapping)."""

    FEATURES = list(_POINT_OUTPUT)

    @pytest.fixture
    def validation(self):
        validation = TestLabelsValidation()
        validation.setup_method()
        return validation

    def _run(self, validation, feature_name, points, labels, nearest=False, missing_cells=()):
        spec = _POINT_OUTPUT[feature_name]
        request = _guard_request(feature_name, labelled=False)
        request["feature"]["points"] = [list(p) for p in points]
        if labels is not None:
            request["feature"]["labels"] = labels
        feature = validation._build_request_shapes(request)[1]
        axes = ["step", "latitude", "longitude"] + (["levelist"] if spec["levels"] else [])
        compressed = [a for a in axes if a not in feature.uncompressed_axes()]
        tree = _in_memory_tree(feature, compressed, nearest, spec["steps"], spec["levels"])
        covjson = _encode_in_memory_tree(tree, feature_name, missing_cells)
        assert covjson["domainType"] == spec["domain_type"]
        assert feature.coverage_type() == ("PointSeries" if feature_name == "timeseries" else spec["domain_type"])
        if feature_name == "timeseries":
            assert len(covjson["coverages"]) == 1
        return covjson

    @staticmethod
    def _assert_coverages(covjson, feature_name, cells, labels, missing=()):
        """One logical result per cell request: coordinates, values, and optional label, in order."""
        offsets = _POINT_OUTPUT[feature_name]["offsets"]
        spec = _POINT_OUTPUT[feature_name]
        for c in covjson["coverages"]:
            axes = c["domain"]["axes"]
            if spec["domain_type"] == "VerticalProfile":
                assert axes["z"]["values"] == list(spec["levels"]) and len(axes["t"]["values"]) == 1
            else:
                assert "z" not in axes and len(axes["t"]["values"]) == len(spec["steps"])
        coverages = _coverages(covjson)
        assert len(coverages) == len(cells)
        for i, ((label, points, values), (lat, lon)) in enumerate(zip(coverages, cells)):
            assert points == [pytest.approx((lat, lon))], f"coverage {i}"
            if i in missing:
                assert values == [None] * len(offsets), f"coverage {i}"
            else:
                assert values == pytest.approx([lon + off for off in offsets]), f"coverage {i}"
        if feature_name == "timeseries":
            (coverage,) = covjson["coverages"]
            unique = sorted(set(cells))
            assert coverage["domain"]["axes"]["composite"]["values"] == [
                pytest.approx((lon, lat)) for lat, lon in unique
            ]
            assert coverage["mars:pointCompositeIndices"] == [unique.index(cell) for cell in cells]
            if labels is None:
                assert "mars:pointLabels" not in coverage
                assert all(label is None for label, _, _ in coverages)
            else:
                assert coverage["mars:pointLabels"] == labels
                assert [label for label, _, _ in coverages] == labels
            return
        metadata = [c["mars:metadata"] for c in covjson["coverages"]]
        if labels is None:
            assert all("label" not in m for m in metadata)
        else:
            assert all("label" in m for m in metadata)
            assert [m["label"] for m in metadata] == labels

    @pytest.mark.parametrize("feature_name", FEATURES)
    def test_labels_on_every_coverage_in_request_order(self, validation, feature_name):
        """Labels (not sorted; one is 0 and one a string) are written per coverage, in request order."""
        cells = [CELL_3, CELL_1, CELL_2]  # not in grid order either
        labels = ["Zulu", 0, "Alpha"]
        covjson = self._run(validation, feature_name, cells, labels)
        self._assert_coverages(covjson, feature_name, cells, labels)

    @pytest.mark.parametrize("feature_name", FEATURES)
    def test_no_label_key_without_labels(self, validation, feature_name):
        cells = [CELL_3, CELL_1, CELL_2]
        covjson = self._run(validation, feature_name, cells, None)
        self._assert_coverages(covjson, feature_name, cells, None)

    @pytest.mark.parametrize("feature_name", FEATURES)
    @pytest.mark.parametrize("labelled", [True, False], ids=["labels", "no-labels"])
    @pytest.mark.parametrize(
        "points, nearest",
        [
            ([CELL_1, CELL_1, CELL_4], False),  # the same cell requested twice
            ([(48.0, 11.0), (48.0, 11.2), (50.0, 11.3)], True),  # different points snapping to one cell
        ],
        ids=["exact-duplicate", "nearest-snap"],
    )
    def test_two_points_in_one_cell_give_two_coverages(self, validation, feature_name, labelled, points, nearest):
        labels = ["A", "B", "C"] if labelled else None
        covjson = self._run(validation, feature_name, points, labels, nearest=nearest)
        cells = [CELL_1, CELL_1, CELL_4]
        self._assert_coverages(covjson, feature_name, cells, labels)
        first, second, _ = _coverages(covjson)
        assert first[1:] == second[1:]  # same cell: identical coordinates and values

    @pytest.mark.parametrize("feature_name", FEATURES)
    @pytest.mark.parametrize("labelled", [True, False], ids=["labels", "no-labels"])
    @pytest.mark.parametrize("missing_index", [0, 1, 2], ids=["first", "middle", "last"])
    def test_point_without_data_is_kept_with_null_values(self, validation, feature_name, labelled, missing_index):
        """A requested point with no data keeps its coverage, position in the request and label; values are null."""
        cells = [CELL_1, CELL_2, CELL_3]
        labels = ["A", "B", "C"] if labelled else None
        covjson = self._run(validation, feature_name, cells, labels, missing_cells=[cells[missing_index]])
        self._assert_coverages(covjson, feature_name, cells, labels, missing={missing_index})
        # null in the serialised CoverageJSON too
        payload = json.loads(json.dumps(covjson))
        label, _, values = _coverages(payload)[missing_index]
        assert values == [None] * len(_POINT_OUTPUT[feature_name]["offsets"])
        assert label == (labels[missing_index] if labelled else None)


def _rect(lat0, lat1, lon0, lon1):
    return [[lat0, lon0], [lat0, lon1], [lat1, lon1], [lat1, lon0], [lat0, lon0]]


def _grid_cells(lat0, lat1, lon0, lon1):
    """The O80 grid cells (rounded lat, lon) inside a lat/lon rectangle (bounds chosen clear of any cell)."""
    import polytope_feature.datacube.transformations.datacube_mappers.mapper_types.octahedral as octahedral

    mapper = octahedral.OctahedralGridMapper("values", ["latitude", "longitude"], OCTAHEDRAL_N)
    return {
        (round(lat, 6), round(lon, 6))
        for lat in mapper.first_axis_vals()
        if lat0 <= lat <= lat1
        for lon in mapper.second_axis_vals([lat])
        if lon0 <= lon <= lon1
    }


# Two overlapping rectangles: A has rows 46.54/47.66/48.78, B rows 48.78/49.91; they share part of row 48.78
POLYGON_A = (46.0, 49.3, 10.0, 14.0)
POLYGON_B = (48.0, 50.5, 12.0, 16.0)


@requires_label_output
class TestLabelOutputPolygon:
    """polygon: one MultiPoint coverage per polygon, labelled per polygon, in request order."""

    @pytest.fixture
    def validation(self):
        validation = TestLabelsValidation()
        validation.setup_method()
        return validation

    def _run(self, validation, rectangles, labels):
        request = _guard_request("polygon", labelled=False)
        rings = [_rect(*r) for r in rectangles]
        request["feature"]["shape"] = rings if len(rings) > 1 else rings[0]
        if labels is not None:
            request["feature"]["labels"] = labels
        feature = validation._build_request_shapes(request)[1]
        compressed = [a for a in ["step", "latitude", "longitude"] if a not in feature.uncompressed_axes()]
        tree = _in_memory_tree(feature, compressed, nearest=False, steps=(0,))
        covjson = _encode_in_memory_tree(tree, "polygon")
        assert covjson["domainType"] == "MultiPoint" == feature.coverage_type()
        return covjson

    @staticmethod
    def _assert_coverages(covjson, rectangles, labels):
        """One coverage per polygon, in request order, holding exactly the cells inside that polygon."""
        coverages = _coverages(covjson)
        assert len(coverages) == len(rectangles)
        for (label, points, values), rectangle in zip(coverages, rectangles):
            cells = [(round(lat, 6), round(lon, 6)) for lat, lon in points]
            assert len(cells) == len(set(cells)), "a cell appears twice in one polygon's coverage"
            assert set(cells) == _grid_cells(*rectangle)
            assert values == pytest.approx([lon for _, lon in points])
        metadata = [c["mars:metadata"] for c in covjson["coverages"]]
        if labels is None:
            assert all("label" not in m for m in metadata)
        else:
            assert all("label" in m for m in metadata)
            assert [m["label"] for m in metadata] == labels

    def test_test_polygons_overlap(self):
        """Guard for the fixtures below: the two rectangles share cells, and each has cells of its own."""
        a, b = _grid_cells(*POLYGON_A), _grid_cells(*POLYGON_B)
        assert a & b and a - b and b - a

    @pytest.mark.parametrize("order", [[POLYGON_A, POLYGON_B], [POLYGON_B, POLYGON_A]], ids=["A-B", "B-A"])
    def test_overlapping_polygons_one_labelled_coverage_each(self, validation, order):
        """Shared cells appear in both coverages; coverages follow the request order, not the labels'."""
        labels = ["Zulu", "Alpha"]
        covjson = self._run(validation, order, labels)
        self._assert_coverages(covjson, order, labels)

    @pytest.mark.parametrize("order", [[POLYGON_A, POLYGON_B], [POLYGON_B, POLYGON_A]], ids=["A-B", "B-A"])
    def test_overlapping_polygons_without_labels(self, validation, order):
        covjson = self._run(validation, order, None)
        self._assert_coverages(covjson, order, None)

    def test_single_polygon(self, validation):
        covjson = self._run(validation, [POLYGON_A], ["Only"])
        self._assert_coverages(covjson, [POLYGON_A], ["Only"])

    def test_single_polygon_without_labels(self, validation):
        covjson = self._run(validation, [POLYGON_A], None)
        self._assert_coverages(covjson, [POLYGON_A], None)


# -- Polygon labels: nesting depth and rings --


def _square(a, b):
    return [[a, a], [a, b], [b, b], [b, a], [a, a]]


class TestPolygonLabels:
    """Each polygon (ring) is one labelled unit: depth 2 is one ring, depth 3 a list of rings."""

    @staticmethod
    def _polygon(shape, labels=None):
        from polytope_mars.features.polygon import Polygons

        config = SimpleNamespace(limits=SimpleNamespace(max_polygon_points=100000))
        feature_config = {"type": "polygon", "shape": shape}
        if labels is not None:
            feature_config["labels"] = labels
        return Polygons(feature_config, config)

    @staticmethod
    def _tags(feature):
        (union,) = feature.get_shapes()
        return [s.tag for s in union._shapes]

    def test_single_ring_unlabelled(self):
        assert self._tags(self._polygon(_square(0, 10))) == [(0, None)]

    def test_single_ring_one_label(self):
        assert self._tags(self._polygon(_square(0, 10), ["P"])) == [(0, "P")]

    def test_single_ring_needs_exactly_one_label(self):
        with pytest.raises(ValueError, match="Number of labels"):
            self._polygon(_square(0, 10), ["P", "Q"])

    def test_list_of_rings_one_label_each(self):
        feature = self._polygon([_square(0, 4), _square(6, 10)], ["P", "Q"])
        assert self._tags(feature) == [(0, "P"), (1, "Q")]

    def test_list_of_rings_unlabelled_still_tagged_per_ring(self):
        assert self._tags(self._polygon([_square(0, 4), _square(6, 10)])) == [(0, None), (1, None)]

    def test_list_of_rings_label_count_must_match(self):
        with pytest.raises(ValueError, match="Number of labels"):
            self._polygon([_square(0, 4), _square(6, 10)], ["P"])

    def test_inner_ring_is_a_separate_labelled_polygon_not_a_hole(self):
        """Depth 3 has no hole semantics: an inner ring is just another polygon unit, filled and tagged."""
        feature = self._polygon([_square(0, 10), _square(4, 6)], ["Outer", "Inner"])
        assert self._tags(feature) == [(0, "Outer"), (1, "Inner")]

    @pytest.mark.parametrize(
        "shape",
        [
            [[_square(0, 4)], [_square(6, 10)]],  # depth 4
            [[_square(0, 10), _square(4, 6)]],  # depth 5: one MultiPolygon unit with a hole
        ],
        ids=["depth-4", "depth-5"],
    )
    def test_deeper_nesting_is_rejected(self, shape):
        """Not supported yet (separate PR). Rejected only by accident today (unpacking error in the area
        calculation), not by an explicit check; tighten the match when a clear error is added."""
        with pytest.raises(ValueError):
            self._polygon(shape)


class TestLabelsRejectedForUnsupportedFeatures:
    """Features that do not support labels reject them with a clear ValueError (no data access needed)."""

    FEATURES = {
        "boundingbox": {"points": [[0, 0], [1, 1]]},
        "circle": {"center": [[0, 0]], "radius": 1},
        "trajectory": {"points": [[0, 0, 0, 0], [1, 1, 1, 1]], "inflation": 0.1},
        "frame": {"inner_box": [[0, 0], [1, 1]], "outer_box": [[-1, -1], [2, 2]]},
        "shapefile": {"file": "does-not-exist.shp"},
    }

    @pytest.mark.parametrize("feature_type", list(FEATURES))
    def test_labels_rejected(self, feature_type):
        conf = Conflator(app_name="polytope_mars", model=PolytopeMarsConfig).load()
        feature_class = pm_api.features[feature_type]
        # Frame and Shapefile do not implement every abstract method yet, so stub those to be able to construct them.
        stubs = {name: (lambda self: None) for name in feature_class.__abstractmethods__}
        feature_class = type(feature_class.__name__, (feature_class,), stubs)
        feature_config = {"type": feature_type, **self.FEATURES[feature_type], "labels": ["A", "B"]}
        with pytest.raises(ValueError, match=f"labels are not supported for {feature_type} features"):
            feature_class(feature_config, conf)

    def test_every_non_label_feature_is_covered(self):
        """Fails when a new feature is registered without either label support or a rejection test."""
        label_features = {"timeseries", "verticalprofile", "polygon", "position"}
        assert set(pm_api.features) - label_features == set(self.FEATURES)


# -- Request-side label rules, every feature that supports labels --
#
# Rules (covjsonkit CHANGES_GUIDE / LABELS_GUIDE): labels are optional, a list with one entry per point
# (one per polygon for polygons) in request order; entries are strings or whole numbers and unique; bool,
# float, None and nested values are rejected. Checked on the built polytope shapes, no data access.

_ABSENT = object()
_UNIT_NAMES = {"timeseries": "points", "position": "points", "verticalprofile": "points", "polygon": "polygons"}
_POINTS = [[48.0, 11.0], [-9.10, 38.78], [51.5, 6.5]]
_RINGS = [_square(0, 4), _square(6, 10), _square(12, 16)]


def _labelled_request(feature_name, labels=_ABSENT, n_units=3):
    """A valid request for ``feature_name`` with ``n_units`` points/polygons and the given labels (or none)."""
    request = _guard_request(feature_name, labelled=False)
    feature = request["feature"]
    if feature_name == "polygon":
        feature["shape"] = _RINGS[:n_units]
    else:
        feature["points"] = [list(p) for p in _POINTS[:n_units]]
    if labels is not _ABSENT:
        feature["labels"] = labels
    return request


class TestRequestSideLabelRules:
    """Label rules for timeseries, position, verticalprofile and polygon (no FDB/GribJump needed)."""

    LABELLED = list(_UNIT_NAMES)

    @pytest.fixture
    def validation(self):
        validation = TestLabelsValidation()
        validation.setup_method()
        return validation

    @staticmethod
    def _tags(preq):
        """Tags of the per-point / per-polygon shapes inside the Union the feature built, in order."""
        union = next(s for s in preq.shapes if isinstance(s, shapes.Union))
        return [s.tag for s in union._shapes]

    def _build(self, validation, feature_name, labels=_ABSENT, n_units=3):
        return validation._build_request_shapes(_labelled_request(feature_name, labels, n_units))

    # -- accepted --

    @pytest.mark.parametrize("feature_name", LABELLED)
    def test_labels_absent_works_and_tags_carry_none(self, validation, feature_name):
        preq, feature = self._build(validation, feature_name)
        assert feature.labels is None
        assert self._tags(preq) == [(0, None), (1, None), (2, None)]

    @pytest.mark.parametrize("feature_name", LABELLED)
    def test_labels_explicit_none_is_treated_as_absent(self, validation, feature_name):
        preq, feature = self._build(validation, feature_name, labels=None)
        assert feature.labels is None
        assert self._tags(preq) == [(0, None), (1, None), (2, None)]

    @pytest.mark.parametrize("feature_name", LABELLED)
    def test_tags_follow_request_order(self, validation, feature_name):
        """Labels are not sorted: tag i is (i, label i), in the order of the points / rings in the request."""
        labels = ["Zulu", 7, "Alpha"]
        preq, feature = self._build(validation, feature_name, labels)
        assert self._tags(preq) == [(0, "Zulu"), (1, 7), (2, "Alpha")]
        union = next(s for s in preq.shapes if isinstance(s, shapes.Union))
        if feature_name == "polygon":
            assert [s._points for s in union._shapes] == [[list(p) for p in ring] for ring in _RINGS]
        else:
            assert [s.values for s in union._shapes] == [[p] for p in _POINTS]

    @pytest.mark.parametrize("feature_name", LABELLED)
    def test_single_unit_with_one_label(self, validation, feature_name):
        preq, _ = self._build(validation, feature_name, ["Only"], n_units=1)
        assert self._tags(preq) == [(0, "Only")]

    @pytest.mark.parametrize("feature_name", LABELLED)
    def test_whole_number_and_string_labels_accepted(self, validation, feature_name):
        preq, _ = self._build(validation, feature_name, [0, "1", 2])
        assert self._tags(preq) == [(0, 0), (1, "1"), (2, 2)]

    # -- rejected --

    @pytest.mark.parametrize("feature_name", LABELLED)
    @pytest.mark.parametrize("labels", [["A", "B"], ["A", "B", "C", "D"], []], ids=["too-few", "too-many", "empty"])
    def test_count_mismatch(self, validation, feature_name, labels):
        unit = _UNIT_NAMES[feature_name]
        with pytest.raises(ValueError) as excinfo:
            self._build(validation, feature_name, labels)
        message = str(excinfo.value)
        assert "Number of labels (" in message
        assert f"must match number of {unit}" in message
        assert f"Number of labels ({len(labels)}) must match number of {unit} (3)" in message

    @pytest.mark.parametrize("feature_name", LABELLED)
    @pytest.mark.parametrize(
        "labels",
        [["A", "A", "B"], ["A", "B", "A"], [1, 2, 1], ["A", "A", "A"]],
        ids=["adjacent", "split", "int", "all"],
    )
    def test_duplicate_labels(self, validation, feature_name, labels):
        with pytest.raises(ValueError) as excinfo:
            self._build(validation, feature_name, labels)
        assert "labels must be unique" in str(excinfo.value)

    @pytest.mark.parametrize("feature_name", LABELLED)
    @pytest.mark.parametrize(
        "bad_label",
        [True, False, 1.5, 2.0, None, ["a"], [["a"]], {"a": 1}, ("a",)],
        ids=["True", "False", "float", "whole-float", "None", "list", "nested-list", "dict", "tuple"],
    )
    @pytest.mark.parametrize("position", [0, 2], ids=["first", "last"])
    def test_wrong_label_type(self, validation, feature_name, bad_label, position):
        labels = ["A", "B", "C"]
        labels[position] = bad_label
        with pytest.raises(ValueError) as excinfo:
            self._build(validation, feature_name, labels)
        assert "labels must be strings or integers" in str(excinfo.value)

    @pytest.mark.parametrize("feature_name", LABELLED)
    @pytest.mark.parametrize(
        "labels",
        ["ABC", 3, 1.5, True, {"a": 1, "b": 2, "c": 3}, ("A", "B", "C")],
        ids=["str", "int", "float", "bool", "dict", "tuple"],
    )
    def test_labels_must_be_a_list(self, validation, feature_name, labels):
        with pytest.raises(ValueError) as excinfo:
            self._build(validation, feature_name, labels)
        assert "must be a list" in str(excinfo.value)
