"""The practice-client backend of the hazard-detector collector (TRAINING / TRAINER only).

:mod:`rsg.training.hazard_collect` defines the collector and its game-facing interface
(:class:`~rsg.training.hazard_collect.CollectBackend`); this module implements that interface over
a connected :class:`~rsg.practice.training.PracticeTrainingLink`, like the other training adapters
in :mod:`rsg.practice.training`. It lives here, not in the training package, because the practice
client adapts to the training module and never the other way round
(``tests/practice/test_boundary.py::test_dependencies_point_one_way``; moved 2026-10-07).

``@untested``: never run against the live rsg-practice build; the live run is queued
(``docs/DECISIONS.md`` "[detector]").

CLI: ``python -m rsg.practice.hazard_collect run OUT [--seed N] [--plan JSON]`` (needs the game
free; it runs scenarios and world commands on the practice instance). ``plan`` and ``dataset``
stay offline in ``python -m rsg.training.hazard_collect``.
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Any, Sequence

from rsg.core.availability import untested
from rsg.core.observation import Frame
from rsg.core.ruleset import RunMode
from rsg.training.hazard_collect import DEFAULT_SLOTS, CollectPlan, CollectReport, HazardCollector
from rsg.training.practice_labels import PracticeLabelFrame

__all__ = ["LABEL_SETTINGS", "PracticeCollectBackend", "main", "run_practice_collection"]

LABEL_SETTINGS: dict[str, Any] = {"categories": ["entity", "lava", "fire"], "every_n_frames": 1, "max_entity_distance": 64.0, "occlusion_samples": 9}


@untested("never run against the live rsg-practice build; queued (docs/DECISIONS.md [detector])")
class PracticeCollectBackend:
    """:class:`~rsg.training.hazard_collect.CollectBackend` over a connected ``PracticeTrainingLink``
    and a frame source.

    The link's TrainingMode supplies COMMANDS (scenarios, world commands), TEACHER_LABELS
    (``labels.configure`` / ``labels.snapshot``) and SYNC_STEPPING (tick freeze / step)."""

    def __init__(self, link: Any, frames: Any) -> None:
        from rsg.core.ruleset import Channel

        self.link = link
        self.frames = frames
        self.ruleset_hash = link.mode.ruleset.ruleset_hash()
        link.client.grant(link.mode.token(Channel.COMMANDS), link.mode.token(Channel.TEACHER_LABELS))
        self.scen = link.scenarios()
        self.stepper = link.stepper()

    async def start_scenario(self, scenario: str, variant: int) -> None:
        await self.scen.start(scenario, variant=variant)

    async def command(self, line: str) -> None:
        await self.link.client.world_command(line, as_player=True)

    async def configure_labels(self) -> None:
        await self.link.client.call("labels.configure", dict(LABEL_SETTINGS))

    async def restore_labels(self) -> None:
        await self.link.client.call("labels.configure", {"reset": True})

    async def freeze(self) -> None:
        await self.stepper.freeze()

    async def unfreeze(self) -> None:
        await self.stepper.unfreeze()

    async def step(self, n: int) -> None:
        if n > 0:
            await self.stepper.step(n)

    async def label_snapshot(self) -> PracticeLabelFrame:
        msg = await self.link.client.call("labels.snapshot", {})
        return PracticeLabelFrame.from_push(msg if isinstance(msg, dict) else {})

    async def grab(self) -> Frame:
        return await self.frames.grab()


@untested("never run against the live rsg-practice build; queued (docs/DECISIONS.md [detector])")
async def run_practice_collection(plan: CollectPlan, out_root: Path) -> CollectReport:
    """Connect to the practice instance as TRAINING / TRAINER, collect, disconnect."""
    from rsg.core.ruleset import Channel, ProcessRole, Ruleset, TimingTier, install_ruleset
    from rsg.live.profile import live_settings
    from rsg.shell.capture import frame_source_from_settings
    from rsg.training.training_mode import TrainingMode

    from .training import PracticeTrainingLink

    ruleset = install_ruleset(Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, tier=TimingTier.PAUSE, run_id="hazard-collect"))
    mode = TrainingMode(ruleset)
    link = PracticeTrainingLink(mode)
    await link.connect()
    try:
        grabber = None
        if ruleset.allows(Channel.FRAME_MOD):
            from rsg.live.background import BackgroundInput

            grabber = BackgroundInput(ruleset, client=link.client).frame_grabber()  # the mod's frame socket when exported
        frames = frame_source_from_settings(live_settings(None), ruleset=ruleset, grabber=grabber)
        backend = PracticeCollectBackend(link, frames)
        return await HazardCollector(backend, out_root).run(plan)
    finally:
        await link.close()


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m rsg.practice.hazard_collect", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="collect on the practice instance (TRAINING; needs the game free)")
    r.add_argument("out")
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--plan", default=None, help="JSON CollectPlan (default: DEFAULT_SLOTS)")
    a = p.parse_args(argv)
    plan = CollectPlan.model_validate_json(a.plan) if a.plan else CollectPlan(slots=DEFAULT_SLOTS, seed=a.seed)
    rep = asyncio.run(run_practice_collection(plan, Path(a.out)))
    print(rep.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
