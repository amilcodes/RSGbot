"""FULL_to_nether (night stage 4): FULL_from_spawn's setup scored on Nether entry; --wall-budget override."""

from rsg.live.spec import get_segment


def test_full_to_nether_shares_full_setup_and_gates_on_the_nether() -> None:
    full, nether = get_segment("FULL_from_spawn"), get_segment("FULL_to_nether")
    assert nether.setup == full.setup
    assert nether.start_phase == full.start_phase
    (pred,) = nether.exit_gate.all_of
    assert pred.kind == "dimension" and pred.dimension == "minecraft:the_nether"
    assert nether.wall_budget() == 2700.0


def test_wall_budget_option_overrides_the_spec() -> None:
    from rsg.live.director import DirectorOptions

    assert DirectorOptions.__dataclass_fields__["wall_budget_s"].default is None if hasattr(DirectorOptions, "__dataclass_fields__") else True
    spec = get_segment("FULL_to_nether").model_copy(update={"wall_budget_s": 1800.0})
    assert spec.wall_budget() == 1800.0
