"""R3: progress-based stopping for gathering loops (docs/STUDY_EARLY_GAME.md sections 5 and 10.3).

A :class:`ProgressPolicy` decides when a gathering loop stops, on progress and never on a clock while it is productive:

* ``COUNT_MET``        the request's gain reached its count (succeeded);
* ``FRUITLESS_ROUTES`` ``fruitless_max`` (5) routes in a row gained nothing and broke nothing (partial / failed). A
                       route is one attempt at one target (approach + break + pickup); a fruitless route blacklists
                       **the failing target**, never "the nearest";
* ``BREAK_BUDGET``     count + ``break_slack`` (4) breaks of the wanted block without the count arriving (drops lost);
                       soft breaks (leaves, dirt on the line of sight) never count against it;
* ``IGT_CAP``          the request's absolute game-time cap (``igt_cap_s``): an infrastructure limit, not the stop rule.

``NO_TARGET_IN_VIEW`` (no targets after the explore legs) is the loop's own exit (BUILD-C registers it with R4).

Counters live in a plain dict (``state``), so a resumed attempt (R2: ``request.state["progress"]``) keeps its fruitless
streak, its blacklist, its route / break totals (for the receipt) and the IGT cap's start. ``want`` and ``have`` are this
attempt's (a re-issue asks for ``count - gained``; the loop measures ``have`` from its own start count), so the break
budget is measured on the same side: the wanted breaks of THIS attempt (``breaks_wanted`` minus its value when the
attempt opened) against ``want + break_slack``. Skills never import ``rsg.commander``: the settings come from
``ctx.extras["commander.progress"]`` (installed by the Commander wiring from ``CommanderConfig.progress``).
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Mapping

from rsg.skills.receipt import ReceiptBuilder, register_receipt_codes

PROGRESS_EXTRAS_KEY = "commander.progress"
"""``ctx.extras`` -> mapping of :class:`ProgressSettings` fields (``CommanderConfig.progress``)."""

Cell = tuple[int, int, int]

register_receipt_codes(
    "progress",
    {
        "COUNT_MET": ("the requested count was gained", ""),
        "FRUITLESS_ROUTES": ("routes in a row gained nothing and broke nothing; their targets are blacklisted", "go elsewhere for it (another tree or hillside, mine_down for stone) and re-issue"),
        "BREAK_BUDGET": ("broke count + slack wanted blocks and the count did not arrive (drops lost or out of reach)", "pick up the drops lying near the broken blocks, then re-issue"),
        "IGT_CAP": ("the request's absolute game-time cap ran out (an infrastructure limit)", "re-issue if it was still gaining"),
    },
)


@dataclass(frozen=True)
class ProgressSettings:
    """The skill-side copy of ``CommanderConfig.progress`` (same field names and defaults)."""

    fruitless_max: int = 5
    break_slack: int = 4
    hang_net_s: float = 60.0
    igt_cap_s: float = 600.0

    @classmethod
    def from_extras(cls, extras: Mapping[str, Any] | None) -> "ProgressSettings":
        raw = (extras or {}).get(PROGRESS_EXTRAS_KEY)
        if not raw:
            return cls()
        if not isinstance(raw, Mapping):
            raw = {f.name: getattr(raw, f.name) for f in fields(cls) if hasattr(raw, f.name)}
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in names})


class ProgressPolicy:
    """``run.progress``: the stop rule of a gathering loop. ``have`` is what the request gained since its baseline."""

    def __init__(self, want: int, cfg: ProgressSettings | Any | None = None, state: dict[str, Any] | None = None, blacklist: set[Cell] | None = None, *, now_s: float | None = None) -> None:
        self.want = int(want)
        c = cfg if cfg is not None else ProgressSettings()
        self.cfg = ProgressSettings(**{f.name: getattr(c, f.name) for f in fields(ProgressSettings) if hasattr(c, f.name)})
        self.state: dict[str, Any] = state if state is not None else {}
        for k in ("routes", "fruitless", "fruitless_total", "breaks_wanted", "breaks_soft"):
            self.state.setdefault(k, 0)
        if now_s is not None:
            self.state.setdefault("start_s", float(now_s))
        self._breaks0 = int(self.state["breaks_wanted"])  # an earlier attempt's breaks: not against this attempt's budget
        self._black: set[Cell] = blacklist if blacklist is not None else set()

    # -- what the loop reports ----------------------------------------------------------------------------------
    def note_route(self, target: Cell, *, gained: int, broke: bool) -> bool:
        """One attempt at ``target`` ended. Fruitless (nothing wanted gained, target not broken): the streak grows and
        ``target`` is blacklisted. Returns whether it was fruitful."""
        self.state["routes"] += 1
        if gained > 0 or broke:
            self.state["fruitless"] = 0
            return True
        self.state["fruitless"] += 1
        self.state["fruitless_total"] += 1
        self.blacklist(target)
        return False

    def note_break(self, *, wanted: bool) -> None:
        """A block broken: ``wanted`` (the gathered block) counts against the break budget; soft breaks never do."""
        self.state["breaks_wanted" if wanted else "breaks_soft"] += 1

    def blacklist(self, target: Cell) -> None:
        self._black.add((int(target[0]), int(target[1]), int(target[2])))

    def blacklisted(self, target: Cell) -> bool:
        return (int(target[0]), int(target[1]), int(target[2])) in self._black

    @property
    def blacklist_cells(self) -> frozenset[Cell]:
        return frozenset(self._black)

    @property
    def breaks_this_attempt(self) -> int:
        """Wanted breaks since this attempt opened (the break budget's side; ``want`` / ``have`` are per attempt)."""
        return int(self.state["breaks_wanted"]) - self._breaks0

    # -- the decision -------------------------------------------------------------------------------------------
    def stop(self, have: int, now_s: float | None = None) -> str | None:
        """None (keep going) or the stop code: COUNT_MET, FRUITLESS_ROUTES, BREAK_BUDGET, IGT_CAP (in that order)."""
        if have >= self.want:
            return "COUNT_MET"
        if self.state["fruitless"] >= self.cfg.fruitless_max:
            return "FRUITLESS_ROUTES"
        if self.breaks_this_attempt >= self.want + self.cfg.break_slack:
            return "BREAK_BUDGET"
        start = self.state.get("start_s")
        if now_s is not None and start is not None and now_s - float(start) >= self.cfg.igt_cap_s:
            return "IGT_CAP"
        return None

    def owes(self, have: int, item: str = "") -> str:
        left = self.want - have
        return f"{left} more {item.split(':', 1)[-1]}".strip() if left > 0 else ""

    def report(self, b: ReceiptBuilder | None) -> None:
        """Write the counters to the receipt (routes, fruitless, breaks, blacklisted)."""
        if b is None:
            return
        s = self.state
        b.set("routes", s["routes"], "routes")
        if s["fruitless_total"]:
            b.set("routes.fruitless", s["fruitless_total"], "routes")
        b.set("broken.target", s["breaks_wanted"], "blocks")
        if s["breaks_soft"]:
            b.set("broken.soft", s["breaks_soft"], "blocks")
        if self._black:
            b.set("blacklisted", len(self._black))


__all__ = ["PROGRESS_EXTRAS_KEY", "ProgressPolicy", "ProgressSettings"]
