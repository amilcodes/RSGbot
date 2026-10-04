"""The 21 fact scenarios, one module per row of ``validation_facts.yaml``.

Module names equal each row's ``scenario_ref`` suffix (and the rsg-practice experiment id); each
module defines ``Scenario`` (a :class:`~rsg.validation.scenarios.base.FactScenario`).
:func:`load_scenarios` imports all of them and checks that every V-id has exactly one module and
that the module's ``validation_id`` matches its catalog row.
"""

from __future__ import annotations

import importlib

from ..spec import ValidationCatalog
from .base import FactScenario, ScenarioContext

SCENARIO_MODULES: tuple[str, ...] = (
    "v01_bucket_portal",
    "v02_shield_vs_blasts",
    "v03_projectile_damage",
    "v04_fire_res_vs_blaze",
    "v05_dragon_breath",
    "v06_bed_perched_dragon",
    "v07_crystal_melee",
    "v08_bed_spawn_and_dusk",
    "v09_entity_counter",
    "v10_pie_chart",
    "v11_eye_target",
    "v12_booth_barter",
    "v13_golem_pillar",
    "v14_boat_fall",
    "v15_corner_hits",
    "v16_guide_statements",
    "v17_snowball_blaze",
    "v18_water_trap",
    "v19_stronghold_rings",
    "v20_pause_frame",
    "v21_loot_tables",
)


def scenario_class(module: str) -> type[FactScenario]:
    mod = importlib.import_module(f"{__name__}.{module}")
    cls = getattr(mod, "Scenario")
    if not (isinstance(cls, type) and issubclass(cls, FactScenario)):
        raise TypeError(f"{module}.Scenario is not a FactScenario")
    return cls


def load_scenarios(catalog: ValidationCatalog | None = None) -> dict[str, FactScenario]:
    """Every scenario keyed by V-id, checked against the catalog."""
    cat = catalog or ValidationCatalog.load()
    out: dict[str, FactScenario] = {}
    for module in SCENARIO_MODULES:
        sc = scenario_class(module)(cat)
        if sc.experiment != module:
            raise ValueError(f"{module} implements {sc.validation_id}, whose scenario_ref is {sc.scenario_ref}")
        if sc.validation_id in out:
            raise ValueError(f"two modules implement {sc.validation_id}")
        out[sc.validation_id] = sc
    missing = set(cat.ids()) - set(out)
    if missing:
        raise ValueError(f"no scenario module for {sorted(missing)}")
    return out


def get_scenario(key: str, catalog: ValidationCatalog | None = None) -> FactScenario:
    """By V-id, experiment name or scenario_ref."""
    cat = catalog or ValidationCatalog.load()
    spec = cat.get(key)
    return scenario_class(spec.scenario_ref.rsplit(".", 1)[-1])(cat)


__all__ = ["FactScenario", "SCENARIO_MODULES", "ScenarioContext", "get_scenario", "load_scenarios", "scenario_class"]
