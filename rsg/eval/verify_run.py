"""verify-run: cross-check an attempt against independent evidence.

Modelled on the 8:43 project's ``verify-run.mjs`` (fresh start, every death recorded,
dragon killed in the world file, survival, difficulty, commands disabled, source
unchanged, video spanning the log) and extended for the declared ruleset. Sources that
must agree:

* the agent's **event log** and **attempt record** (what the agent says happened);
* the **run manifest** (ruleset + hash, source and config hashes, frozen build);
* the **world files** via an :class:`~rsg.eval.sources.OracleSource` (level.dat,
  advancements, stats, practice-mod marker);
* the evaluator's **State Output timeline** and **SpeedRunIGT record** from its sink;
* the **video** duration;
* the campaign's previously seen seeds (rotating seeds).

The evaluator's own identity is the authority: ``expected_run_id`` (the run the
evaluator process was started for) and the evaluator's ruleset mode must match what the
agent's manifest and attempt record claim, so an agent cannot point verification at
another run's evidence.

Each check returns PASS / FAIL / WARN / UNAVAILABLE / SKIPPED. ``verified`` is ``False``
if any required check FAILs, ``None`` (unverifiable) if any required check is
UNAVAILABLE, and ``True`` only when every required check PASSes. Missing evidence never
verifies a run.
"""

from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.records import AttemptOutcome, AttemptRecord, RunManifest, canonical_hash
from rsg.core.ruleset import Difficulty, Ruleset, RunMode, TimingTier, retimed_igt_seconds
from rsg.core.version import GAME_VERSION, TICKS_PER_SECOND

from .evaluator import EvaluatorReport, SpeedRunIgtRecord, VideoProbeResult
from .logs import LoggedEvent
from .sources import AdvancementTruth, PlayerTruth, StatsTruth, WorldTruth


class CheckStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    WARN = "warn"
    UNAVAILABLE = "unavailable"
    SKIPPED = "skipped"


class CheckResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    status: CheckStatus
    required: bool
    detail: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)


MILESTONE_ADVANCEMENTS: dict[str, str] = {
    "portal.entered_nether": "minecraft:story/enter_the_nether",
    "fortress.rods_7": "minecraft:nether/obtain_blaze_rod",
    "stronghold.entered": "minecraft:story/follow_ender_eye",
    "end.arrived": "minecraft:story/enter_the_end",
    "dragon.killed": "minecraft:end/kill_dragon",
}
"""Agent milestones (phases.yaml) whose credit implies a vanilla advancement in the world file."""

CREDITS_MILESTONE = "dragon.exit_portal_entered"
DRAGON_MILESTONE = "dragon.killed"
KILL_DRAGON_ADVANCEMENT = "minecraft:end/kill_dragon"
STAT_DEATHS = "minecraft:deaths"
STAT_LEAVE_GAME = "minecraft:leave_game"
STAT_PLAY_TICKS = "minecraft:play_one_minute"  # ticks played in 1.16.1 (renamed play_time in 1.17)
RULE_KEEP_INVENTORY = "keepInventory"
ADVANCEMENT_TIME_FORMAT = "%Y-%m-%d %H:%M:%S %z"
PAUSE_STARTED_KIND = "pause_started"

DEFAULT_WORLDGEN: dict[str, Any] = {
    "generate_features": True,
    "bonus_chest": False,
    "overworld_generator_type": "minecraft:noise",
    "overworld_generator_settings": "minecraft:overworld",
    "large_biomes": False,
    "overworld_biome_source": "minecraft:vanilla_layered",
}
"""1.16.1 save-format values of default world generation (blank seed box, Default world type,
structures on, no bonus chest): the declared ruleset bans every other world type."""

DECLARATION_HASH_LABEL = "Declaration hash (run id excluded)"
"""Line a campaign RULESET.md carries so one published declaration matches every attempt of the
campaign (each attempt's ruleset differs from the campaign's only in its run id)."""


def declaration_hash(ruleset: Ruleset | Mapping[str, Any]) -> str:
    """Hash of a ruleset without its run id (``Ruleset.ruleset_hash`` includes the run id)."""
    body = ruleset.model_dump(mode="json") if isinstance(ruleset, Ruleset) else dict(ruleset)
    body.pop("run_id", None)
    return canonical_hash(body)


def declaration_hash_line(ruleset: Ruleset | Mapping[str, Any]) -> str:
    return f"{DECLARATION_HASH_LABEL}: {declaration_hash(ruleset)}"


class VerifyPolicy(BaseModel):
    """Which evidence is mandatory and the tolerances of the numeric cross-checks."""

    model_config = ConfigDict(frozen=True)

    require_world_files: bool = True
    require_igt_record: bool = True
    require_state_output: bool = True
    require_video: bool = True
    require_sink_chain: bool = True
    igt_abs_tolerance_s: float = 5.0
    igt_rel_tolerance: float = 0.02
    world_ticks_tolerance_s: float = 10.0
    world_ticks_excess_tolerance_s: float = 300.0  # credits roll + the runner's save-and-quit after completion
    video_tolerance_s: float = 8.0  # verify-run.mjs: video length within 8 s of the log span
    pause_count_tolerance: int = 0
    max_leave_game: int = 1  # the runner closes the world once after termination
    clock_skew_s: float = 120.0  # advancement timestamps vs manifest creation time
    require_config_hash: bool = True  # M19: source AND config hashes are cross-checked
    require_declaration: bool = True  # B6: the published RULESET.md is hash-matched
    require_evaluator_isolation: bool = True  # the during-run evaluator could not read the agent's run log

    def igt_tolerance(self, igt_s: float) -> float:
        return max(self.igt_abs_tolerance_s, self.igt_rel_tolerance * igt_s)


class VerifyInputs(BaseModel):
    """Everything verify-run may look at. ``None`` means "not available"."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    manifest: RunManifest | None = None
    attempt: AttemptRecord | None = None
    events: tuple[LoggedEvent, ...] | None = None
    event_log_problems: tuple[str, ...] = ()
    world: WorldTruth | None = None
    player: PlayerTruth | None = None
    advancements: dict[str, AdvancementTruth] | None = None
    stats: StatsTruth | None = None
    evaluator_report: EvaluatorReport | None = None
    igt_record: SpeedRunIgtRecord | None = None  # overrides the one in the evaluator report
    sink_chain_problems: tuple[str, ...] | None = None  # None = sink not checked
    video: VideoProbeResult | None = None
    expected_source_hash: str | None = None  # recomputed from the frozen build tree
    expected_config_hash: str | None = None
    declaration_markdown: str | None = None  # the published RULESET.md for this attempt (or its campaign)
    previous_seeds: frozenset[str] = frozenset()
    expected_run_id: str | None = None  # the run the evaluator was started for (authority over the agent's files)
    expected_mode: RunMode | None = None  # the run mode the evaluator scored (defaults to the evaluator report's mode)
    agent_run_log_dir: str | None = None  # must be under the during-run evaluator's filesystem guard


class VerifyReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str | None
    verified: bool | None
    checks: tuple[CheckResult, ...]
    seed: str | None = None
    official_igt_seconds: float | None = None

    def by_id(self, check_id: str) -> CheckResult:
        return next(c for c in self.checks if c.id == check_id)

    @property
    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if c.status is CheckStatus.FAIL]

    @property
    def unavailable_required(self) -> list[CheckResult]:
        return [c for c in self.checks if c.required and c.status is CheckStatus.UNAVAILABLE]


# --- helpers ------------------------------------------------------------------------------------------


def parse_utc(s: str | None) -> datetime | None:
    if not s:
        return None
    for fmt in (ADVANCEMENT_TIME_FORMAT, "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _milestones(events: Sequence[LoggedEvent]) -> list[str]:
    return [str(e.get("milestone_id")) for e in events if e.kind == "milestone_reached"]


class _Ctx:
    def __init__(self, inputs: VerifyInputs, policy: VerifyPolicy) -> None:
        self.i = inputs
        self.p = policy
        self.checks: list[CheckResult] = []
        self.ruleset: Ruleset | None = None  # the manifest's ruleset, once it validated

    def add(self, cid: str, status: CheckStatus, required: bool, detail: str = "", **evidence: Any) -> None:
        self.checks.append(CheckResult(id=cid, status=status, required=required, detail=detail, evidence=evidence))

    @property
    def igt_record(self) -> SpeedRunIgtRecord | None:
        if self.i.igt_record is not None:
            return self.i.igt_record
        return self.i.evaluator_report.igt_record if self.i.evaluator_report is not None else None

    @property
    def completed(self) -> bool:
        return self.i.attempt is not None and self.i.attempt.outcome is AttemptOutcome.COMPLETED

    @property
    def expected_mode(self) -> RunMode | None:
        if self.i.expected_mode is not None:
            return self.i.expected_mode
        rep = self.i.evaluator_report
        if rep is None:
            return None
        try:
            return RunMode(rep.mode)
        except ValueError:
            return None


# --- checks --------------------------------------------------------------------------------------------


def _check_manifest(c: _Ctx) -> None:
    m, a = c.i.manifest, c.i.attempt
    if m is None or a is None:
        c.add("artifacts_present", CheckStatus.FAIL, True, "run manifest and attempt record are both required", manifest=m is not None, attempt=a is not None)
        return
    c.add("artifacts_present", CheckStatus.PASS, True)
    if m.run_id != a.run_id:
        c.add("run_id_consistent", CheckStatus.FAIL, True, f"manifest {m.run_id!r} vs attempt {a.run_id!r}")
    else:
        c.add("run_id_consistent", CheckStatus.PASS, True)
    exp = c.i.expected_run_id
    if exp is not None:
        ok = m.run_id == exp and a.run_id == exp
        c.add("run_id_matches_evaluator", CheckStatus.PASS if ok else CheckStatus.FAIL, True, "" if ok else f"evaluator verifies {exp!r}; manifest says {m.run_id!r}, attempt says {a.run_id!r}")
    try:
        ruleset = Ruleset.model_validate(m.ruleset)
        recomputed = ruleset.ruleset_hash()
    except Exception as exc:
        c.add("ruleset_hash", CheckStatus.FAIL, True, f"manifest ruleset does not validate: {exc}")
        ruleset = None
    else:
        ok = recomputed == m.ruleset_hash
        c.add("ruleset_hash", CheckStatus.PASS if ok else CheckStatus.FAIL, True, "" if ok else "manifest ruleset_hash does not match its ruleset", recomputed=recomputed)
        c.ruleset = ruleset
    if m.game_version != GAME_VERSION:
        c.add("manifest_game_version", CheckStatus.FAIL, True, f"manifest game_version {m.game_version!r}, declared {GAME_VERSION}")
    if ruleset is not None:
        problems = []
        if ruleset.timing_tier.value != a.timing_tier:
            problems.append(f"tier {ruleset.timing_tier.value} vs attempt {a.timing_tier}")
        if ruleset.reset_regime.value != a.regime:
            problems.append(f"regime {ruleset.reset_regime.value} vs attempt {a.regime}")
        if ruleset.run_id != m.run_id:
            problems.append(f"ruleset run_id {ruleset.run_id!r} vs manifest {m.run_id!r}")
        c.add("ruleset_matches_attempt", CheckStatus.FAIL if problems else CheckStatus.PASS, True, "; ".join(problems))
        want = c.expected_mode
        if want is not None:
            ok = ruleset.mode is want
            c.add("ruleset_mode", CheckStatus.PASS if ok else CheckStatus.FAIL, True, "" if ok else f"manifest mode {ruleset.mode.value}, the evaluator scored a {want.value} run", expected=want.value)
        elif not ruleset.mode.is_ruleset:
            c.add("ruleset_mode", CheckStatus.WARN, False, f"mode {ruleset.mode.value} is not a declared ruleset run")
        else:
            c.add("ruleset_mode", CheckStatus.PASS, False)
    md = c.i.declaration_markdown
    if md is None:
        c.add("declaration_hash", CheckStatus.UNAVAILABLE, c.p.require_declaration, "no RULESET.md supplied")
    else:
        per_run = f"Ruleset hash: {m.ruleset_hash}" in md
        campaign = ruleset is not None and declaration_hash_line(ruleset) in md
        ok = per_run or campaign
        c.add(
            "declaration_hash",
            CheckStatus.PASS if ok else CheckStatus.FAIL,
            True,
            "" if ok else "RULESET.md carries neither the manifest's ruleset hash nor its run-id-free declaration hash",
            matched="run" if per_run else ("campaign" if campaign else None),
        )
    # frozen source
    problems = []
    if not m.frozen_build:
        problems.append("manifest says the build was not frozen")
    if a.source_hash != m.source_hash:
        problems.append("attempt source_hash differs from the manifest")
    if c.i.expected_source_hash is not None and m.source_hash != c.i.expected_source_hash:
        problems.append("source tree changed since the run (hash mismatch)")
    status = CheckStatus.FAIL if problems else (CheckStatus.PASS if c.i.expected_source_hash is not None else CheckStatus.UNAVAILABLE)
    c.add("source_unchanged", status, True, "; ".join(problems) or ("" if status is CheckStatus.PASS else "no recomputed source hash supplied"))
    if c.i.expected_config_hash is None:
        c.add("config_hash", CheckStatus.UNAVAILABLE, c.p.require_config_hash, "no config hash supplied")
    else:
        ok = m.config_hash == c.i.expected_config_hash
        c.add("config_hash", CheckStatus.PASS if ok else CheckStatus.FAIL, True, "" if ok else "config hash differs from the manifest")


def _check_event_log(c: _Ctx) -> None:
    evs = c.i.events
    if evs is None:
        c.add("event_log_integrity", CheckStatus.FAIL, True, "no event log")
        return
    problems = list(c.i.event_log_problems)
    seqs = [e.seq for e in evs]
    if any(s is None for s in seqs):
        problems.append("events without seq")
    else:
        for prev, cur in zip(seqs, seqs[1:]):
            if cur != prev + 1:  # type: ignore[operator]
                problems.append(f"seq gap or reorder at {prev} -> {cur}")
                break
        if seqs and seqs[0] != 1:
            problems.append(f"log starts at seq {seqs[0]} (truncated)")
    run_ids = {e.run_id for e in evs}
    if c.i.manifest is not None and run_ids - {c.i.manifest.run_id}:
        problems.append(f"foreign run ids in log: {sorted(str(r) for r in run_ids - {c.i.manifest.run_id})}")
    starts = [e for e in evs if e.kind == "run_started"]
    ends = [e for e in evs if e.kind == "run_ended"]
    if len(starts) != 1 or (evs and evs[0].kind != "run_started"):
        problems.append("log must open with exactly one run_started")
    if len(ends) != 1 or (evs and evs[-1].kind != "run_ended"):
        problems.append("log must close with exactly one run_ended")
    c.add("event_log_integrity", CheckStatus.FAIL if problems else CheckStatus.PASS, True, "; ".join(problems), events=len(evs))
    if c.i.manifest is not None and starts:
        ok = starts[0].get("ruleset_hash") == c.i.manifest.ruleset_hash
        c.add("run_started_ruleset", CheckStatus.PASS if ok else CheckStatus.FAIL, True, "" if ok else "run_started ruleset hash differs from the manifest")
    if c.i.attempt is not None and ends:
        ok = ends[-1].get("outcome") == c.i.attempt.outcome.value
        c.add("outcome_consistent", CheckStatus.PASS if ok else CheckStatus.FAIL, True, "" if ok else f"run_ended says {ends[-1].get('outcome')!r}, attempt says {c.i.attempt.outcome.value!r}")


def _check_option_sets(c: _Ctx) -> None:
    evs = c.i.events
    if evs is None:
        return
    problems = []
    last_offered: list[str] | None = None
    decisions = 0
    for e in evs:
        if e.kind == "option_set_offered":
            last_offered = list(e.get("offered") or [])
        elif e.kind == "arbiter_decided" and e.get("chosen") is not None:
            decisions += 1
            if last_offered is None:
                problems.append(f"decision seq {e.seq} has no preceding option set")
            elif e.get("chosen") not in last_offered:
                problems.append(f"decision seq {e.seq} chose {e.get('chosen')!r} outside the offered set")
    if c.i.attempt is not None and c.i.attempt.option_set_log is None:
        problems.append("attempt record has no option_set_log")
    c.add("option_sets_logged", CheckStatus.FAIL if problems else CheckStatus.PASS, True, "; ".join(problems[:5]), decisions=decisions)
    attempts = [e for e in evs if e.kind == "ruleset_violation_attempt"]
    c.add(
        "ruleset_violation_attempts",
        CheckStatus.WARN if attempts else CheckStatus.PASS,
        False,
        f"{len(attempts)} refused violation attempt(s) logged" if attempts else "",
    )


def _check_not_configured(c: _Ctx) -> None:
    a, evs = c.i.attempt, c.i.events
    if a is None or a.outcome is not AttemptOutcome.NOT_CONFIGURED:
        return
    credited = _milestones(evs or ())
    ok = not credited and not a.splits
    c.add("not_configured_credits_nothing", CheckStatus.PASS if ok else CheckStatus.FAIL, True, "" if ok else f"NOT_CONFIGURED run credited {credited or [s.milestone_id for s in a.splits]}")


def _check_world(c: _Ctx) -> None:
    w = c.i.world
    req = c.p.require_world_files
    if w is None:
        c.add("world_files", CheckStatus.UNAVAILABLE, req, "no world-file oracle")
        return
    c.add("world_files", CheckStatus.PASS, req)

    def flag(cid: str, good: bool | None, detail: str) -> None:
        if good is None:
            c.add(cid, CheckStatus.UNAVAILABLE, req, f"{detail}: unknown")
        else:
            c.add(cid, CheckStatus.PASS if good else CheckStatus.FAIL, req, "" if good else detail)

    declared = c.ruleset.difficulty.value if c.ruleset is not None else Difficulty.EASY.value
    flag("difficulty_declared", None if w.difficulty is None else w.difficulty == declared, f"difficulty is {w.difficulty}, declared {declared}")
    versions = {"world": w.version_name}
    rec = c.igt_record
    if rec is not None and rec.mc_version:
        versions["speedrunigt"] = rec.mc_version
    known = {k: v for k, v in versions.items() if v is not None}
    wrong = {k: v for k, v in known.items() if v != GAME_VERSION}
    if wrong:
        c.add("game_version", CheckStatus.FAIL, req, f"not {GAME_VERSION}: {wrong}", **known)
    elif w.version_name is None:
        c.add("game_version", CheckStatus.UNAVAILABLE, req, "level.dat Version.Name unknown", **known)
    else:
        c.add("game_version", CheckStatus.PASS, req, **known)
    observed = {k: getattr(w, k) for k in DEFAULT_WORLDGEN}
    off = {k: v for k, v in observed.items() if v is not None and v != DEFAULT_WORLDGEN[k]}
    unknown = [k for k, v in observed.items() if v is None]
    if off:
        c.add("default_worldgen", CheckStatus.FAIL, req, f"not default world generation: {off}", **observed)
    elif unknown:
        c.add("default_worldgen", CheckStatus.UNAVAILABLE, req, f"world generation settings unknown: {unknown}", **observed)
    else:
        c.add("default_worldgen", CheckStatus.PASS, req)
    flag("commands_disabled", None if w.allow_commands is None else not w.allow_commands, "allowCommands is set")
    flag("survival", None if w.game_type is None else w.game_type == "survival", f"game type is {w.game_type}")
    keep = w.game_rule_bool(RULE_KEEP_INVENTORY)
    flag("keep_inventory_off", None if keep is None else not keep, "keepInventory is on")
    flag("no_practice_mod", None if w.practice_marker is None else not w.practice_marker, "world carries the rsg-practice marker (cannot be certified)")
    if w.seed is None:
        c.add("seed_fresh", CheckStatus.UNAVAILABLE, req, "seed not readable")
    else:
        seed = str(w.seed)
        dup = seed in c.i.previous_seeds
        c.add("seed_fresh", CheckStatus.FAIL if dup else CheckStatus.PASS, req, "seed already played in this campaign" if dup else "", seed=seed)
    # completion evidence
    killed = w.dragon_killed
    if c.completed:
        flag("dragon_killed", killed, "level.dat DragonFight.DragonKilled is not set")
    elif killed:
        c.add("dragon_killed", CheckStatus.FAIL, req, "world shows the dragon killed but the attempt is not COMPLETED")
    else:
        c.add("dragon_killed", CheckStatus.SKIPPED, False, "attempt not completed")


def _check_player_and_progress(c: _Ctx) -> None:
    req = c.p.require_world_files
    if c.completed:
        seen = c.i.player.seen_credits if c.i.player is not None else None
        rec = c.igt_record
        evidence = [x for x in (seen, rec.is_completed if rec is not None else None) if x is not None]
        claimed = CREDITS_MILESTONE in _milestones(c.i.events or ())
        if not evidence:
            c.add("credits_reached", CheckStatus.UNAVAILABLE, req, "neither seenCredits nor a SpeedRunIGT completion flag is available")
        elif all(evidence) and claimed:
            c.add("credits_reached", CheckStatus.PASS, req)
        else:
            c.add("credits_reached", CheckStatus.FAIL, req, f"seenCredits={seen}, igt_completed={rec.is_completed if rec else None}, milestone_logged={claimed}")
    adv = c.i.advancements
    if adv is None:
        c.add("milestones_match_advancements", CheckStatus.UNAVAILABLE, req, "no advancements file")
    else:
        claimed = set(_milestones(c.i.events or ()))
        false_credit = [m for m, a in MILESTONE_ADVANCEMENTS.items() if m in claimed and not (adv.get(a) and adv[a].done)]
        missed = [m for m, a in MILESTONE_ADVANCEMENTS.items() if m not in claimed and adv.get(a) and adv[a].done]
        if false_credit:
            c.add("milestones_match_advancements", CheckStatus.FAIL, req, f"milestones credited without the world advancement: {false_credit}")
        elif missed:
            c.add("milestones_match_advancements", CheckStatus.WARN, False, f"advancements earned but never credited: {missed}")
        else:
            c.add("milestones_match_advancements", CheckStatus.PASS, req)
        if c.completed:
            k = adv.get(KILL_DRAGON_ADVANCEMENT)
            c.add("kill_dragon_advancement", CheckStatus.PASS if (k and k.done) else CheckStatus.FAIL, req, "" if (k and k.done) else "end/kill_dragon not done")
        created = parse_utc(c.i.manifest.created_utc) if c.i.manifest is not None else None
        if created is None:
            c.add("world_fresh", CheckStatus.UNAVAILABLE, req, "manifest creation time unknown")
        else:
            early = []
            for a in adv.values():
                for crit, ts in a.criteria.items():
                    t = parse_utc(ts)
                    if t is not None and (created - t).total_seconds() > c.p.clock_skew_s:
                        early.append(f"{a.id}#{crit}@{ts}")
            c.add("world_fresh", CheckStatus.FAIL if early else CheckStatus.PASS, req, f"criteria earned before the run started: {early[:3]}" if early else "")
    st = c.i.stats
    if st is None:
        c.add("deaths_recorded", CheckStatus.UNAVAILABLE, req, "no stats file")
        c.add("no_save_and_quit", CheckStatus.UNAVAILABLE, req, "no stats file")
        return
    logged = len([e for e in (c.i.events or ()) if e.kind == "death"])
    recorded = len(c.i.attempt.deaths) if c.i.attempt is not None else None
    world = st.custom(STAT_DEATHS) or 0
    ok = logged == world and (recorded is None or recorded == world)
    c.add("deaths_recorded", CheckStatus.PASS if ok else CheckStatus.FAIL, req, "" if ok else f"world stats {world} deaths, log {logged}, attempt {recorded}", world=world, logged=logged)
    leaves = st.custom(STAT_LEAVE_GAME) or 0
    ok = leaves <= c.p.max_leave_game
    c.add("no_save_and_quit", CheckStatus.PASS if ok else CheckStatus.FAIL, req, "" if ok else f"leave_game = {leaves}")


def _check_timing(c: _Ctx) -> None:
    a = c.i.attempt
    rec = c.igt_record
    req = c.p.require_igt_record
    if rec is None or rec.igt_seconds is None:
        c.add("official_igt", CheckStatus.UNAVAILABLE, req, "no SpeedRunIGT record")
    else:
        problems = []
        if rec.open_lan not in (None, False, 0):
            problems.append("SpeedRunIGT recorded Open to LAN")
        if rec.is_cheat_allowed:
            problems.append("SpeedRunIGT recorded cheats allowed")
        if a is not None and rec.is_completed is not None and rec.is_completed != (a.outcome is AttemptOutcome.COMPLETED):
            problems.append(f"SpeedRunIGT completion {rec.is_completed} vs attempt outcome {a.outcome.value}")
        c.add("official_igt", CheckStatus.FAIL if problems else CheckStatus.PASS, req, "; ".join(problems), igt_seconds=rec.igt_seconds)
        if a is not None:
            diff = abs(a.timing.igt_seconds - rec.igt_seconds)
            tol = c.p.igt_tolerance(rec.igt_seconds)
            c.add("agent_igt_estimate", CheckStatus.PASS if diff <= tol else CheckStatus.WARN, False, "" if diff <= tol else f"agent estimate off by {diff:.1f} s", diff_s=diff)
            cap_s = a.timing.igt_cap_minutes * 60.0
            over = rec.igt_seconds > cap_s
            if over == a.timing.over_cap:
                c.add("cap_consistent", CheckStatus.PASS, True)
            elif abs(rec.igt_seconds - cap_s) > tol:
                c.add("cap_consistent", CheckStatus.FAIL, True, f"official IGT {rec.igt_seconds:.1f} s gives over_cap={over}, attempt says {a.timing.over_cap}")
            else:  # an honest estimate on the cap boundary; apply_verification recomputes over_cap from the official IGT
                c.add("cap_consistent", CheckStatus.WARN, False, f"over_cap disagrees within {tol:.1f} s of the {cap_s:.0f} s cap; recomputed from the official IGT")
        if c.i.stats is not None and c.i.stats.custom(STAT_PLAY_TICKS) is not None:
            played = c.i.stats.custom(STAT_PLAY_TICKS) / TICKS_PER_SECOND  # type: ignore[operator]
            excess = played - rec.igt_seconds
            if excess > c.p.world_ticks_excess_tolerance_s:
                c.add("world_ticks_match_igt", CheckStatus.FAIL, c.p.require_world_files, f"world played {played:.1f} s but the run's IGT is {rec.igt_seconds:.1f} s: played before the run (not fresh)")
            elif abs(excess) <= c.p.world_ticks_tolerance_s:
                c.add("world_ticks_match_igt", CheckStatus.PASS, False)
            else:
                c.add("world_ticks_match_igt", CheckStatus.WARN, False, f"world played {played:.1f} s vs IGT {rec.igt_seconds:.1f} s")
    tl = c.i.evaluator_report.timeline if c.i.evaluator_report is not None else None
    req_s = c.p.require_state_output
    if tl is None:
        c.add("evaluator_pauses", CheckStatus.UNAVAILABLE, req_s, "no State Output timeline")
        c.add("no_world_exit", CheckStatus.UNAVAILABLE, req_s, "no State Output timeline")
    else:
        c.add("no_world_exit", CheckStatus.PASS if tl.world_exits == 0 else CheckStatus.FAIL, req_s, "" if tl.world_exits == 0 else f"left the world {tl.world_exits} time(s) during the run")
        if a is not None:
            problems = []
            if tl.pause_count > a.timing.pause_count + c.p.pause_count_tolerance:
                problems.append(f"evaluator saw {tl.pause_count} pauses, agent logged {a.timing.pause_count}")
            status = CheckStatus.FAIL if problems else CheckStatus.PASS
            if not problems and tl.pause_count < a.timing.pause_count:
                status = CheckStatus.WARN
                problems.append(f"agent logged {a.timing.pause_count} pauses, evaluator saw {tl.pause_count}")
            c.add("evaluator_pauses", status, req_s, "; ".join(problems), evaluator=tl.pause_count, agent=a.timing.pause_count)
    if a is not None and a.timing_tier == TimingTier.REALTIME.value:
        problems = []
        if a.timing.pause_count > 0 or a.timing.paused_seconds > 0:
            problems.append(f"attempt records {a.timing.pause_count} pause(s), {a.timing.paused_seconds:.1f} s paused")
        logged = [e.seq for e in (c.i.events or ()) if e.kind == PAUSE_STARTED_KIND]
        if logged:
            problems.append(f"{len(logged)} pause_started event(s) in the log")
        if tl is not None and tl.pause_count > 0:
            problems.append(f"the evaluator saw {tl.pause_count} pause(s) (world-load pause excluded)")
        c.add("realtime_no_pauses", CheckStatus.FAIL if problems else CheckStatus.PASS, True, "; ".join(problems))
    if a is not None and rec is not None and rec.igt_seconds is not None:
        paused = tl.paused_seconds if tl is not None else a.timing.paused_seconds
        applies, retimed = retimed_igt_seconds(rec.igt_seconds, paused, a.timing.retime_threshold_minutes)
        c.add("retime", CheckStatus.PASS, False, "retime applies" if applies else "", applies=applies, retimed_igt_seconds=retimed)


def _check_video(c: _Ctx) -> None:
    req = c.p.require_video
    v = c.i.video
    if v is None:
        c.add("video_full_duration", CheckStatus.UNAVAILABLE, req, "no video recording")
        return
    walls = [e.wall for e in (c.i.events or ()) if e.wall is not None]
    span = (max(walls) - min(walls)) if len(walls) >= 2 else (c.i.attempt.timing.rta_seconds if c.i.attempt is not None else None)
    if span is None:
        c.add("video_full_duration", CheckStatus.UNAVAILABLE, req, "no log span to compare against")
        return
    ok = v.duration_s + c.p.video_tolerance_s >= span
    c.add("video_full_duration", CheckStatus.PASS if ok else CheckStatus.FAIL, req, "" if ok else f"video {v.duration_s:.1f} s shorter than the log span {span:.1f} s", video_s=v.duration_s, span_s=span)


def _check_sink(c: _Ctx) -> None:
    req = c.p.require_sink_chain
    probs = c.i.sink_chain_problems
    if probs is None:
        c.add("evaluator_sink_chain", CheckStatus.UNAVAILABLE, req, "evaluator sink not checked")
    else:
        c.add("evaluator_sink_chain", CheckStatus.FAIL if probs else CheckStatus.PASS, req, "; ".join(probs[:3]))
    rep = c.i.evaluator_report
    want = c.i.expected_run_id or (c.i.manifest.run_id if c.i.manifest is not None else None)
    if rep is not None and want is not None:
        ok = rep.run_id == want
        c.add("evaluator_run_id", CheckStatus.PASS if ok else CheckStatus.FAIL, True, "" if ok else f"evaluator scored {rep.run_id!r}, verifying {want!r}")
    _check_isolation(c)


def _within(path: str, roots: Sequence[str]) -> bool:
    p = Path(path).expanduser().resolve()
    for r in roots:
        root = Path(r).expanduser().resolve()
        if p == root or p.is_relative_to(root):
            return True
    return False


def _check_isolation(c: _Ctx) -> None:
    """The during-run evaluator held a filesystem guard over the agent's run log."""
    req = c.p.require_evaluator_isolation
    rep = c.i.evaluator_report
    if rep is None:
        c.add("evaluator_isolation", CheckStatus.UNAVAILABLE, req, "no evaluator report")
        return
    if not rep.guards:
        c.add("evaluator_isolation", CheckStatus.UNAVAILABLE, req, "the evaluator report lists no process guards")
        return
    roots = [str(r) for r in (rep.guards.get("fs_guard_roots") or [])]
    if not roots:
        c.add("evaluator_isolation", CheckStatus.FAIL, req, "the evaluator ran without a filesystem guard on the agent's run log", guards=rep.guards)
    elif c.i.agent_run_log_dir is not None and not _within(c.i.agent_run_log_dir, roots):
        c.add("evaluator_isolation", CheckStatus.FAIL, req, f"run log {c.i.agent_run_log_dir} was not under the evaluator's guard {roots}", roots=roots)
    else:
        c.add("evaluator_isolation", CheckStatus.PASS, req, roots=roots)


CHECKS: tuple[Callable[[_Ctx], None], ...] = (
    _check_manifest,
    _check_event_log,
    _check_option_sets,
    _check_not_configured,
    _check_world,
    _check_player_and_progress,
    _check_timing,
    _check_video,
    _check_sink,
)


def verify_run(inputs: VerifyInputs, policy: VerifyPolicy | None = None) -> VerifyReport:
    """Run every cross-check and derive the verdict (see module docstring)."""
    ctx = _Ctx(inputs, policy or VerifyPolicy())
    for check in CHECKS:
        check(ctx)
    required = [ch for ch in ctx.checks if ch.required]
    if any(ch.status is CheckStatus.FAIL for ch in ctx.checks if ch.required):
        verified: bool | None = False
    elif any(ch.status is CheckStatus.UNAVAILABLE for ch in required):
        verified = None
    else:
        verified = True
    rec = ctx.igt_record
    return VerifyReport(
        run_id=inputs.expected_run_id or (inputs.attempt.run_id if inputs.attempt is not None else (inputs.manifest.run_id if inputs.manifest else None)),
        verified=verified,
        checks=tuple(ctx.checks),
        seed=str(inputs.world.seed) if inputs.world is not None and inputs.world.seed is not None else None,
        official_igt_seconds=rec.igt_seconds if rec is not None else None,
    )


def apply_verification(attempt: AttemptRecord, report: VerifyReport, *, igt_record: SpeedRunIgtRecord | None = None, paused_seconds: float | None = None) -> AttemptRecord:
    """The evaluated attempt: seed and verdict filled, official IGT substituted when available.

    The agent's own IGT estimate is kept in ``notes`` so both figures stay published.
    """
    update: dict[str, Any] = {"verified": report.verified}
    if report.seed is not None:
        update["seed"] = report.seed
    if igt_record is not None and igt_record.igt_seconds is not None:
        t = attempt.timing
        paused = t.paused_seconds if paused_seconds is None else paused_seconds
        applies, retimed = retimed_igt_seconds(igt_record.igt_seconds, paused, t.retime_threshold_minutes)
        timing = t.model_copy(
            update={
                "igt_seconds": igt_record.igt_seconds,
                "igt_source": "speedrunigt_record",
                "rta_seconds": igt_record.rta_seconds if igt_record.rta_seconds is not None else t.rta_seconds,
                "retime_applies": applies,
                "retimed_igt_seconds": retimed,
                "over_cap": igt_record.igt_seconds > t.igt_cap_minutes * 60.0,
            }
        )
        update["timing"] = timing
        note = f"agent_igt_estimate_s={t.igt_seconds:.3f} ({t.igt_source})"
        update["notes"] = f"{attempt.notes}; {note}" if attempt.notes else note
    return attempt.model_copy(update=update)


def render_checks(checks: Iterable[CheckResult]) -> list[Mapping[str, Any]]:
    return [{"id": c.id, "status": c.status.value, "required": c.required, "detail": c.detail} for c in checks]
