"""Direct v2's answer schema, parser, block-interaction actions and system prompt (docs/DIRECT_V2.md section 3).

The vocabulary is v1 Direct's (primitives and every Commander skill op, compiled by the same
StepCompiler) plus three actions that act on exactly what the model points at:

* ``mine_at``: aim exactly at a frame point and break that block (clearing soft blocks in front of
  it first), checked against the F3 targeted block;
* ``clear_path_to``: break soft blocks and step toward a target until it is in reach under the crosshair;
* ``scan``: views in several directions in a split second, returned as thumbnails on the next turn.

The answer envelope gains ``reasoning`` (the why and what the next frame should show: it stays in the
conversation, because the model's thinking does not) and ``summary`` (only when a SUMMARY REQUEST asks);
``escalate`` is gone (one model decides every step).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .direct_actions import ACTION_NAMES, DIRECT_RULES, LEAN_PRIMS, DirectAction, DirectAnswer, PrimSpec, _clauses, direct_reference, parse_action, parse_spec
from .dsl import Arg, DslError, TargetRef, load_json
from .prompts import ROUTE

V2_ACTIONS: dict[str, PrimSpec] = {
    p.name: p
    for p in (
        PrimSpec(
            "mine_at",
            "aim exactly at a point of image 0 and break that block, verified by the F3 targeted block (must be within reach, 4.5 blocks); soft blocks in front of it (leaves, grass, dirt, sand, gravel, snow) are broken first, up to max_blocks; code picks the best hotbar tool",
            {"target": Arg("target", True), "expect": Arg("item"), "max_blocks": Arg("int", default=3, lo=1, hi=6)},
            1200,
        ),
        PrimSpec(
            "clear_path_to",
            "get a target block within reach under the crosshair: aim at it, break soft blocks in the way, step toward it (hazard-gated) and re-aim, until `expect` is in reach (then mine_at it)",
            {"target": Arg("target", True), "expect": Arg("item", True), "max_blocks": Arg("int", default=6, lo=1, hi=12)},
            1600,
        ),
        PrimSpec(
            "scan",
            "look in 4 or 8 directions at once and get every view back as a thumbnail on the next turn (facing restored; the world is frozen while it turns where the motor supports it)",
            {"views": Arg("int", default=4, choices=("4", "8")), "pitch": Arg("num", default=0.0, lo=-60, hi=60)},
            400,
        ),
        PrimSpec(
            "pie_scan",
            "pie-ray: the Shift+F3 profiler chart says whether a spawner (a Nether fortress) or chests (a bastion, fortress or ruined portal) are loaded within render distance (~110-175 blocks); directions=8 also measures their BEARING to a few degrees (they are drawn only while in view: the edges of that yaw window are bisected), and a second directions=8 scan 30-40 blocks sideways gives their POSITION (the two bearings cross). It runs by itself on every arrival in the Nether (held while a ghast or an enderman is heard). 10-30 s of game time; F3, your facing and your hotbar slot are restored",
            {"directions": Arg("int", default=0, choices=("0", "4", "8"))},
            1600,
        ),
    )
}
V2_NAMES: tuple[str, ...] = tuple(V2_ACTIONS)
ACTION_NAMES_V2: tuple[str, ...] = ACTION_NAMES + V2_NAMES
TARGET_KINDS = {"mine_at": ("pixel", "mark", "cell"), "clear_path_to": ("pixel", "mark", "cell", "bearing")}


@dataclass
class Direct2Answer(DirectAnswer):
    reasoning: str = ""
    summary: str | None = None


CROSSHAIR = "crosshair"  # mine_at / clear_path_to target: wherever the crosshair points when the action runs


def _crosshair_args(do: str, args: Any) -> tuple[Any, bool]:
    """``target=crosshair`` swapped for a placeholder the spec parser accepts (and whether it was there)."""
    if do not in TARGET_KINDS:
        return args, False
    try:
        if isinstance(args, dict):
            raw = dict(args)
        else:  # the bare form ("mine_at crosshair") as parse_spec takes it for the one required argument
            raw = _clauses(" ".join(f"target={t}" if t.lower() == CROSSHAIR else t for t in str(args or "").split()))
    except DslError:
        return args, False
    if str(raw.get("target", "")).strip().lower() != CROSSHAIR:
        return args, False
    raw["target"] = "px:0/0"
    return raw, True


def parse_v2_action(do: str, args: Any, why: str = "", *, gather_budget_s: float | None = None, lean: bool = False) -> DirectAction:
    if do in V2_ACTIONS:
        args, crosshair = _crosshair_args(do, args)
        out = parse_spec(V2_ACTIONS[do], args)
        if crosshair:
            # 2026-10-07 [direct2-replay]: px / cell / mark targets are resolved against image 0 at decision time,
            # so "clear_path_to X; mine_at px:<centre>" re-aimed at the OLD centre after the walk; crosshair keeps
            # the facing the earlier actions left
            out["target"] = CROSSHAIR
        elif do in TARGET_KINDS:
            t = out["target"]
            kinds = TARGET_KINDS[do]
            if not isinstance(t, TargetRef) or t.kind not in kinds:
                forms = {"pixel": "px:U/V", "mark": "mark:C", "cell": "cell:e2", "bearing": "bearing:YAW"}
                raise DslError(f"{do}: target=" + ", ".join([*(forms[k] for k in kinds), CROSSHAIR]))
        if do == "scan":
            out["views"] = int(out.get("views", 4))
        return DirectAction(do, "v2", out, why[:160])  # type: ignore[arg-type]
    if do == "gather" and gather_budget_s is not None and "budget_s" not in str(args if not isinstance(args, dict) else " ".join(args)):
        # v2: gather defaults to a short budget (it ate 268 of 595 s in the run the user watched); the model may ask for more
        raw = dict(args) if isinstance(args, dict) else _clauses(args or "")
        raw["budget_s"] = str(gather_budget_s)
        return parse_action(do, raw, why)
    if lean and do in LEAN_PRIMS:
        return DirectAction(do, "prim", parse_spec(LEAN_PRIMS[do], args), why[:160])
    return parse_action(do, args, why)


def parse_direct2(text: str | dict[str, Any], *, max_actions: int = 4, notes_chars: int = 600, summary_chars: int = 1500, tree: bool = False, gather_budget_s: float | None = 20.0, actions: tuple[str, ...] | None = None) -> Direct2Answer:
    """Validate a v2 answer (all errors collected; only over-long text is cut, with a warning)."""
    ans = Direct2Answer()
    try:
        obj = text if isinstance(text, dict) else load_json(text)
    except DslError as exc:
        ans.errors.append(str(exc))
        return ans
    if not isinstance(obj, dict):
        ans.errors.append("the answer must be a JSON object")
        return ans
    allowed = {"observation", "reasoning", "plan", "actions", "notes", "summary"} | ({"tree"} if tree else set())
    extra = set(obj) - allowed
    if extra:
        ans.errors.append(f"unknown top-level fields: {', '.join(sorted(extra))}")
    if tree:
        from .tree_ops import parse_tree_ops

        ans.tree, tw = parse_tree_ops(obj.get("tree"))
        ans.warnings += tw
    ans.observation = str(obj.get("observation") or "")[:400]
    ans.reasoning = str(obj.get("reasoning") or "")[:600]
    ans.plan = str(obj.get("plan") or "")[:400]
    for key, limit in (("notes", notes_chars), ("summary", summary_chars)):
        v = obj.get(key)
        if v is not None and not isinstance(v, str):
            ans.errors.append(f"{key}: a string or null")
        elif isinstance(v, str):
            if len(v) > limit:
                ans.warnings.append(f"{key} cut to {limit} chars")
            setattr(ans, key, v[:limit] if v.strip() else None)
    acts = obj.get("actions")
    if not isinstance(acts, list) or not acts:
        ans.errors.append(f"actions: 1 to {max_actions} actions")
        return ans
    if len(acts) > max_actions:
        ans.errors.append(f"actions: at most {max_actions}")
    for i, a in enumerate(acts[:max_actions]):
        if not isinstance(a, dict):
            ans.errors.append(f"actions[{i}]: must be an object")
            continue
        do = a.get("do")
        if do not in (actions or ACTION_NAMES_V2):
            ans.errors.append(f"actions[{i}].do: unknown action {do!r}")
            continue
        try:
            ans.actions.append(parse_v2_action(do, a.get("args", ""), str(a.get("why") or ""), gather_budget_s=gather_budget_s,
                                               lean=actions is not None and set(actions) <= set(LEAN_ACTIONS)))  # the lean menu
        except DslError as exc:
            ans.errors.append(f"actions[{i}] {do}: {exc}")
    return ans


def direct2_wire_schema(tree: bool = False, actions: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Provider-safe JSON schema of one v2 answer (bounds in descriptions; code validates)."""
    action = {
        "type": "object",
        "additionalProperties": False,
        "required": ["do", "args", "why"],
        "properties": {
            "do": {"type": "string", "enum": list(actions or ACTION_NAMES_V2)},
            "args": {"type": "string", "description": "key=value clauses, e.g. 'target=cell:e2 expect=#logs' or 'keys=forward ticks=10'"},
            "why": {"type": "string", "description": "<= 100 chars"},
        },
    }
    out: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["observation", "reasoning", "plan", "actions", "notes", "summary"],
        "properties": {
            "observation": {"type": "string", "description": "<= 300 chars: what the frame, the numbers, EFFECTS and SOUND show now"},
            "reasoning": {"type": "string", "description": "<= 400 chars: why these actions, and what the next frame should show if they work"},
            "plan": {"type": "string", "description": "<= 200 chars: the current sub-goal and the next few steps"},
            "actions": {"type": "array", "items": action, "description": "1..4 actions, run in order"},
            "notes": {"type": ["string", "null"], "description": "pinned facts to keep across sessions (replaces the old notes), or null to keep them"},
            "summary": {"type": ["string", "null"], "description": "only when a SUMMARY REQUEST asks: the episodic summary (the request gives the length); else null"},
        },
    }
    if tree:
        from .tree_ops import tree_property

        out["required"] = [*out["required"], "tree"]
        out["properties"] = {**out["properties"], "tree": tree_property()}
    return out


# --- the stable system prompt -----------------------------------------------------------------------------------

DIRECT2_SESSION = """\
This is ONE conversation for the whole attempt. Each user turn is one step: a STEP header, an EFFECTS line (what your last actions changed, measured by code), the packet blocks that changed since the last step (unchanged blocks are listed by name; their last text above still holds), a SOUND block, earlier frames as small thumbnails when useful, and image 0, the current frame. Your earlier answers and frames stay above: use them as your memory (what you tried, what you saw, where things are). The world is frozen while you think.

When a long attempt is split into chapters, a new conversation starts with a SEED turn: the story so far (your own summaries), the facts code tracks, and the last steps with thumbnails. A SUMMARY REQUEST on a step asks you to fill `summary` (the episodic summary for your successor: sub-goal, what you tried and how it went, places with F3 coordinates, what to do next, what to avoid) while you still act normally.
"""

DIRECT2_CONTRACT = """\
Output: one JSON object matching the schema, through the structured-output channel only: observation, reasoning, plan, 1-4 actions, notes, summary.
- reasoning is the only part of your thinking that stays in the conversation: say why, and what the next frame should show if the actions work. Judge the next step against it.
- Targets: px:U/V, cell:e2 and mark:C always mean that point of image 0 AS SENT; code turns them into absolute angles when you answer, so they stay right after earlier looks in the same answer, but they never follow a walk. target=crosshair means wherever the crosshair points when the action runs: use it for any block action that comes after a walk, a clear_path_to or a look in the same answer.
- Block actions act on exactly what you point at. To get a block you can see: clear_path_to its cell / pixel with expect=<item> (it breaks leaves or dirt in the way and steps closer until the block is in reach, leaving the crosshair on it), then mine_at target=crosshair; for the next log of a trunk, look dpitch=-30 and mine_at target=crosshair again. EFFECTS shows each block broken and each item gained.
- clear_path_to walks at most about 12 one-block steps: for a target farther than about 10 blocks, first approach it (approach target=cell:.. expect_block=..) or walk_bearing toward it, then clear_path_to on the next step. For a visible target, approach (it walks to the point and faces it, refusing drops) beats a blind walk_bearing.
- Bearings are F3 yaws: 0 south (+Z), 90 west (-X), 180 north (-Z), -90 east (+X); turning right raises the yaw. To face something you see, look_at its cell instead of working out a bearing. Block N spans N.0 to N+1.0, negatives too (block -13 spans -13.0 to -12.0, centre -12.5; F3's Block line is XYZ rounded down). Your body is 0.6 wide (XYZ +-0.3): through a 1-wide gap (a door, a tunnel, a portal) stand within 0.2 of the gap's centre N+0.5; a body edge on a frame or post's face (XYZ exactly 0.3 from it) is blocked by it (live 2026-10-23: five tries to step into a lit portal from its frame's corner).
- Primitives are exact and cheap (aiming, short walks, hotbar, GUI clicks). Skill actions run whole routines (craft, goto, mine_down, build_portal ...): prefer one when it does exactly what you need. gather searches by itself and often wanders: use it only when no target is in view, and watch its record in SKILLS.
- scan costs no game time: use it instead of look_around (slow, and it timed out) or turning step by step when you need to see what is around you. One scan is enough: after it, act on the thumbnails.
- After a skill or block action you are called again, so put it last (later actions are dropped if it fails). Any refused or failed action ends the batch.
- notes: optional pinned facts that must survive a chapter change (coordinates, the plan of record). null keeps them.
- Make every step count: a lone small look or a short wait is rarely the best step when a scan, an approach or a block action would get you further.
- If two steps in a row changed nothing (EFFECTS), change the approach: another target, another bearing, another action. REFLECT on a step asks you to review the last steps against the goal before acting.
"""

DIRECT2_EXAMPLES = """\
EXAMPLES (each is one whole answer; notes and summary null unless needed)

1) A trunk at cell e1 about 6 blocks away up a slope, leaves around it:
{"observation": "Oak trunk at e1 on the hill, ~6 blocks; grass slope between.", "reasoning": "clear_path_to walks up and breaks leaves until the log is in reach; next frame should show bark filling the centre and F3 targeting oak_log.", "plan": "Logs x4: trunk at e1, then the next tree.", "actions": [
  {"do": "clear_path_to", "args": "target=cell:e1 expect=#logs", "why": "get the trunk in reach"},
  {"do": "mine_at", "args": "target=crosshair expect=#logs", "why": "the log clear_path_to left under the crosshair"}], "notes": null, "summary": null}

2) F3 targets birch_log at reach; 1 log so far:
{"observation": "Birch log under the crosshair, 2.5 blocks; inventory birch_log 1.", "reasoning": "Mine upward: each look up exposes the next log; EFFECTS should show birch_log +1 per mine_at.", "plan": "Logs 4, then planks, table, pickaxe.", "actions": [
  {"do": "mine_at", "args": "target=crosshair expect=#logs", "why": "this log"},
  {"do": "look", "args": "dpitch=-30", "why": "next log up"},
  {"do": "mine_at", "args": "target=crosshair expect=#logs", "why": "next log"}], "notes": null, "summary": null}

3) Nothing useful in view:
{"observation": "Open plain, no trees in this frame.", "reasoning": "A scan shows all four sides at no game time; pick the nearest tree from the thumbnails next step.", "plan": "Find trees.", "actions": [
  {"do": "scan", "args": "views=4", "why": "look around"}], "notes": null, "summary": null}

4) 4 logs, no table:
{"observation": "oak_log 4, no table.", "reasoning": "craft plans planks, sticks and the table; EFFECTS should show wooden_pickaxe +1.", "plan": "Wooden pickaxe, then stone.", "actions": [
  {"do": "craft", "args": "items=wooden_pickaxe:1", "why": "craft_kit plans the chain"}], "notes": "S1: logs -> wooden pickaxe -> 3 cobblestone -> stone pickaxe + axe.", "summary": null}
"""


def direct2_reference() -> str:
    lines = [direct_reference(), "", "Block actions (Direct v2):"]
    for p in V2_ACTIONS.values():
        args = []
        for k, a in p.args.items():
            t = a.kind if not a.choices else "|".join(a.choices)
            req = "" if a.required else f"={a.default}" if a.default is not None else "?"
            args.append(f"{k}:{t}{req}")
        lines.append(f"- {p.name}({', '.join(args)}) {p.summary}")
    lines.append("Targets: px:U/V (pixel of image 0), cell:e2, mark:C (points of image 0 as sent), crosshair (wherever the crosshair points when the action runs); clear_path_to also bearing:YAW (absolute F3 yaw, looking level). gather's default budget here is 20 s (budget_s= up to its max).")
    return "\n".join(lines)


DIRECT2_RULES = DIRECT_RULES.replace("(the DIRECT block lists what your last actions changed)", "(the EFFECTS line lists what your last actions changed)")
DIRECT2_SYSTEM = "\n".join([DIRECT2_RULES, DIRECT2_SESSION, DIRECT2_CONTRACT, direct2_reference(), "", DIRECT2_EXAMPLES, ROUTE])

# --- lean pure control (Direct2Config.lean, the user 2026-10-11) -------------------------------------------------
# The live tally of 8 no-safety attempts: the basic actions the model drives itself succeed 88-100% for seconds of game time;
# the coded routines (build_portal 0/20, find_lava 0/27, mine_down 7/33, tunnel 33/69, walk_bearing 13/27) ate ~14 min of
# game time per attempt. Lean mode offers only these; the route guide carries the know-how.
LEAN_ACTIONS: tuple[str, ...] = ("look", "look_at", "move", "sneak", "pillar", "bridge", "tunnel", "stairs", "retrace", "hit", "fight", "shelter", "seal", "bed_setup", "bed_bomb", "landing_setup", "landing_bomb", "landing_strike", "wait_perch", "breath_check", "run_in", "end_route", "pearl_in", "pearl_down", "goto_cell", "swap_hands", "attack", "mine_target", "mine_at", "use", "hotbar", "inventory", "click_slot", "drop", "wait_ticks", "scan", "pie_scan", "reread")

LEAN_CONTRACT = """\
Output: one JSON object matching the schema, through the structured-output channel only: observation, reasoning, plan, 1-4 actions, notes, summary.
- You control the player directly with basic actions; there are no automatic routines. Nothing refuses or interrupts an action: you are the only judge of what is safe. Look before you move.
- reasoning is the only part of your thinking that stays in the conversation: say why, and what the next frame should show if the actions work. Judge the next step against it.
- Targets: px:U/V, cell:e2 and mark:C always mean that point of image 0 AS SENT; code turns them into absolute angles when you answer, so they stay right after earlier looks in the same answer, but they never follow a move. target=crosshair means wherever the crosshair points when the action runs: use it for a block action that comes after a move or a look in the same answer.
- Bearings are F3 yaws: 0 south (+Z), 90 west (-X), 180 north (-Z), -90 east (+X); turning right raises the yaw. look_at a cell, pixel or bearing to face it. Pitch: positive looks down. Block N spans N.0 to N+1.0, negatives too (block -13 spans -13.0 to -12.0, centre -12.5; F3's Block line is XYZ rounded down). Your body is 0.6 wide (XYZ +-0.3): through a 1-wide gap (a door, a tunnel, a portal) stand within 0.2 of the gap's centre N+0.5; a body edge on a frame or post's face (XYZ exactly 0.3 from it) is blocked by it.
- Walking: move holds keys for N ticks (about 4 blocks per second walking, 5.5 sprinting with keys=forward,sprint; jump+forward climbs one block). Moves last exactly the ticks asked for, so on ground you have seen is flat and clear, walk the whole stretch in one move; check the next frame near edges, water and lava. sneak on=true near ledges, lava and while bridging or placing frame blocks (a crouched player never walks off an edge; the STEP header shows SNEAK on); sneak on=false for travel (crouching is 3x slower). In the Nether you start crouched for the first look around; travel standing: a standing forward move (walk, sprint or sprint-jump) looks at the ground ahead every second and stops itself before a drop, gap or lava (the result says DROP / GAP / LAVA AHEAD), so on open ground sprint 100-200 ticks in one move (5-11 s, 25-60 blocks); it walks down steps of up to 3 blocks itself. Moves backward or sideways are checked the same way, along the way they go: backing off an edge the forward move refused stops just the same; go down a drop with stairs dy=-N. Crouched you cover 1.3 blocks per second: keep it for walking along an edge, bridging and placing. The crouch stays held across actions and decisions until sneak on=false; crouched, use on a crafting table, furnace or chest places the held block instead of opening it, so turn sneak off first.
- Mining: mine_at a cell or pixel (it breaks soft blocks in front first), or aim with look / look_at and mine_target (both pick the best hotbar tool and stop when the block breaks). Prefer them to a long attack: attack holds the button for all its ticks even after the block is gone (stone with a pickaxe breaks in under a second). Hold the right tool: select its hotbar slot first (a pickaxe for stone and ores; the hand breaks stone very slowly and drops nothing).
- Placing and using: select the item with hotbar, aim at the face to place against, use ticks=1. Buckets, flint and steel, beds, food and doors all work through use (eating: use ticks=35 with food held). A bucket toggles: one use fills or empties it and a second use undoes that, so use it once and check the held item on the next frame before using it again. To climb straight up (out of a pit, to look around), select a block and pillar n=3. To cross a gap, lava or a drop at your own height, face where you want to go, select a stack of blocks and bridge n=8 (it does the crouched back-up-and-place loop itself and checks every block; in the Nether it stops 12 blocks out from land: cross wider lava along the shore or by tunnel); then turn around to walk on. To go through a wall or hill of netherrack, face the way and tunnel n=16 (it digs and walks the cut itself, standing, and stops on lava); to climb out of one or down a cliff, stairs dy=12 or dy=-8 digs a staircase up or down the way you face. Both dig with your cheapest pickaxe (stone before iron: keep the iron one for gold blocks, which a stone pickaxe cannot mine); a stone pickaxe lasts ~60 blocks of tunnel, so keep cobblestone and sticks to craft more. With no pickaxe (or when it breaks) they dig by hand: netherrack ~2 s a block, stone ~7.5 s and it drops nothing. Scan from where they come out. Never dig straight up in the Nether (mine overhead, then pillar): a lava pocket above pours down the shaft onto you with no way out; stairs never breaks the block over your head.
- Fighting: hit n=4 gap=25 clicks attack n times at the crosshair, one full-strength hit each (a held attack button hits a mob only once; a stone axe needs ~25 ticks between hits, a sword ~13). Re-aim between calls if the mob moves.
- Shield: keep it in the offhand (swap_hands moves the held item there). Raise it by holding use while the selected item has no right-click use of its own (a pickaxe, axe or sword, not blocks, food or buckets): use ticks=40 to stand and block, or move keys=back,use to back off blocking. It stops arrows, creeper blasts and ghast fireballs from the front.
- Crafting and smelting: inventory action=open (or aim at a crafting table / furnace and use), then click_slot. Player inventory screen: result 0, 2x2 grid 1-4, main 9-35, hotbar 36-44. Crafting table: result 0, grid 1-9 (row by row), main 10-36, hotbar 37-45. Furnace: input 0, fuel 1, output 2, main 3-29, hotbar 30-38. Left click picks up / puts down a stack, right click one item; shift=true moves a stack straight to the other part. Close the screen when done.
- scan costs no game time: it shows 4 or 8 directions at once as thumbnails on the next turn. Use it to look around before choosing where to go.
- pie_scan (Nether): tells whether a spawner (fortress) or chests (bastion) are loaded within the render distance (~110 blocks at 8, ~175 at 12). It keeps you still ~10 s: do it on solid ground in cover, never on a bridge or ledge over the lava sea (a ghast's blast knocks you off). Nothing listed: no structure that close, travel on ~100 blocks and pie_scan again. Listed: pie_scan directions=8 gives its bearing; a second directions=8 30-40 blocks to the side gives its position where the bearings cross, so keep your heading until two readings agree. scan views' E: rendered/loaded counts also rise toward a bastion's crowd of mobs (striders over a lava sea and ghasts count too).
- reread fields=inventory re-reads your inventory (when counts are unknown).
- Hints in TREE / NEXT / ADVISORIES may name routines (find_lava, build_portal, mine_down, goto, craft ...) that you do not have: read them as advice and do the same thing with your basic actions.
- notes: optional pinned facts that must survive a chapter change (coordinates, the plan of record). null keeps them.
- If two steps in a row changed nothing (EFFECTS), change the approach. REFLECT on a step asks you to review the last steps against the goal before acting.
"""

LEAN_EXAMPLES = """\
EXAMPLES (each is one whole answer; notes and summary null unless needed)

1) A log under the crosshair, 2.5 blocks away, axe in slot 2:
{"observation": "Oak log under the crosshair at reach.", "reasoning": "Axe first, then mine this log and the one above; EFFECTS should show oak_log +2.", "plan": "4 logs, then planks and a table.", "actions": [
  {"do": "hotbar", "args": "slot=2", "why": "axe"},
  {"do": "mine_at", "args": "target=crosshair expect=#logs", "why": "this log"},
  {"do": "look", "args": "dpitch=-30", "why": "next log up"},
  {"do": "mine_at", "args": "target=crosshair expect=#logs", "why": "next log"}], "notes": null, "summary": null}

2) Nothing useful in view:
{"observation": "Open plain, no trees in this frame.", "reasoning": "A scan shows every side at no game time; pick a direction from the thumbnails next step.", "plan": "Find trees.", "actions": [
  {"do": "scan", "args": "views=8 pitch=10", "why": "look around"}], "notes": null, "summary": null}

3) A tree about 12 blocks away at bearing 40, flat grass between:
{"observation": "Birch about 12 blocks ahead-right, flat ground.", "reasoning": "Face it and walk 2.5 s; the next frame should show the trunk close.", "plan": "Logs.", "actions": [
  {"do": "look_at", "args": "target=bearing:40", "why": "face the tree"},
  {"do": "move", "args": "keys=forward,sprint ticks=40", "why": "walk to it"}], "notes": null, "summary": null}

4) 3 oak_log, no table (inventory closed):
{"observation": "oak_log 3 in hotbar slot 1 (screen slot 36).", "reasoning": "Planks in the 2x2 grid: one log in slot 1, take 4 planks from slot 0 twice; next frame shows the screen.", "plan": "Planks, table, sticks, wooden pickaxe.", "actions": [
  {"do": "inventory", "args": "action=open", "why": "crafting grid"},
  {"do": "click_slot", "args": "slot=36 button=left", "why": "pick up the logs"},
  {"do": "click_slot", "args": "slot=1 button=right", "why": "one log into the grid"},
  {"do": "click_slot", "args": "slot=36 button=left", "why": "put the rest back"}], "notes": null, "summary": null}
"""


def _lean_summary(text: str) -> str:
    """An action summary without the refusals safety none no longer applies (they are only warnings now)."""
    import re

    text = re.sub(r"\s*\(code refuses [^)]*\)", "", text)
    text = re.sub(r";\s*code refuses [^)]*(?=\))", "", text)
    return text.replace("; never underfoot or overhead", "")


def lean_reference() -> str:
    """The ACTIONS section of the lean prompt: only the LEAN_ACTIONS."""
    from .direct_actions import PRIMS
    from .dsl import OPS

    lines = ["ACTIONS (args; ticks are game ticks, 20 = 1 s):"]
    specs = {**PRIMS, **LEAN_PRIMS, **V2_ACTIONS}
    for name in LEAN_ACTIONS:
        p = specs.get(name)
        if p is not None:
            args = []
            for k, a in p.args.items():
                t = a.kind if not a.choices else "|".join(a.choices)
                req = "" if a.required else f"={a.default}" if a.default is not None else "?"
                args.append(f"{k}:{t}{req}")
            lines.append(f"- {p.name}({', '.join(args)}) {_lean_summary(p.summary)}")
        elif name in OPS:
            o = OPS[name]
            args = [f"{k}:{a.kind if not a.choices else '|'.join(a.choices)}" for k, a in o.args.items()]
            lines.append(f"- {o.name}({', '.join(args)}) {o.summary}")
    lines.append("Targets: px:U/V (pixel of image 0), cell:e2, mark:C (points of image 0 as sent), crosshair; look_at also bearing:YAW.")
    lines.append("Items: minecraft ids with or without the minecraft: prefix, or groups #logs, #planks, #pickaxes, #axes, #beds, #boats, #food.")
    return "\n".join(lines)


_CODE_SAFETY = "- Code owns safety: it refuses moves into visible lava or off a known drop, releases keys when you take damage, and gates, invariants and reflexes run without you. You cannot change them."
LEAN_RULES = DIRECT2_RULES.replace(_CODE_SAFETY, (
    "- Nothing protects you but your own judgement: no code refuses a move into lava, off a ledge or into the void, nothing"
    " releases your keys when you take damage, and no routine acts for you. A held move keeps going until its ticks run out."))
assert LEAN_RULES != DIRECT2_RULES, "the code-safety line moved: update _CODE_SAFETY"
DIRECT2_LEAN_SYSTEM = "\n".join([LEAN_RULES, DIRECT2_SESSION, LEAN_CONTRACT, lean_reference(), "", LEAN_EXAMPLES])

SUMMARY_REQUEST = (
    "SUMMARY REQUEST: this chapter of the conversation ends after this step. Besides acting, fill `summary` (<= {n} chars) for "
    "your successor session: the sub-goal, what you tried and how it went, places with F3 coordinates, what to do next, what to avoid."
)


def skills_line(rows: Iterable[tuple[str, int, int, str | None]]) -> str:
    """The SKILLS line of Direct v2 (live planner and the replays): ``(name, ok, runs, last failure or None)`` rows,
    the 12 most-run first."""
    out = []
    for name, ok, n, last in sorted(rows, key=lambda r: -r[2])[:12]:
        out.append(f"{name} {ok}/{n} ok" + (f" (last failure: {last})" if last is not None else ""))
    return "SKILLS (this attempt): " + ("; ".join(out) if out else "none run yet")


def lint_direct2_prefix() -> list[str]:
    from rsg.core.knowledge import lint_text_against_rejected_claims

    return lint_text_against_rejected_claims(DIRECT2_SYSTEM)


__all__ = [
    "ACTION_NAMES_V2",
    "CROSSHAIR",
    "DIRECT2_LEAN_SYSTEM",
    "DIRECT2_SYSTEM",
    "LEAN_ACTIONS",
    "SUMMARY_REQUEST",
    "TARGET_KINDS",
    "V2_ACTIONS",
    "V2_NAMES",
    "Direct2Answer",
    "direct2_reference",
    "direct2_wire_schema",
    "lint_direct2_prefix",
    "parse_direct2",
    "parse_v2_action",
    "skills_line",
]
