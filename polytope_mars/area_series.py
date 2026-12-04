"""Spec area-series identities, independent of point-feature planning.

Physical groups remain one instant/member so extraction remains budgeted. The
writer closes each run/member before starting the next; polygons share its spill
and are replayed in request order, not in polygon-major request-wide order.
"""

import pandas as pd


def area_plan(base):
    """Wrap a spec MultiPoint plan without changing its physical field groups."""

    class AreaSeriesPlan(base):
        domain_type = "MultiPointSeries"

        def groups(self):
            groups = super().groups()
            axes = self.group_axes()
            along = {"time"} if self.time_axis == "step" else {"step"}
            identity = {"date", "hdate", "time", "number", "year", "month"} - along

            def run(g):
                if self.time_axis == "step":
                    return pd.Timestamp(g.path["date"])
                return self.ref(g)

            def key(g):
                other = tuple((a, v) for a, v in zip(axes, g.key) if a not in along | identity)
                return (run(g), self.number(g), other)

            groups.sort(key=lambda g: (key(g), g.t))
            times = {}
            for g in groups:
                g.coverage_key = key(g)
                seen = times.setdefault(g.coverage_key, [])
                if g.t[0] not in seen:
                    seen.append(g.t[0])
                g.time_index = seen.index(g.t[0])
                g.mars_metadata = dict(g.mars_metadata)
                g.mars_metadata.pop("step", None)
                number = g.mars_metadata.pop("number")
                g.mars_metadata["number"] = number
                if "Forecast date" in g.mars_metadata:
                    forecast = g.mars_metadata.pop("Forecast date")
                    g.mars_metadata["Forecast date"] = forecast
            shared = {k: tuple(v) for k, v in times.items()}
            for g in groups:
                g.series_times = shared[g.coverage_key]
            return groups

    return AreaSeriesPlan
