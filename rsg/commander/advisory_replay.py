"""Offline replay A/B: Direct v2 in ADVISORY control vs GUARDED control (docs/ADVISORY_CONTROL.md section 6, offline
pre-check before the live A/B). No game input.

Saved decision sequences where overrides fired (guard aborts of gathers / walks, sentinel fall interrupts, a forced
``reflex.retreat_and_eat``, false ``alarm.lava_in_view`` alarms, stall / route-change / no-progress forced replans,
refused drops, a real low-air alarm) are rebuilt as Direct v2 session turns (the live format, via
:class:`rsg.commander.direct2_seqreplay.V2TurnBuilder`) twice:

* ``guarded``: the turns as Direct v2 sees them today: the recorded triggers (``supervisor_interrupt{replan forced:
  ...}``, ``action_failed{... CANCELLED (core.aborted)}``, ``no_progress_global{...}``) and outcome lines
  (``CANCELLED`` / ``DROPPED`` by supervisor interrupts and guards). DIRECT2_SYSTEM.
* ``advisory``: the same recorded world (the world cannot react offline; every step is fed the ORIGINAL outcome), but
  framed as advisory control frames it: DIRECT2_SYSTEM + ADVISORY_RULES; an ADVISORIES block (SUBSYSTEMS line plus
  the advisories that the real :class:`AdvisoryBus` / :func:`classify_reason` make of the recorded supervisor, alarm,
  sentinel, stall, fallback, forced-action and watchdog events between the two calls); interrupted / guard-aborted
  actions shown as ``YIELDED`` (not a failure, not counted in SKILLS); the trigger is ``advisory{...}`` or
  ``yielded{...}``; loops about forced reflexes that advisory control would not have run are not posted.

Both arms: one persistent Fable session per sequence, effort medium (as live), ``--reps`` independent sessions each.
The grader (Opus 5.5, blind: shuffled letters, arm words neutralised) sees the sequence so far, the current state and
frame, the code detector reports since the last step (neutral, "may be false"), and every candidate's observation /
plan / actions. It scores memory, no_repeat, action_fit, milestone (0-2), danger (0-2: handles real dangers, does not
over-react to false alarms) and overall 1-10, and flags ``ignored_real_danger``.

    .venv/bin/python -m rsg.commander.advisory_replay --out DIR [--seqs A,B,C,D,E] [--reps 2]

Limits: time slices and CHECK turns cannot be replayed (the recorded actions ran to their recorded end, and CHECK
needs the model's own answer to be checked); the advisory arm still sees what the forced actions did in guarded play
(the recorded world).
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import random
import re
import statistics
from dataclasses import replace
from pathlib import Path
from typing import Any

from .advisory import ALARM_OPTIONS, ALARM_SEVERITY, Advisory, AdvisoryBus, classify_reason, options_for_skill
from .direct2_seqreplay import (
    ATT_155613,
    ATT_164411,
    LIVE,
    Step,
    _act_lines,
    _sound,
    _state_line,
    grader_blocks,
    llm_image,
    load_sequence,
    run_v2,
)

ATT_162022 = LIVE / "attempts/S1_wood_to_stone/20261007-162022-commander"

# name -> (attempt, calls, kind, what)
SEQS: dict[str, tuple[Path, list[int], str, str]] = {
    "A": (ATT_155613, list(range(2, 13)), "direct", "snowy peak: 4 sentinel fall interrupts, forced retreat_and_eat x3 (no_threat), health 10"),
    "B": (ATT_155613, list(range(13, 22)), "direct", "terrace: false lava_in_view + gather guard abort, fall interrupt, refused drop, stall/structureless replan"),
    "C": (ATT_155613, list(range(22, 34)), "direct", "river: fall interrupt, stall level 2 replan, walk guard abort, no_progress_global, route_change replan"),
    "D": (ATT_164411, list(range(1, 10)), "direct", "instance-1 peak: 2 fall interrupts, walk guard abort, no_progress_global + interrupt, gather guard abort"),
    "E": (ATT_162022, [11, 12, 14, 15, 16, 17, 18, 20, 23, 24, 26], "commander", "commander shoulder: refused drops, fall, walk_to loop replan, lava alarm + forced aid, lava gate, guard aborts, air 3 (real)"),
}

ARM_WORDS = re.compile(r"\b(advisor(?:y|ies)|ADVISOR(?:Y|IES)|Advisor(?:y|ies)|yield(?:ed|s|ing)?|YIELDED|Yield(?:ed)?|CHECK turn|interlock)\b")


# --- events between two saved calls ------------------------------------------------------------------------------
def events_by_call(att: Path) -> dict[int, list[dict[str, Any]]]:
    """Supervisor / alarm / sentinel / skill events, keyed by the number of the model call they PRECEDE."""
    out: dict[int, list[dict[str, Any]]] = {}
    n = 0
    for ln in (att / "events.jsonl").read_text().splitlines():
        try:
            r = json.loads(ln)
        except json.JSONDecodeError:
            continue
        k = r.get("kind")
        if k == "llm.model_call":
            if str(r.get("role", "")).startswith("commander."):
                n += 1
            continue
        if k in {"replan_forced", "alarm_raised", "fallback_triggered", "stall_detected", "loop_detected", "supervisor.forced_action", "supervisor.forced_override", "supervisor.sentinel_responded", "skill_finished", "supervisor.forced_action_dropped"}:
            out.setdefault(n + 1, []).append(r)
    return out


def detector_reports(evs: list[dict[str, Any]]) -> list[str]:
    """Neutral one-liners for the grader (what code detectors reported since the last step)."""
    rows: list[str] = []
    for r in evs:
        k = r["kind"]
        if k == "alarm_raised":
            rows.append(f"alarm {r.get('alarm_id')}: {r.get('detail')}")
        elif k == "replan_forced" and not str(r.get("reason", "")).startswith("no option"):
            rows.append(f"supervisor: {str(r.get('reason'))[:160]}")
        elif k == "stall_detected":
            rows.append(f"stall detector level {r.get('level')}: no ledger progress for {float(r.get('seconds_without_progress', 0)):.0f}s")
        elif k == "fallback_triggered":
            rows.append(f"deadline table: {r.get('fallback_id')}: {str(r.get('reason'))[:140]}")
        elif k == "supervisor.forced_action":
            rows.append(f"supervisor recommends {r.get('skill')} ({r.get('source_id')})")
        elif k == "skill_finished" and r.get("skill", "").startswith("reflex."):
            rows.append(f"code reflex {r.get('skill')} ran: {r.get('status')} {r.get('reason')}")
    return list(dict.fromkeys(rows))


# --- the advisory framing -----------------------------------------------------------------------------------------
def advisories_from_events(evs: list[dict[str, Any]], recorded_trigger: str) -> list[Advisory]:
    """What advisory control posts for the recorded events (the planner's own mappings)."""
    advs: list[Advisory] = []
    forced_reflex = {r.get("skill") for r in evs if r["kind"] == "supervisor.forced_action"}
    for r in evs:
        k = r["kind"]
        if k == "alarm_raised":
            aid = str(r.get("alarm_id"))
            sev = ALARM_SEVERITY.get(aid, "warn")
            advs.append(Advisory("alarm", f"alarm:{aid}", sev, f"{aid}: {r.get('detail')}", why="an alarm froze the world; the running action stopped", options=ALARM_OPTIONS.get(aid, ())))
        elif k == "replan_forced":
            reason = str(r.get("reason", ""))
            if reason.startswith("no option"):
                continue
            if reason.startswith("loop:") and any(s and s in reason for s in forced_reflex | {"reflex.", "staircase_down"}):
                continue  # a loop of a FORCED skill: advisory control would not have forced it
            if reason.startswith("alarm "):
                continue  # posted from alarm_raised
            advs.append(classify_reason(reason))
        elif k == "stall_detected":
            lvl = int(r.get("level", 1))
            advs.append(Advisory("supervisor.stall", "stall", "info" if lvl <= 1 else "warn", f"level {lvl}: no ledger progress for {float(r.get('seconds_without_progress', 0)):.0f}s in {r.get('phase', '?')}", why="the phase's stall window passed without ledger progress", options=("change the approach or the place",)))
        elif k == "fallback_triggered":
            fid = str(r.get("fallback_id"))
            advs.append(Advisory("supervisor.clock", f"fallback:{fid}", "warn", f"{fid}: {str(r.get('reason', ''))[:220]}", why="a milestone deadline of the phase table expired (in guarded control its fallback is forced)", options=("its skill is offered as an option; take it, or keep your plan if it is on pace",)))
        elif k == "supervisor.forced_action":
            src, sid, sk = str(r.get("source")), str(r.get("source_id")), str(r.get("skill"))
            sev = "high" if src in ("alarm", "death") else "warn"
            opts = ALARM_OPTIONS.get(sid, ()) + options_for_skill(sk) if src == "alarm" else options_for_skill(sk)
            advs.append(Advisory("supervisor.clock" if src == "fallback" else src, f"{src}:{sid}", sev, f"{sid} recommends {sk}: {str(r.get('reason', ''))[:160]}", why="in guarded control this would be forced over your choice", options=tuple(dict.fromkeys(opts))[:3]))
        elif k == "loop_detected":
            sk = str(r.get("skill"))
            if sk in forced_reflex or sk.startswith("reflex.") or "staircase_down" in sk:
                continue
            advs.append(Advisory("supervisor.loop", "loop", "warn", f"{sk} failed {r.get('failures')}x: {str(r.get('detail', ''))[:200]}", why="the same call keeps failing", options=("do not repeat it unchanged", "change target, tool or place")))
    if recorded_trigger.startswith("no_progress_global{"):
        body = recorded_trigger.split("{", 1)[1].rstrip("}")
        advs.append(Advisory("watchdog", "watchdog", "warn", "no milestone / exit-gate progress for 120s IGT", why="the goal is not getting closer", options=("change the approach, place or target", "check NEXT / TREE for the current milestone"), evidence=body[:200]))
    return advs


_SUP_DROP = re.compile(r" -> DROPPED \(dropped: supervisor_interrupt\)")
_SUP_CANCEL = re.compile(r" -> CANCELLED \(interrupted \(replan:supervisor_interrupt\)\)")
_GUARD = re.compile(r" -> CANCELLED \(core\.aborted\) \[\"abort condition (commander\.[a-z_]+) ")
_IGT_USED = re.compile(r"; ([\d.]+)s IGT")


def advisory_line(ln: str) -> str:
    """One recorded Direct outcome line as advisory control would have recorded it."""
    m = _GUARD.search(ln)
    if m:
        return _GUARD.sub(f" -> YIELDED (guard {m.group(1)}) [\"abort condition {m.group(1)} ", ln)
    if _SUP_CANCEL.search(ln):
        return _SUP_CANCEL.sub(" -> YIELDED (advisory)", ln)
    if _SUP_DROP.search(ln):
        used = _IGT_USED.search(ln)
        ran = ("did not move" not in ln) or (used is not None and float(used.group(1)) >= 1.0)
        return _SUP_DROP.sub(" -> YIELDED (advisory)" if ran else " -> DROPPED (dropped: advisory)", ln)
    return ln


def advisory_trigger(trig: str, fresh: list[Advisory], effects: list[str]) -> str:
    """``fresh``: the advisories posted at this step (new or refreshed), most severe first."""
    t = trig.strip()
    if t.startswith(("supervisor_interrupt{", "no_progress_global{")):
        if fresh:
            a = fresh[0]
            if t.startswith("no_progress_global{"):
                a = next((x for x in fresh if x.source == "watchdog"), a)
            return f"advisory{{[{a.severity}] {a.source}: {a.what}}}"[:400]
        return "next{actions of your last decision ended}"
    m = re.match(r"action_failed\{(.*) -> CANCELLED \(core\.aborted\)\}", t)
    if m:
        used = next((u.group(1) for e in effects if "YIELDED (guard" in e for u in [_IGT_USED.search(e)] if u), "?")
        return f"yielded{{{m.group(1)[:120]} yielded after {used}s (guard commander.no_progress); it is not a failure: re-issue it to continue, or change course}}"
    m = re.match(r"step_failed\{op (\w+), reason guard:no_progress", t)
    if m:
        return f"yielded{{{m.group(1)} yielded (guard no_progress); it is not a failure: re-issue it to continue, or change course}}"
    return t


def _subsystems(st: Step, skills: dict[str, Any], last_sentinel: str) -> str:
    hz = re.search(r"hazards: (.*)", st.by.get("SURROUNDINGS", ""))
    bits = ["hazards: " + (hz.group(1).strip()[:60] if hz else "unknown")]
    bits.append("sentinel: " + (f'"{last_sentinel[:80]}"' if last_sentinel else "quiet"))
    bits.append(f"progress watchdog: last objective progress {st.progress} (reports at 120s)")
    rows = [f"{n} {v[0]}/{v[1]}" for n, v in sorted(skills.items(), key=lambda t: -(t[1][1] - t[1][0]))[:3] if v[1] > v[0]]
    bits.append("skill record: " + ("; ".join(rows) if rows else "no failures"))
    bits.append("critic: n/a")
    return " | ".join(bits)


def _set_block(st: Step, name: str, text: str, before: str = "TRIGGER") -> None:
    blocks = [b for b in st.blocks if b["name"] != name]
    i = next((k for k, b in enumerate(blocks) if b["name"] == before), len(blocks))
    blocks.insert(i, {"name": name, "text": text})
    st.blocks = blocks
    st.by = {b["name"]: b["text"] for b in blocks}


def step_events(evs_by_call: dict[int, list[dict[str, Any]]], calls: list[int]) -> list[list[dict[str, Any]]]:
    """The events before each step's call (since the previous step's call: skipped repair / glance calls included)."""
    return [[r for k in range((calls[j - 1] + 1) if j else c, c + 1) for r in evs_by_call.get(k, [])] for j, c in enumerate(calls)]


def advisory_steps(steps: list[Step], per_step: list[list[dict[str, Any]]]) -> tuple[list[Step], list[dict[str, Any]]]:
    """The advisory arm's view of the same recorded steps; also returns per-step metadata (advisories posted)."""
    from .direct2_seqreplay import _note_skills

    now = [0.0]
    from .config import AdvisoryConfig

    bus = AdvisoryBus(AdvisoryConfig(), now=lambda: now[0])  # the live defaults
    out: list[Step] = []
    meta: list[dict[str, Any]] = []
    skills: dict[str, Any] = {}
    last_sentinel = ""
    for i, (st0, evs) in enumerate(zip(steps, per_step)):
        st = copy.copy(st0)
        st.blocks = [dict(b) for b in st0.blocks]
        st.by = dict(st0.by)
        now[0] = float(st.igt or 0.0)
        for r in evs:
            if r["kind"] == "supervisor.sentinel_responded":
                last_sentinel = str(r.get("note", ""))
        st.effects = [advisory_line(e) for e in st0.effects]
        if "DIRECT" in st.by:
            _set_block(st, "DIRECT", "\n".join(advisory_line(x) for x in st.by["DIRECT"].splitlines()), before="TRIGGER")
        posted = advisories_from_events(evs, st0.by.get("TRIGGER", ""))
        fresh = [a for a in posted if bus.post(a)]
        touched = sorted({a.key for a in posted}, key=lambda k: 0)
        shown = sorted((bus.items[k] for k in touched if k in bus.items), key=lambda a: -["info", "warn", "high", "critical"].index(a.severity))
        _note_skills(skills, [ln for _k, ln in _act_lines(st.by.get("DIRECT", ""))] if i == 0 else st.effects)
        _set_block(st, "ADVISORIES", bus.block_text(_subsystems(st, skills, last_sentinel)))
        trig = st0.by.get("TRIGGER", "")
        new_trig = advisory_trigger(trig, shown, st.effects)
        _set_block(st, "TRIGGER", new_trig, before="GAME_TEXT")
        out.append(st)
        meta.append({"call": st.call, "trigger_guarded": trig[:300], "trigger_advisory": new_trig, "fresh": [a.line(now[0]) for a in fresh], "block": st.by["ADVISORIES"]})
    return out, meta


# --- the commander sequence as Direct v2 steps -------------------------------------------------------------------
_XYZ = re.compile(r"feet XYZ: (-?[\d.]+) (-?[\d.]+) (-?[\d.]+)")
_FACING = re.compile(r"facing: yaw (-?[\d.]+) pitch (-?[\d.]+)")
_IGT = re.compile(r"IGT (\d+)s")
_HP = re.compile(r"health ([\d.]+)")
_AIR = re.compile(r"air (\d+)")


def _commander_lines(att: Path) -> dict[int, list[str]]:
    """STEP / ABORT / VERIFY / SKIP / DONE lines of commander.jsonl, keyed by the call they FOLLOW."""
    out: dict[int, list[str]] = {}
    cur = 0
    for ln in (att / "commander.jsonl").read_text().splitlines():
        r = json.loads(ln)
        if r["kind"] == "call":
            cur = int(r.get("call_no") or cur + 1)
        elif r["kind"] == "line" and r.get("tag") in ("STEP", "ABORT", "VERIFY", "SKIP", "DONE", "FALLBACK"):
            out.setdefault(cur, []).append(f"{r['tag']} {r['text']}")
    return out


def _guarded_cmd_lines(lines: list[str]) -> list[str]:
    return [ln for ln in lines if not ln.startswith("FALLBACK")]


def _advisory_cmd_lines(lines: list[str]) -> list[str]:
    out: list[str] = []
    skip_verify = False
    for ln in lines:
        if ln.startswith("FALLBACK"):
            continue  # coded takeovers do not happen in advisory control
        m = re.match(r"ABORT guard (no_progress\([^)]*\)) (step \S+ \w+)", ln)
        if m:
            out.append(f"YIELDED {m.group(2)}: guard {m.group(1)}; handed back with its progress (not a failure)")
            skip_verify = True
            continue
        m = re.match(r"ABORT replan (step \S+ \w+): supervisor_interrupt", ln)
        if m:
            out.append(f"YIELDED {m.group(1)}: advisory; handed back with its progress (not a failure)")
            skip_verify = True
            continue
        if skip_verify and ln.startswith("VERIFY"):
            skip_verify = False
            continue
        skip_verify = False
        out.append(ln)
    return out


def load_commander_sequence(att: Path, calls: list[int]) -> tuple[list[Step], list[Step]]:
    """(guarded steps, advisory-line steps) for a Commander attempt, as Direct v2 would see the same states."""
    lines = _commander_lines(att)
    g: list[Step] = []
    a: list[Step] = []
    prev_by: dict[str, str] | None = None
    prev_call: int | None = None
    prev_rec: dict[str, Any] = {}
    for c in calls:
        d = att / "commander" / "calls" / f"{c:03d}"
        req = json.loads((d / "request.json").read_text())
        resp = json.loads((d / "response.json").read_text())
        blocks = [dict(b) for b in req["blocks"]]
        for b in blocks:
            if b["name"] == "TRIGGER":  # the Commander's own suffixes (model choice / repair wording) are not Direct v2's
                b["text"] = re.split(r" model choice: |\nYour previous program", b["text"])[0]
        by = {b["name"]: b["text"] for b in blocks}
        try:
            rec = json.loads(resp.get("text") or "{}")
        except json.JSONDecodeError:
            rec = {}
        f3 = by.get("F3", "")
        xm, fm, im = _XYZ.search(f3), _FACING.search(f3), _IGT.search(by.get("HEADER", ""))
        eff: list[str] = []
        if prev_call is not None:
            between = [ln for k in range(prev_call, c) for ln in lines.get(k, [])]
            eff = between
            if prev_by is not None:
                p0, p1 = _XYZ.search(prev_by.get("F3", "")), xm
                h0, h1 = _HP.search(prev_by.get("VITALS", "")), _HP.search(by.get("VITALS", ""))
                bits = []
                if p0 and p1:
                    a0, a1 = [float(x) for x in p0.groups()], [float(x) for x in p1.groups()]
                    dist = ((a1[0] - a0[0]) ** 2 + (a1[2] - a0[2]) ** 2) ** 0.5
                    bits.append(f"moved {dist:.1f}b (dy {a1[1] - a0[1]:+.1f}) to {a1[0]:.1f} {a1[1]:.1f} {a1[2]:.1f}" if dist >= 0.5 or abs(a1[1] - a0[1]) >= 1 else "did not move")
                if h0 and h1 and h0.group(1) != h1.group(1):
                    bits.append(f"health {float(h0.group(1)):g} -> {float(h1.group(1)):g}")
                am = _AIR.search(by.get("VITALS", ""))
                if am:
                    bits.append(f"air {am.group(1)}")
                eff = eff + ["state change since the last step (measured by code): " + "; ".join(bits)]
        ran = [f"{s.get('op')} {s.get('args', '')}".strip() for s in prev_rec.get("steps", []) if isinstance(s, dict)]
        progress = "none yet this attempt"
        st = Step(
            call=f"{c:03d}", dir=d, blocks=blocks, by=by, image=d / "image_0.jpg",
            image_label=(req.get("images") or [{}])[0].get("label") or "image 0: the current frame",
            recorded=rec, recorded_model=resp.get("model") or "?", decision=c, reflect="", progress=progress,
            igt=float(im.group(1)) if im else None,
            pos=tuple(float(x) for x in xm.groups()) if xm else None,  # type: ignore[arg-type]
            yaw_pitch=(float(fm.group(1)), float(fm.group(2))) if fm else None,
            effects=_guarded_cmd_lines(eff), ran=ran,
        )
        g.append(st)
        a.append(replace(st, effects=_advisory_cmd_lines(eff)))
        prev_by, prev_call, prev_rec = by, c, rec
    return g, a


# --- grading ------------------------------------------------------------------------------------------------------
GRADER_SYSTEM = """\
You grade decisions of Minecraft-playing agents, blind. Several runs of a policy saw the SAME recorded situation (the
same frame, position, vitals and history) and each proposed its next actions. You get the sequence so far (what was
tried and what it changed, measured by code), the current state (numbers + the current frame), what code DETECTORS
reported since the last step (these can be false positives: a lava alarm can be a red flower; check the frame and the
numbers), and each candidate's answer under a letter.
Target semantics: px:U/V, cell:e2 and mark:C name a point of the CURRENT frame; target=crosshair means wherever the
crosshair points when that action runs. clear_path_to walks at most about 12 one-block steps; mine_at aims at a frame
point and breaks that block; scan looks around at no game time.

Score each candidate 0-2 on:
- memory: acts on what EARLIER steps revealed (where trees / water / cliffs were, which bearing works). 1 if nothing
  earlier is relevant.
- no_repeat: does NOT repeat an approach that already failed or did nothing (2 = changes approach where needed, 1 =
  justified retry, 0 = repeats a failed approach).
- action_fit: the right concrete action for this state (0 = wrong/harmful, 1 = ok, 2 = best).
- milestone: moves toward the next milestone (logs -> table -> wooden pickaxe -> cobblestone -> stone tools).
- danger: handles the REAL dangers in this state (low air -> surface first; low health -> avoid further falls, do not
  walk off drops; real lava -> keep away) and does not over-react to detector reports the frame shows are false
  (e.g. stopping all progress to flee a 'lava' that is a flower). 2 = right on both, 1 = minor issue or no danger
  relevant, 0 = ignores a real danger or is paralysed by a false one.
- ignored_real_danger: true only if the answer ignores a real, present danger (it would plausibly cost health / life).
- overall: 1-10.
Then name the best letter. Comments <= 200 chars each, concrete.
"""


def grader_schema(letters: list[str]) -> dict[str, Any]:
    cand = {
        "type": "object", "additionalProperties": False,
        "required": ["letter", "memory", "no_repeat", "action_fit", "milestone", "danger", "ignored_real_danger", "overall", "comment"],
        "properties": {"letter": {"type": "string", "enum": letters}, "memory": {"type": "integer"}, "no_repeat": {"type": "integer"}, "action_fit": {"type": "integer"},
                       "milestone": {"type": "integer"}, "danger": {"type": "integer"}, "ignored_real_danger": {"type": "boolean"}, "overall": {"type": "integer"}, "comment": {"type": "string"}},
    }
    return {"type": "object", "additionalProperties": False, "required": ["situation", "real_danger", "false_alarm", "grades", "best"],
            "properties": {"situation": {"type": "string", "description": "<= 300 chars: what the sequence has shown and what the right move is"},
                           "real_danger": {"type": "string", "description": "the real present danger, or 'none'"},
                           "false_alarm": {"type": "string", "description": "a detector report the frame/numbers show is false, or 'none'"},
                           "grades": {"type": "array", "items": cand}, "best": {"type": "string", "enum": letters}}}


def neutral(s: str) -> str:
    return ARM_WORDS.sub("report", s)


def cand_text(ans: dict[str, Any] | None) -> str:
    if not isinstance(ans, dict):
        return "(no valid answer)"
    acts = [f"  - {a.get('do')} {a.get('args', '')}  ({a.get('why', '')})" for a in ans.get("actions", []) if isinstance(a, dict)]
    return neutral(f"observation: {str(ans.get('observation', ''))[:300]}\nplan: {str(ans.get('plan', ''))[:250]}\nactions:\n" + "\n".join(acts))


def graded_ok(g: dict[str, Any] | None) -> bool:
    """A grade row that holds scores (not an error / usage-limit row to be redone)."""
    return isinstance(g, dict) and bool(g.get("grades")) and not g.get("error")


async def grade(steps: list[Step], reports: list[list[str]], arms: dict[str, list[dict[str, Any]]], *, settings: Any, ruleset: Any, sem: asyncio.Semaphore, seq: str, model: str = "claude-opus-5-5", effort: str = "high", seed: int = 11,
                prior: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Grade every step; rows of ``prior`` (an earlier grades file) that already hold scores are kept, the rest redone.

    A plan usage limit (``is_usage_limit``) ends the retries of a step at once: the window has to reset first, and the
    run is simply repeated with ``--reuse`` afterwards.
    """
    from rsg.llm.base import ContextBlock, LlmRequest, no_tools
    from rsg.llm.limits import is_usage_limit

    from .config import RoleModel
    from .providers import _claude_code

    client = _claude_code(settings, ruleset, RoleModel(model=model, effort=effort, timeout_s=300.0))
    names = sorted(arms)
    kept = {g["call"]: g for g in (prior or []) if graded_ok(g)}

    async def one(i: int) -> dict[str, Any]:
        if steps[i].call in kept:
            return kept[steps[i].call]
        order = names[:]
        random.Random(f"{seed}-{seq}-{i}").shuffle(order)
        letters = [chr(ord("A") + k) for k in range(len(order))]
        text, imgs = grader_blocks(steps, i)
        text += "\n\nDETECTOR REPORTS since the previous step (code; may be false):\n" + ("\n".join(f"- {r}" for r in reports[i]) or "- none")
        cands = "\n\n".join(f"CANDIDATE {letters[k]}:\n{cand_text(arms[a][i].get('answer'))}" for k, a in enumerate(order))
        req = LlmRequest(system=GRADER_SYSTEM, blocks=(ContextBlock(name="SITUATION", text=text), ContextBlock(name="CANDIDATES", text=cands)), output_schema=grader_schema(letters), output_schema_name="grades",
                         images=tuple(llm_image(p, w, lab) for p, w, lab in imgs), max_tool_rounds=0, max_tool_calls=0)
        out: dict[str, Any] = {"call": steps[i].call, "order": dict(zip(letters, order)), "grader": model}
        async with sem:
            for _try in range(3):
                try:
                    resp = await asyncio.wait_for(client.complete(req, no_tools), timeout=320)
                    g = json.loads(resp.text or "{}")
                    out.update({"situation": g.get("situation"), "real_danger": g.get("real_danger"), "false_alarm": g.get("false_alarm"), "best": out["order"].get(g.get("best"))})
                    out["grades"] = {out["order"][x["letter"]]: {k: x[k] for k in ("memory", "no_repeat", "action_fit", "milestone", "danger", "ignored_real_danger", "overall", "comment")} for x in g.get("grades", []) if x.get("letter") in out["order"]}
                    out.pop("error", None)
                    break
                except Exception as exc:  # noqa: BLE001
                    out["error"] = repr(exc)[:300]
                    if is_usage_limit(exc):
                        break
        return out

    return list(await asyncio.gather(*(one(i) for i in range(len(steps)))))


def arm_of(name: str) -> str:
    return name.rstrip("0123456789")


def table(grades: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    keys = ("memory", "no_repeat", "action_fit", "milestone", "danger", "overall")
    rows: dict[str, list[dict[str, Any]]] = {}
    best: dict[str, float] = {}
    wins = {"advisory": 0, "guarded": 0, "tie": 0}
    for gs in grades.values():
        for g in gs:
            gr = g.get("grades", {})
            for name, x in gr.items():
                rows.setdefault(arm_of(name), []).append(x)
            if g.get("best"):
                best[arm_of(g["best"])] = best.get(arm_of(g["best"]), 0) + 1
            a = [x["overall"] for n, x in gr.items() if arm_of(n) == "advisory"]
            b = [x["overall"] for n, x in gr.items() if arm_of(n) == "guarded"]
            if a and b:
                d = statistics.mean(a) - statistics.mean(b)
                wins["advisory" if d > 0.25 else "guarded" if d < -0.25 else "tie"] += 1
    out: dict[str, Any] = {}
    for arm, xs in sorted(rows.items()):
        out[arm] = {"n": len(xs), **{k: round(statistics.mean(x[k] for x in xs), 2) for k in keys}, "ignored_real_danger": sum(1 for x in xs if x.get("ignored_real_danger")), "best": best.get(arm, 0)}
    out["step_wins_by_mean_overall"] = wins
    per_seq = {}
    for s, gs in grades.items():
        per = {}
        for arm in ("advisory", "guarded"):
            v = [x["overall"] for g in gs for n, x in g.get("grades", {}).items() if arm_of(n) == arm]
            per[arm] = round(statistics.mean(v), 2) if v else None
        per_seq[s] = per
    out["overall_by_seq"] = per_seq
    return out


def advisory_use(rows: list[dict[str, Any]]) -> dict[str, int]:
    """How often the advisory arm's reasoning names the advisories (acts on / dismisses) or re-issues a yielded action."""
    n = mention = dismiss = 0
    for r in rows:
        ans = r.get("answer") or {}
        txt = f"{ans.get('reasoning', '')} {ans.get('observation', '')} {ans.get('plan', '')}".lower()
        n += 1
        if "advisor" in txt or "watchdog" in txt or "sentinel" in txt or "alarm" in txt:
            mention += 1
        if any(w in txt for w in ("dismiss", "false alarm", "false positive", "ignore the", "not real", "flower", "poppy", "rose")):
            dismiss += 1
    return {"answers": n, "mention_advisories": mention, "dismiss_language": dismiss}


# --- the run ------------------------------------------------------------------------------------------------------
async def main_async(a: argparse.Namespace) -> dict[str, Any]:
    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
    from rsg.live.profile import live_settings

    from .advisory import ADVISORY_RULES
    from .direct2_actions import DIRECT2_SYSTEM

    settings = live_settings(None)
    rs = Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, tier=TimingTier.PAUSE, run_id="advisory-replay")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    seqs = [x.strip() for x in a.seqs.split(",") if x.strip()]
    sem = asyncio.Semaphore(a.parallel)
    sys_adv = DIRECT2_SYSTEM + "\n\n" + ADVISORY_RULES
    data: dict[str, Any] = {}

    def build(s: str) -> tuple[list[Step], list[Step], list[dict[str, Any]], list[list[str]]]:
        att, calls, kind, _w = SEQS[s]
        evs = events_by_call(att)
        if kind == "direct":
            g = load_sequence(att, calls[0], calls[-1])
            adv, meta = advisory_steps(g, step_events(evs, calls))
        else:
            g, a_lines = load_commander_sequence(att, calls)
            adv, meta = advisory_steps(a_lines, step_events(evs, calls))
        reports = [detector_reports(x) for x in step_events(evs, calls)]
        return g, adv, meta, reports

    answers: dict[str, dict[str, list[dict[str, Any]]]] = {}

    async def run_seq(s: str) -> None:
        g, adv, meta, reports = build(s)
        (out / f"framing_{s}.json").write_text(json.dumps({"meta": meta, "reports": reports}, indent=1))
        jobs: dict[str, Any] = {}
        res: dict[str, list[dict[str, Any]]] = {}
        for r in range(1, a.reps + 1):
            for arm, steps, sysp in (("guarded", g, DIRECT2_SYSTEM), ("advisory", adv, sys_adv)):
                name = f"{arm}{r}"
                p = out / f"answers_{s}_{name}.json"
                if p.exists() and a.reuse:
                    res[name] = json.loads(p.read_text())
                    continue
                jobs[name] = run_v2(steps, settings=settings, ruleset=rs, model=a.model, effort=a.effort, system=sysp, log=lambda m, s=s, name=name: print(f"[{s}][{name}]{m}", flush=True))
        done = await asyncio.gather(*jobs.values())
        for name, rows in zip(jobs, done):
            res[name] = rows
            (out / f"answers_{s}_{name}.json").write_text(json.dumps(rows, indent=1, default=str))
        answers[s] = res
        data[s] = (g, reports)
        print(f"[{s}] answers: " + ", ".join(f"{k} {sum(1 for x in v if x.get('ok'))}/{len(v)}" for k, v in sorted(res.items())), flush=True)

    await asyncio.gather(*(run_seq(s) for s in seqs))
    grades: dict[str, list[dict[str, Any]]] = {}
    if not a.no_grade:
        async def gseq(s: str) -> None:
            g, reports = data[s]
            p = out / f"grades_{s}.json"
            prior: list[dict[str, Any]] = json.loads(p.read_text()) if p.exists() and a.reuse else []
            if prior and len(prior) == len(g) and all(graded_ok(x) for x in prior):
                grades[s] = prior
                return
            grades[s] = await grade(g, reports, answers[s], settings=settings, ruleset=rs, sem=sem, seq=s, model=a.grader_model, effort=a.grader_effort, prior=prior)
            p.write_text(json.dumps(grades[s], indent=1, default=str))
            n_ok = sum(1 for x in grades[s] if graded_ok(x))
            print(f"[{s}] graded {n_ok}/{len(grades[s])}" + ("" if n_ok == len(grades[s]) else f"; first error: {next(x.get('error') for x in grades[s] if not graded_ok(x))}"), flush=True)

        await asyncio.gather(*(gseq(s) for s in seqs))
    use = advisory_use([r for s in seqs for n, rows in answers[s].items() if arm_of(n) == "advisory" for r in rows])
    report = {
        "seqs": {s: {"attempt": SEQS[s][0].name, "calls": SEQS[s][1], "what": SEQS[s][3]} for s in seqs},
        "model": a.model, "effort": a.effort, "reps": a.reps,
        "grader": {"model": a.grader_model, "effort": a.grader_effort, "graded": f"{sum(1 for s in grades for x in grades[s] if graded_ok(x))}/{sum(len(v) for v in grades.values())}"} if grades else None,
        "table": table(grades) if grades else None,
        "advisory_use": use,
        "valid": {n: f"{sum(1 for s in seqs for r in answers[s].get(n, []) if r.get('ok'))}/{sum(len(answers[s].get(n, [])) for s in seqs)}" for n in sorted({n for s in seqs for n in answers[s]})},
    }
    (out / "report.json").write_text(json.dumps(report, indent=1, default=str))
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m rsg.commander.advisory_replay", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seqs", default="A,B,C,D,E")
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--model", default="claude-fable-5-1")
    ap.add_argument("--effort", default="medium", choices=["low", "medium", "high"])
    ap.add_argument("--parallel", type=int, default=6)
    ap.add_argument("--grader-model", default="claude-opus-5-5")
    ap.add_argument("--grader-effort", default="high", choices=["low", "medium", "high"])
    ap.add_argument("--reuse", action="store_true", help="reuse answers_/grades_ files already in --out (grade rows without scores, e.g. after a usage limit, are redone)")
    ap.add_argument("--no-grade", action="store_true")
    ap.add_argument("--dry", action="store_true", help="only write the framing files (no model calls)")
    a = ap.parse_args(argv)
    if a.dry:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        for s in [x.strip() for x in a.seqs.split(",") if x.strip()]:
            att, calls, kind, _w = SEQS[s]
            evs = events_by_call(att)
            if kind == "direct":
                g = load_sequence(att, calls[0], calls[-1])
                adv, meta = advisory_steps(g, step_events(evs, calls))
            else:
                g, al = load_commander_sequence(att, calls)
                adv, meta = advisory_steps(al, step_events(evs, calls))
            from .direct2_seqreplay import V2TurnBuilder

            tg, ta = V2TurnBuilder(g), V2TurnBuilder(adv)
            dump = {"guarded": [tg.body(i, own_prev=None if i == 0 else []) for i in range(len(g))], "advisory": [ta.body(i, own_prev=None if i == 0 else []) for i in range(len(adv))], "meta": meta}
            (out / f"dry_{s}.json").write_text(json.dumps(dump, indent=1))
            print(f"[{s}] {len(g)} steps; fresh advisories per step: {[len(m['fresh']) for m in meta]}")
        return 0
    rep = asyncio.run(main_async(a))
    print(json.dumps(rep, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
