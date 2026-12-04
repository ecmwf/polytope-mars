from typing import Literal, Optional

from conflator import ConfigModel
from polytope_feature.options import Config
from pydantic import ConfigDict, Field, field_validator, model_validator


class DatacubeConfig(ConfigModel):
    type: str = "gribjump"
    config: str = "config.yaml"
    uri: str = "http://localhost:8000"


class CovjsonEncoderConfig(ConfigModel):
    #: name of the parameter database (``covjsonkit/data/<param_db>``)
    param_db: str = "ecmwf"
    #: full compatibility policy, server-side only; legacy is planned for retirement after one release
    layout: Literal["legacy", "spec"] = "spec"
    #: upper bound on the array text (coordinates/values) of one fragment of a streamed covjson domain
    #: (covjsonkit's ``DEFAULT_MAX_FRAGMENT_BYTES``); also the ``fragment_bytes`` term of the unit sizing (twice this value)
    max_fragment_bytes: int = 8 * 1024 * 1024
    #: total RAM for pending area-series values; zero is disk-only (safe default)
    spill_memory_limit: int = 0
    #: conservative retained-array/output model cap for spec point coverages (not the caller's whole-tree get)
    max_point_buffer_bytes: int = Field(default=32 * 1024 * 1024, strict=True, gt=0)

    @field_validator("spill_memory_limit", mode="before")
    @classmethod
    def _check_spill_memory_limit(cls, value):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("encoders.covjson.spill_memory_limit must be a non-negative integer number of bytes")
        return value

    @field_validator("max_fragment_bytes", mode="before")
    @classmethod
    def _no_bool_fragment_bytes(cls, value):
        # pydantic would read True as 1
        if isinstance(value, bool):
            raise ValueError(f"encoders.covjson.max_fragment_bytes must be a positive number of bytes, got {value!r}")
        return value

    @field_validator("max_fragment_bytes")
    @classmethod
    def _check_max_fragment_bytes(cls, value):
        if value <= 0:
            raise ValueError(f"encoders.covjson.max_fragment_bytes must be a positive number of bytes, got {value!r}")
        return value


class TensogramEncoderConfig(ConfigModel):
    """Settings of the tensogram encoder (:mod:`polytope_mars.encoders.tensogram`)."""

    #: upper bound on the raw bytes behind one tensogram message; also the ``fragment_bytes`` term
    #: of the unit sizing (twice this value)
    max_fragment_bytes: int = 8 * 1024 * 1024
    #: compression tensogram applies to every data object (``none`` to store the values raw)
    compression: str = "zstd"
    #: level for codecs that take one (``None``: the codec's default)
    compression_level: Optional[int] = None
    #: integrity hash per data object (``None`` to skip hashing)
    hash: Optional[str] = "xxh3"


class EncodersConfig(ConfigModel):
    model_config = ConfigDict(extra="allow")

    covjson: CovjsonEncoderConfig = CovjsonEncoderConfig()
    tensogram: TensogramEncoderConfig = TensogramEncoderConfig()


class LimitsConfig(ConfigModel):
    """What bounds one request: polygon size, and the memory one ``datacube.get`` may cost.

    The unit sizing (:mod:`polytope_mars.sizing`) plans a unit of ``k`` field groups when

        ``buffer_cpp(unit) x safety_factor``
        ``  + bytes_per_value x python_values``
        ``  + 2 x the encoder's max_fragment_bytes  <=  memory_budget_bytes``

    with ``buffer_cpp(unit) = n_fields x (8 x n_points + n_points / 8 + bytes_per_range x
    n_ranges)`` (gribjump's own residency, the only term the safety factor applies to) and
    ``python_values`` the values the Python side holds at once: **one field group**, because a unit's
    fields arrive one at a time (``FDBDatacube.get_iter``).  Two
    hard caps apply on top, independent of the budget: ``max_fields_per_call`` and
    ``max_values_per_unit``.  Without a budget a unit is one field group.

    A **field** is never split: a group whose fields do not fit one call together is fetched one
    (param, level) per call, and a request one field of which does not fit at all is refused
    (``max_points_per_field`` is the explicit, pre-slicing form of that refusal).

    ``bytes_per_value`` and ``bytes_per_range`` are measured
    (docs/design/measurements.md, ``python tools/measure_memory.py calibrate``); only
    ``memory_budget_bytes`` has to be set per deployment.
    """

    #: max number of vertices over all polygons of a request
    max_polygon_points: int = 3600
    #: max points per field, estimated before slicing from the grid density and the feature area (None: off)
    max_points_per_field: Optional[int] = None
    #: max bytes the request tree itself may cost -- estimated before slicing from the branching axes
    #: and the points per field (:mod:`polytope_mars.limits`) and measured exactly after ``prepare``.
    #: None: half of ``memory_budget_bytes`` when that is set, otherwise off.
    max_tree_bytes: Optional[int] = None
    #: memory one ``datacube.get`` may cost; None: one field group per call, nothing refused
    memory_budget_bytes: Optional[int] = None
    #: measured Python-side peak bytes per value held at once (the leaf arrays plus the float64
    #: field copy handed to the encoder), the same constant for every grid
    bytes_per_value: int = 32
    #: bytes one gribjump index range costs in an ``ExtractionResult``: two vector headers plus two
    #: heap allocations, for the values and the bitmap of that range
    bytes_per_range: int = 96
    #: measured bytes per point one spatial sub-tree of the request tree costs, the constant
    #: ``max_tree_bytes`` is estimated with: 24 B/point of spatial-node arrays after ``prepare``
    #: (``coordinates`` 16 B + ``indexes`` 8 B) plus the row leaves the slicer builds before the fold
    #: (9-16 B/point measured, docs/design/measurements.md)
    bytes_per_point_tree: int = 40
    #: multiplier on the estimated gribjump buffer of a unit
    safety_factor: float = 1.5
    #: hard cap on the values of one ``datacube.get``, independent of the estimate and of the
    #: budget (256M values ~ 2 GB of gribjump buffer at 8 B/value): a backstop, not a planner
    max_values_per_unit: Optional[int] = 256_000_000
    #: hard cap on the fields of one ``datacube.get``: keeps the request list gribjump has to parse
    #: (and the pruned tree) bounded however large the budget is
    max_fields_per_call: int = 1024

    @model_validator(mode="after")
    def _check_limits(self):
        for name in (
            "bytes_per_value",
            "bytes_per_range",
            "bytes_per_point_tree",
            "safety_factor",
        ):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"limits.{name} must be positive, got {value!r}")
        if self.max_values_per_unit is not None and self.max_values_per_unit < 1:
            raise ValueError(f"limits.max_values_per_unit must be positive or null, got {self.max_values_per_unit!r}")
        if self.max_tree_bytes is not None and self.max_tree_bytes < 1:
            raise ValueError(f"limits.max_tree_bytes must be positive or null, got {self.max_tree_bytes!r}")
        if self.max_fields_per_call < 1:
            raise ValueError(f"limits.max_fields_per_call must be positive, got {self.max_fields_per_call!r}")
        return self


class PolytopeMarsConfig(ConfigModel):
    datacube: DatacubeConfig = DatacubeConfig()
    options: Config = Config()
    encoders: EncodersConfig = EncodersConfig()
    limits: LimitsConfig = LimitsConfig()
