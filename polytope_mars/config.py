from typing import Optional

from conflator import ConfigModel
from polytope_feature.options import Config
from pydantic import ConfigDict, field_validator, model_validator


class DatacubeConfig(ConfigModel):
    type: str = "gribjump"
    config: str = "config.yaml"
    uri: str = "http://localhost:8000"


class CovjsonEncoderConfig(ConfigModel):
    #: name of the parameter database (``covjsonkit/data/<param_db>``)
    param_db: str = "ecmwf"
    #: upper bound on the array text (coordinates/values) of one fragment of a streamed covjson domain
    #: (covjsonkit's ``DEFAULT_MAX_FRAGMENT_BYTES``); also the ``fragment_bytes`` term of the unit sizing (twice this value)
    max_fragment_bytes: int = 8 * 1024 * 1024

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


class CoordinatePackingConfig(ConfigModel):
    """Quantised coordinates of the tensogram encoder (``encoders.tensogram.coordinate_packing``).

    Latitude and longitude are packed with tensogram's ``simple_packing`` (as GRIB 2 does) and compressed;
    the error is at most the coordinate range / 2**bits, about 3 cm for a 5 degree box at 24 bits.  The
    values are never quantised.
    """

    #: bits per packed value
    bits: int = 24
    #: codec of the packed values: ``szip`` (GRIB 2 CCSDS), or any codec tensogram accepts, or ``none``
    compression: str = "szip"
    #: fewest points a coordinate tensor needs to be packed; with fewer, the packing parameters in its
    #: descriptor cost more than the packing saves (about 32 points)
    min_points: int = 32

    @model_validator(mode="after")
    def _valid_packing(self):
        # below 8 bits the error bound does not hold, above 52 float64 cannot hold the packed values
        if not 8 <= self.bits <= 52:
            raise ValueError(f"encoders.tensogram.coordinate_packing.bits must be 8 to 52, got {self.bits}")
        # tensogram's szip takes packed samples of whole bytes, and libaec at most 32 bits
        if self.compression == "szip" and self.bits not in (8, 16, 24, 32):
            raise ValueError(
                f"encoders.tensogram.coordinate_packing.bits must be 8, 16, 24 or 32 with szip, got {self.bits}"
            )
        if self.min_points < 1:
            raise ValueError(
                f"encoders.tensogram.coordinate_packing.min_points must be positive, got {self.min_points}"
            )
        return self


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
    #: several consecutive coverages with the same points per message, their coordinates written once
    #: (schema version 2); ``False``: one coverage per message (schema version 1)
    share_coordinates: bool = False
    #: one (level, point) tensor per parameter and coverage, with a ``level`` coordinate, instead of one tensor
    #: per level (fewer, larger objects for vertical profiles and other requests on many levels)
    stack_levels: bool = False
    #: one (step, ...) tensor per parameter for the steps of a message (needs ``share_coordinates``, as only then
    #: a message holds several steps)
    stack_steps: bool = False
    #: quantised latitude and longitude (see :class:`CoordinatePackingConfig`); ``None``: float64, like the values
    coordinate_packing: Optional[CoordinatePackingConfig] = None

    @model_validator(mode="after")
    def _steps_need_shared_coordinates(self):
        if self.stack_steps and not self.share_coordinates:
            raise ValueError("encoders.tensogram.stack_steps needs encoders.tensogram.share_coordinates")
        return self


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
