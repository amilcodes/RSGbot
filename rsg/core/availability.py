"""Availability / health reporting and placeholder marking.

Every integration that depends on something the user must enable (API keys, model
weights, the client jar, a running game, a Node bridge) exposes ``availability()``
returning a :class:`HealthReport`, and raises ``NotConfigured`` when used while
unconfigured. ``rsg doctor`` (runner module) aggregates these reports.

Placeholder classes (integrations built in place but not runnable here) are decorated
with :func:`placeholder`. tests/core/test_placeholder_lint.py statically scans every
``@placeholder`` class in the package and fails if one contains ``return True`` or a
SUCCEEDED outcome, so a placeholder can never fake success.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Callable, TypeVar

from pydantic import BaseModel, ConfigDict


class Availability(StrEnum):
    AVAILABLE = "available"
    NOT_CONFIGURED = "not_configured"
    UNAVAILABLE = "unavailable"
    DEGRADED = "degraded"
    UNTESTED = "untested"  # configured, code path exists, never exercised against the real dependency


class HealthReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    component: str
    availability: Availability
    detail: str = ""
    enable_hint: str = ""  # what to set (mirrors NotConfigured.what_to_set)


@dataclass(frozen=True)
class PlaceholderInfo:
    component: str
    enable: str
    untested: bool
    qualname: str


PLACEHOLDER_REGISTRY: dict[str, PlaceholderInfo] = {}

T = TypeVar("T", bound=type)


def placeholder(component: str, enable: str, *, untested: bool = True) -> Callable[[T], T]:
    """Mark a class as an in-place integration that is not runnable in this environment.

    The class must raise ``NotConfigured`` (or return an explicit UNAVAILABLE status)
    until its dependency is enabled. It must never return fabricated data.
    """

    def deco(cls: T) -> T:
        info = PlaceholderInfo(
            component=component,
            enable=enable,
            untested=untested,
            qualname=f"{cls.__module__}.{cls.__qualname__}",
        )
        setattr(cls, "__rsg_placeholder__", info)
        PLACEHOLDER_REGISTRY[info.qualname] = info
        return cls

    return deco


def untested(reason: str) -> Callable[[T], T]:
    """Mark code that is written against an unavailable dependency and never executed here."""

    def deco(obj: T) -> T:
        setattr(obj, "__rsg_untested__", reason)
        return obj

    return deco
