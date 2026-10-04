"""rsg.eval (M19): campaigns, the evaluator process, the post-run oracle, verify-run,
attribution, ablations, the bastion-finder field test and reports.

The agent may never import this package (``rsg.eval`` is on the AGENT import denylist in
ruleset runs). It runs in the EVALUATOR role (a separate OS process beside a ruleset
run, then EVAL_POSTRUN after termination), in VALIDATION (scenario scoring with the
practice-mod oracle) and offline (reports).

    benchmarks.py   typed view of rsg/core/data/benchmarks.yaml (pass bars, Elo bands, death prior ...)
    sources.py      OracleSource: pluggable ground truth (world files, the rsg-practice oracle, fixtures)
    oracle.py       WorldFileOracle: level.dat / player / advancements / stats / region structure starts (nbtlib)
    logs.py         RunArtifactReader (RUN_LOG_READ): agent event log, manifest, attempt record
    evaluator.py    State Output, SpeedRunIGT record, write-only hash-chained sink, OBS hook, EvaluatorSession
    process.py      ``python -m rsg.eval during|postrun``; evaluate_postrun
    verify_run.py   cross-checks of log vs world vs evaluator vs hashes vs video
    campaign.py     CampaignSpec, Campaign ledger, pass-bar evaluation, seed-selection accounting
    attribution.py  splits vs the MCSR Elo-band table; deaths vs the MCSR prior
    ablations.py    arbiter / knowledge / pause / perception-ladder matrices
    field_tests.py  the bastion-finder field test (B2)
    scenarios.py    set-piece / scenario scoring after retries (B3)
    reports.py      Markdown and JSON reports, RULESET.md, the six-build checklist
    stats.py        Wilson intervals, exact binomial and Fisher tests, quantiles
    testing.py      synthetic NBT worlds, fixture oracles, agent-artefact builders (tests only)
"""

from .ablations import AblationCell, AblationMatrix, AblationResults, CellOverrides, cell_overrides, evaluate_matrix
from .attribution import DeathAttribution, SegmentComparison, attribute_deaths, campaign_split_comparison, compare_segments
from .benchmarks import Benchmarks, PassBar
from .benchmarks import load as load_benchmarks
from .campaign import BarKind, Campaign, CampaignSpec, PassBarResult, PassBarStatus, SeedSelectionAccounting, campaign_ruleset, evaluate_pass_bar
from .errors import CampaignIntegrityError, OracleFeatureUnavailable, RegimeMixError, SinkTampered, WorldFileError
from .evaluator import (
    EvaluatorReport,
    EvaluatorSession,
    GameState,
    ObsVideoHook,
    SinkReader,
    SpeedRunIgtRecord,
    SpeedRunIgtRecordReader,
    StateOutputReader,
    VideoProbe,
    WriteOnlyResultSink,
    verify_sink_chain,
)
from .field_tests import BastionFinderTrial, BearingClaim, FieldTestConfig, FieldTestResult, run_bastion_finder_field_test, score_trial
from .logs import LoggedEvent, RunArtifactReader
from .oracle import WorldFileOracle
from .process import EXIT_ERROR, EXIT_REJECTED, EXIT_SINK_TAMPERED, EXIT_UNVERIFIABLE, EXIT_VERIFIED, evaluate_postrun, evaluator_command, postrun_command
from .reports import BuildStatus, CampaignReport, build_campaign_report, render_campaign_markdown, six_build_checklist, write_report_bundle
from .scenarios import ScenarioScore, score_scenarios
from .sources import (
    BastionType,
    OracleFeature,
    OracleOrigin,
    OracleSource,
    PracticeOracleCaller,
    PracticeOracleSource,
    StructureCoverage,
    StructureKind,
    StructureQuery,
    StructureTruth,
    WorldTruth,
)
from .verify_run import CheckStatus, VerifyInputs, VerifyPolicy, VerifyReport, apply_verification, declaration_hash, verify_run

__all__ = [
    "EXIT_ERROR",
    "EXIT_REJECTED",
    "EXIT_SINK_TAMPERED",
    "EXIT_UNVERIFIABLE",
    "EXIT_VERIFIED",
    "AblationCell",
    "AblationMatrix",
    "AblationResults",
    "BastionFinderTrial",
    "BarKind",
    "BastionType",
    "BearingClaim",
    "Benchmarks",
    "BuildStatus",
    "Campaign",
    "CampaignIntegrityError",
    "CampaignReport",
    "CampaignSpec",
    "CellOverrides",
    "CheckStatus",
    "DeathAttribution",
    "EvaluatorReport",
    "EvaluatorSession",
    "FieldTestConfig",
    "FieldTestResult",
    "GameState",
    "LoggedEvent",
    "ObsVideoHook",
    "OracleFeature",
    "OracleFeatureUnavailable",
    "OracleOrigin",
    "OracleSource",
    "PassBar",
    "PassBarResult",
    "PassBarStatus",
    "PracticeOracleCaller",
    "PracticeOracleSource",
    "RegimeMixError",
    "RunArtifactReader",
    "ScenarioScore",
    "SeedSelectionAccounting",
    "SegmentComparison",
    "SinkReader",
    "SinkTampered",
    "SpeedRunIgtRecord",
    "SpeedRunIgtRecordReader",
    "StateOutputReader",
    "StructureCoverage",
    "StructureKind",
    "StructureQuery",
    "StructureTruth",
    "VerifyInputs",
    "VerifyPolicy",
    "VerifyReport",
    "VideoProbe",
    "WorldFileError",
    "WorldFileOracle",
    "WorldTruth",
    "WriteOnlyResultSink",
    "apply_verification",
    "attribute_deaths",
    "build_campaign_report",
    "campaign_ruleset",
    "campaign_split_comparison",
    "cell_overrides",
    "compare_segments",
    "declaration_hash",
    "evaluate_matrix",
    "evaluate_pass_bar",
    "evaluate_postrun",
    "evaluator_command",
    "load_benchmarks",
    "postrun_command",
    "render_campaign_markdown",
    "run_bastion_finder_field_test",
    "score_scenarios",
    "score_trial",
    "six_build_checklist",
    "verify_run",
    "verify_sink_chain",
    "write_report_bundle",
]
