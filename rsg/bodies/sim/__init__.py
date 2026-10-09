"""SimBody (module body_sim): a deterministic toy Minecraft 1.16.1 world for offline tests.

Not a ruleset body: ``rsg.core.registry`` allows it only in OFFLINE_SIM and TRAINING, the
factory needs a ``SIM_STATE`` capability token, and the import guard refuses this package
in a ruleset AGENT process. Everything it reports carries ``Provenance.SIM``.

Main entry points::

    from rsg.bodies.sim import build_sim_body, build_scenario, SimHarness

    world = build_scenario("booth_barter_site", seed=3)          # a ready world
    body = build_sim_body(settings, ruleset, clock, bus, scenario=world)
    h = await SimHarness.create("perched_dragon", seed=1)          # body + lock + views + context

Numbers come from the core facts plus the ``sim.*`` tables (``data/sim_facts.yaml``)
through :class:`SimRules`; see docs/modules/body_sim.md for the full contract.
"""

from .actuator import SimActuator, SimQuickViews, SimTickFreezer, SimTickSource, align_clock
from .body import SIM_CHORDS, SIM_WIDGETS, SimComposedBody, build_sim_body, make_sim_clock, profile_hash, sim_config_from_settings
from .harness import SimHarness
from .inventory import SimStack
from .reasons import SIM_REASONS, SimScenarioLoaded, SimTruth
from .rules import SIM_FACTS_PATH, SimRules, load_sim_facts
from .scenarios import SCENARIOS, Scenario, build_scenario, list_scenarios, parse_scenario_ref
from .seedprofile import NetherPlanner, SeedProfile
from .sources import SIM_CHANNELS
from .threat_scenarios import THREAT_SCENARIOS, ThreatMonitor  # registers the threat scenarios in SCENARIOS
from .truth import SimTruthView
from .views import SimViews
from .world import SimConfig, SimWorld

__all__ = [
    "SCENARIOS",
    "SIM_CHANNELS",
    "SIM_CHORDS",
    "SIM_FACTS_PATH",
    "SIM_REASONS",
    "SIM_WIDGETS",
    "NetherPlanner",
    "Scenario",
    "SeedProfile",
    "SimActuator",
    "SimComposedBody",
    "SimConfig",
    "SimHarness",
    "SimRules",
    "SimScenarioLoaded",
    "SimStack",
    "SimQuickViews",
    "SimTickFreezer",
    "SimTickSource",
    "SimTruth",
    "SimTruthView",
    "SimViews",
    "SimWorld",
    "THREAT_SCENARIOS",
    "ThreatMonitor",
    "align_clock",
    "build_scenario",
    "build_sim_body",
    "list_scenarios",
    "load_sim_facts",
    "make_sim_clock",
    "profile_hash",
    "parse_scenario_ref",
    "sim_config_from_settings",
]
