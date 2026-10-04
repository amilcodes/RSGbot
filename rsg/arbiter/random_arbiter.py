"""RandomArbiter: seeded uniform choice over the offered options (the ablation baseline).

The design report's arbiter ablation compares a decision model against the coded
scheduler and a random selector (MCJev ships a random ``--mock`` mode; neither MCJev nor
the Astra+Jev run published that comparison). To isolate the *discretionary* choice,
every arm shares the same call building (params, tick budget, abort conditions) and, by
default, the same respect for supervisor-forced options and the same coded safety
(``respect_safety``: the coded scheduler's safety rules choose on fire / creeper / low
health / hunger, and no fight is drawn below the retreat threshold); only the pick among
the rest is uniform. Cool-downs and the idle filter are not applied, so the baseline stays
uniform over every safe option.

Reproducibility: the sequence of choices is a pure function of the seed and the sequence
of offered option lists (one ``Random(seed)`` stream, one draw per decision).
"""

import hashlib
import random

from rsg.core.arbiter import ArbiterKind, ArbiterStatus
from rsg.core.availability import Availability, HealthReport
from rsg.core.directive import Directive
from rsg.core.events import EventBus
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.knowledge import FactBase
from rsg.core.latency import LatencyMonitor
from rsg.core.worldview import WorldView

from .base import BaseArbiter, CallBuilder, DecisionDraft, best_by_score, is_forced, option_index
from .coded import CodedScheduler, CodedSchedulerConfig

DEFAULT_FORCED_SCORE_FLOOR = 50.0


def seed_from_run_id(run_id: str) -> int:
    """A stable 63-bit seed derived from the run id (logged in the rationale of every decision)."""
    return int.from_bytes(hashlib.sha256(run_id.encode("utf-8")).digest()[:8], "big") >> 1


class RandomArbiter(BaseArbiter):
    """Seeded uniform choice over the offered options."""

    kind = ArbiterKind.RANDOM

    def __init__(
        self,
        seed: int,
        *,
        respect_forced: bool = True,
        respect_safety: bool = True,
        forced_score_floor: float = DEFAULT_FORCED_SCORE_FLOOR,
        calls: CallBuilder | None = None,
        bus: EventBus | None = None,
        monitor: LatencyMonitor | None = None,
        history: int = 8,
        facts: FactBase | None = None,
        safety_config: CodedSchedulerConfig | None = None,
    ) -> None:
        super().__init__(bus=bus, monitor=monitor, calls=calls, history=history)
        self.seed = int(seed)
        self.respect_forced = respect_forced
        self.respect_safety = respect_safety
        self.forced_score_floor = forced_score_floor
        self._rng = random.Random(self.seed)
        self.draws = 0
        self.guard: CodedScheduler | None = None
        if respect_safety:
            self.guard = CodedScheduler(safety_config or CodedSchedulerConfig(forced_score_floor=forced_score_floor), facts=facts, calls=self.calls)

    def availability(self) -> HealthReport:
        return HealthReport(component="arbiter.random", availability=Availability.AVAILABLE, detail=f"seed={self.seed}")

    async def _decide(self, view: WorldView, directive: Directive | None, options: OptionSet) -> DecisionDraft:
        if self.guard is not None:
            sc = self.guard.screen(view, directive, options, forced=self.respect_forced, hygiene=False)
            if sc.draft is not None:
                return sc.draft
            return self._draw([(o, sc.params[o.skill]) for o in sc.pool], view, directive)
        order = option_index(options)
        resolved: list[tuple[OfferedOption, dict]] = []
        seen: set[str] = set()
        for o in options.offered:
            if o.skill in seen:
                continue
            p = self.calls.resolve_params(o, directive, view)
            if p is not None:
                resolved.append((o, p))
                seen.add(o.skill)
        if not resolved:
            return DecisionDraft(status=ArbiterStatus.NO_OPTION, rationale="no option has resolvable params")
        if self.respect_forced:
            forced = [o for o, _ in resolved if is_forced(o, self.forced_score_floor)]
            if forced:
                o = best_by_score(forced, order)
                p = next(pp for oo, pp in resolved if oo.skill == o.skill)
                call = self.calls.build(o, view, directive, p)
                return DecisionDraft(status=ArbiterStatus.OK, call=call, tier="forced", rationale=f"forced option {o.skill}")
        return self._draw(resolved, view, directive)

    def _draw(self, resolved: list[tuple[OfferedOption, dict]], view: WorldView, directive: Directive | None) -> DecisionDraft:
        """One uniform draw over ``resolved`` (non-empty)."""
        i = self._rng.randrange(len(resolved))
        self.draws += 1
        o, p = resolved[i]
        call = self.calls.build(o, view, directive, p)
        return DecisionDraft(
            status=ArbiterStatus.OK,
            call=call,
            tier="uniform",
            probabilities={oo.skill: 1.0 / len(resolved) for oo, _ in resolved},
            rationale=f"seed={self.seed} draw={self.draws} index={i}/{len(resolved)}",
        )
