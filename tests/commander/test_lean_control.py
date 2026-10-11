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
