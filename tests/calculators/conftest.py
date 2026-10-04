"""Fixtures for the calculator tests: the core fact base and modified copies of it."""

from typing import Any, Callable

import pytest

from rsg.calculators.barter import barter_entries
from rsg.core.knowledge import FactBase, ValidationResult


@pytest.fixture(scope="session")
def facts() -> FactBase:
    return FactBase.load_core()


@pytest.fixture
def with_facts(facts: FactBase) -> Callable[..., FactBase]:
    """``with_facts({"fact.id": new_value}, overlays=[...])`` -> a modified copy of the core facts."""

    def build(changes: dict[str, Any] | None = None, overlays: list[ValidationResult] | None = None, **extra: Any) -> FactBase:
        changes = dict(changes or {})
        out = []
        for fid in facts.ids():
            f = facts.get(fid)
            if fid in changes:
                upd: dict[str, Any] = {"value": changes.pop(fid)}
                if f.status.needs_conservative:
                    upd["conservative_value"] = upd["value"]
                f = f.model_copy(update=upd)
            out.append(f)
        if changes:
            raise KeyError(f"unknown fact ids {sorted(changes)}")
        return FactBase(out, overlays or [])

    return build


def validated(fact_id: str, value: Any) -> ValidationResult:
    """A validation overlay saying ``fact_id`` was measured as ``value``."""
    return ValidationResult(
        fact_id=fact_id,
        validation_id="V99",
        status="validated",
        measured_value=value,
        evidence_refs=("test://overlay",),
        date="2026-10-04",
        scenario="calculators.test",
    )


@pytest.fixture
def overlay() -> Callable[[str, Any], ValidationResult]:
    return validated


def make_jar_barter_table(reader: Any, **override: Any) -> dict[str, Any]:
    """A synthetic gameplay/piglin_bartering.json in the 1.16 loot-table format, built from the facts."""
    entries = []
    for e in barter_entries(reader):
        weight, lo, hi = override.get(e.item, (e.weight, e.min_count, e.max_count))
        name, functions = e.item, []
        if e.item.endswith("_soul_speed"):
            name = "book" if e.item.startswith("enchanted_book") else e.item.removesuffix("_soul_speed")
            functions.append({"function": "minecraft:enchant_randomly", "enchantments": ["minecraft:soul_speed"]})
        elif e.item.endswith("_fire_resistance"):
            name = e.item.removesuffix("_fire_resistance")
            functions.append({"function": "minecraft:set_nbt", "tag": '{Potion:"minecraft:fire_resistance"}'})
        if (lo, hi) != (1, 1):
            functions.append({"function": "minecraft:set_count", "count": {"min": lo, "max": hi, "type": "minecraft:uniform"}})
        entries.append({"type": "minecraft:item", "weight": weight, "name": f"minecraft:{name}", "functions": functions})
    return {"type": "minecraft:barter", "pools": [{"rolls": 1, "entries": entries}]}


@pytest.fixture
def jar_table() -> Callable[..., dict[str, Any]]:
    """``jar_table(reader, ender_pearl=(10, 4, 8))`` -> a synthetic jar barter table (optionally altered)."""
    return make_jar_barter_table
