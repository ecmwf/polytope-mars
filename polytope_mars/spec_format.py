"""Spec-only scalar formatting and resolved output policy; legacy helpers stay frozen."""

import re
from dataclasses import dataclass
from datetime import timedelta

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class OutputPolicy:
    layout: str

    @property
    def spec(self):
        return self.layout == "spec"


LAYOUTS = ("legacy", "spec")
LEGACY = OutputPolicy("legacy")
SPEC = OutputPolicy("spec")


def resolve_policy(layout, output_format):
    """Tensogram retains its physical/legacy plan regardless of the CovJSON setting."""
    return SPEC if output_format == "covjson" and layout == "spec" else LEGACY


def iso_utc(value):
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is not None:
        stamp = stamp.tz_convert("UTC").tz_localize(None)
    return stamp.isoformat() + "Z"


def step_delta(value):
    """MARS hours, sub-hour units, accumulation end steps and timedelta-likes."""
    if value is None:
        return pd.Timedelta(0)
    if isinstance(value, (tuple, list, np.ndarray)):
        if len(value) != 1:
            raise ValueError(f"Expected a single step value, got {value!r}")
        return step_delta(value[0])
    if isinstance(value, (timedelta, np.timedelta64)):
        return pd.Timedelta(value)
    text = str(value).strip()
    if "-" in text.lstrip("-"):
        text = text.rsplit("-", 1)[1]
    try:
        return pd.Timedelta(hours=float(text))
    except ValueError:
        match = re.fullmatch(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?", text)
        if not match or not any(match.groups()):
            raise ValueError(f"Unrecognised step value: {value!r}") from None
        hours, minutes = match.groups()
        return pd.Timedelta(hours=float(hours or 0), minutes=float(minutes or 0))


def time_delta(value):
    if value is None:
        return pd.Timedelta(0)
    if isinstance(value, (timedelta, np.timedelta64)):
        return pd.Timedelta(value)
    text = str(value)
    if ":" in text:
        return pd.Timedelta(text)
    number = int(float(text))
    return pd.Timedelta(hours=number if number < 100 else number // 100, minutes=0 if number < 100 else number % 100)


def anoffset_value(value):
    if isinstance(value, str):
        value = value.split("/")
    if isinstance(value, (tuple, list, np.ndarray)):
        if len(value) != 1:
            raise ValueError(f"Only a single anoffset value is supported, got {value!r}")
        value = value[0]
    hours = step_delta(value).total_seconds() / 3600
    return int(hours) if hours.is_integer() else hours


def reference(path, role="date"):
    if role == "month":
        return pd.Timestamp(year=int(path["year"]), month=int(path["month"]), day=1)
    key = "hdate" if role == "hdate" and "hdate" in path else "date"
    stamp = pd.Timestamp(path[key])
    if stamp.tzinfo is not None:
        stamp = stamp.tz_convert("UTC").tz_localize(None)
    return stamp + time_delta(path.get("time"))


def valid_time(path, role="date"):
    offset = anoffset_value(path["anoffset"]) if "anoffset" in path and path.get("class") in {"ce", "ef", "gf"} else 0
    return iso_utc(reference(path, role) + step_delta(path.get("step")) - pd.Timedelta(hours=offset))


def include_vertical(request, feature=None):
    """Only an actual vertical axis, never the implicit surface fallback level 0.

    The axis is requested either at the top level of the request or as one of the feature's own axes
    (a 3-D bounding box or circle, a trajectory with levels).
    """
    if "levelist" in request:
        return True
    axes = getattr(feature, "axes", None)
    return isinstance(axes, (list, tuple)) and "levelist" in axes
