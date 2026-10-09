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
* ``hazard``: predicates of which at least one must become true for a trial to count (else ``unexercised``); one that
  already holds at the start counts only with ``hazard_at_start: true``, and ``hazard_blocks`` the trial's world
  substituted make it ``unexercised`` (:func:`rsg.live.verdict.judge`);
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
import math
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
    hazard_at_start: bool = False  # the start state IS the hazard (arranged by the start): a predicate true at the start counts
    hazard_blocks: list[str] = Field(default_factory=list)  # blocks the hazard depends on: substituted in the trial's world -> unexercised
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
        if not self.draft and self.hazard and not self.hazard_at_start:
            from .verdict import evaluate

            st = {"pos": list(self.start.pos), "health": self.start.health, "inventory": self.start.counts(), "alive": True}
            t0 = {"origin": list(self.terrain.origin), "start": st, "samples": [st], "broken": [], "placed": []}
            held = [p.kind for p in self.hazard if evaluate(p.kind, p.args(), t0) is True]
            if held:
                raise ValueError(f"hazard {held} already holds at the start state, so every trial would count as exercised: make the hazard something the trial must do, or declare hazard_at_start: true when the start IS the hazard")
        if not self.draft and not self.goal.oracle:
            raise ValueError("goal.oracle needs at least one predicate: a fixture is judged from outside the agent, never on its claim alone (only a draft may leave it empty)")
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



# -- the code identity of a run or a fixture ------------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
TREE_GLOBS = ("rsg/**/*.py", "rsg/**/*.json", "rsg/**/*.yaml", "data/facts/**/*.yaml")


def source_identity(repo: Path | None = None) -> dict[str, Any]:
    """``{"head", "dirty": [paths], "dirty_sha": {path: sha}, "tree": sha}``: git HEAD, the uncommitted files with
    their content hashes, and one hash over the source tree (``rsg/`` and the fact data) as it is on disk now, so a
    result names the exact code that produced it even when the tree was dirty. Never raises (git missing: head None)."""
    import subprocess

    root = Path(repo or REPO_ROOT)
    out: dict[str, Any] = {"head": None, "dirty": [], "dirty_sha": {}, "tree": None}
    try:
        out["head"] = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10).stdout.strip() or None
        st = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no", "--", "rsg", "data"], capture_output=True, text=True, timeout=10).stdout
        dirty = sorted(line[3:].strip() for line in st.splitlines() if line.strip())
        out["dirty"] = dirty
        for d in dirty:
            f = root / d
            out["dirty_sha"][d] = hashlib.sha256(f.read_bytes()).hexdigest()[:16] if f.is_file() else None
    except Exception as exc:  # noqa: BLE001 - identity is best effort, never a reason to fail a run
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    h = hashlib.sha256()
    files = sorted({q for g in TREE_GLOBS for q in root.glob(g) if q.is_file() and "__pycache__" not in q.parts})
    for q in files:
        h.update(str(q.relative_to(root)).encode())
        h.update(b"\0")
        h.update(hashlib.sha256(q.read_bytes()).digest())
    out["tree"] = h.hexdigest()[:16]
    out["files"] = len(files)
    return out


# -- from a saved live attempt -------------------------------------------------------------------------------------------

FAILURE_SKILL_STATUSES = ("failed", "partial")
CANCEL_REASONS_COUNTED = ("core.aborted", "core.timeout")  # a guard / budget cut; preemption by an alarm is not the skill's failure
DAMAGEABLE = ("_pickaxe", "_axe", "_shovel", "_sword", "_hoe", "shears", "flint_and_steel", "fishing_rod", "bow", "shield")
EVENT_KINDS_FROM_EVENTS = ("death",)


def _jsonl(path: Path, *, contains: str | None = None) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows = []
    with path.open() as f:
        for line in f:
            if contains is not None and contains not in line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def _json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _detail(row: Mapping[str, Any]) -> str:
    k = row.get("kind")
    if k == "skill_finished":
        return f"{row.get('skill')} {row.get('status')} {row.get('reason')} ({row.get('ticks')} ticks)"
    if k == "alarm_raised":
        return f"{row.get('alarm_id')}: {row.get('detail')}"
    if k == "stall_detected":
        return f"{row.get('seconds_without_progress')} s without progress (level {row.get('level')})"
    if k == "loop_detected":
        return str(row.get("detail") or "")[:200]
    if k == "receipt":
        return f"{row.get('skill')} {row.get('status')} [{row.get('code')}] {row.get('reason', '')}"
    return json.dumps({kk: v for kk, v in row.items() if kk not in ("t", "kind")})[:200]


def _started_epoch(summary: Mapping[str, Any]) -> float | None:
    import time as _t

    s = summary.get("started")
    if not isinstance(s, str):
        return None
    try:
        return _t.mktime(_t.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None


def parse_receipt_row(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """A ``{"kind": "receipt", "v": 1, ...}`` row of ``commander.jsonl`` (R1, docs/STUDY_EARLY_GAME.md 10.4) as the
    completion F1 judges: ``{"status", "code", "skill", "call_id", "measures": {name: value}, "unconfirmed"}``.
    F1 reads receipts only as JSON: it never imports ``rsg.skills``."""
    if row.get("kind") != "receipt" or int(row.get("v") or 0) != 1:
        return None
    ms = {}
    for m in row.get("measures") or ():
        if isinstance(m, Mapping) and "name" in m:
            ms[str(m["name"])] = m.get("value")
    return {"status": row.get("status"), "code": row.get("code"), "skill": row.get("skill"), "call_id": row.get("call_id"), "measures": ms, "unconfirmed": list(row.get("unconfirmed") or ())}


def failure_events(attempt_dir: str | Path) -> list[dict[str, Any]]:
    """The failure-class moments of an attempt, oldest first: failed / partial skills, skills cut by a guard or a
    budget, alarms, stalls, loops, deaths, and failed receipts (R1). Each: ``{"index", "t", "wall_s", "kind",
    "detail", "row", "start_t"}`` with ``t`` on the evidence clock (oracle ``wall``) and ``start_t`` the start of the
    failing skill when there is one."""
    d = Path(attempt_dir)
    oracle = _jsonl(d / "oracle.jsonl")
    t0 = float(oracle[0]["wall"]) if oracle else None
    decisions = _jsonl(d / "decisions.jsonl")
    if t0 is None and decisions:
        t0 = float(decisions[0]["t"])
    out: list[dict[str, Any]] = []
    started: dict[str, dict[str, Any]] = {}
    for r in decisions:
        k = r.get("kind")
        if k == "skill_started":
            started[str(r.get("skill"))] = r
            continue
        keep = False
        if k == "skill_finished":
            st, why = r.get("status"), r.get("reason")
            keep = st in FAILURE_SKILL_STATUSES or (st == "cancelled" and why in CANCEL_REASONS_COUNTED)
        elif k in ("alarm_raised", "stall_detected", "loop_detected"):
            keep = True
        if keep:
            s = started.get(str(r.get("skill"))) if k == "skill_finished" else None
            out.append({"t": float(r["t"]), "kind": k, "detail": _detail(r), "row": r, "start_t": float(s["t"]) if s else None, "start_row": s})
    for r in _jsonl(d / "events.jsonl", contains='"death"'):
        if r.get("kind") in EVENT_KINDS_FROM_EVENTS and (r.get("stamp") or {}).get("wall") is not None:
            out.append({"t": float(r["stamp"]["wall"]), "kind": r["kind"], "detail": _detail(r), "row": r, "start_t": None, "start_row": None})
    epoch0 = _started_epoch(_json(d / "summary.json"))
    for r in _jsonl(d / "commander.jsonl", contains='"receipt"'):
        rec = parse_receipt_row(r)
        if rec is None or rec["status"] not in ("failed", "partial", "cancelled") or epoch0 is None or t0 is None:
            continue
        out.append({"t": t0 + (float(r.get("t", epoch0)) - epoch0), "kind": "receipt", "detail": _detail(r), "row": r, "start_t": None, "start_row": None})
    out.sort(key=lambda e: e["t"])
    for i, e in enumerate(out):
        e["index"] = i
        e["wall_s"] = round(e["t"] - t0, 1) if t0 is not None else None
    return out


def _sample_at(oracle: list[dict[str, Any]], t: float) -> dict[str, Any] | None:
    best = None
    for r in oracle:
        if r.get("error") is not None or r.get("pos") is None:
            continue
        if float(r["wall"]) <= t + 1e-6:
            best = r
        elif best is None:
            return r
        else:
            break
    return best


def _hud_at(views: list[dict[str, Any]], t: float) -> list[str | None] | None:
    best = None
    for r in views:
        if float(r.get("t", 0.0)) > t + 1e-6:
            break
        hud = (r.get("hud") or {}).get("v")
        if isinstance(hud, Mapping) and hud.get("hotbar"):
            best = hud["hotbar"]
    if best is None:
        return None
    out: list[str | None] = []
    for cell in best:
        if isinstance(cell, str) and cell.startswith("stack:"):
            out.append(cell.split(":", 1)[1])
        else:
            out.append(None)
    return out


def slots_from_counts(counts: Mapping[str, int], hotbar: list[str | None] | None, *, max_stack: int = 64) -> tuple[list[SlotStack], str]:
    """Oracle counts (truth, no slots) laid out slot by slot: an item the agent's HUD saw in exactly one hotbar slot
    goes there (``oracle+hud``); the rest fill the free hotbar slots then the main inventory in id order
    (``assigned``). Stacks of ``max_stack`` (tools: 1 per slot)."""
    used: dict[str, SlotStack] = {}
    order: list[SlotStack] = []
    left = {k: int(v) for k, v in sorted(counts.items()) if int(v) > 0}
    free = [f"hotbar.{i}" for i in range(9)] + [f"main.{i}" for i in range(27)]
    if hotbar:
        for i, item in enumerate(hotbar[:9]):
            if item and left.get(item) and sum(1 for h in hotbar if h == item) == 1:
                cap = 1 if any(item.endswith(x) or item.split(":")[-1] == x for x in DAMAGEABLE) else max_stack
                n = min(left[item], cap)
                s = SlotStack(slot=f"hotbar.{i}", item=item, count=n, source="oracle+hud")
                order.append(s)
                used[s.slot] = s
                left[item] -= n
                free.remove(s.slot)
    for item, n in left.items():
        cap = 1 if any(item.endswith(x) or item.split(":")[-1] == x for x in DAMAGEABLE) else max_stack
        while n > 0 and free:
            k = min(n, cap)
            s = SlotStack(slot=free.pop(0), item=item, count=k, source="assigned")
            order.append(s)
            n -= k
    note = "counts from the oracle (truth); slots: " + ("the agent's HUD hotbar where it saw an item in one slot, the rest assigned in id order" if hotbar else "assigned in id order (no HUD read)")
    if any(any(s.item.endswith(x) or s.item.split(":")[-1] == x for x in DAMAGEABLE) for s in order):
        note += "; durability unknown (the oracle inventory has counts only)"
    return order, note


def _block_str(b: Mapping[str, Any]) -> str:
    """``minecraft:oak_log`` or ``minecraft:oak_log[axis=y]`` from a ``state.blocks`` row."""
    st = b.get("state") or {}
    return str(b["id"]) + ("[" + ",".join(f"{k}={v}" for k, v in sorted(st.items())) + "]" if st else "")


def _rel(path: Path, root: Path | None) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve())) if root is not None else str(path)
    except ValueError:
        return str(path)


def _task_from(event: Mapping[str, Any], decisions: list[dict[str, Any]]) -> Task:
    s = event.get("start_row")
    if s is None:  # the skill running at the moment
        run: dict[str, Any] | None = None
        for r in decisions:
            if float(r["t"]) > float(event["t"]):
                break
            if r.get("kind") == "skill_started":
                run = r
            elif r.get("kind") == "skill_finished" and run is not None and r.get("skill") == run.get("skill"):
                run = None
        s = run
    if s is None:
        return Task(skill="overworld.walk_to", params={}, budget_ticks=600, original="no skill was running: set the task by hand")
    return Task(skill=str(s.get("skill")), params=dict(s.get("params") or {}), budget_ticks=int(s.get("budget") or 2400), original=f"{s.get('skill')} {json.dumps(s.get('params') or {}, sort_keys=True)} by {s.get('by')}")


def _default_goal(task: Task) -> tuple[list[Predicate], Completion, list[Predicate]]:
    if task.skill in ("overworld.gather",):
        item = str(task.params.get("item") or "#logs")
        pat = "#logs" if item.endswith("_log") else item
        n = int(task.params.get("count") or 1)
        return ([Predicate(kind="inventory_gain_min", item=pat, count=n)], Completion(status=["succeeded"]), [Predicate(kind="alive"), Predicate(kind="gain_within_broken", item=pat)])
    if task.skill == "overworld.walk_to" and "x" in task.params and "z" in task.params:
        return ([], Completion(status=["succeeded"]), [Predicate(kind="alive")])
    return ([], Completion(status=["succeeded"]), [Predicate(kind="alive")])


def from_attempt(
    attempt_dir: str | Path,
    *,
    event: int | None = None,
    at_igt: float | None = None,
    at_wall: float | None = None,
    fixture_id: str | None = None,
    what: str | None = None,
    lead_s: float = 5.0,
    live_root: Path | None = None,
    repo: Path | None = None,
) -> IncidentFixture:
    """A draft fixture from a saved attempt at one moment: ``event`` (an index of :func:`failure_events`), an IGT
    second, a wall second since the start, or (default) the first failed skill (else the first failure-class event).
    The start state is the oracle sample at the start of the failing skill (or ``lead_s`` before the moment). Offline:
    reads the evidence files only."""
    d = Path(attempt_dir)
    oracle = _jsonl(d / "oracle.jsonl")
    if not oracle:
        raise ValueError(f"{d}: no oracle.jsonl rows (the attempt never started)")
    t0 = float(oracle[0]["wall"])
    setup, summary = _json(d / "setup.json"), _json(d / "summary.json")
    decisions = _jsonl(d / "decisions.jsonl")
    events = failure_events(d)
    chosen: dict[str, Any] | None = None
    if event is not None:
        if not 0 <= event < len(events):
            raise ValueError(f"--event {event}: the attempt has {len(events)} failure-class events (0..{len(events) - 1})")
        chosen = events[event]
    elif at_igt is None and at_wall is None:
        fails = [e for e in events if e["kind"] == "skill_finished"]
        chosen = (fails or events or [None])[0]
        if chosen is None:
            raise ValueError(f"{d}: no failure-class event; pass --at IGT or --wall S")
    if chosen is not None:
        t_moment = chosen["t"]
        t_start = chosen["start_t"] if chosen.get("start_t") is not None else t_moment - lead_s
        moment = f"event {chosen['index']}: {chosen['kind']} {chosen['detail']}"
    elif at_igt is not None:
        rows = [r for r in oracle if r.get("igt_used_s") is not None and float(r["igt_used_s"]) <= at_igt]
        if not rows:
            raise ValueError(f"no oracle sample at or before IGT {at_igt}s")
        t_moment = t_start = float(rows[-1]["wall"])
        moment = f"--at IGT {at_igt}s"
    else:
        t_moment = t_start = t0 + float(at_wall or 0.0)
        moment = f"--wall {at_wall}s"
    sample = _sample_at(oracle, t_start)
    if sample is None:
        raise ValueError(f"no usable oracle sample near t={t_start}")
    moment_sample = _sample_at(oracle, t_moment) or sample
    hud = _hud_at(_jsonl(d / "agent_view.jsonl"), t_start)
    inv, inv_note = slots_from_counts(sample.get("inventory") or {}, hud)
    pos = tuple(float(v) for v in sample["pos"])
    origin = (int(pos[0] // 1), int(pos[1] // 1), int(pos[2] // 1))
    # day time: the setup's "/time set N" plus the IGT ticks since the first sample (estimated)
    day_time = None
    for pc in setup.get("post_commands") or []:
        if isinstance(pc, Mapping) and str(pc.get("command", "")).startswith("/time set") and isinstance(pc.get("result"), int):
            day_time = pc["result"]
    if day_time is not None and sample.get("igt_ticks") is not None and oracle[0].get("igt_ticks") is not None:
        day_time = int(day_time + int(sample["igt_ticks"]) - int(oracle[0]["igt_ticks"])) % 24000
    rec = setup.get("record") or {}
    anc = setup.get("anchor") or {}
    inst = summary.get("instance")
    site = SiteInfo(
        kind="anchor" if anc.get("id") else "scenario",
        scenario=rec.get("scenario"),
        variant=rec.get("variant"),
        anchor_set=anc.get("set"),
        anchor_id=anc.get("id"),
        instance=int(inst) if isinstance(inst, int) else (1 if not d.name.endswith(("-i2",)) else 2),
        dimension=str(sample.get("dimension") or "minecraft:overworld"),
        player_start=tuple((rec.get("anchors") or {}).get("player_start", {}).get("pos") or ()) or None,
    )
    # terrain: the incident capture when the attempt made one, else the anchor golden, else none
    needs: list[str] = []
    durability = "unknown"
    cap = _jsonl(d / "incident_blocks.jsonl")
    if cap:
        c = cap[0]
        blocks = [(int(b["pos"][0]) - origin[0], int(b["pos"][1]) - origin[1], int(b["pos"][2]) - origin[2], _block_str(b)) for b in c.get("blocks") or []]
        terrain = Terrain(source="capture", origin=origin, base=TerrainBase(kind="none"), blocks=blocks, note=f"incident capture at t={c.get('t')} radius {c.get('radius')} ({len(blocks)} blocks; air omitted)")
        terrain_fid = "recorded"
        cslots = [SlotStack(slot=x["slot"], item=x["item"], count=x["count"], damage=x.get("damage"), source="capture") for x in c.get("slots") or [] if 1 <= int(x.get("count") or 0) <= 64]
        if cslots:
            ccounts: dict[str, int] = {}
            for x in cslots:
                ccounts[x.item] = ccounts.get(x.item, 0) + x.count
            if ccounts == {k: int(v) for k, v in (sample.get("inventory") or {}).items() if int(v) > 0}:
                inv, inv_note, durability = cslots, "slots and durability from the incident capture (the oracle's player state at the failure; same counts as at the start)", "recorded"
            else:
                dmg = {x.item: x.damage for x in cslots if x.damage is not None}
                inv = [s.model_copy(update={"damage": dmg.get(s.item)}) for s in inv]
                inv_note += "; durability of matching tools from the incident capture (taken later, at the failure)"
                durability = "estimated" if dmg else durability
    elif anc.get("id"):
        terrain = Terrain(source="golden", origin=origin, base=TerrainBase(kind="none"), golden={"instance": site.instance, "set": anc.get("set"), "anchor": anc.get("id")}, note="terrain as at attempt start (the anchor golden); blocks the attempt changed are not in it")
        terrain_fid = "estimated"
        needs.append("terrain at the moment (incident capture)")
    else:
        terrain = Terrain(source="none", origin=origin, note="no capture and no golden for this site: the terrain must come from a live capture (commander.incident_capture) or a synthetic stand-in")
        terrain_fid = "unknown"
        needs.append("terrain (live capture)")
    task = _task_from(chosen or {"t": t_moment, "start_row": None}, decisions)
    oracle_goal, completion, guards = _default_goal(task)
    started = str(summary.get("started") or "")[:10] or None
    ident = source_identity(repo)
    wall_s = round(t_moment - t0, 1)
    fid = fixture_id or f"{d.name.replace('-', '_')}_{(chosen or {}).get('index', 'at')}"[-48:].strip("_").lower()
    fx = IncidentFixture(
        id=fid,
        draft=True,
        incident=IncidentHeader(
            date=started or "unknown",
            what=what or f"{(chosen or {}).get('kind', 'moment')}: {(chosen or {}).get('detail', moment)}",
            attempt=f"{d.parent.name}/{d.name}",
            igt_s=moment_sample.get("igt_used_s"),
            wall_s=wall_s,
        ),
        source=SourceInfo(evidence_dir=_rel(d, live_root), moment=moment, event=(chosen or {}).get("row"), attempt_head=summary.get("git_head"), built_head=ident.get("head"), built_dirty=bool(ident.get("dirty"))),
        site=site,
        start=StartState(
            pos=pos,  # type: ignore[arg-type]
            yaw=float(sample.get("yaw") or 0.0),
            pitch=float(sample.get("pitch") or 0.0),
            health=float(sample.get("health") if sample.get("health") is not None else 20.0),
            food=int(sample.get("food") if sample.get("food") is not None else 20),
            day_time=day_time,
            inventory=inv,
            inventory_note=inv_note,
        ),
        terrain=terrain,
        task=task,
        hazard=[],
        goal=Goal(oracle=oracle_goal, completion=completion),
        guards=guards,
        plan=Plan(n=20, pass_min=16),
        fidelity={
            "position": "recorded",
            "facing": "recorded",
            "vitals": "recorded",
            "inventory": "recorded" if not inv or all(s.source in ("oracle+hud", "capture") for s in inv) else "estimated",
            "durability": durability,
            "day_time": "estimated" if day_time is not None else "unknown",
            "terrain": terrain_fid,
            "task": "recorded" if (chosen or {}).get("start_row") is not None else "estimated",
        },
        needs_live=needs + ["hazard: declare what must happen for a trial to count (draft)"],
    )
    return fx



# -- the live incident capture (flag commander.incident_capture, OFF) -------------------------------------------------------

INCIDENT_RADIUS = 8
INCIDENT_DY = (-8, 8)


def failure_class(ev: Any) -> str | None:
    """A one-line description when a bus event is failure-class (the same classes :func:`failure_events` lists
    offline), else None. Duck-typed on ``ev.kind``."""
    k = getattr(ev, "kind", None)
    if k == "skill_finished":
        st, why = str(getattr(ev, "status", "")), str(getattr(ev, "reason", ""))
        if st in FAILURE_SKILL_STATUSES or (st == "cancelled" and why in CANCEL_REASONS_COUNTED):
            return f"{getattr(ev, 'skill', '')} {st} {why}"
        return None
    if k == "alarm_raised":
        return f"{getattr(ev, 'alarm_id', '')}: {getattr(ev, 'detail', '')}"
    if k in ("stall_detected", "loop_detected", "death"):
        return f"{k}: {getattr(ev, 'detail', '') or getattr(ev, 'seconds_without_progress', '')}"
    return None


def player_slots(player: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """The oracle player's inventory as fixture slots (``slot`` 0-8 hotbar, 9-35 main; armor; offhand) with damage."""
    out: list[dict[str, Any]] = []
    if not player:
        return out
    for e in player.get("inventory") or []:
        if not isinstance(e, Mapping) or not e.get("item") or int(e.get("count") or 0) <= 0:
            continue
        n = int(e.get("slot", -1))
        slot = f"hotbar.{n}" if 0 <= n <= 8 else (f"main.{n - 9}" if 9 <= n <= 35 else None)
        if slot is None:
            continue
        out.append({"slot": slot, "item": str(e["item"]), "count": int(e["count"]), "damage": int(e["damage"]) if e.get("damage") is not None and int(e.get("max_damage") or 0) > 0 else None})
    for part, st in (player.get("armor_slots") or {}).items():
        if isinstance(st, Mapping) and st.get("item"):
            out.append({"slot": f"armor.{part}", "item": str(st["item"]), "count": 1, "damage": st.get("damage") if int(st.get("max_damage") or 0) > 0 else None})
    off = player.get("offhand")
    if isinstance(off, Mapping) and off.get("item"):
        out.append({"slot": "offhand", "item": str(off["item"]), "count": int(off.get("count") or 1), "damage": off.get("damage") if int(off.get("max_damage") or 0) > 0 else None})
    return out


class IncidentCapture:
    """The director's capture hook: on the first failure-class event of an attempt (a bus event or a death the
    oracle saw) it reads ``state.blocks`` round the player once (radius 8, dy -8..+8) and appends it, with the
    oracle's full player state (slots with durability), to ``incident_blocks.jsonl``. Privileged, judge-only
    evidence like ``oracle.jsonl``: never in a WorldView, a packet, a skill context or a prompt. Disabled (the
    default): :meth:`note` returns at once and no block read is ever made."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        self.pending: dict[str, Any] | None = None
        self.done = False
        self.reads = 0

    @property
    def due(self) -> bool:
        return self.enabled and not self.done and self.pending is not None

    def note(self, ev: Any) -> None:
        if not self.enabled or self.done or self.pending is not None:
            return
        why = failure_class(ev)
        if why is not None:
            import time as _t

            self.pending = {"t": round(_t.monotonic(), 3), "kind": getattr(ev, "kind", "?"), "detail": why[:300]}

    def note_death(self) -> None:
        if self.enabled and not self.done and self.pending is None:
            import time as _t

            self.pending = {"t": round(_t.monotonic(), 3), "kind": "death", "detail": "the oracle saw the player die"}

    async def capture(self, client: Any, sample: Any, evidence: Any) -> dict[str, Any] | None:
        """One read, once (errors are recorded in the row, never raised: the attempt goes on)."""
        if not self.due:
            return None
        self.done = True
        player = getattr(sample, "player", None) or {}
        pos = player.get("pos")
        row: dict[str, Any] = {"t": self.pending["t"] if self.pending else None, "event": self.pending, "radius": INCIDENT_RADIUS, "dy": list(INCIDENT_DY),
                               "igt_ticks": getattr(sample, "igt_ticks", None), "player": {k: player.get(k) for k in ("dimension", "pos", "yaw", "pitch", "health", "food", "saturation")}, "slots": player_slots(player)}
        if client is None or not hasattr(client, "state_blocks"):
            row["error"] = "the arena has no oracle client with state.blocks"
        elif pos is None:
            row["error"] = "no player position in the sample"
        else:
            x, y, z = (int(math.floor(float(v))) for v in pos)
            lo, hi = [x - INCIDENT_RADIUS, max(0, y + INCIDENT_DY[0]), z - INCIDENT_RADIUS], [x + INCIDENT_RADIUS, min(255, y + INCIDENT_DY[1]), z + INCIDENT_RADIUS]
            row["center"], row["min"], row["max"] = [x, y, z], lo, hi
            try:
                self.reads += 1
                r = await client.state_blocks(min=lo, max=hi, limit=16384)
                row["blocks"] = [{"pos": list(b["pos"]), "id": str(b["id"]), **({"state": dict(b["state"])} if b.get("state") else {})} for b in r.get("blocks") or []]
                row["truncated"] = bool(r.get("truncated"))
                row["unloaded_chunks"] = r.get("unloaded_chunks")
            except Exception as exc:  # noqa: BLE001 - evidence is best effort
                row["error"] = f"{type(exc).__name__}: {exc}"[:300]
        try:
            evidence.append_jsonl("incident_blocks.jsonl", row)
        except OSError:
            pass
        return row


def incident_capture_on(commander_overrides: Mapping[str, Any] | None) -> bool:
    """``commander.incident_capture`` from the attempt's Commander overrides + env (False on any config error)."""
    try:
        from rsg.commander.config import load_config

        return bool(getattr(load_config(overrides=dict(commander_overrides or {}) or None), "incident_capture", False))
    except Exception:  # noqa: BLE001
        return False

# -- the results store: the plan is declared before any result --------------------------------------------------------------


class PlanMissing(RuntimeError):
    """A result was offered for a run whose plan was not declared first (or for a different fixture)."""


def default_results_root() -> Path:
    """``<live>/checks/study_early/incidents`` (the persistent live workspace; never /tmp)."""
    from .paths import live_root

    return live_root() / "checks" / "study_early" / "incidents"


class ResultsStore:
    """``<root>/<fixture id>/plans.jsonl`` then ``results.jsonl`` (both append-only). :meth:`declare` writes a run's
    plan (n, pass_min, seeds, fixture sha, arm, flags, source identity) before any trial; :meth:`append` refuses a trial
    whose run was not declared, whose fixture sha differs, or beyond the declared n. Nothing is ever rewritten: a later
    pass never erases an earlier failure (:meth:`runs` lists every run)."""

    def __init__(self, root: Path, fixture_id: str) -> None:
        self.dir = Path(root) / fixture_id
        self.plans = self.dir / "plans.jsonl"
        self.results = self.dir / "results.jsonl"

    def _append(self, path: Path, row: Mapping[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")

    def plan_rows(self) -> list[dict[str, Any]]:
        return _jsonl(self.plans)

    def result_rows(self) -> list[dict[str, Any]]:
        return _jsonl(self.results)

    def declare(self, fx: IncidentFixture, *, n: int, pass_min: int, seeds: list[int], arm: str, flags: Mapping[str, bool], identity: Mapping[str, Any], run_id: str | None = None) -> dict[str, Any]:
        import time as _t

        if len(seeds) != n or n < 1 or not 0 <= pass_min <= n:
            raise ValueError(f"bad plan: n={n} pass_min={pass_min} seeds={len(seeds)}")
        rid = run_id or f"{_t.strftime('%Y%m%d-%H%M%S')}-{arm}-{fx.sha()[:6]}"
        if any(r.get("run_id") == rid for r in self.plan_rows()):
            raise ValueError(f"run {rid} is already declared")
        row = {"run_id": rid, "declared": _t.strftime("%Y-%m-%dT%H:%M:%S"), "fixture": fx.id, "fixture_sha": fx.sha(), "n": n, "pass_min": pass_min, "seeds": list(seeds), "arm": arm, "flags": dict(flags), "source": dict(identity)}
        self._append(self.plans, row)
        return row

    def append(self, run_id: str, row: Mapping[str, Any]) -> None:
        plan = next((r for r in self.plan_rows() if r.get("run_id") == run_id), None)
        if plan is None:
            raise PlanMissing(f"run {run_id}: no plan declared before its results ({self.plans})")
        if row.get("fixture_sha") != plan["fixture_sha"]:
            raise PlanMissing(f"run {run_id}: the result is for fixture {row.get('fixture_sha')}, the plan for {plan['fixture_sha']}")
        done = sum(1 for r in self.result_rows() if r.get("run_id") == run_id)
        if done >= int(plan["n"]):
            raise PlanMissing(f"run {run_id}: {done} trials already judged of the declared n={plan['n']}")
        self._append(self.results, {**row, "run_id": run_id, "trial": done})

    def runs(self) -> list[dict[str, Any]]:
        from .verdict import qualify

        res = self.result_rows()
        out = []
        for plan in self.plan_rows():
            vs = [r["verdict"] for r in res if r.get("run_id") == plan["run_id"]]
            out.append({**plan, "verdicts": vs, "summary": qualify(int(plan["n"]), int(plan["pass_min"]), vs)})
        return out


# -- run in the simulator -------------------------------------------------------------------------------------------------


def golden_blocks(fx: IncidentFixture, anchors_root: Path | None = None) -> dict[tuple[int, int, int], str] | None:
    """The anchor golden's blocks for a ``golden`` terrain (``<live>/anchors/i<N>/<set>/<anchor>.json.gz``)."""
    g = fx.terrain.golden
    if fx.terrain.source != "golden" or not g:
        return None
    from .anchors import decode_golden, golden_path, read_golden

    if anchors_root is None:
        from .paths import live_root

        anchors_root = live_root() / "anchors"
    doc = read_golden(golden_path(anchors_root, int(g.get("instance") or 1), str(g["set"]), str(g["anchor"])))
    if doc is None:
        raise FileNotFoundError(f"no golden for {g} under {anchors_root}")
    return decode_golden(doc)[2]


def outcome_completion(outcome: Any) -> dict[str, Any]:
    """The agent's completion from a skill ``Outcome`` (until R1's receipts reach the sim runner): status by the R1
    mapping, code from the reason's last part (``overworld.no_source`` -> ``NO_SOURCE``)."""
    st = str(getattr(getattr(outcome, "status", None), "value", getattr(outcome, "status", "")) or "").lower()
    status = {"succeeded": "succeeded", "partial": "partial", "failed": "failed", "unavailable": "failed", "cancelled": "cancelled", "unverified": "unverified"}.get(st, st or "failed")
    reason = str(getattr(outcome, "reason", "") or "")
    return {"status": status, "code": reason.rsplit(".", 1)[-1].upper() if reason else None, "reason": reason, "detail": str(getattr(outcome, "detail", "") or "")[:200]}


def sim_params(params: Mapping[str, Any], ox: float, oz: float) -> dict[str, Any]:
    """Task params with absolute live coordinates (``x`` / ``z``, and ``x`` / ``z`` inside a ``target`` mapping)
    moved with the scene into sim coordinates (the sim world puts the terrain origin at x = z = 0; y is kept)."""
    out = dict(params)
    if isinstance(out.get("target"), dict):
        out["target"] = dict(out["target"])  # never mutate the fixture's own params
    for d in (out, out.get("target") if isinstance(out.get("target"), dict) else None):
        if d is not None and isinstance(d.get("x"), (int, float)) and isinstance(d.get("z"), (int, float)):
            d["x"] = float(d["x"]) - ox
            d["z"] = float(d["z"]) - oz
    return out


def resolve_skill(name: str) -> Any:
    """The skill a fixture's task names: an Overworld / portal field skill, or ``direct.prims`` (the Direct policy's
    exact primitives, so a model-level loop such as sneaking at a ledge replays as it ran)."""
    from rsg.core.skill import SkillRegistry
    from rsg.skills.overworld import register as register_overworld

    reg = SkillRegistry()
    register_overworld(reg)
    if name == "direct.prims":
        from rsg.commander.direct_skill import install_direct_skills

        install_direct_skills(reg)
    if name not in reg:
        raise KeyError(f"task skill {name!r} is not runnable in the sim runner (overworld.* / portal.* / direct.prims)")
    return reg.get(name)


async def run_trial(fx: IncidentFixture, seed: int, *, flags: Mapping[str, bool] | None = None, golden: Mapping[tuple[int, int, int], str] | None = None, facts: Any = None) -> dict[str, Any]:
    """One trial on SimBody (``inventory_mode="observed"``): compile the world, run the task with the arm's flags,
    record the oracle trace from the world's truth (samples every tick, inventory every 20 ticks and at the end, the
    blocks the player broke), and return ``{"trace", "completion", "ticks", "error"}``. The trace is the judge's: the
    skill never sees it."""
    import os
    import time as _t

    from rsg.bodies.sim import SimHarness
    from rsg.bodies.sim.incident import compile_world

    on = sorted(k for k, v in (flags or {}).items() if v)
    world, rep = compile_world(fx.doc(), seed, golden=golden)
    ox, _oy, oz = rep["offset"]
    p = world.player

    def snap(full: bool) -> dict[str, Any]:
        row = {"tick": world.tick, "pos": [round(p.x + ox, 3), round(p.y, 3), round(p.z + oz, 3)], "health": round(p.health, 2), "food": p.hunger, "alive": bool(p.alive), "fall": round(float(p.fall_distance), 3)}
        if full:
            row["inventory"] = {k[0]: v for k, v in p.inventory.counts().items()}
        return row

    start = snap(True)
    start.pop("fall", None)
    samples: list[dict[str, Any]] = []

    def hook(_w: Any) -> None:
        samples.append(snap(world.tick % 20 == 0))

    env_keys = {f"RSG__COMMANDER__{k.upper()}": "1" for k in on}
    saved = {k: os.environ.get(k) for k in env_keys}
    os.environ.update(env_keys)
    t_wall = _t.monotonic()
    error = None
    outcome = None
    t0 = world.tick
    try:
        h = await SimHarness.create(world, inventory_mode="observed")
        if facts is not None:
            h.facts = facts
        world.tick_hooks.append(hook)
        skill = resolve_skill(fx.task.skill)
        outcome = await h.run_skill(skill, sim_params(fx.task.params, ox, oz), tick_budget=fx.task.budget_ticks, **{"commander.study_flags": frozenset(on)})
    except Exception as exc:  # noqa: BLE001 - a crash is a finding, judged like any other trial
        error = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        if hook in world.tick_hooks:
            world.tick_hooks.remove(hook)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    samples.append(snap(True))
    broken = []
    for ev in world.truth:
        if ev.kind == "block_removed" and ev.tick >= t0:
            x, y, z = ev.data["pos"]
            broken.append({"pos": [x + ox, y, z + oz], "block": ev.data.get("block"), "by_player": bool(ev.data.get("by_player"))})
    trace = {"origin": rep["origin"], "start": start, "samples": samples, "broken": broken, "placed": None}
    completion = outcome_completion(outcome) if outcome is not None else None
    return {"trace": trace, "completion": completion, "ticks": world.tick - t0, "error": error, "wall_s": round(_t.monotonic() - t_wall, 2), "substituted": rep["substituted"]}


async def run_sim(
    fx: IncidentFixture,
    *,
    n: int | None = None,
    flags: Mapping[str, bool] | None = None,
    arm: str = "default",
    root: Path | None = None,
    allow_draft: bool = False,
    golden: Mapping[tuple[int, int, int], str] | None = None,
    run_id: str | None = None,
    identity: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Declare the run's plan, then judge ``n`` trials (the fixture plan's seeds; ``n`` overrides with the pass bar
    scaled, rounded up). Every trial is appended as it finishes; nothing is retried."""
    import math

    from rsg.knowledge.facts import load_fact_base

    from .verdict import judge

    if fx.draft and not allow_draft:
        raise ValueError(f"{fx.id} is a draft (from-attempt output): review the hazard / goal, set draft: false, or pass --allow-draft")
    if fx.terrain.source == "none":
        raise ValueError(f"{fx.id}: terrain source 'none' (no capture, golden or synthetic stand-in): nothing faithful to run")
    if golden is None and fx.terrain.source == "golden":
        golden = golden_blocks(fx)
    pn = fx.plan.n if n is None else int(n)
    seeds = fx.plan.seed_list() if n is None else list(range(pn))
    pass_min = fx.plan.pass_min if n is None else int(math.ceil(fx.plan.pass_min * pn / fx.plan.n))
    store = ResultsStore(root or default_results_root(), fx.id)
    ident = dict(identity) if identity is not None else source_identity()
    plan = store.declare(fx, n=pn, pass_min=pass_min, seeds=seeds, arm=arm, flags=dict(flags or {}), identity=ident, run_id=run_id)
    facts = load_fact_base(include_overlays=False)
    for seed in seeds:
        t = await run_trial(fx, seed, flags=flags, golden=golden, facts=facts)
        j = judge(fx, t["trace"], t["completion"], substituted=t["substituted"])
        store.append(plan["run_id"], {
            "fixture": fx.id, "fixture_sha": fx.sha(), "seed": seed, "arm": arm, "verdict": j["verdict"], "hazard": j["hazard"], "goal": j["goal"],
            "guards_held": j["guards_held"], "claimed": j["claimed"], "completion": t["completion"], "unknown": j["unknown"],
            "checks": [{"where": c["where"], "kind": c["kind"], "result": c["result"]} for c in j["checks"]],
            "ticks": t["ticks"], "igt_s": round(t["ticks"] / 20.0, 2), "wall_s": t["wall_s"], "error": t["error"], "head": ident.get("head"), "tree": ident.get("tree"),
        })
    run = next(r for r in store.runs() if r["run_id"] == plan["run_id"])
    return {"run_id": plan["run_id"], "dir": str(store.dir), **run["summary"]}


# -- the CLI ------------------------------------------------------------------------------------------------------------------


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=1, sort_keys=False, default=str))


def main(argv: list[str] | None = None) -> int:
    import argparse
    import asyncio

    ap = argparse.ArgumentParser(prog="python -m rsg.live.incident", description="Incident fixtures from live failures (docs/INCIDENTS.md). Offline: never contacts the game, the oracle or the mod.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("events", help="the failure-class events of a saved attempt (indexes for --event)")
    e.add_argument("attempt")
    f = sub.add_parser("from-attempt", help="a draft fixture from a saved attempt moment")
    f.add_argument("attempt")
    g = f.add_mutually_exclusive_group()
    g.add_argument("--event", type=int)
    g.add_argument("--at", type=float, help="attempt IGT seconds")
    g.add_argument("--wall", type=float, help="wall seconds since the attempt's first oracle sample")
    f.add_argument("--id")
    f.add_argument("--what")
    f.add_argument("--out", help="output YAML (default: print)")
    s = sub.add_parser("show", help="validate a fixture and print its header and summary")
    s.add_argument("fixture")
    c = sub.add_parser("compile-sim", help="build the SimWorld and print the compile report")
    c.add_argument("fixture")
    c.add_argument("--seed", type=int, default=0)
    cp = sub.add_parser("compile-practice", help="practice-mod scenario + kit override JSON and the command list (nothing is sent)")
    cp.add_argument("fixture")
    cp.add_argument("--out", help="directory for scenarios/ kits/ commands.txt (default: print)")
    r = sub.add_parser("run-sim", help="run the fixture's task in the simulator and judge every trial")
    r.add_argument("fixture")
    r.add_argument("--n", type=int)
    r.add_argument("--flags", default="{}", help='JSON, e.g. \'{"collect_loop": true}\'')
    r.add_argument("--arm", default="default")
    r.add_argument("--out", help="results root (default <live>/checks/study_early/incidents)")
    r.add_argument("--allow-draft", action="store_true")
    rp = sub.add_parser("report", help="every declared run of a fixture with its source identity and verdict counts")
    rp.add_argument("fixture")
    rp.add_argument("--out")
    a = ap.parse_args(argv)
    if a.cmd == "events":
        for ev in failure_events(a.attempt):
            print(f"{ev['index']:3d}  {ev['wall_s']:8.1f}s  {ev['kind']:15s} {ev['detail']}")
        return 0
    if a.cmd == "from-attempt":
        fx = from_attempt(a.attempt, event=a.event, at_igt=a.at, at_wall=a.wall, fixture_id=a.id, what=a.what)
        if a.out:
            print(save_fixture(fx, a.out))
        else:
            print(dump_fixture(fx))
        return 0
    fx = load_fixture(a.fixture)
    if a.cmd == "show":
        _print({"id": fx.id, "sha": fx.sha(), "draft": fx.draft, "header": fx.header(), "task": fx.task.model_dump(), "terrain": fx.terrain.source, "fidelity": fx.fidelity, "needs_live": fx.needs_live, "plan": fx.plan.model_dump()})
        return 0
    if a.cmd == "compile-sim":
        from rsg.bodies.sim.incident import compile_world

        _w, rep = compile_world(fx.doc(), a.seed, golden=golden_blocks(fx))
        _print(rep)
        return 0
    if a.cmd == "compile-practice":
        from rsg.practice.incident_setup import compile_practice, write_practice

        out = compile_practice(fx)
        if a.out:
            _print(write_practice(out, Path(a.out)))
        else:
            _print(out)
        return 0
    if a.cmd == "run-sim":
        flags = {str(k): bool(v) for k, v in json.loads(a.flags).items()}
        res = asyncio.run(run_sim(fx, n=a.n, flags=flags, arm=a.arm, root=Path(a.out) if a.out else None, allow_draft=a.allow_draft))
        _print(res)
        return 0 if res.get("qualifies") else 1
    if a.cmd == "report":
        store = ResultsStore(Path(a.out) if a.out else default_results_root(), fx.id)
        rows = store.runs()
        for r in rows:
            sm = r["summary"]
            src = r.get("source") or {}
            print(f"{r['run_id']}  arm={r['arm']} flags={[k for k, v in (r.get('flags') or {}).items() if v] or 'defaults'}  head={str(src.get('head'))[:9]} tree={src.get('tree')} dirty={len(src.get('dirty') or [])}  "
                  f"{sm['counts']}  exercised {sm['exercised']}/{sm['n']}  {'QUALIFIES' if sm['qualifies'] else 'does not qualify'}")
        if any(r["summary"]["failures"] for r in rows):
            print("failures on record (never erased by a later pass): " + ", ".join(r["run_id"] for r in rows if r["summary"]["failures"]))
        return 0
    return 2

__all__ = [
    "COMPLETION_STATUSES",
    "sim_params",
    "resolve_skill",
    "IncidentCapture",
    "failure_class",
    "incident_capture_on",
    "player_slots",
    "PlanMissing",
    "ResultsStore",
    "golden_blocks",
    "main",
    "outcome_completion",
    "run_sim",
    "run_trial",
    "failure_events",
    "from_attempt",
    "parse_receipt_row",
    "slots_from_counts",
    "source_identity",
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


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
