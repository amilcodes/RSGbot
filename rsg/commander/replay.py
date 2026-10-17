"""Offline replay of saved live evidence through the Commander (docs/COMMANDER.md 14, items 1-3).

``rsg commander replay --evidence DIR [--limit 6] [--role commander|glance] [--model M]``:

* decision points come from an attempt directory (``agent_view.jsonl`` state rows, ``decisions.jsonl``
  skill outcomes, ``frames/``). [R1] failure-enriched: points just before a skill that ended
  ``failed`` / ``cancelled`` / ``partial`` come first; their TRIGGER names the failure and earlier
  failures in the attempt become AVOID lines;
* each point is rebuilt as a WorldView (position, facing, dimension, vitals, detections, hazards,
  verified inventory) with the logged reading statuses (a live ``low_confidence`` HUD stays
  ``low_confidence`` here), plus the frame the agent had at that moment. Rows carry the monotonic
  clock and frames only a file mtime; the offset between the two clocks is recovered from the
  mtime of ``agent_view.jsonl`` against its last row (checked against ``decisions.jsonl``), so a
  frame is the newest one captured at or before the row. When the offset cannot be recovered the
  match falls back to order and the point is flagged;
* the role answers through the configured provider; the report scores schema validity and the
  compile rate after feasibility (the same validator the live loop uses), the first op, latency,
  tokens and shadow $.

Offline only: no game input. Every call goes to the claude_code provider unless configured otherwise.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rsg.llm.base import ContextBlock

_VEC = re.compile(r"x=(-?[\d.]+), y=(-?[\d.]+), z=(-?[\d.]+)")
_FAC = re.compile(r"yaw=(-?[\d.]+), pitch=(-?[\d.]+)")


@dataclass
class Point:
    row: dict[str, Any]
    trigger: str
    frame: Path | None
    avoid: list[tuple[str, str]]
    label: str
    evidence: str = ""
    frame_age_s: float | None = None  # row time - frame capture time (None: matched by order)
    evidence_dir: Path | None = None


def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def clock_offset(evidence: Path, rows: list[dict[str, Any]] | None = None) -> float | None:
    """epoch - monotonic for this attempt (file mtime of the last write vs the last row's ``t``),
    or None when the two log files disagree by more than 2 s."""
    import os

    offs = []
    for name, key in (("agent_view.jsonl", "t"), ("decisions.jsonl", "t"), ("oracle.jsonl", "wall")):
        p = evidence / name
        rs = rows if (name == "agent_view.jsonl" and rows) else _jsonl(p)
        rs = [r for r in rs if isinstance(r.get(key), (int, float))]
        if not rs or not p.exists():
            continue
        offs.append(os.path.getmtime(p) - float(rs[-1][key]))
    if not offs or max(offs) - min(offs) > 2.0:
        return None
    return sorted(offs)[len(offs) // 2]


def frame_matcher(evidence: Path, rows: list[dict[str, Any]]) -> Any:
    """``t -> (frame, age_s | None)``: the newest frame captured at or before ``t`` (clock-aligned),
    else the order-matched one (age None)."""
    import os

    frames = sorted(p for p in (evidence / "frames").glob("*.png") if "outcome" not in p.name) if (evidence / "frames").exists() else []
    off = clock_offset(evidence, rows)
    t0, t1 = (rows[0]["t"], rows[-1]["t"]) if rows else (0.0, 1.0)
    stamped = [(os.path.getmtime(p) - off, p) for p in frames] if off is not None else []

    def at(t: float) -> tuple[Path | None, float | None]:
        if not frames:
            return None, None
        if stamped:
            best = None
            for ft, p in stamped:
                if ft <= t + 0.05:
                    best = (p, max(0.0, t - ft))
            return best if best is not None else (stamped[0][1], None)
        k = int(round((t - t0) / max(1e-6, t1 - t0) * (len(frames) - 1)))
        return frames[max(0, min(len(frames) - 1, k))], None

    return at


def load_points(evidence: Path, limit: int = 6) -> list[Point]:
    rows = [r for r in _jsonl(evidence / "agent_view.jsonl") if r.get("phase")]
    decisions = _jsonl(evidence / "decisions.jsonl")
    if not rows:
        return []
    match = frame_matcher(evidence, rows)

    def frame_at(t: float) -> Path | None:
        return match(t)[0]

    def row_before(t: float) -> dict[str, Any]:
        best = rows[0]
        for r in rows:
            if r["t"] <= t:
                best = r
            else:
                break
        return best

    pts: list[Point] = []
    avoid: list[tuple[str, str]] = []
    starts = {d.get("skill"): d for d in decisions if d.get("kind") == "skill_started"}
    for d in decisions:
        if d.get("kind") != "skill_finished" or d.get("status") not in ("failed", "cancelled", "partial", "unverified"):
            continue
        st = starts.get(d.get("skill"))
        t = st["t"] if st is not None and st["t"] <= d["t"] else d["t"]
        r = row_before(t)
        pts.append(Point(r, f"step_failed{{op use_skill, reason {d.get('reason')}, skill {d.get('skill')}}}", frame_at(r["t"]), list(avoid), f"before {d.get('skill')} {d.get('status')}", evidence.name, match(r["t"])[1], evidence))
        avoid.append((str(d.get("skill")), str(d.get("reason"))))
    if len(pts) < limit:
        extra = limit - len(pts)  # fixed before the loop appends (the old loop indexed past the end)
        for k in range(extra):
            r = rows[int((k + 0.5) / extra * (len(rows) - 1))]
            pts.append(Point(r, "program_done", frame_at(r["t"]), [], "random", evidence.name, match(r["t"])[1], evidence))
    # distinct (skill, reason) first, then the repeats
    seen: set[str] = set()
    first, later = [], []
    for p in pts:
        key = p.trigger
        (later if key in seen else first).append(p)
        seen.add(key)
    return (first + later)[:limit]


def _as_reading(cell: dict[str, Any] | None, value: Any) -> Any:
    """The logged status / confidence / detail around ``value`` (OK when the row has none)."""
    from rsg.core.observation import Reading, ReadingStatus
    from rsg.core.provenance import Provenance
    from rsg.core.stamp import Stamp

    cell = cell or {}
    try:
        st = ReadingStatus(str(cell.get("s") or "ok"))
    except ValueError:
        st = ReadingStatus.OK
    if value is None or st not in (ReadingStatus.OK, ReadingStatus.LOW_CONFIDENCE, ReadingStatus.STALE):
        return Reading.unknown(provenance=Provenance.SIM, stamp=Stamp(tick=0, wall=0.0), source="replay", detail=cell.get("d") or None)
    conf = float(cell.get("c") if isinstance(cell.get("c"), (int, float)) else 1.0)
    return Reading(value=value, status=st, confidence=max(0.0, min(1.0, conf)), provenance=Provenance.SIM, stamp=Stamp(tick=0, wall=0.0), source="replay", detail=cell.get("d") or None)


def point_at_frame(evidence: Path, frame_name: str) -> Point | None:
    """The decision point for one saved frame: the first state row at or after its capture
    (clock-aligned), the attempt's failures before it as AVOID lines, and the latest of them
    (within 30 s) as the TRIGGER (else ``program_done``)."""
    import os

    rows = [r for r in _jsonl(evidence / "agent_view.jsonl") if r.get("phase")]
    f = evidence / "frames" / frame_name
    off = clock_offset(evidence, rows)
    if not rows or off is None or not f.exists():
        return None
    ft = os.path.getmtime(f) - off
    after = [r for r in rows if r["t"] >= ft - 0.05]
    if not after:
        return None
    r = after[0]
    avoid: list[tuple[str, str]] = []
    trigger, label = "program_done", "frame"
    for d in _jsonl(evidence / "decisions.jsonl"):
        if d.get("kind") == "skill_finished" and d.get("status") in ("failed", "cancelled", "partial", "unverified") and d["t"] <= r["t"]:
            avoid.append((str(d.get("skill")), str(d.get("reason"))))
            if r["t"] - d["t"] <= 30.0:
                trigger = f"step_failed{{op use_skill, reason {d.get('reason')}, skill {d.get('skill')}}}"
                label = f"after {d.get('skill')} {d.get('status')}"
    if trigger != "program_done":
        avoid = avoid[:-1]  # the trigger itself is not also an AVOID line
    return Point(r, trigger, f, avoid, label, evidence.name, max(0.0, r["t"] - ft), evidence)


def attempt_context(evidence: Path | None, t: float) -> dict[str, Any]:
    """What the live packet had beyond the state row: the gated option set offered last before
    ``t`` (decisions.jsonl) and the day-time offset of the setup's ``/time set N``."""
    out: dict[str, Any] = {"offered": [], "day_offset": None}
    if evidence is None:
        return out
    for d in _jsonl(evidence / "decisions.jsonl"):
        if d.get("kind") == "option_set_offered" and d.get("t", 0.0) <= t:
            out["offered"] = list(d.get("offered") or [])
    try:
        spec = json.loads((evidence / "spec.json").read_text())
        for c in (spec.get("setup") or {}).get("post_commands") or []:
            m = re.match(r"/time set (\d+)", str(c))
            if m:
                out["day_offset"] = int(m.group(1))
    except (OSError, ValueError):
        pass
    return out


class FrameF3:
    """[replay fidelity] reads the F3 overlay from a saved full-resolution frame with the live
    reader, so the packet's F3 block (targeted block, biome, light) is what the live packet had;
    also checks the frame against the state row (a frame from before a scenario teleport is
    flagged ``mismatch``). Built lazily; any failure means ``unread``."""

    def __init__(self, settings: Any) -> None:
        self.src = None
        try:
            from rsg.perception.overlay import F3Source
            from rsg.perception.overlay.factory import overlay_context_from_settings

            self.src = F3Source(overlay_context_from_settings(settings)[0])
        except Exception:  # noqa: BLE001 - no jar / calibration: the replay goes on without F3
            self.src = None

    def read(self, frame_path: Path | None, row: dict[str, Any]) -> tuple[Any, str]:
        if self.src is None or frame_path is None:
            return None, "unread"
        try:
            import math

            import cv2

            from rsg.core.observation import Frame
            from rsg.core.stamp import Stamp

            px = cv2.imread(str(frame_path))
            rd = self.src.read_frame(Frame(1, px, 0.0), Stamp(tick=0, wall=0.0))
        except Exception:  # noqa: BLE001
            return None, "unread"
        if not rd.known or rd.value is None or rd.value.xyz is None:
            return None, "unread"
        m = _VEC.search(str((row.get("position") or {}).get("v", "")))
        if m:
            d = math.dist([float(m.group(i)) for i in (1, 2, 3)], [rd.value.xyz.x, rd.value.xyz.y, rd.value.xyz.z])
            if d > 3.0:
                return None, f"mismatch(frame is {d:.0f} blocks from the state row)"
        return rd, "ok"


def view_of(row: dict[str, Any], *, faithful: bool = True, day_offset: int | None = None) -> Any:
    """A WorldView from one ``agent_view.jsonl`` row (offline tool; test helpers build it).

    ``faithful`` keeps the logged reading statuses and the (empty) detection / hazard channels,
    so the packet says what the live packet said; ``False`` makes every reading OK."""
    from rsg.core.observation import HudState
    from rsg.core.units import Dimension, Facing, Vec3
    from rsg.gates.testing import inventory
    from rsg.supervisor.testing import sup_view

    wrap = _as_reading if faithful else (lambda cell, v: v)
    kw: dict[str, Any] = {"phase": row.get("phase")}
    m = _VEC.search(str((row.get("position") or {}).get("v", "")))
    if m:
        kw["position"] = wrap(row.get("position"), Vec3(float(m.group(1)), float(m.group(2)), float(m.group(3))))
    f = _FAC.search(str((row.get("facing") or {}).get("v", "")))
    if f:
        kw["facing"] = wrap(row.get("facing"), Facing(float(f.group(1)), float(f.group(2))))
    dim = (row.get("dimension") or {}).get("v")
    if dim:
        try:
            kw["dimension"] = wrap(row.get("dimension"), Dimension(dim))
        except ValueError:
            pass
    hud = (row.get("hud") or {}).get("v")
    if isinstance(hud, dict):
        kw["hud"] = wrap(row.get("hud"), HudState(health=hud.get("health"), hunger=hud.get("hunger"), air=hud.get("air"), underwater=hud.get("underwater")))
    if faithful:
        for name in ("detections", "hazards"):
            cell = row.get(name) or {}
            if isinstance(cell.get("v"), list) and not cell["v"]:
                kw[name] = _as_reading(cell, ())
    inv = row.get("inventory") or {}
    if inv.get("known"):
        kw["inventory_snapshot"] = inventory(inv.get("counts") or {})
    tick = int(row.get("igt_est") or 0)
    return sup_view(tick, seq=int(row.get("seq") or 1), day_time=None if day_offset is None else (day_offset + tick) % 24000, **kw)


_TARGET = re.compile(r"\b(?:target|from)=(\S+)")


def grounding(prog: Any, view: Any, packet_text: str, landmarks: tuple[str, ...] = ()) -> dict[str, Any]:
    """How a program points at the world (offline score; no ground truth needed).

    * refs: target kinds used (mark / cell / landmark / spot / xyz / bearing);
    * free_numbers: xyz / bearing / walk_bearing numbers that appear nowhere in the packet (the
      model made them up from pixels) — the RULES forbid that;
    * reread_first: the first step re-reads (expected when TRUST lists a suspect field);
    * uses_suspect: a step names a field TRUST lists as suspect without a reread first."""
    refs: dict[str, int] = {}
    free: list[str] = []
    nums_in_packet = set(re.findall(r"-?\d+(?:\.\d+)?", packet_text))
    pos = view.position.value_or_none() if view.position.known else None

    def in_packet(x: str) -> bool:
        try:
            v = float(x)
        except ValueError:
            return False
        if x in nums_in_packet or f"{v:.1f}" in nums_in_packet or str(int(v)) in nums_in_packet:
            return True
        # whole-block neighbours of the feet position count as grounded (stand here, one step over)
        if pos is not None:
            return any(abs(v - c) <= 2.0 for c in (pos.x, pos.y, pos.z))
        return False

    for st in prog.steps:
        a = st.short()
        for t in _TARGET.findall(a):
            kind = "mark" if t.startswith("mark:") else "cell" if t.startswith("cell:") else "spot" if t.startswith("spot:") else "xyz" if t.startswith("xyz:") else "bearing" if t.startswith("bearing:") else "landmark" if re.fullmatch(r"L\d+", t) else "other"
            refs[kind] = refs.get(kind, 0) + 1
            if kind == "xyz":
                free += [f"{st.op} {t}" for x in t[4:].split("/") if not in_packet(x)][:1]
        if st.op == "walk_bearing":
            refs["walk_bearing"] = refs.get("walk_bearing", 0) + 1
    suspects = re.findall(r"^(\S+): suspect", packet_text.split("## TRUST")[-1].split("## ")[0] if "## TRUST" in packet_text else "", re.M)
    first = prog.steps[0].op if prog.steps else None
    return {"refs": refs, "free_numbers": free, "reread_first": first == "reread", "trust_suspects": suspects}


def _segment_goal(segment: str) -> tuple[str, float | None, tuple[tuple[str, int], ...]]:
    """The goal line, IGT budget and exit-gate items the live director gives the Commander for
    ``segment`` (rsg/live/agent.py)."""
    try:
        from rsg.commander.packet import GOAL_CHARS
        from rsg.live.spec import get_segment

        spec = get_segment(segment)
        goal = spec.goal.rationale or spec.title
        items = tuple((p.items[0], p.count) for p in spec.exit_gate.predicates() if p.kind == "inventory_min" and len(p.items) == 1)
        return f"{goal} (exit gate: {spec.exit_gate.describe()})"[:GOAL_CHARS], spec.igt_budget_s, items
    except Exception:  # noqa: BLE001
        return "S1: stone pickaxe and stone axe", 600.0, (("minecraft:stone_pickaxe", 1), ("minecraft:stone_axe", 1))


async def replay(evidence: Path | None, *, limit: int = 6, role: str = "commander", cfg: Any = None, settings: Any = None, ruleset: Any = None, out: Path | None = None, clients: dict[str, Any] | None = None, points: list[Point] | None = None, faithful: bool = True, dry_run: bool = False, segment: str = "S1_wood_to_stone") -> dict[str, Any]:
    """Re-ask saved decision points. ``points`` (from :func:`load_points` over several attempts)
    replaces ``evidence``/``limit``; ``dry_run`` builds and saves the packets without calling."""
    import cv2

    from rsg.runner.registry import build_skill_registry

    from .caller import ModelCaller
    from .compile import StepCompiler, promised_items
    from .config import CommanderConfig
    from .critic import glance
    from .dsl import parse_program, program_wire_schema
    from .macros import install_commander_skills
    from .memory import CommanderMemory, fingerprint
    from .meter import CommanderMeter
    from .packet import PacketBuilder, PacketContext, encode_bgr, prepare_frame
    from .prompts import COMMANDER_SYSTEM, phase_card_block
    from .providers import RoleClients

    cfg = cfg or CommanderConfig()
    meter = CommanderMeter(cfg)
    rc = RoleClients(cfg, settings, ruleset, clients=clients)
    caller = ModelCaller(rc, meter, out_dir=out)
    reg = build_skill_registry()
    install_commander_skills(reg)
    from rsg.core.predicates import default_registry

    cards = None
    try:
        from rsg.knowledge import KnowledgeBase

        cards = KnowledgeBase.load(settings).cards if settings is not None else None
    except Exception:  # noqa: BLE001
        cards = None
    results = []
    f3reader = FrameF3(settings) if settings is not None else None
    from .packet import phase_items_from_table

    goal, igt_budget_s, seg_items = _segment_goal(segment)
    phases = None
    try:
        from rsg.knowledge import KnowledgeBase

        phases = KnowledgeBase.load(settings).phases if settings is not None else None
    except Exception:  # noqa: BLE001
        phases = None
    phase_items = phase_items_from_table(phases)
    pts = points if points is not None else load_points(evidence, limit) if evidence is not None else []
    for i, pt in enumerate(pts):
        actx = attempt_context(pt.evidence_dir, float(pt.row.get("t") or 0.0))
        view = view_of(pt.row, faithful=faithful, day_offset=actx["day_offset"])
        img = cv2.imread(str(pt.frame)) if pt.frame is not None else None
        mem = CommanderMemory(goal=goal)
        for skill, reason in pt.avoid:
            mem.note_failure((skill, reason.split(".", 1)[-1], "-"), reason, fingerprint(view), 0.0)
        f3r, f3_check = f3reader.read(pt.frame, pt.row) if f3reader is not None else (None, "unread")
        if f3_check.startswith("mismatch"):
            img = None  # never show the model a frame from another place than its numbers
        builder = PacketBuilder(
            PacketContext(
                segment=goal[:60],
                f3=(lambda f3r=f3r: f3r),
                frame=(lambda img=img: (img, 0.0)),
                offered=(lambda o=tuple(actx["offered"]): o),
                phase_items=phase_items,
                segment_items=seg_items,
                vfov_deg=float(getattr(getattr(settings, "client", None), "fov_normal", 70) or 70),
                igt_budget_s=igt_budget_s,
            ),
            image_width=cfg.image_width,
            marks=cfg.marks,
        )
        how = "frame matched by order" if pt.frame_age_s is None else f"frame captured {pt.frame_age_s:.1f}s before this state"
        pk = builder.build(view, mem, pt.trigger + f"\n(replay of {pt.evidence or (evidence.name if evidence else '?')}, point {pt.label}; {how})")
        t0 = time.perf_counter()
        row: dict[str, Any] = {"point": i, "evidence": pt.evidence, "label": pt.label, "frame": pt.frame.name if pt.frame else None, "frame_age_s": None if pt.frame_age_s is None else round(pt.frame_age_s, 1), "f3": f3_check, "trust": dict(pk.trust.suspects)}
        if out is not None:
            pdir = out / "packets"
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / f"{i:02d}.txt").write_text(pk.text(), encoding="utf-8")
            if pk.images:
                import base64

                (pdir / f"{i:02d}.jpg").write_bytes(base64.b64decode(pk.images[0].data_b64))
        if dry_run:
            row["packet_chars"] = len(pk.text())
            results.append(row)
            continue
        if role == "glance":
            px = prepare_frame(img, cfg.checkin.image_width) if img is not None else None
            v = await glance(caller, f"step: use_skill (replay)\nwhy you are asked: {pt.trigger}", encode_bgr(px) if px is not None else None, trigger="replay")
            row.update({"verdict": v.verdict if v else None, "hazard": v.hazard if v else None, "seen": v.seen if v else None, "reason": v.reason if v else None})
        else:
            card = None
            try:
                card = cards.card(view.phase) if cards is not None and view.phase in cards else None
            except Exception:  # noqa: BLE001
                card = None
            blocks = [ContextBlock(name="PHASE_CARD", text=phase_card_block(card), cache_breakpoint=True), *pk.blocks]
            res = await caller.call(role, COMMANDER_SYSTEM, blocks, program_wire_schema(cfg.wire_form), images=tuple(pk.images), trigger=pt.trigger)
            row.update({"error": res.error, "detail": res.detail[:200], "latency_s": round(res.latency_s, 1), "tokens_out": res.usage.output_tokens if res.usage else None, "tokens_in": res.usage.total_input if res.usage else None, "shadow_usd": round(res.shadow_usd, 4)})
            if res.ok:
                pr = parse_program(res.text or "", form=cfg.wire_form)
                row["schema_ok"] = pr.ok
                row["parse_errors"] = pr.errors[:5]
                if pr.ok and pr.program is not None:
                    comp = StepCompiler(reg, mem, predicates=default_registry())
                    errs: list[str] = []
                    plans = []
                    for j, st in enumerate(pr.program.steps):
                        p, e = comp.compile_step(st, view, geom=pk.geometry)
                        errs += e
                        if p is not None:
                            errs += comp.feasibility(p, view, promised=promised_items(plans), first=(j == 0))
                            plans.append(p)
                    row.update({"compile_ok": not errs, "compile_errors": errs[:5], "intent": pr.program.intent, "ops": [s.short() for s in pr.program.steps], "whys": [s.why for s in pr.program.steps], "confidence": pr.program.confidence, "grounding": grounding(pr.program, view, pk.text())})
        row["wall_s"] = round(time.perf_counter() - t0, 1)
        results.append(row)
    ok = [r for r in results if r.get("schema_ok")]
    summary = {
        "evidence": str(evidence) if evidence is not None else sorted({p.evidence for p in pts}),
        "role": role,
        "points": len(results),
        "schema_ok": len(ok),
        "compile_ok": sum(1 for r in results if r.get("compile_ok")),
        "meter": meter.summary(),
        "results": results,
    }
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        (out / "replay.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    return summary


__all__ = ["FrameF3", "Point", "attempt_context", "clock_offset", "point_at_frame", "frame_matcher", "grounding", "load_points", "replay", "view_of"]
