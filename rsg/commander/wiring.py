"""Wiring the Commander into the runner (``StackConfig.arbiter_factory``, core change request 4).

``commander_factory(cfg, ...)`` returns a callable that :func:`rsg.runner.stack.build_upper_stack`
calls with the run's parts after the executive is built. It registers the ``commander.*`` skills,
builds the planner (memory, compiler, monitors, packet builder, meter, role clients) and the
:class:`~rsg.commander.arbiter.CommanderArbiter`, and exposes ``before_cycle`` (the planner's
``process_due``) for ``RunnerExecutive.set_before_cycle``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Mapping

from rsg.llm.base import LlmClient

from .arbiter import CommanderArbiter
from .caller import ModelCaller
from .config import CommanderConfig
from .macros import install_commander_skills
from .meter import CommanderMeter
from .planner import CommanderPlanner, PlannerDeps
from .providers import RoleClients

log = logging.getLogger(__name__)


class CommanderHandle:
    """What the factory returns: the arbiter (the executive's), plus the planner and hook."""

    def __init__(self, arbiter: CommanderArbiter, planner: CommanderPlanner, caller: ModelCaller) -> None:
        self.arbiter = arbiter
        self.planner = planner
        self.caller = caller

    def set_out_dir(self, out_dir: Path | None) -> None:
        self.caller.out_dir = out_dir

    def summary(self) -> dict[str, Any]:
        return self.arbiter.summary()

    async def aclose(self) -> None:
        """End what the planner keeps running across cycles (Direct v2: the Claude session process)."""
        fn = getattr(self.planner, "aclose", None)
        if fn is not None:
            await fn()


def _operator_paused(body: Any) -> Callable[[], bool]:
    """Whether the operator pause holds the run (flag set, or the coordinator still resuming); never on bodies without one."""
    gate = getattr(getattr(body, "controller", None), "operator_gate", None)
    if gate is None:
        return lambda: False
    return lambda: bool(gate.flag_paused() or gate.latched is not None)


def commander_factory(cfg: CommanderConfig, *, clients: Mapping[str, LlmClient] | None = None, out_dir: Path | None = None, client_factory: Any = None, on_built: Callable[[CommanderHandle], None] | None = None) -> Callable[[dict[str, Any]], Any]:
    v2 = cfg.granularity == "direct2"
    step = cfg.granularity == "step" or v2
    if v2:
        # Direct v2 (rsg/commander/direct2.py, docs/DIRECT_V2.md): one persistent conversation per attempt over the same
        # packet / memory / meter / logging / arbiter; NEXT (or TREE), SOUND and the clean INVENTORY on
        from .direct2 import direct2_config

        run_cfg = direct2_config(cfg)
    elif step:
        # the hybrid per-step policy (rsg/commander/direct.py): the same packet / memory / providers / meter /
        # logging / arbiter, a per-step planner, per-attempt call caps and the direct.prims skill
        from .direct import step_config

        run_cfg = step_config(cfg)
    else:
        run_cfg = cfg

    def build(parts: dict[str, Any]) -> CommanderArbiter:
        cfg = run_cfg
        reg = parts["registry"]
        install_commander_skills(reg)
        if step:
            from .direct_skill import install_direct_skills

            install_direct_skills(reg)
        if v2:
            from .direct2_skill import install_direct2_skills

            install_direct2_skills(reg)  # direct.block (mine_at / clear_path_to) and direct.scan: v2 only (v1's OFFERED line unchanged)
        sup = parts["supervisor"]
        wm = parts["world_model"]
        ex = parts["executive"]
        extras = parts.get("context_extras") or {}
        extras.setdefault("commander.survey", {})
        meter = CommanderMeter(cfg)
        rc = RoleClients(cfg, parts.get("settings"), parts.get("ruleset"), clients=clients, factory=client_factory)
        caller = ModelCaller(rc, meter, publish=parts["bus"].publish if parts.get("bus") is not None else None, latch=parts.get("limit_latch"), out_dir=out_dir, log_calls=cfg.log_calls)
        fk = parts.get("frame_keeper")
        prof = extras.get("client_profile")
        vfov = float(getattr(prof, "fov_normal", 70) or 70)
        deps = PlannerDeps(
            registry=reg,
            supervisor=sup,
            world_model=wm,
            executive=ex,
            pause=parts["pause"],
            clock=parts["clock"],
            bus=parts.get("bus"),
            coded=parts.get("coded"),
            predicates=sup.predicates,
            gates=parts.get("gates"),
            knowledge=parts.get("knowledge"),
            latch=parts.get("limit_latch"),
            f3_source=lambda: getattr(wm, "_recent_f3", None),
            frame_source=(fk.latest if fk is not None else (lambda: (None, None))),
            spotter=lambda: extras.get("vision_spotter"),
            vfov_deg=vfov,
            operator_paused=_operator_paused(parts.get("body")),
        )
        if v2:
            from .direct2 import Direct2Planner
            from .direct2_skill import SCAN_EXTRAS_KEY

            planner: CommanderPlanner = Direct2Planner(cfg, deps, caller)
            for d in (extras, getattr(ex, "context_extras", None)):
                if isinstance(d, dict):
                    d[SCAN_EXTRAS_KEY] = planner.scan_buffer  # type: ignore[attr-defined]  # scan views -> the next turn
        elif step:
            from .direct import DirectPlanner

            planner = DirectPlanner(cfg, deps, caller)
        else:
            planner = CommanderPlanner(cfg, deps, caller)
        if getattr(planner, "spatial", None) is not None:
            from rsg.worldmodel.spatial import EXTRAS_KEY

            extras[EXTRAS_KEY] = planner.spatial.mem  # explore / search skills read frontier advice from it
            ex_extras = getattr(ex, "context_extras", None)
            if isinstance(ex_extras, dict):
                # RunnerExecutive copied context_extras when it was built (before this factory ran) and hands ITS
                # copy to every skill call: without this the skills never saw the memory (found 2026-10-07, DEBT.md)
                ex_extras[EXTRAS_KEY] = planner.spatial.mem
            if getattr(cfg, "search_policy", False):
                # the coded long-horizon search (flag commander.search_policy; needs the spatial memory)
                from .search_skill import install_search_skills

                install_search_skills(reg)
                planner.spatial.search_enabled = True  # the MAP block names the skill and the searches in progress
        elif getattr(cfg, "search_policy", False):
            log.warning("commander.search_policy needs commander.spatial_memory: search.target not registered")
        study = getattr(planner, "study", frozenset())
        if study:
            # the early-game study (docs/STUDY_EARLY_GAME.md): skills read the flags that are on and hand their receipts
            # to the planner's sink; installed in both extras dicts (the executive copied context_extras when built)
            from rsg.skills.progress import PROGRESS_EXTRAS_KEY
            from rsg.skills.receipt import RECEIPTS_EXTRAS_KEY, STUDY_FLAGS_EXTRAS_KEY

            for d in (extras, getattr(ex, "context_extras", None)):
                if isinstance(d, dict):
                    d[STUDY_FLAGS_EXTRAS_KEY] = study
                    d[RECEIPTS_EXTRAS_KEY] = planner.receipts
                    d[PROGRESS_EXTRAS_KEY] = cfg.progress.model_dump()  # R3 settings (skills never import rsg.commander)
                    if getattr(planner, "requests", None) is not None:
                        from rsg.skills.request import REQUESTS_EXTRAS_KEY, RESUME_EXTRAS_KEY

                        d[REQUESTS_EXTRAS_KEY] = planner.requests  # R2: open requests survive across skill calls
                        d[RESUME_EXTRAS_KEY] = cfg.resume.model_dump()
        from .config import motor_safety

        if motor_safety(cfg) == "none" and parts.get("options") is not None:
            parts["options"].enforce_gates = False  # no gate removes a skill: the model decides (the user 2026-10-10)
        if motor_safety(cfg) in ("minimal", "none"):
            # advisory-pure (control advisory, no interlocks): motor refusals become warnings except the hard stops
            # (MotorConfig.safety; rsg.motor.context.HARD_STOPS); installed in both extras dicts like the study flags
            from rsg.motor.context import MotorConfig

            for d in (extras, getattr(ex, "context_extras", None)):
                if isinstance(d, dict):
                    base = d.get("motor_config")
                    d["motor_config"] = (base if isinstance(base, MotorConfig) else MotorConfig()).model_copy(update={"safety": motor_safety(cfg)})
        if ex is not None and hasattr(planner, "running_progress"):
            # a supervisor loop cancel is withheld while the running call makes measured progress (stall_spare_progress_s)
            ex.progress_probe = planner.running_progress
        if getattr(planner, "advisor", None) is not None and ex is not None:
            # advisory control (commander.control: advisory; docs/ADVISORY_CONTROL.md): the executive offers and reports
            # forced actions instead of running them over the policy, and the sentinel's first aid asks the interlocks
            ex.advisory_control = True
            ex.interlock_allows = planner.interlock_allows_sentinel
            ex.alarms_advise_only = not bool(getattr(getattr(getattr(planner, "cfg", None), "advisory", None), "interlocks", True))
        coded = parts.get("coded")
        arb = CommanderArbiter(planner, coded=coded if hasattr(coded, "screen") else None, calls=getattr(coded, "calls", None), bus=parts.get("bus"), monitor=parts.get("latency"), facts=parts.get("facts"))
        if motor_safety(cfg) == "none":
            # no low-health abort on the model's calls (live 2026-10-13 06:07: in lava at 12 HP, the escape move was cut at
            # 10 HP by core.health_below and the next step was too late); a death still ends a call (core.dead)
            import copy

            arb.calls = copy.copy(arb.calls)
            arb.calls.policy = arb.calls.policy.model_copy(update={"abort_on_low_health": False})
        arb.before_cycle = planner.process_due  # type: ignore[attr-defined]
        handle = CommanderHandle(arb, planner, caller)
        arb.handle = handle  # type: ignore[attr-defined]
        if on_built is not None:
            on_built(handle)
        return arb

    return build


__all__ = ["CommanderHandle", "commander_factory"]
