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
    cap = _jsonl(d / "incident_blocks.jsonl")
    if cap:
        c = cap[0]
        blocks = [(int(b["pos"][0]) - origin[0], int(b["pos"][1]) - origin[1], int(b["pos"][2]) - origin[2], str(b["id"])) for b in c.get("blocks") or []]
        terrain = Terrain(source="capture", origin=origin, base=TerrainBase(kind="none"), blocks=blocks, note=f"incident capture at t={c.get('t')} radius {c.get('radius')} ({len(blocks)} blocks; air omitted)")
        terrain_fid = "recorded"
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
            "inventory": "recorded" if not inv or all(s.source == "oracle+hud" for s in inv) else "estimated",
            "durability": "unknown",
            "day_time": "estimated" if day_time is not None else "unknown",
            "terrain": terrain_fid,
            "task": "recorded" if (chosen or {}).get("start_row") is not None else "estimated",
        },
        needs_live=needs + ["hazard: declare what must happen for a trial to count (draft)"],
    )
    return fx

__all__ = [
    "COMPLETION_STATUSES",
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
