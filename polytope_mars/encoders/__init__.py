"""Output encoder registry: the request's top-level ``format`` key selects the encoder."""

from __future__ import annotations

from typing import Callable

from .base import Block, Encoder

__all__ = ["Block", "Encoder", "get_encoder", "supported_formats"]


def _covjson(config) -> Encoder:
    from covjsonkit.stream import CovjsonStreamEncoder

    config = dict(config)
    layout = config.pop("layout", "legacy")
    return CovjsonStreamEncoder(config, layout=layout)


def _tensogram(config) -> Encoder:
    # Spelled absolutely, and ignored by the type checker, because this module's name is also that of
    # the tensogram distribution: resolvers that search the environment before the package look there.
    from polytope_mars.encoders.tensogram import (  # type: ignore[import-not-found]
        TensogramEncoder,
    )

    return TensogramEncoder(config)


#: format name -> factory(config of that format) -> Encoder
_REGISTRY: dict[str, Callable[..., Encoder]] = {"covjson": _covjson, "tensogram": _tensogram}


def supported_formats() -> tuple[str, ...]:
    return tuple(sorted(_REGISTRY))


def _format_config(config, fmt: str):
    """The ``encoders.<fmt>`` section of a PolytopeMarsConfig (or of a plain dict), as a dict."""
    if config is None:
        return {}
    if isinstance(config, dict):
        encoders = config.get("encoders", config)
    else:
        encoders = getattr(config, "encoders", None)
        dump = getattr(encoders, "model_dump", None)
        encoders = dump() if callable(dump) else {}
    section = encoders.get(fmt) if isinstance(encoders, dict) else None
    dump = getattr(section, "model_dump", None)
    if callable(dump):
        section = dump()
    return dict(section) if isinstance(section, dict) else {}


def get_encoder(format: str, config=None, *, layout=None) -> Encoder:
    """A new encoder for ``format`` configured from ``config`` (a PolytopeMarsConfig, its ``encoders``
    section as a dict, or None).  Unknown formats raise ``ValueError``."""
    factory = _REGISTRY.get(format) if isinstance(format, str) else None
    if factory is None:
        raise ValueError(f"Unsupported output format {format!r}; supported formats: {', '.join(supported_formats())}")
    section = _format_config(config, format)
    if format == "covjson" and layout is not None:
        section["layout"] = layout
    return factory(section)
