"""The user 2026-10-11: "strip the skills ... lean pure model control". Direct2Config.lean: the action menu is the basic
actions only (no skill routine is offered, parsed or described), the prompt says nothing protects the player, and the
arbiter never picks a coded skill in the model's place."""

from __future__ import annotations

from rsg.commander.direct2_actions import DIRECT2_LEAN_SYSTEM, LEAN_ACTIONS, direct2_wire_schema, parse_direct2


def _answer(do: str, args: str = "") -> dict:
    return {"observation": "", "reasoning": "", "plan": "", "actions": [{"do": do, "args": args, "why": ""}], "notes": None, "summary": None}


def test_the_lean_menu_has_no_skill_routines():
    for skill in ("build_portal", "find_lava", "mine_down", "tunnel", "goto", "walk_bearing", "craft", "gather", "clear_path_to"):
        assert skill not in LEAN_ACTIONS
        assert parse_direct2(_answer(skill), actions=LEAN_ACTIONS).errors
    assert direct2_wire_schema(actions=LEAN_ACTIONS)["properties"]["actions"]["items"]["properties"]["do"]["enum"] == list(LEAN_ACTIONS)
    ok = parse_direct2(_answer("move", "keys=forward ticks=20"), actions=LEAN_ACTIONS)
    assert not ok.errors and ok.actions[0].do == "move"


def test_the_lean_prompt_promises_no_protection():
    actions = DIRECT2_LEAN_SYSTEM.split("ACTIONS (")[1].split("Targets:")[0]
    assert "Code owns safety" not in DIRECT2_LEAN_SYSTEM and "Nothing protects you" in DIRECT2_LEAN_SYSTEM
    assert "refuses" not in actions and "build_portal(" not in DIRECT2_LEAN_SYSTEM


async def test_a_crouched_move_brakes_before_sneak_lets_go_and_the_mode_persists():
    """Live 2026-10-11: sneak released together with forward let the slide carry the player off a Nether ledge."""
    from types import SimpleNamespace

    from rsg.commander.direct_skill import SNEAK_BRAKE_TICKS, DirectPrims, PrimAction, PrimsParams

    sets: list = []
    waits: list[int] = []

    class MC:
        no_safety = True

        def __init__(self):
            self.keys = None

        async def set_keys(self, k):
            sets.append(k)

        async def wait(self, n):
            waits.append(n)

        async def snap_motor(self):
            return SimpleNamespace(health=20.0)

        class _Hold:
            def __init__(self, outer, k):
                self.outer, self.k = outer, k

            async def __aenter__(self):
                sets.append(self.k)

            async def __aexit__(self, *a):
                return False

        def holding(self, k):
            return MC._Hold(self, k)

    clock = SimpleNamespace(igt_ticks=lambda: 0)
    ctx = SimpleNamespace(clock=clock, body=None, call=SimpleNamespace(skill="direct.prims"), cancel_requested=lambda: False)
    skill = DirectPrims.__new__(DirectPrims)
    hp = {"sneak": True, "ref": 20.0}
    p = PrimsParams(actions=[PrimAction(do="move", keys=("forward",), ticks=5)], sneak_mode=True)
    import rsg.commander.direct_skill as ds

    async def no_abort(_ctx):
        return None

    ds_poll, ds.poll_aborts = ds.poll_aborts, no_abort
    try:
        await skill._one(ctx, MC(), PrimAction(do="move", keys=("forward",), ticks=5), p, hp)
    finally:
        ds.poll_aborts = ds_poll
    assert sets[0].forward and sets[0].sneak  # the mode crouched a plain move
    assert sets[-1].sneak and not sets[-1].forward and waits[-1] == SNEAK_BRAKE_TICKS
    await skill._one(ctx, MC(), PrimAction(do="sneak", on=False), p, hp)
    assert hp["sneak"] is False
