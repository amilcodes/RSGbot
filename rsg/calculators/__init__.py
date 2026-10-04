"""rsg.calculators (M02): exact numbers over the 1.16.1 fact base, exposed as strategist tools.

Every calculator is a pure function ``fn(facts: FactBase, **kwargs) -> CalcResult`` that
lists the fact ids it used; Monte Carlo calculators take a seed and record it. Game
numbers come from the fact base (formulas included, evaluated by
:mod:`rsg.calculators.formula`); the few the core base lacks are local defaults in
:mod:`rsg.calculators.pending`, reported in every result that uses them.

Modules: :mod:`.barter`, :mod:`.kills`, :mod:`.eyes`, :mod:`.explosion`, :mod:`.fall`,
:mod:`.triangulation`, :mod:`.structures`, :mod:`.strongholds`, :mod:`.loot`,
:mod:`.dragon`; :mod:`.tools` is the strategist surface (``tool_descriptions``,
``CalculatorToolbox``, ``call_tool``). Fact- or data-side failures raise
:class:`CalculatorDataError`, distinct from argument errors.
"""

from .barter import (
    barter_expected_yield,
    barter_ingots_for_target,
    barter_monte_carlo,
    barter_success_probability,
    barter_time,
    pearls_combined_probability,
    verify_barter_table,
)
from .base import REGISTRY, CalculatorDataError, CalculatorSpec, FactReader, calculator
from .dragon import dragon_perch_odds, dragon_perches_needed, dragon_strafe_odds
from .explosion import explosion_damage, explosion_safe_distance, explosion_table
from .eyes import eyes_budget, eyes_needed, eyes_throws_supported
from .fall import fall_damage, max_safe_fall
from .formula import FormulaError, compile_formula, evaluate_formula
from .kills import kills_for_drops
from .loot import LootContext, LootEngine, UnsupportedLootFeature, loot_scenario, loot_simulate
from .strongholds import stronghold_distance_monte_carlo
from .structures import (
    nether_no_fortress_inner_four,
    nether_quadrant_search_order,
    nether_region_info,
    nether_structures_monte_carlo,
)
from .tools import CalculatorToolbox, ToolArgumentError, UnknownTool, call_tool, tool_descriptions, tool_names
from .triangulation import (
    BayesianSolver,
    NextThrowSuggestion,
    StrongholdCandidate,
    StrongholdPosterior,
    ThrowObservation,
    TwoRayFix,
    eye_target_offset,
    range_error,
    snap_to_chunk_target,
    suggest_next_throw,
    triangulate_stronghold,
    triangulation_range_error,
    triangulation_two_ray,
    two_ray,
)

__all__ = [
    "REGISTRY",
    "BayesianSolver",
    "CalculatorDataError",
    "CalculatorSpec",
    "CalculatorToolbox",
    "FactReader",
    "FormulaError",
    "LootContext",
    "LootEngine",
    "NextThrowSuggestion",
    "StrongholdCandidate",
    "StrongholdPosterior",
    "ThrowObservation",
    "ToolArgumentError",
    "TwoRayFix",
    "UnknownTool",
    "UnsupportedLootFeature",
    "barter_expected_yield",
    "barter_ingots_for_target",
    "barter_monte_carlo",
    "barter_success_probability",
    "barter_time",
    "calculator",
    "call_tool",
    "compile_formula",
    "dragon_perch_odds",
    "dragon_perches_needed",
    "dragon_strafe_odds",
    "evaluate_formula",
    "eye_target_offset",
    "explosion_damage",
    "explosion_safe_distance",
    "explosion_table",
    "eyes_budget",
    "eyes_needed",
    "eyes_throws_supported",
    "fall_damage",
    "kills_for_drops",
    "loot_scenario",
    "loot_simulate",
    "max_safe_fall",
    "nether_no_fortress_inner_four",
    "nether_quadrant_search_order",
    "nether_region_info",
    "nether_structures_monte_carlo",
    "pearls_combined_probability",
    "range_error",
    "snap_to_chunk_target",
    "stronghold_distance_monte_carlo",
    "suggest_next_throw",
    "tool_descriptions",
    "tool_names",
    "triangulate_stronghold",
    "triangulation_range_error",
    "triangulation_two_ray",
    "two_ray",
    "verify_barter_table",
]
