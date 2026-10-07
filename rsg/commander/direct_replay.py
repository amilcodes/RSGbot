"""Offline replay of saved live decision points through the per-step policy (docs/DIRECT.md).

The same points, WorldView reconstruction, F3 frame check and packet as the Commander's replay
(:mod:`rsg.commander.replay`), at the per-step frame size, plus the DIRECT block of a first
decision; the answer is scored for schema validity, compile rate (primitives resolved against the
frame geometry, skill actions through the StepCompiler with feasibility), the actions chosen, and
latency / tokens / shadow $. Offline only: no game input.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from rsg.llm.base import ContextBlock


async def replay_direct(points: list[Any], *, roles: list[str] | None = None, cfg: Any = None, settings: Any = None, ruleset: Any = None, out: Path | None = None, clients: dict[str, Any] | None = None, segment: str = "S1_wood_to_stone", history: list[str] | None = None, notes: str = "") -> dict[str, Any]:
    """``history`` / ``notes``: a DIRECT block as if earlier decisions had happened (e.g. a failed skill, to
    see whether the policy falls back to primitives)."""
    import cv2

    from rsg.core.predicates import default_registry
    from rsg.runner.registry import build_skill_registry

    from .caller import ModelCaller
    from .compile import StepCompiler
    from .config import CommanderConfig
    from .direct import DirectPlanner, direct_block_text, step_config
    from .direct_actions import DIRECT_SYSTEM, direct_wire_schema, parse_direct
    from .direct_skill import install_direct_skills
    from .macros import install_commander_skills
    from .memory import CommanderMemory
    from .meter import CommanderMeter
    from .packet import PacketBuilder, PacketContext, phase_items_from_table
    from .prompts import phase_card_block
    from .providers import RoleClients
    from .replay import FrameF3, _segment_goal, attempt_context, view_of

    cfg = step_config(cfg or CommanderConfig(granularity="step"))
    meter = CommanderMeter(cfg)
    caller = ModelCaller(RoleClients(cfg, settings, ruleset, clients=clients), meter, out_dir=out)
    reg = build_skill_registry()
    install_commander_skills(reg)
    install_direct_skills(reg)
    kb = None
    try:
        from rsg.knowledge import KnowledgeBase

        kb = KnowledgeBase.load(settings) if settings is not None else None
    except Exception:  # noqa: BLE001
        kb = None
    phase_items = phase_items_from_table(getattr(kb, "phases", None))
    goal, igt_budget_s, seg_items = _segment_goal(segment)
    f3reader = FrameF3(settings) if settings is not None else None
    tree_arm = bool(getattr(cfg, "objective_tree", False))  # the TREE arm of the offline A/B (docs/OBJECTIVE_TREE.md 10)
    schema = direct_wire_schema(tree=tree_arm)
    system = DIRECT_SYSTEM
    if tree_arm:
        from .prompts import with_tree_ops

        system = with_tree_ops(DIRECT_SYSTEM)
    results: list[dict[str, Any]] = []
    for i, pt in enumerate(points):
        role = (roles or ["commander"])[i % len(roles or ["commander"])]
        actx = attempt_context(pt.evidence_dir, float(pt.row.get("t") or 0.0))
        view = view_of(pt.row, day_offset=actx["day_offset"])
        img = cv2.imread(str(pt.frame)) if pt.frame is not None else None
        f3r, f3_check = f3reader.read(pt.frame, pt.row) if f3reader is not None else (None, "unread")
        if f3_check.startswith("mismatch"):
            img = None
        mem = CommanderMemory(goal=goal)
        builder = PacketBuilder(
            PacketContext(
                segment=goal[:60], role="direct (per-step policy)", f3=(lambda f3r=f3r: f3r), frame=(lambda img=img: (img, 0.0)), offered=(lambda o=tuple(actx["offered"]): o),
                phase_items=phase_items, segment_items=seg_items, vfov_deg=float(getattr(getattr(settings, "client", None), "fov_normal", 70) or 70), igt_budget_s=igt_budget_s,
            ),
            image_width=cfg.direct.image_width,
            marks=cfg.marks,
        )
        hook = None
        f3v = f3r.value if f3r is not None and getattr(f3r, "known", False) else None
        if tree_arm:  # the TREE block in NEXT's slot and the trimmed card, as live (offline A/B arm)
            from .tree_hook import TreeHook

            hook = TreeHook(root_title=goal)
            builder.ctx.next_text = hook.next_text
            builder.ctx.next_name = "TREE"
        elif getattr(cfg, "progression_context", False):  # the NEXT block and the trimmed card, as live (offline A/B arm)
            from .progression import ProgressionHook

            hook = ProgressionHook()
            builder.ctx.next_text = hook.next_text
        trig = "start" if role == "escalation" else "next"
        pk = builder.build(view, mem, f"{trig}\n(replay of {pt.evidence}, point {pt.label})")
        k = next((j for j, b in enumerate(pk.blocks) if b.name == "TRIGGER"), len(pk.blocks))
        pk.blocks.insert(k, ContextBlock(name="DIRECT", text=direct_block_text(1 + len(history or []), role, "replay: start" if role == "escalation" else "replay: routine", len(history or []), notes, list(history or []), reflect=role == "escalation")))
        card = None
        try:
            card = kb.cards.card(view.phase) if kb is not None and view.phase in kb.cards else None
        except Exception:  # noqa: BLE001
            card = None
        card_text = phase_card_block(card)
        if hook is not None and card is not None:
            card_text = phase_card_block(hook.phase_card(card, view, f3v, mem))
        blocks = [ContextBlock(name="PHASE_CARD", text=card_text, cache_breakpoint=True), *pk.blocks]
        row: dict[str, Any] = {"point": i, "role": role, "evidence": pt.evidence, "label": pt.label, "frame": pt.frame.name if pt.frame else None, "image": [(im.width, im.height) for im in pk.images], "f3": f3_check}
        if out is not None:
            pdir = out / "packets"
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / f"{i:02d}.txt").write_text("\n\n".join(b.render() for b in blocks[1:]), encoding="utf-8")
            if pk.images:
                import base64

                (pdir / f"{i:02d}.jpg").write_bytes(base64.b64decode(pk.images[0].data_b64))
        t0 = time.perf_counter()
        res = await caller.call(role, system, blocks, schema, images=tuple(pk.images), schema_name="direct_actions", trigger=f"replay {pt.label}")
        row.update({"error": res.error, "detail": res.detail[:200], "latency_s": round(res.latency_s, 1), "tokens_in": res.usage.total_input if res.usage else None, "tokens_out": res.usage.output_tokens if res.usage else None, "shadow_usd": round(res.shadow_usd, 4)})
        if res.ok:
            ans = parse_direct(res.text or "", max_actions=cfg.direct.max_actions, notes_chars=cfg.direct.notes_chars, tree=tree_arm)
            if tree_arm and isinstance(hook, TreeHook):
                row["tree_ops"] = [r.line() for r in hook.apply_ops(ans.tree, role=role)]
            row.update({"schema_ok": ans.ok, "parse_errors": ans.errors[:5], "observation": ans.observation, "plan": ans.plan, "actions": [a.text() for a in ans.actions], "notes": ans.notes, "escalate": ans.escalate})
            if ans.ok:
                comp = StepCompiler(reg, mem, predicates=default_registry())
                errs: list[str] = []
                first = True
                for a in ans.actions:
                    if a.kind == "prim":
                        try:
                            DirectPlanner._prim_dict(a, pk.geometry)
                        except ValueError as exc:
                            errs.append(f"{a.do}: {exc}")
                        continue
                    assert a.step is not None
                    p, e = comp.compile_step(a.step, view, geom=pk.geometry)
                    errs += e
                    if p is not None:
                        errs += comp.feasibility(p, view, first=first)
                        first = False
                row.update({"compile_ok": not errs, "compile_errors": errs[:5]})
        row["wall_s"] = round(time.perf_counter() - t0, 1)
        results.append(row)
    lat = sorted(r["latency_s"] for r in results if r.get("latency_s") is not None and r.get("error") is None)
    summary = {
        "points": len(results),
        "schema_ok": sum(1 for r in results if r.get("schema_ok")),
        "compile_ok": sum(1 for r in results if r.get("compile_ok")),
        "latency_p50_s": lat[len(lat) // 2] if lat else None,
        "latency_range_s": (lat[0], lat[-1]) if lat else None,
        "meter": meter.summary(),
        "results": results,
    }
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        (out / "replay_direct.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    return summary


__all__ = ["replay_direct"]
