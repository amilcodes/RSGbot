"""rsg.live: the live segment harness (practice instance only; never in a ruleset run).

A *segment* is one slice of the run (chop a tree, cast a portal, barter, ...) played by the real
agent stack on the real 1.16.1 client:

    rsg segment list
    rsg segment run smoke.chop_tree [--arbiter coded|llm] [--variant N] [--igt-budget S] [--out DIR]
    rsg segment results [--out DIR]

* :mod:`.spec` - :class:`SegmentSpec` (scenario setup, start phase, declared kit, the segment
  goal as a strategist directive, the oracle-scored exit gate, budgets) and the catalogue.
* :mod:`.arena` - :class:`PracticeArena`: the ONLY holder of the rsg-practice oracle client.
  It sets the scenario up (``scenario.start``, ``/rsgp`` and vanilla commands) and scores the
  exit gate (``state.*``). Nothing it reads is ever handed to the agent stack.
* :mod:`.agent` - :func:`build_live_agent`: the real upper stack of ``rsg.runner``
  (WorldModel + supervisor in the segment's phase + gates + the configured arbiter + every
  registered skill + motor primitives) on the PixelBody, pause tier.
* :mod:`.audit` - :class:`PixelOnlyAudit`: every observation that reaches the WorldModel must
  carry pixel provenance; the only declared exception is the segment's start kit.
* :mod:`.director` - :class:`SegmentDirector`: one attempt end to end (setup, run, IGT budget,
  scoring, evidence, results.json).
* :mod:`.evidence` - the evidence directory, ``results.json`` and the operator log.

Process role: VALIDATION / VALIDATOR (``COMMANDS`` + ``MINEFLAYER_STATE_FULL`` for the arena,
``FRAME`` + ``INPUT_OS`` for the body). The ruleset's provenance rules are permissive in that
mode, so the pixel-only property of the agent is enforced by structure (the arena is never
passed to the stack) and checked by :class:`PixelOnlyAudit` on every capture.
"""

from __future__ import annotations

from rsg.core.errors import PrivilegedImportForbidden
from rsg.core.ruleset import active_ruleset


def refuse_in_ruleset_process() -> None:
    rs = active_ruleset()
    if rs is not None and rs.mode.is_ruleset:
        raise PrivilegedImportForbidden(f"rsg.live drives the practice oracle and may not run under {rs.mode.value}", name="rsg.live")


refuse_in_ruleset_process()

from .spec import CATALOGUE, ExitGate, GatePredicate, ScenarioSetup, SegmentGoal, SegmentSpec, get_segment, load_kit  # noqa: E402

__all__ = [
    "CATALOGUE",
    "ExitGate",
    "GatePredicate",
    "ScenarioSetup",
    "SegmentGoal",
    "SegmentSpec",
    "get_segment",
    "load_kit",
    "refuse_in_ruleset_process",
]
