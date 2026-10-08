"""Incident fixtures: a live failure turned into a reproducible scenario (docs/STUDY_EARLY_GAME.md section 9, F1).

The rule (from the Mine AI MCP study): every live failure becomes a fixture *before* it is fixed, and the fixture is
judged from outside the agent. A fixture (``rsg/live/data/incidents/<id>.yaml``) holds

* ``incident``: the dated header (which attempt, when, what went wrong, who saw it);
* ``source``: where it came from (attempt evidence dir, the event that chose the moment, the code identity that built
  the fixture; the attempt's own head when it was recorded);
* ``site``: the practice scenario / anchor the attempt ran at;
* ``start``: position, facing, health, food, day time and the inventory slot by slot (durability where known);
* ``terrain``: blocks relative to ``origin`` (from an incident capture), the anchor golden, a synthetic stand-in, or
  none; ``fidelity`` says which parts are recorded and which are not, ``needs_live`` what a live capture must add;
* ``task``: the action to run (a registered skill + params + tick budget; the arm's flags come from the runner);
* ``hazard``: predicates of which at least one must become true for a trial to count (else ``unexercised``);
* ``goal``: oracle predicates (all) and the completion the agent must claim (receipt / outcome status);
* ``guards``: anti-false-pass predicates (all must hold, or the goal is not met);
* ``plan``: ``n`` trials and ``pass_min``, declared before any result is written.

Predicates are judged by :mod:`rsg.live.verdict` over an oracle trace (live ``oracle.jsonl`` or the simulator's
truth), never over anything the agent saw. The fixture and its verdicts are privileged evaluation data: never in a
WorldView, a packet, a skill context or a model prompt.

CLI (``python -m rsg.live.incident ...``; ``python -m rsg.live.fixture`` is the same tool)::

    events ATTEMPT_DIR                                     # the failure-class events (indexes for --event)
    from-attempt ATTEMPT_DIR [--event N | --at IGT_S | --wall S] [--id ID] [--what TEXT] [--out FILE]
    show FIXTURE                                           # validate + summary
    compile-sim FIXTURE [--seed N]                         # SimWorld report (substitutions, offset)
    compile-practice FIXTURE [--out DIR]                   # scenario + kit override JSON and the command list
    run-sim FIXTURE [--n N] [--flags JSON] [--arm NAME] [--out DIR]
    report FIXTURE_OR_DIR                                  # every run with its source identity and verdict counts
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal, Mapping

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA = "rsg/incident@1"
INCIDENTS_DIR = Path(__file__).resolve().parent / "data" / "incidents"
SLOT_NAMES = tuple(f"hotbar.{i}" for i in range(9)) + tuple(f"main.{i}" for i in range(27)) + ("offhand", "armor.head", "armor.chest", "armor.legs", "armor.feet")
COMPLETION_STATUSES = ("succeeded", "partial", "failed", "cancelled", "yielded", "unverified")
FIDELITY_PARTS = ("position", "facing", "vitals", "inventory", "durability", "day_time", "terrain", "task")
FIDELITY_VALUES = ("recorded", "estimated", "synthetic", "unknown")


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IncidentHeader(_M):
    date: str  # "2026-10-07"
    what: str  # what went wrong, in one or two sentences
    attempt: str | None = None  # "<segment>/<attempt id>" (relative to the attempts root)
    igt_s: float | None = None  # attempt IGT at the moment
    wall_s: float | None = None  # wall seconds since the attempt started at the moment
    seen_by: str = ""  # "user", "operator", "census" ...


class SourceInfo(_M):
    evidence_dir: str | None = None  # the attempt evidence dir (relative to the live root when under it)
    moment: str = ""  # how the start moment was chosen ("event 3: skill_finished overworld.gather failed core.timeout")
    event: dict[str, Any] | None = None  # the decisions.jsonl / events.jsonl row that chose it
    attempt_head: str | None = None  # the code head the attempt ran (None: not recorded by the director then)
    built_head: str | None = None  # the code head that built this fixture
    built_dirty: bool | None = None


class SiteInfo(_M):
    kind: Literal["scenario", "anchor", "synthetic"] = "scenario"
    scenario: str | None = None
    variant: int | None = None
    anchor_set: str | None = None
    anchor_id: str | None = None
    instance: int | None = None
    dimension: str = "minecraft:overworld"
    player_start: tuple[float, float, float] | None = None


class SlotStack(_M):
    slot: str
    item: str
    count: int = 1
    damage: int | None = None  # durability used (None: unknown)
    source: str = ""  # "oracle", "oracle+hud", "assigned", "synthetic"

    @field_validator("slot")
    @classmethod
    def _slot(cls, v: str) -> str:
        if v not in SLOT_NAMES:
            raise ValueError(f"unknown slot {v!r} (hotbar.0-8, main.0-26, offhand, armor.*)")
        return v

    @field_validator("item")
    @classmethod
    def _item(cls, v: str) -> str:
        if ":" not in v:
            raise ValueError(f"item ids are namespaced ('minecraft:oak_log'), got {v!r}")
        return v

    @field_validator("count")
    @classmethod
    def _count(cls, v: int) -> int:
        if not 1 <= v <= 64:
            raise ValueError(f"count must be 1..64, got {v}")
        return v


class StartState(_M):
    pos: tuple[float, float, float]
    yaw: float = 0.0
    pitch: float = 0.0
    health: float = 20.0
    food: int = 20
    saturation: float | None = None
    day_time: int | None = None
    selected: int | None = None
    inventory: list[SlotStack] = Field(default_factory=list)
    inventory_note: str = ""

    @model_validator(mode="after")
    def _slots_unique(self) -> "StartState":
        seen = [s.slot for s in self.inventory]
        dup = sorted({s for s in seen if seen.count(s) > 1})
        if dup:
            raise ValueError(f"inventory slots used twice: {dup}")
        return self

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for s in self.inventory:
            out[s.item] = out.get(s.item, 0) + s.count
        return out


class TerrainBase(_M):
    kind: Literal["flat", "none"] = "flat"
    floor: str = "minecraft:grass_block"
    under: str = "minecraft:dirt"
    half: int = 16
    clear: int = 24


class Terrain(_M):
    source: Literal["capture", "golden", "synthetic", "none"] = "none"
    origin: tuple[int, int, int] = (0, 0, 0)  # absolute block of the start feet: blocks are relative to it
    base: TerrainBase = Field(default_factory=TerrainBase)
    blocks: list[tuple[int, int, int, str]] = Field(default_factory=list)  # [dx, dy, dz, id]; later rows win
    fills: list[tuple[int, int, int, int, int, int, str]] = Field(default_factory=list)  # [dx0,dy0,dz0,dx1,dy1,dz1,id]; before blocks
    golden: dict[str, Any] | None = None  # {"instance", "set", "anchor"} when source == "golden"
    note: str = ""


class Task(_M):
    kind: Literal["skill"] = "skill"
    skill: str
    params: dict[str, Any] = Field(default_factory=dict)
    budget_ticks: int = 2400
    original: str = ""  # what the live run actually did, when the fixture's task stands in for it


class Predicate(BaseModel):
    """``{kind: ..., <args>}``; the kinds and their arguments are checked by :func:`rsg.live.verdict.check_predicate`."""

    model_config = ConfigDict(extra="allow")

    kind: str
    note: str = ""

    def args(self) -> dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if k not in ("kind", "note")}


class Completion(_M):
    status: list[str] = Field(default_factory=lambda: ["succeeded"])
    code: str | None = None  # the receipt code required, when one is

    @field_validator("status")
    @classmethod
    def _status(cls, v: list[str]) -> list[str]:
        bad = [s for s in v if s not in COMPLETION_STATUSES]
        if bad or not v:
            raise ValueError(f"completion status must be a non-empty subset of {COMPLETION_STATUSES}, got {v}")
        return v


class Goal(_M):
    oracle: list[Predicate] = Field(default_factory=list)
    completion: Completion = Field(default_factory=Completion)


class Plan(_M):
    n: int = 20
    pass_min: int = 16
    seeds: list[int] | None = None  # None: 0..n-1

    @model_validator(mode="after")
    def _sane(self) -> "Plan":
        if self.n < 1 or not 0 <= self.pass_min <= self.n:
            raise ValueError(f"plan needs n >= 1 and 0 <= pass_min <= n, got n={self.n} pass_min={self.pass_min}")
        if self.seeds is not None and len(self.seeds) != self.n:
            raise ValueError(f"plan seeds must list n={self.n} seeds, got {len(self.seeds)}")
        return self

    def seed_list(self) -> list[int]:
        return list(self.seeds) if self.seeds is not None else list(range(self.n))


class IncidentFixture(_M):
    schema_: str = Field(SCHEMA, alias="schema")
    id: str
    draft: bool = False  # True: written by from-attempt and not reviewed (run-sim refuses it without --allow-draft)
    incident: IncidentHeader
    source: SourceInfo = Field(default_factory=SourceInfo)
    site: SiteInfo = Field(default_factory=SiteInfo)
    start: StartState
    terrain: Terrain = Field(default_factory=Terrain)
    task: Task
    hazard: list[Predicate] = Field(default_factory=list)  # any of them true: the trial was exercised
    goal: Goal = Field(default_factory=Goal)
    guards: list[Predicate] = Field(default_factory=list)
    plan: Plan = Field(default_factory=Plan)
    fidelity: dict[str, str] = Field(default_factory=dict)  # part -> recorded / estimated / synthetic / unknown
    needs_live: list[str] = Field(default_factory=list)  # what a live capture / run must add before the fixture is faithful

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        import re

        if not re.fullmatch(r"[a-z0-9_]{3,48}", v):
            raise ValueError(f"fixture id must be [a-z0-9_]{{3,48}} (it becomes a practice kit / scenario token), got {v!r}")
        return v

    @field_validator("schema_")
    @classmethod
    def _schema(cls, v: str) -> str:
        if v != SCHEMA:
            raise ValueError(f"not an {SCHEMA} document: {v!r}")
        return v

    @model_validator(mode="after")
    def _predicates_and_fidelity(self) -> "IncidentFixture":
        from .verdict import check_predicate

        for where, preds in (("hazard", self.hazard), ("goal.oracle", self.goal.oracle), ("guards", self.guards)):
            for i, p in enumerate(preds):
                problem = check_predicate(p.kind, p.args())
                if problem:
                    raise ValueError(f"{where}[{i}] {p.kind}: {problem}")
        for part, val in self.fidelity.items():
            if part not in FIDELITY_PARTS or val not in FIDELITY_VALUES:
                raise ValueError(f"fidelity {part}={val!r}: parts {FIDELITY_PARTS}, values {FIDELITY_VALUES}")
        return self

    # -- identity --------------------------------------------------------------------------------------------------
    def doc(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=False)

    def sha(self) -> str:
        """The content hash of the fixture (canonical JSON): a run's plan names the exact fixture it ran."""
        return hashlib.sha256(json.dumps(self.doc(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]

    def header(self) -> str:
        inc = self.incident
        where = f" {inc.attempt}" if inc.attempt else ""
        at = f" at IGT {inc.igt_s:.1f}s" if inc.igt_s is not None else ""
        live = f"; needs live: {', '.join(self.needs_live)}" if self.needs_live else ""
        return f"{inc.date}{where}{at}: {inc.what}{live}"


# -- load / save ---------------------------------------------------------------------------------------------------------


def load_fixture(src: str | Path | Mapping[str, Any]) -> IncidentFixture:
    """A fixture from a YAML / JSON path, an id in the library, or a mapping."""
    if isinstance(src, Mapping):
        return IncidentFixture.model_validate(dict(src))
    p = Path(src)
    if not p.exists() and not p.suffix:
        p = INCIDENTS_DIR / f"{src}.yaml"
    text = p.read_text()
    doc = yaml.safe_load(text) if p.suffix in (".yaml", ".yml") else json.loads(text)
    return IncidentFixture.model_validate(doc)


def dump_fixture(fx: IncidentFixture) -> str:
    """YAML with the header first (stable key order: the model's field order)."""
    doc = fx.doc()
    head = f"# incident fixture {fx.id}: {fx.header()}\n# docs/INCIDENTS.md; judged by rsg.live.verdict (privileged evaluation data: never an agent input)\n"
    return head + yaml.safe_dump(doc, sort_keys=False, default_flow_style=None, width=120, allow_unicode=False)


def save_fixture(fx: IncidentFixture, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(dump_fixture(fx))
    return p


def library() -> list[IncidentFixture]:
    """Every fixture in ``rsg/live/data/incidents/`` (sorted by id)."""
    return sorted((load_fixture(p) for p in INCIDENTS_DIR.glob("*.yaml")), key=lambda f: f.id)


__all__ = [
    "COMPLETION_STATUSES",
    "INCIDENTS_DIR",
    "SCHEMA",
    "SLOT_NAMES",
    "Completion",
    "Goal",
    "IncidentFixture",
    "IncidentHeader",
    "Plan",
    "Predicate",
    "SiteInfo",
    "SlotStack",
    "SourceInfo",
    "StartState",
    "Task",
    "Terrain",
    "TerrainBase",
    "dump_fixture",
    "library",
    "load_fixture",
    "save_fixture",
]
