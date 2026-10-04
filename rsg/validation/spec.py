"""The 21 validation facts (``rsg/core/data/validation_facts.yaml``) as a typed catalog.

Each row names its scenario module (``scenario_ref``); :class:`ValidationCatalog` maps
V-ids, experiment names (the module suffix, also the rsg-practice experiment id) and fact ids
onto each other, and :func:`parse_sample_target` reads the leading count of the row's
``sample_size`` ("50 casts", "5 hits per projectile per difficulty") so each scenario's
declared sample target can be checked against the frozen data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from rsg.core.knowledge import ValidationFactSpec, load_validation_facts

SCENARIO_PACKAGE = "rsg.validation.scenarios"
VALIDATION_IDS: tuple[str, ...] = tuple(f"V{i:02d}" for i in range(1, 22))

_TARGET = re.compile(r"^\s*(?P<n>\d[\d,]*)\s*(?P<unit>.*?)\s*$")


@dataclass(frozen=True)
class SampleTarget:
    """``count`` is the leading integer of the YAML ``sample_size`` (``None`` when it has none)."""

    count: int | None
    unit: str
    text: str


def parse_sample_target(text: str) -> SampleTarget:
    """``"50 casts"`` -> ``SampleTarget(50, "casts")``; ``"all chest tables used"`` -> count ``None``."""
    first = text.split(",")[0] if re.match(r"^\s*\d+ ", text) else text
    m = _TARGET.match(first)
    if not m:
        return SampleTarget(count=None, unit=text.strip(), text=text)
    return SampleTarget(count=int(m.group("n").replace(",", "")), unit=m.group("unit"), text=text)


def experiment_name(spec: ValidationFactSpec) -> str:
    """Module suffix of ``scenario_ref`` (``v14_boat_fall``); also the rsg-practice experiment id."""
    return spec.scenario_ref.rsplit(".", 1)[-1]


class ValidationCatalog:
    """Lookup over the 21 frozen validation facts."""

    def __init__(self, specs: list[ValidationFactSpec]) -> None:
        self._by_id = {s.id: s for s in specs}
        self._by_experiment = {experiment_name(s): s for s in specs}
        self._owner: dict[str, str] = {}
        for s in specs:
            if not s.scenario_ref.startswith(SCENARIO_PACKAGE + "."):
                raise ValueError(f"{s.id}: scenario_ref {s.scenario_ref!r} is outside {SCENARIO_PACKAGE}")
            for fid in s.fact_ids:
                if fid in self._owner:
                    raise ValueError(f"fact {fid} is claimed by both {self._owner[fid]} and {s.id}")
                self._owner[fid] = s.id

    @classmethod
    def load(cls, path: Path | str | None = None) -> "ValidationCatalog":
        return cls(load_validation_facts(path))

    def ids(self) -> list[str]:
        return sorted(self._by_id)

    def get(self, key: str) -> ValidationFactSpec:
        """By V-id (``V03``), experiment (``v03_projectile_damage``) or full scenario_ref."""
        k = key.strip()
        if k.upper() in self._by_id:
            return self._by_id[k.upper()]
        name = k.rsplit(".", 1)[-1]
        if name in self._by_experiment:
            return self._by_experiment[name]
        raise KeyError(f"unknown validation fact or scenario {key!r}")

    def owner_of(self, fact_id: str) -> str | None:
        """The V-id whose scenario decides ``fact_id`` (``None`` if no validation fact lists it)."""
        return self._owner.get(fact_id)

    def fact_ids(self) -> list[str]:
        return sorted(self._owner)

    def sample_target(self, key: str) -> SampleTarget:
        return parse_sample_target(self.get(key).test.sample_size)

    def __iter__(self):  # type: ignore[no-untyped-def]
        return iter(self._by_id[k] for k in sorted(self._by_id))

    def __len__(self) -> int:
        return len(self._by_id)
