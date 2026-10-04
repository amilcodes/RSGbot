"""Offline lesson review: list run-loop candidates, confirm, promote and expire lessons.

This is the reviewer half of the lesson loop (the run loop may only write candidates that
expire at run end; see rsg.core.knowledge.LessonStore). It runs only in a REVIEWER process
of an OFFLINE_SIM ruleset (``rsg lessons ...`` spawns one; ``python -m rsg.knowledge.promote``
installs one), and the ruleset import guard refuses this module in a ruleset AGENT process.

Rules (safe-completion report, self-written notes paragraph; knowledge evidence section 7):

* a lesson is confirmed only with new evidence from a new episode: every confirmation names
  its episode (``run_index``, mandatory), which must differ from the episode that wrote the
  lesson (the single loss itself) and from every episode that already confirmed it. The
  episode is recorded on the lesson as an ``episode:<run_index>:<evidence ref>`` evidence
  reference (the core Lesson model has no episode list), and a ``runs/<run_id>/`` path in the
  reference must not name the creating run or an already-confirming run either;
* promotion into a gate or test needs two *distinct* confirming episodes or a scripted test
  that exists in the repository (``tests/<path>.py[::node]``), and names the gate / test it
  became; a ``risk.<field>`` target must be a bounded RiskPolicy field and match the lesson's
  own ``risk_field`` (kind ``risk_setting`` only);
* lessons written after a single loss carry an expiry and lapse unless renewed;
* risk settings stay bounded numbers (enforced by the core Lesson model);
* a lesson whose text re-states a rejected claim can never be confirmed or promoted.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Sequence

from rsg.core.config import PROJECT_ROOT, Settings
from rsg.core.directive import RiskPolicy
from rsg.core.errors import RsgError, RulesetViolation
from rsg.core.knowledge import (
    Lesson,
    LessonStatus,
    LessonStore,
    RejectedClaim,
    lint_text_against_rejected_claims,
    load_rejected_claims,
)
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, active_ruleset, install_ruleset

PROMOTION_TARGET_RE = re.compile(r"^(gate\.[a-z0-9_.]+|risk\.[a-z0-9_]+|tests/[\w./-]+(::[\w\[\]-]+)*)$")
"""What a promoted lesson may become: a gate id, a bounded risk-policy field, or a test node."""

SCRIPTED_TEST_RE = re.compile(r"^tests/(?:[\w-]+/)*[\w-]+\.py(?:::[\w\[\]-]+)*$")
"""A scripted test reference: ``tests/<path>.py`` optionally followed by ``::Class::test_node[param]``."""

EPISODE_REF_RE = re.compile(r"^episode:(\d+):(.+)$", re.DOTALL)
RUN_PATH_RE = re.compile(r"(?:^|/)runs/([^/#\s]+)/")


def confirming_episodes(lesson: Lesson) -> tuple[int, ...]:
    """Distinct run indices recorded by :meth:`ReviewSession.confirm` (``episode:<n>:`` refs), sorted."""
    out = {int(m.group(1)) for r in lesson.evidence_refs if (m := EPISODE_REF_RE.match(r))}
    return tuple(sorted(out))


def _strip_episode(ref: str) -> str:
    m = EPISODE_REF_RE.match(ref)
    return m.group(2) if m else ref


def _run_id_of(ref: str) -> str | None:
    m = RUN_PATH_RE.search(_strip_episode(ref))
    return m.group(1) if m else None


def check_scripted_test(ref: str, repo_root: Path | str = PROJECT_ROOT) -> str:
    """Return ``ref`` when it names an existing test file (and node, when given); refuse otherwise.

    The node check is static: each ``::`` segment (parameters stripped) must be defined in the
    file as ``def <name>`` / ``async def <name>`` / ``class <name>``. Whether the test passes is
    for CI to show; this only stops a made-up reference from standing in for evidence.
    """
    if not SCRIPTED_TEST_RE.match(ref) or ".." in ref.split("::", 1)[0].split("/"):
        raise PromotionRefused(f"scripted test {ref!r} must look like tests/<path>.py[::node]")
    root = Path(repo_root).resolve()
    rel, *nodes = ref.split("::")
    path = (root / rel).resolve()
    if root not in path.parents or not path.is_file():
        raise PromotionRefused(f"scripted test file {rel} does not exist under {root}")
    text = path.read_text(encoding="utf-8")
    for node in nodes:
        name = node.split("[", 1)[0]
        if not re.search(rf"^\s*(?:async\s+def|def|class)\s+{re.escape(name)}\b", text, re.MULTILINE):
            raise PromotionRefused(f"scripted test node {name!r} is not defined in {rel}")
    return ref


class PromotionRefused(RsgError):
    """A review action broke the lesson rules (missing evidence, too few confirmations, lint hit ...)."""


def require_offline_reviewer(ruleset: Ruleset | None = None) -> Ruleset:
    """The installed (or given) ruleset must be OFFLINE_SIM / REVIEWER; anything else is refused."""
    rs = ruleset or active_ruleset()
    if rs is None:
        raise RulesetViolation("lesson review needs an installed OFFLINE_SIM / REVIEWER ruleset")
    if rs.mode is not RunMode.OFFLINE_SIM or rs.role is not ProcessRole.REVIEWER:
        raise RulesetViolation(f"lesson review is offline only (got {rs.mode.value} / {rs.role.value})")
    return rs


class ReviewSession:
    """Reviewer operations over one lesson directory, with REVIEWER capability tokens."""

    def __init__(
        self,
        root: Path | str,
        ruleset: Ruleset | None = None,
        *,
        claims: Sequence[RejectedClaim] | None = None,
        repo_root: Path | str = PROJECT_ROOT,
    ) -> None:
        rs = require_offline_reviewer(ruleset)
        self.root = Path(root)
        self.repo_root = Path(repo_root)
        self.store = LessonStore(self.root, rs.require(Channel.LESSONS_READ), rs.require(Channel.LESSON_PROMOTE))
        self.claims = list(claims) if claims is not None else load_rejected_claims()

    # -- reading ------------------------------------------------------------------------------------------
    def lessons(self, status: LessonStatus | str | None = None) -> list[Lesson]:
        out = self.store.all()
        if status is not None:
            out = [l for l in out if l.status is LessonStatus(status)]
        return out

    def candidates(self, run_id: str | None = None) -> list[Lesson]:
        """Run-loop candidates waiting for review (optionally of one run)."""
        return [l for l in self.lessons(LessonStatus.CANDIDATE) if run_id is None or l.created_run == run_id]

    def show(self, lesson_id: str) -> Lesson:
        return self.store.get(lesson_id)

    # -- writing ------------------------------------------------------------------------------------------
    def _lint(self, lesson: Lesson) -> None:
        hits = lint_text_against_rejected_claims(lesson.text, self.claims)
        if hits:
            raise PromotionRefused(f"lesson {lesson.id} re-states rejected claims {hits}; reject it instead")

    def confirm(
        self,
        lesson_id: str,
        evidence_ref: str,
        *,
        run_index: int,
        run_id: str | None = None,
        single_loss: bool | None = None,
    ) -> Lesson:
        """Add one confirming episode (``run_index``, mandatory) with new evidence.

        Refused when the evidence is already on the lesson, when the episode is the one that
        wrote the lesson or one that already confirmed it, or when the evidence path
        (``runs/<run_id>/...``) or ``run_id`` names the creating run or an already-confirming run.
        """
        lesson = self.store.get(lesson_id)
        if lesson.status in (LessonStatus.EXPIRED, LessonStatus.REJECTED):
            raise PromotionRefused(f"lesson {lesson_id} is {lesson.status.value}; it cannot be confirmed")
        if not isinstance(run_index, int) or isinstance(run_index, bool) or run_index < 0:
            raise PromotionRefused("a confirmation must name its episode (run_index >= 0)")
        ref = evidence_ref.strip()
        if not ref:
            raise PromotionRefused("a confirmation needs an evidence reference (run log line, recording, test)")
        if EPISODE_REF_RE.match(ref):
            raise PromotionRefused("pass the plain evidence reference; the episode prefix is added by the review")
        if ref in {_strip_episode(r) for r in lesson.evidence_refs}:
            raise PromotionRefused(f"evidence {ref!r} is already on lesson {lesson_id}")
        if lesson.created_run_index is not None and run_index == lesson.created_run_index:
            raise PromotionRefused(f"run {run_index} wrote lesson {lesson_id}; a confirmation needs another episode")
        if run_index in confirming_episodes(lesson):
            raise PromotionRefused(f"run {run_index} already confirmed lesson {lesson_id}; a second episode is needed")
        ref_run = run_id or _run_id_of(ref)
        if ref_run is not None:
            if ref_run == lesson.created_run:
                raise PromotionRefused(f"evidence from run {ref_run} is the run that wrote lesson {lesson_id}")
            confirmed_runs = {_run_id_of(r) for r in lesson.evidence_refs if EPISODE_REF_RE.match(r)}
            if ref_run in confirmed_runs:
                raise PromotionRefused(f"run {ref_run} already confirmed lesson {lesson_id}; a second episode is needed")
        self._lint(lesson)
        stored = f"episode:{run_index}:{ref}"
        return self.store.confirm(lesson_id, stored, run_index=run_index, single_loss=single_loss)

    def promote(self, lesson_id: str, target_id: str, *, scripted_test_ref: str | None = None) -> Lesson:
        """Promote into a gate / risk field / test: needs two distinct confirming episodes or a real scripted test."""
        lesson = self.store.get(lesson_id)
        if lesson.status in (LessonStatus.EXPIRED, LessonStatus.REJECTED):
            raise PromotionRefused(f"lesson {lesson_id} is {lesson.status.value}; it cannot be promoted")
        if not PROMOTION_TARGET_RE.match(target_id):
            raise PromotionRefused(f"promotion target {target_id!r} must be gate.<id>, risk.<field> or tests/<path>")
        if target_id.startswith("risk."):
            field = target_id[len("risk.") :]
            if field not in RiskPolicy.bounds():
                raise PromotionRefused(f"{field!r} is not a RiskPolicy field")
            if lesson.kind != "risk_setting" or lesson.risk_field != field:
                raise PromotionRefused(
                    f"only a risk_setting lesson for {field!r} can become risk.{field} (lesson {lesson_id} is "
                    f"{lesson.kind}, risk_field={lesson.risk_field!r})"
                )
        elif target_id.startswith("tests/"):
            check_scripted_test(target_id, self.repo_root)
        test_ref = scripted_test_ref or lesson.scripted_test_ref
        if test_ref:
            check_scripted_test(test_ref, self.repo_root)
        episodes = confirming_episodes(lesson)
        if len(episodes) < 2 and not test_ref:
            raise PromotionRefused(
                f"lesson {lesson_id} has {len(episodes)} distinct confirming episode(s); promotion needs two or a scripted test"
            )
        self._lint(lesson)
        return self.store.promote(lesson_id, target_id, scripted_test_ref=scripted_test_ref)

    def expire(self, lesson_id: str) -> Lesson:
        return self.store.expire(lesson_id)

    def close_run(self, run_id: str) -> list[Lesson]:
        """End of a run: every candidate it wrote that was not confirmed expires."""
        return [self.store.expire(l.id) for l in self.candidates(run_id)]

    def expire_stale(self, current_run_index: int) -> list[Lesson]:
        """Expire confirmed / promoted lessons whose expiry passed (single-loss lessons not renewed)."""
        out: list[Lesson] = []
        for l in self.lessons():
            if l.status in (LessonStatus.CONFIRMED, LessonStatus.PROMOTED) and l.expired(current_run_index):
                out.append(self.store.expire(l.id))
        return out

    def report(self) -> str:
        counts: dict[str, int] = {}
        for l in self.lessons():
            counts[l.status.value] = counts.get(l.status.value, 0) + 1
        lines = ["lessons: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none")]
        for l in self.lessons(LessonStatus.CONFIRMED):
            eps = ",".join(str(e) for e in confirming_episodes(l)) or "none"
            lines.append(f"  confirmed {l.id} episodes={eps} (promotable: {len(confirming_episodes(l)) >= 2})")
        for l in self.candidates():
            lines.append(f"  candidate {l.id} run={l.created_run} kind={l.kind}: {l.text}")
            lines += [f"    evidence {e}" for e in l.evidence_refs]
        return "\n".join(lines)


def _dump(lesson: Lesson) -> str:
    return json.dumps(lesson.model_dump(mode="json"), sort_keys=True)


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m rsg.knowledge.promote <command> ...`` (REVIEWER process; installs the ruleset if none)."""
    parser = argparse.ArgumentParser(prog="rsg.knowledge.promote", description="Offline lesson review (REVIEWER role).")
    parser.add_argument("--config", default=None, help="rsg.yaml path (default: RSG_CONFIG or ./rsg.yaml)")
    parser.add_argument("--root", default=None, help="lesson directory (default: paths.lessons_dir)")
    sub = parser.add_subparsers(dest="command", required=True)
    p_list = sub.add_parser("list", help="list lessons")
    p_list.add_argument("--status", default=None, choices=[s.value for s in LessonStatus])
    p_list.add_argument("--run", default=None, help="only candidates of this run id")
    sub.add_parser("report", help="counts and pending candidates")
    p_show = sub.add_parser("show")
    p_show.add_argument("lesson_id")
    p_conf = sub.add_parser("confirm")
    p_conf.add_argument("lesson_id")
    p_conf.add_argument("evidence_ref")
    p_conf.add_argument("--run-index", type=int, required=True, help="index of the confirming episode (run)")
    p_conf.add_argument("--run-id", default=None, help="id of the confirming run (default: from a runs/<id>/ evidence path)")
    p_conf.add_argument("--single-loss", action="store_true")
    p_prom = sub.add_parser("promote")
    p_prom.add_argument("lesson_id")
    p_prom.add_argument("target_id", help="gate.<id>, risk.<field> or tests/<path>")
    p_prom.add_argument("--scripted-test", default=None)
    p_exp = sub.add_parser("expire")
    p_exp.add_argument("lesson_id")
    p_close = sub.add_parser("close-run")
    p_close.add_argument("run_id")
    p_stale = sub.add_parser("expire-stale")
    p_stale.add_argument("current_run_index", type=int)
    args = parser.parse_args(argv)

    settings = Settings.load(args.config)
    rs = active_ruleset() or install_ruleset(Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.REVIEWER, run_id="lesson-review"))
    session = ReviewSession(args.root or settings.paths.lessons_dir, rs)
    out = sys.stdout
    try:
        if args.command == "list":
            rows = session.candidates(args.run) if args.run else session.lessons(args.status)
            for l in rows:
                out.write(f"{l.id}\t{l.status.value}\tx{l.confirmations}\t{l.kind}\t{l.text}\n")
        elif args.command == "report":
            out.write(session.report() + "\n")
        elif args.command == "show":
            out.write(_dump(session.show(args.lesson_id)) + "\n")
        elif args.command == "confirm":
            confirmed = session.confirm(
                args.lesson_id,
                args.evidence_ref,
                run_index=args.run_index,
                run_id=args.run_id,
                single_loss=args.single_loss or None,
            )
            out.write(_dump(confirmed) + "\n")
        elif args.command == "promote":
            out.write(_dump(session.promote(args.lesson_id, args.target_id, scripted_test_ref=args.scripted_test)) + "\n")
        elif args.command == "expire":
            out.write(_dump(session.expire(args.lesson_id)) + "\n")
        elif args.command == "close-run":
            for l in session.close_run(args.run_id):
                out.write(f"expired {l.id}\n")
        elif args.command == "expire-stale":
            for l in session.expire_stale(args.current_run_index):
                out.write(f"expired {l.id}\n")
    except (PromotionRefused, FileNotFoundError) as exc:
        sys.stderr.write(f"refused: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI shim
    raise SystemExit(main())
