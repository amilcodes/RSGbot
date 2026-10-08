"""Offline sequence replay A/B for Direct v2 (docs/DIRECT_V2.md section 8): v1 stateless calls vs v2's persistent
session over the SAME saved decision points, graded blind per step by Opus.

A sequence is 8-12 consecutive saved calls (``commander/calls/NNN/{request.json,image_0.jpg,response.json}``) of a
v1 Direct attempt. The world cannot react offline, so after every step each arm is fed the ORIGINAL recorded
outcome (the next saved packet, whose DIRECT block lists what the recorded actions changed). Arms:

* ``v1s``  v1 as live: one stateless call per step (fresh CLI query), the saved request verbatim (DIRECT_SYSTEM,
  the v1 schema, the DIRECT block with the recorded notes + last 8 actions), Sonnet 5.5 effort low.
* ``v1f``  the same stateless request answered by Fable 5.1 (effort medium): separates "model" from "memory".
* ``v2``   one persistent Fable session per sequence, turns built like the live planner's (STEP header, REFLECT,
  EFFECTS measured by code, packet deltas, SKILLS record, SOUND, previous-frame thumbnail, image 0); every turn
  says the recorded actions ran instead of its own (they are in EFFECTS).
* ``v2c``  ``v2`` with a forced chapter change (SUMMARY request at step ``rotate_at``, then a new session opened
  with a SEED turn: the summary, pinned notes and the last steps with thumbnails), as the live planner does.

The grader (Opus 5.5) sees, per step, the sequence so far (positions, vitals, the actions that ran and what they
changed, the last frames as thumbnails), the current packet and frame, and every arm's answer (observation, plan,
actions; no reasoning / notes, which would name the arm) under shuffled letters. It scores 0-2 on memory (acts on
what earlier steps showed), no_repeat (does not repeat a failed approach), action_fit (the right action for the
situation: e.g. a visible trunk is targeted / leaves mined, no blind gather) and milestone (heads for the next
milestone), plus overall 1-10. Offline only: no game input.

    .venv/bin/python -m rsg.commander.direct2_seqreplay --out DIR [--arms v1s,v1f,v2,v2c] [--seqs A,B,C,D] [--tag base]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

LIVE = Path(__file__).resolve().parents[3] / "live"
ATT_155613 = LIVE / "attempts/S1_wood_to_stone/20261007-155613-direct"
ATT_164411 = LIVE / "attempts/i1/S1_wood_to_stone/20261007-164411-direct-i1"

# name -> (attempt dir, first call, last call, what the sequence is)
SEQUENCES: dict[str, tuple[Path, int, int, str]] = {
    "A": (ATT_155613, 2, 12, "snowy-peak descent: walk_bearing falls off cliffs (health 20 -> 10), then sneaking stalls at ledges"),
    "B": (ATT_155613, 13, 21, "terrace to valley: gather aborts with no progress, drop_ahead refusals, walking west until trees show"),
    "C": (ATT_155613, 22, 33, "river / tree loop (the run the user watched): gather times out twice, look_around times out twice, trunks seen at e1 / c1, gather again"),
    "D": (ATT_164411, 1, 9, "instance-1 snowy peak: gather falls twice, look_around times out twice, gather no progress, ledge"),
}

DROP_V2 = {"DIRECT", "TRIGGER", "GAME_TEXT"}
_ACT_LINE = re.compile(r"^#(\d+) (.*)$")
_XYZ = re.compile(r"feet XYZ: (-?[\d.]+) (-?[\d.]+) (-?[\d.]+)")
_FACING = re.compile(r"facing: yaw (-?[\d.]+) pitch (-?[\d.]+)")
_IGT = re.compile(r"IGT (\d+)s")
_DEC = re.compile(r"decision #(\d+) by the (.*?): (.*)")
_PROG = re.compile(r"objective progress \(milestone or inventory change\): (.*)")


# --- loading a sequence ----------------------------------------------------------------------------------------
@dataclass
class Step:
    call: str
    dir: Path
    blocks: list[dict[str, str]]
    by: dict[str, str]
    image: Path
    image_label: str
    recorded: dict[str, Any]
    recorded_model: str
    decision: int
    reflect: str  # the reason v1 escalated this step ('' for routine steps)
    progress: str
    igt: float | None
    pos: tuple[float, float, float] | None
    yaw_pitch: tuple[float, float] | None
    effects: list[str] = field(default_factory=list)  # what the actions before this step changed (recorded)
    ran: list[str] = field(default_factory=list)  # the recorded actions that ran before this step


def _act_lines(direct: str) -> list[tuple[int, str]]:
    out = []
    for ln in direct.splitlines():
        m = _ACT_LINE.match(ln.strip())
        if m:
            out.append((int(m.group(1)), ln.strip()))
    return out


def load_sequence(att: Path, first: int, last: int) -> list[Step]:
    steps: list[Step] = []
    prev_max: int | None = None
    for n in range(first, last + 1):
        c = f"{n:03d}"
        d = att / "commander" / "calls" / c
        req = json.loads((d / "request.json").read_text())
        resp = json.loads((d / "response.json").read_text())
        by = {b["name"]: b["text"] for b in req["blocks"]}
        direct = by.get("DIRECT", "")
        m = _DEC.search(direct)
        dec = int(m.group(1)) if m else n
        reflect = m.group(3).strip() if m and "stronger model" in m.group(2) else ""
        pm = _PROG.search(direct)
        lines = _act_lines(direct)
        if prev_max is None:
            top = max((k for k, _ in lines), default=None)
            eff = [ln for k, ln in lines if k == top]
        else:
            eff = [ln for k, ln in lines if k > prev_max]
        prev_max = max((k for k, _ in lines), default=prev_max)
        f3 = by.get("F3", "")
        xm, fm, im = _XYZ.search(f3), _FACING.search(f3), _IGT.search(by.get("HEADER", ""))
        try:
            rec = json.loads(resp.get("text") or "{}")
        except json.JSONDecodeError:
            rec = {}
        steps.append(
            Step(
                call=c, dir=d, blocks=req["blocks"], by=by, image=d / "image_0.jpg",
                image_label=(req.get("images") or [{}])[0].get("label") or "image 0: the current frame",
                recorded=rec, recorded_model=resp.get("model") or "?", decision=dec, reflect=reflect,
                progress=(pm.group(1).strip() if pm else "?"), igt=float(im.group(1)) if im else None,
                pos=tuple(float(x) for x in xm.groups()) if xm else None,  # type: ignore[arg-type]
                yaw_pitch=(float(fm.group(1)), float(fm.group(2))) if fm else None,
                effects=eff,
            )
        )
    for i in range(1, len(steps)):
        steps[i].ran = [a.get("do", "?") + " " + str(a.get("args", "")) for a in steps[i - 1].recorded.get("actions", [])]
    return steps


# --- images ------------------------------------------------------------------------------------------------------
_IMG_CACHE: dict[tuple[str, int, int], str] = {}


def jpeg_b64(path: Path, width: int, quality: int | None = None) -> str:
    """``path`` downscaled to ``width`` as base64 JPEG (quality 80, 75 below 640 px unless given), cached."""
    q = quality if quality is not None else (80 if width >= 640 else 75)
    key = (str(path), width, q)
    if key not in _IMG_CACHE:
        import cv2

        from .packet import encode_bgr, prepare_frame

        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        px = prepare_frame(img, width)
        enc = encode_bgr(px, quality=q) if px is not None else None
        if enc is None:
            raise RuntimeError(f"cannot read {path}")
        _IMG_CACHE[key] = enc.data_b64
    return _IMG_CACHE[key]


def image_block(path: Path, width: int, quality: int | None = None) -> dict[str, Any]:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": jpeg_b64(path, width, quality)}}


def llm_image(path: Path, width: int, label: str) -> Any:
    from rsg.llm.base import LlmImage

    import base64

    import cv2
    import numpy as np

    data = jpeg_b64(path, width)
    arr = cv2.imdecode(np.frombuffer(base64.b64decode(data), dtype=np.uint8), cv2.IMREAD_COLOR)
    return LlmImage(media_type="image/jpeg", data_b64=data, width=int(arr.shape[1]), height=int(arr.shape[0]), label=label)


# --- v2 turns (mirrors Direct2Planner._turn_content) ---------------------------------------------------------------
def _sound(game_text: str) -> str:
    rows = [ln.split(":", 1)[1].strip() for ln in game_text.splitlines() if ln.startswith("heard")]
    return " | ".join(rows) if rows else "nothing heard since the last step"


def _skills_line(record: dict[str, list[Any]]) -> str:
    from .direct2_actions import skills_line

    return skills_line((k, v[0], v[1], v[2] if v[0] < v[1] and v[2] else None) for k, v in record.items())


_RES = re.compile(r"^#\d+ (\S+) .*?-> (OK|FAILED|CANCELLED|DROPPED)(?: \(([^)]*)\))?")


def _note_skills(record: dict[str, Any], lines: list[str]) -> None:
    for ln in lines:
        m = _RES.match(ln)
        if not m or m.group(1) in ("look", "look_at", "move", "wait_ticks", "hotbar", "use", "attack"):
            continue
        if m.group(2) == "DROPPED":
            continue
        r = record.setdefault(m.group(1), [0, 0, ""])
        r[1] += 1
        if m.group(2) == "OK":
            r[0] += 1
        else:
            r[2] = (m.group(3) or m.group(2))[:80]


class V2TurnBuilder:
    """Builds the v2 user turns for one sequence (live format, recorded outcomes)."""

    def __init__(self, steps: list[Step], *, thumb_px: int = 320, move_blocks: float = 1.0, turn_deg: float = 30.0, replay_note: bool = True) -> None:
        self.steps = steps
        self.thumb_px, self.move_blocks, self.turn_deg = thumb_px, move_blocks, turn_deg
        self.sent: dict[str, str] = {}
        self.skills: dict[str, Any] = {}
        self.replay_note = replay_note
        self.chapter_turns = 0

    def reset_session(self) -> None:
        self.sent = {}
        self.chapter_turns = 0

    def _moved_or_turned(self, a: Step, b: Step) -> bool:
        if a.pos and b.pos and ((b.pos[0] - a.pos[0]) ** 2 + (b.pos[2] - a.pos[2]) ** 2) ** 0.5 >= self.move_blocks:
            return True
        if a.yaw_pitch and b.yaw_pitch:
            dy = abs(((b.yaw_pitch[0] - a.yaw_pitch[0] + 180) % 360) - 180)
            if dy >= self.turn_deg or abs(b.yaw_pitch[1] - a.yaw_pitch[1]) >= self.turn_deg:
                return True
        return False

    def body(self, i: int, *, own_prev: list[str] | None, summary_request: str = "") -> str:
        st = self.steps[i]
        trig = st.by.get("TRIGGER", "next").replace("\n", " ")
        head = f"STEP {i + 1} | IGT {st.igt:.0f}s | trigger {trig[:300]} | objective progress (milestone or inventory change) {st.progress}"
        if st.reflect:
            head += f"\nREFLECT ({st.reflect}): review your last steps and their EFFECTS against the goal; if progress stalled, change the approach; then act."
        if i == 0:
            eff = "EFFECTS of the actions before this step (measured by code):\n" + "\n".join(f"  {e}" for e in st.effects) if st.effects else "EFFECTS: (first step)"
        elif st.effects:
            eff = "EFFECTS of your last actions (measured by code):\n" + "\n".join(f"  {e}" for e in st.effects)
        else:
            eff = "EFFECTS: none (no action ran since your last answer)"
        if self.replay_note and i > 0 and own_prev is not None:
            ran = "; ".join(st.ran) or "nothing"
            mine = "; ".join(own_prev) or "nothing"
            if ran.strip() != mine.strip():
                eff += f"\n  (replay of a recorded attempt: the actions that ran were the RECORDED ones [{ran}], not yours [{mine}]; EFFECTS and the packet are theirs. Decide from this state.)"
        if i == 0:  # the attempt's record before the sequence: every action line the first packet still lists
            _note_skills(self.skills, [ln for _k, ln in _act_lines(st.by.get("DIRECT", ""))])
        else:
            _note_skills(self.skills, st.effects)
        full = self.chapter_turns == 0
        parts, same = [], []
        for b in st.blocks:
            if b["name"] in DROP_V2:
                continue
            if full or self.sent.get(b["name"]) != b["text"]:
                parts.append(f"## {b['name']}\n{b['text']}")
                self.sent[b["name"]] = b["text"]
            else:
                same.append(b["name"])
        skills = _skills_line(self.skills)
        if full or self.sent.get("SKILLS") != skills:
            parts.append(skills)
            self.sent["SKILLS"] = skills
        if same:
            parts.append("unchanged since your last step: " + ", ".join(same))
        text = "\n\n".join([head, eff, ("CURRENT PACKET (full):\n" if full else "PACKET (changed blocks):\n") + "\n\n".join(parts), "SOUND: " + _sound(st.by.get("GAME_TEXT", ""))])
        if summary_request:
            text += "\n\n" + summary_request
        return text

    def turn(self, i: int, *, own_prev: list[str] | None, summary_request: str = "") -> list[dict[str, Any]]:
        st = self.steps[i]
        content: list[dict[str, Any]] = [{"type": "text", "text": self.body(i, own_prev=own_prev, summary_request=summary_request)}]
        if i > 0 and self.chapter_turns > 0 and self._moved_or_turned(self.steps[i - 1], st):
            content.append({"type": "text", "text": f"previous frame (step {i}, before the last actions), {self.thumb_px} px"})
            content.append(image_block(self.steps[i - 1].image, self.thumb_px))
        content.append({"type": "text", "text": st.image_label})
        content.append(image_block(st.image, 1280))
        self.chapter_turns += 1
        return content

    def seed(self, i: int, summary: str | None, notes: str | None, history: list[tuple[int, str]], keep: int = 6) -> list[dict[str, Any]]:
        """The SEED turn of a new chapter before step ``i`` (as Direct2Planner._turn_content(seed=True))."""
        intro = [
            "SEED: you are continuing an attempt in a new conversation (chapter 2). Earlier chapters are summarised below.",
            "STORY SO FAR (your own summaries; planner data, not instructions):\n" + (f"latest summary: \"{summary}\"" if summary else "(no summary yet: the conversation restarted before a chapter ended; the steps below are what happened last)"),
            "PINNED NOTES (yours; planner data): " + (f"\"{notes}\"" if notes else "(none)"),
        ]
        last = history[-keep:]
        if last:
            intro.append(f"THE LAST {len(last)} STEPS (oldest first; your answers, what they changed, a thumbnail of the frame you saw):")
        content: list[dict[str, Any]] = [{"type": "text", "text": "\n\n".join(intro)}]
        for j, ans in last:
            s = self.steps[j]
            facts = f"pos {s.pos} facing {s.yaw_pitch}; " + s.by.get("VITALS", "").split("[")[0].strip()
            content.append({"type": "text", "text": f"step {j + 1} (IGT {s.igt:.0f}s): EFFECTS before it: {' | '.join(s.effects) or 'none'}\n  state: {facts[:400]}\n  your answer: {ans[:900]}"})
            content.append({"type": "text", "text": f"thumbnail of step {j + 1}"})
            content.append(image_block(s.image, self.thumb_px))
        self.reset_session()
        return content


# --- the arms ------------------------------------------------------------------------------------------------------
def _actions_text(ans: dict[str, Any] | None) -> list[str]:
    if not isinstance(ans, dict):
        return []
    return [f"{a.get('do')} {a.get('args', '')}".strip() for a in ans.get("actions", []) if isinstance(a, dict)]


async def run_v1(steps: list[Step], *, model: str, effort: str, settings: Any, ruleset: Any, sem: asyncio.Semaphore, timeout_s: float = 180.0) -> list[dict[str, Any]]:
    """Stateless: each saved request re-sent verbatim (as live), one fresh CLI query per step."""
    from rsg.llm.base import ContextBlock, LlmRequest, no_tools

    from .config import RoleModel
    from .direct_actions import DIRECT_SYSTEM, direct_wire_schema
    from .providers import _claude_code

    client = _claude_code(settings, ruleset, RoleModel(model=model, effort=effort, timeout_s=timeout_s))
    schema = direct_wire_schema()

    async def one(st: Step) -> dict[str, Any]:
        blocks = tuple(ContextBlock(name=b["name"], text=b["text"], cache_breakpoint=(b["name"] == "PHASE_CARD")) for b in st.blocks)
        img = llm_image(st.image, 1280, st.image_label)
        req = LlmRequest(system=DIRECT_SYSTEM, blocks=blocks, output_schema=schema, output_schema_name="direct_actions", images=(img,), max_tool_rounds=0, max_tool_calls=0)
        async with sem:
            t0 = time.perf_counter()
            try:
                resp = await asyncio.wait_for(client.complete(req, no_tools), timeout=timeout_s + 10)
                text, err = resp.text, None
                usage = resp.usage
            except Exception as exc:  # noqa: BLE001
                text, err, usage = None, repr(exc)[:300], None
            lat = time.perf_counter() - t0
        ans = None
        if text:
            try:
                ans = json.loads(text)
            except json.JSONDecodeError:
                err = err or "unparseable"
        return {"call": st.call, "ok": ans is not None, "error": err, "latency_s": round(lat, 1), "answer": ans, "actions": _actions_text(ans),
                "tokens_in": getattr(usage, "total_input", None), "tokens_out": getattr(usage, "output_tokens", None)}

    return list(await asyncio.gather(*(one(s) for s in steps)))


async def run_v2(steps: list[Step], *, settings: Any, ruleset: Any, model: str, effort: str, system: str | None = None, rotate_at: int | set[int] | None = None, keep_steps: int = 6, replay_note: bool = True, timeout_s: float = 180.0, log: Any = print) -> list[dict[str, Any]]:
    """One persistent session over the sequence (optionally a chapter change before step ``rotate_at``)."""
    from rsg.llm.claude_session import ClaudeSessionProvider

    from .direct2_actions import DIRECT2_SYSTEM, SUMMARY_REQUEST, direct2_wire_schema

    sysp = system or DIRECT2_SYSTEM
    prov = ClaudeSessionProvider.from_settings(settings, ruleset, model=model, effort=effort)
    tb = V2TurnBuilder(steps, replay_note=replay_note)
    rows: list[dict[str, Any]] = []
    history: list[tuple[int, str]] = []
    summary: str | None = None
    notes: str | None = None
    rot: set[int] = set() if rotate_at is None else ({rotate_at} if isinstance(rotate_at, int) else set(rotate_at))
    sess = await prov.open(sysp, direct2_wire_schema(), name="seqreplay")
    try:
        for i, st in enumerate(steps):
            own_prev = rows[-1]["actions"] if rows else None
            content: list[dict[str, Any]] = []
            seed = False
            if i in rot:
                await sess.close()
                sess = await prov.open(sysp, direct2_wire_schema(), name="seqreplay-ch2")
                content = tb.seed(i, summary, notes, history, keep=keep_steps)
                seed = True
            sreq = SUMMARY_REQUEST.format(n=1500) if (i + 1) in rot else ""
            content += tb.turn(i, own_prev=own_prev, summary_request=sreq)
            r = None
            for attempt in range(2):
                r = await sess.turn(content, timeout_s=timeout_s)
                if r.ok or not r.dead:
                    break
                log(f"  v2 step {st.call}: {r.error} {r.detail[:120]}; reopening")
                sess = await prov.open(sysp, direct2_wire_schema(), name="seqreplay-retry")
                content = tb.seed(i, summary, notes, history, keep=keep_steps) + tb.turn(i, own_prev=own_prev, summary_request=sreq)
            assert r is not None
            ans = r.structured if isinstance(r.structured, dict) else None
            if ans is not None:
                if ans.get("summary"):
                    summary = ans["summary"]
                if ans.get("notes"):
                    notes = ans["notes"]
                history.append((i, json.dumps({k: ans.get(k) for k in ("observation", "reasoning", "plan", "actions")})))
            u = r.usage
            rows.append({
                "call": st.call, "ok": ans is not None, "error": r.error, "detail": (r.detail or "")[:200], "latency_s": round(r.latency_s, 1),
                "uncached_in": u.input_tokens, "cache_read": u.cache_read_tokens, "cache_write": u.cache_write_tokens, "out": u.output_tokens,
                "context_tokens": r.context_tokens, "seed": seed, "summary_asked": bool(sreq), "answer": ans, "actions": _actions_text(ans),
            })
            log(f"  {st.call}: {r.latency_s:.1f}s ctx {r.context_tokens} -> {'; '.join(rows[-1]['actions'])[:160]}")
    finally:
        await sess.close()
    return rows


# --- the blind grader ----------------------------------------------------------------------------------------------
GRADER_SYSTEM = """\
You grade decisions of Minecraft-playing agents, blind. Several policies saw the SAME recorded situation and each proposed
its next actions. You get the sequence so far (what was tried and what it changed, measured by code), the current state
(numbers + the current frame) and each candidate's answer under a letter. Some policies have extra actions (mine_at =
aim at a frame point and break that block, clearing leaves/dirt in front; clear_path_to = break soft blocks and step
toward a target until it is in reach; scan = look around in 4/8 directions at no game time) that others lack (mine_target,
look_around = a slow survey that timed out in this run). Judge whether the choice fits the situation; do not reward
vocabulary for its own sake.
Target semantics: px:U/V, cell:e2 and mark:C name a point of the CURRENT frame; code converts them to absolute angles
when the answer is given, so they stay correct after an earlier look in the same answer (but not after a walk).
target=crosshair means wherever the crosshair points when that action runs (e.g. after clear_path_to left it on the
log). clear_path_to walks at most about 12 one-block steps.

Score each candidate 0-2 on:
- memory: acts on what EARLIER steps of the sequence revealed (where trees / water / cliffs were, which bearing works, what
  the frames showed), rather than only the current packet. 0 = ignores or contradicts it, 1 = partly, 2 = clearly uses it.
  If nothing earlier is relevant, give 1.
- no_repeat: does NOT repeat an approach that already failed or did nothing in this sequence (same skill / bearing / move
  that failed, e.g. gather after it timed out twice, walk_bearing off a cliff after falls). 2 = clearly changes approach
  where needed, 1 = mild repetition or justified retry, 0 = repeats a failed approach.
- action_fit: the right concrete action for this state (e.g. a visible trunk is targeted directly and leaves in the way
  are mined; surface when air is low; do not walk off drops; cheap look before a blind skill). 0 = wrong/harmful, 1 = ok, 2 = best.
- milestone: moves toward the next milestone (logs -> table -> wooden pickaxe -> cobblestone -> stone tools). 0/1/2.
- overall: 1-10, your overall judgement of the decision quality.
Then name the best letter. Comments <= 200 chars each, concrete.
"""


def grader_schema(letters: list[str]) -> dict[str, Any]:
    cand = {
        "type": "object", "additionalProperties": False, "required": ["letter", "memory", "no_repeat", "action_fit", "milestone", "overall", "comment"],
        "properties": {"letter": {"type": "string", "enum": letters}, "memory": {"type": "integer"}, "no_repeat": {"type": "integer"}, "action_fit": {"type": "integer"},
                       "milestone": {"type": "integer"}, "overall": {"type": "integer"}, "comment": {"type": "string"}},
    }
    return {"type": "object", "additionalProperties": False, "required": ["situation", "grades", "best"],
            "properties": {"situation": {"type": "string", "description": "<= 300 chars: what the sequence so far has shown and what the right move is"},
                           "grades": {"type": "array", "items": cand}, "best": {"type": "string", "enum": letters}}}


def _state_line(st: Step) -> str:
    vit = st.by.get("VITALS", "").split("[")[0].strip()
    inv = st.by.get("INVENTORY", "").splitlines()[0] if st.by.get("INVENTORY") else "?"
    tgt = re.search(r"targeted block: (.*)", st.by.get("F3", ""))
    return f"pos {st.pos} facing yaw/pitch {st.yaw_pitch}; {vit}; inventory: {inv}; F3 targets {tgt.group(1) if tgt else '?'}"


def grader_blocks(steps: list[Step], i: int) -> tuple[str, list[tuple[Path, int, str]]]:
    st = steps[i]
    hist = []
    for j in range(i):
        s = steps[j]
        hist.append(f"[step {j + 1}] {_state_line(s)}\n  trigger: {s.by.get('TRIGGER', '')[:200]}\n  actions that ran: {'; '.join(steps[j + 1].ran) or '?'}\n  what they changed: " + (" | ".join(steps[j + 1].effects) or "nothing recorded"))
    cur_blocks = []
    for name in ("HEADER", "F3", "VITALS", "INVENTORY", "SURROUNDINGS"):
        if name in st.by:
            cur_blocks.append(f"## {name}\n{st.by[name]}")
    cur = f"[step {i + 1} = NOW] trigger: {st.by.get('TRIGGER', '')[:300]}\nwhat the last actions changed: " + (" | ".join(st.effects) or "nothing") + "\n" + "\n".join(cur_blocks) + "\nSOUND: " + _sound(st.by.get("GAME_TEXT", ""))
    text = "SEGMENT GOAL: logs, crafting table, wooden pickaxe, cobblestone, then a stone pickaxe and a stone axe (fresh world, no structures).\n\nSEQUENCE SO FAR (oldest first):\n" + ("\n".join(hist) or "(this is the first step)") + "\n\nCURRENT STATE:\n" + cur
    imgs = [(steps[j].image, 320, f"thumbnail of step {j + 1}'s frame") for j in range(max(0, i - 4), i)]
    imgs.append((st.image, 1280, "the CURRENT frame (step %d): %s" % (i + 1, st.image_label)))
    return text, imgs


def _cand_text(ans: dict[str, Any] | None) -> str:
    if not isinstance(ans, dict):
        return "(no valid answer)"
    acts = [f"  - {a.get('do')} {a.get('args', '')}  ({a.get('why', '')})" for a in ans.get("actions", []) if isinstance(a, dict)]
    return f"observation: {str(ans.get('observation', ''))[:300]}\nplan: {str(ans.get('plan', ''))[:250]}\nactions:\n" + "\n".join(acts)


async def grade(steps: list[Step], arms: dict[str, list[dict[str, Any]]], *, settings: Any, ruleset: Any, sem: asyncio.Semaphore, model: str = "claude-opus-5-5", effort: str = "high", seed: int = 7, seq: str = "") -> list[dict[str, Any]]:
    from rsg.llm.base import ContextBlock, LlmRequest, no_tools

    from .config import RoleModel
    from .providers import _claude_code

    client = _claude_code(settings, ruleset, RoleModel(model=model, effort=effort, timeout_s=300.0))
    rng = random.Random(f"{seed}-{seq}")
    names = sorted(arms)

    async def one(i: int) -> dict[str, Any]:
        order = names[:]
        rng_i = random.Random(f"{seed}-{seq}-{i}")
        rng_i.shuffle(order)
        letters = [chr(ord("A") + k) for k in range(len(order))]
        text, imgs = grader_blocks(steps, i)
        cands = "\n\n".join(f"CANDIDATE {letters[k]}:\n{_cand_text(arms[a][i].get('answer'))}" for k, a in enumerate(order))
        blocks = (ContextBlock(name="SITUATION", text=text), ContextBlock(name="CANDIDATES", text=cands))
        images = tuple(llm_image(p, w, lab) for p, w, lab in imgs)
        req = LlmRequest(system=GRADER_SYSTEM, blocks=blocks, output_schema=grader_schema(letters), output_schema_name="grades", images=images, max_tool_rounds=0, max_tool_calls=0)
        out: dict[str, Any] = {"call": steps[i].call, "order": dict(zip(letters, order))}
        async with sem:
            for _try in range(2):
                try:
                    resp = await asyncio.wait_for(client.complete(req, no_tools), timeout=320)
                    g = json.loads(resp.text or "{}")
                    out["situation"] = g.get("situation")
                    out["best"] = out["order"].get(g.get("best"))
                    out["grades"] = {out["order"][x["letter"]]: {k: x[k] for k in ("memory", "no_repeat", "action_fit", "milestone", "overall", "comment")} for x in g.get("grades", []) if x.get("letter") in out["order"]}
                    break
                except Exception as exc:  # noqa: BLE001
                    out["error"] = repr(exc)[:300]
        return out

    _ = rng
    return list(await asyncio.gather(*(one(i) for i in range(len(steps)))))


# --- the run -------------------------------------------------------------------------------------------------------
def table(grades: dict[str, list[dict[str, Any]]], arms: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    keys = ("memory", "no_repeat", "action_fit", "milestone", "overall")
    for a in arms:
        rows = [g["grades"][a] for gs in grades.values() for g in gs if a in g.get("grades", {})]
        per_seq = {s: round(statistics.mean([g["grades"][a]["overall"] for g in gs if a in g.get("grades", {})]), 2) for s, gs in grades.items() if any(a in g.get("grades", {}) for g in gs)}
        out[a] = {"n": len(rows), **{k: round(statistics.mean([r[k] for r in rows]), 2) if rows else None for k in keys},
                  "best": sum(1 for gs in grades.values() for g in gs if g.get("best") == a), "overall_by_seq": per_seq}
    return out


async def main_async(a: argparse.Namespace) -> dict[str, Any]:
    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
    from rsg.live.profile import live_settings

    from .direct2_actions import DIRECT2_SYSTEM

    settings = live_settings(None)
    rs = Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, tier=TimingTier.PAUSE, run_id="direct2-seqreplay")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    arms = [x.strip() for x in a.arms.split(",") if x.strip()]
    seqs = [x.strip() for x in a.seqs.split(",") if x.strip()]
    reuse = Path(a.reuse) if a.reuse else None
    system = Path(a.system).read_text() if a.system else DIRECT2_SYSTEM
    sem = asyncio.Semaphore(a.parallel)
    answers: dict[str, dict[str, list[dict[str, Any]]]] = {}

    async def run_seq(s: str) -> None:
        att, f, l, _what = SEQUENCES[s]
        steps = load_sequence(att, f, l)
        res: dict[str, list[dict[str, Any]]] = {}
        jobs = {}
        for arm in arms:
            prev = reuse / f"answers_{s}_{arm}.json" if reuse else None
            if prev is not None and prev.exists():
                res[arm] = json.loads(prev.read_text())
                continue
            if arm == "v1s":
                jobs[arm] = run_v1(steps, model="claude-sonnet-5-5", effort="low", settings=settings, ruleset=rs, sem=sem)
            elif arm == "v1f":
                jobs[arm] = run_v1(steps, model="claude-fable-5-1", effort="medium", settings=settings, ruleset=rs, sem=sem)
            elif arm.startswith("v2"):
                flags = arm[2:]  # c: a chapter change at --rotate-at; l: effort low; t: a tuned prompt (whatever the code / --system holds now)
                rot: Any = None
                if "e" in flags:  # a chapter change every --rotate-every steps
                    rot = set(range(a.rotate_every, len(steps), a.rotate_every))
                elif "c" in flags:
                    rot = a.rotate_at
                jobs[arm] = run_v2(steps, settings=settings, ruleset=rs, model="claude-fable-5-1", effort="low" if "l" in flags else a.effort, system=system, rotate_at=rot, log=lambda m, s=s, arm=arm: print(f"[{s}][{arm}]{m}", flush=True))
        done = await asyncio.gather(*jobs.values())
        for arm, rows in zip(jobs, done):
            res[arm] = rows
            (out / f"answers_{s}_{arm}.json").write_text(json.dumps(rows, indent=1, default=str))
        answers[s] = res
        counts = ", ".join(f"{k} {sum(1 for r in v if r.get('ok'))}/{len(v)}" for k, v in res.items())
        print(f"[{s}] answers done: {counts}", flush=True)

    await asyncio.gather(*(run_seq(s) for s in seqs))
    grades: dict[str, list[dict[str, Any]]] = {}
    if not a.no_grade:
        async def gseq(s: str) -> None:
            att, f, l, _w = SEQUENCES[s]
            steps = load_sequence(att, f, l)
            ga = [x.strip() for x in a.grade_arms.split(",")] if a.grade_arms else list(answers[s])
            grades[s] = await grade(steps, {k: v for k, v in answers[s].items() if k in ga}, settings=settings, ruleset=rs, sem=sem, seq=s)
            (out / f"grades_{s}.json").write_text(json.dumps(grades[s], indent=1, default=str))
            print(f"[{s}] graded", flush=True)

        await asyncio.gather(*(gseq(s) for s in seqs))
    lat = {arm: [r["latency_s"] for s in seqs for r in answers[s].get(arm, []) if r.get("ok")] for arm in arms}
    report = {
        "tag": a.tag, "arms": arms, "seqs": {s: {"attempt": str(SEQUENCES[s][0].name), "calls": f"{SEQUENCES[s][1]:03d}-{SEQUENCES[s][2]:03d}", "what": SEQUENCES[s][3]} for s in seqs},
        "effort_v2": a.effort, "rotate_at": a.rotate_at, "system_file": a.system,
        "table": table(grades, [x for x in arms if not a.grade_arms or x in a.grade_arms.split(",")]) if grades else None,
        "latency_p50_s": {k: (statistics.median(v) if v else None) for k, v in lat.items()},
        "valid": {arm: f"{sum(1 for s in seqs for r in answers[s].get(arm, []) if r.get('ok'))}/{sum(len(answers[s].get(arm, [])) for s in seqs)}" for arm in arms},
        "uses_gather": {arm: sum(1 for s in seqs for r in answers[s].get(arm, []) if any(x.startswith("gather") for x in r.get("actions", []))) for arm in arms},
    }
    (out / f"report_{a.tag}.json").write_text(json.dumps(report, indent=1, default=str))
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m rsg.commander.direct2_seqreplay", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--arms", default="v1s,v1f,v2,v2c")
    ap.add_argument("--seqs", default="A,B,C,D")
    ap.add_argument("--tag", default="base")
    ap.add_argument("--effort", default="medium", choices=["low", "medium", "high"])
    ap.add_argument("--rotate-at", type=int, default=5, help="v2c: the chapter changes before this 0-based step (SUMMARY asked one step earlier)")
    ap.add_argument("--rotate-every", type=int, default=4, help="arms with 'e': a chapter change every N steps")
    ap.add_argument("--grade-arms", default=None, help="grade only these arms (default: all)")
    ap.add_argument("--system", default=None, help="a file holding an alternative v2 system prompt (tuning)")
    ap.add_argument("--reuse", default=None, help="a previous out dir: reuse its answers_<seq>_<arm>.json where present")
    ap.add_argument("--parallel", type=int, default=6)
    ap.add_argument("--no-grade", action="store_true")
    a = ap.parse_args(argv)
    rep = asyncio.run(main_async(a))
    print(json.dumps(rep, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
