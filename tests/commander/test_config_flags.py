"""CommanderConfig flag shape: env names derived from the fields, flags OFF by default (cleanup B-3)."""

from __future__ import annotations

from pathlib import Path

from rsg.commander.config import ON_BY_DEFAULT, CommanderConfig, env_overrides, load_config

# The environment variables the hand-written env_overrides read before cleanup B-3: each must still parse the same way.
LEGACY_BOOL = ("API_ENABLED", "SPATIAL_MEMORY", "SEARCH_POLICY", "PROGRESSION_CONTEXT", "OBJECTIVE_TREE", "SOUND_BLOCK", "CLEAN_INVENTORY",
               # the early-game study flags (docs/STUDY_EARLY_GAME.md, 2026-10-08 [study-early]): all OFF
               "CODED_RESULTS", "RESUMABLE_SKILLS", "PROGRESS_STOP", "COLLECT_LOOP", "PENDING_DROPS", "LAYERED_STUCK", "INCIDENT_CAPTURE",
               "ROUTE_GUIDE",  # the written route guide (2026-10-11)
               "LOCKSTEP")  # lockstep game time (2026-10-18)
LEGACY_STR = {"PROVIDER": "anthropic", "WIRE_FORM": "typed", "API_KEY_ENV": "MY_KEY", "GRANULARITY": "direct2", "CONTROL": "advisory"}


def test_every_legacy_env_name_still_parses() -> None:
    for name in LEGACY_BOOL:
        for raw, want in (("1", True), (" on ", True), ("yes", True), ("0", False), ("off", False)):
            assert env_overrides({f"RSG__COMMANDER__{name}": raw}) == {name.lower(): want}
    for name, value in LEGACY_STR.items():
        assert env_overrides({f"RSG__COMMANDER__{name}": f" {value} "}) == {name.lower(): value}
    assert env_overrides({"RSG__COMMANDER__JSON": '{"checkin": {"cadence_s": 4}, "api_enabled": true}'}) == {"checkin": {"cadence_s": 4}}
    assert env_overrides({"RSG__COMMANDER__JSON": "not json", "OTHER": "1"}) == {}


def test_env_reads_exactly_the_off_flags_and_string_settings() -> None:
    names = {"RSG__COMMANDER__" + n: "1" for n in CommanderConfig.model_fields}
    read = set(env_overrides({k.upper(): v for k, v in names.items()}))
    assert read == {n.lower() for n in LEGACY_BOOL} | {n.lower() for n in LEGACY_STR}, read
    # numbers, nested sections, ON-by-default knobs and the runner-set goal go through RSG__COMMANDER__JSON or overrides
    assert not read & (set(ON_BY_DEFAULT) | {"segment_goal", "max_steps", "checkin", "advisory"})


def test_every_bool_flag_is_off_by_default_except_the_documented_knobs() -> None:
    c = load_config(path=Path("/nonexistent"), env={})
    on = {n for n, f in CommanderConfig.model_fields.items() if f.annotation is bool and getattr(c, n)}
    assert on == set(ON_BY_DEFAULT), on
    assert c.control == "guarded" and c.granularity == "program" and not c.api_enabled


def test_study_flags_are_off_and_their_settings_are_nested() -> None:
    from rsg.commander.config import STUDY_FLAGS

    c = load_config(path=Path("/nonexistent"), env={})
    assert len(STUDY_FLAGS) == 7 and not any(getattr(c, n) for n in STUDY_FLAGS) and c.study_flags() == frozenset()
    assert {n.lower() for n in LEGACY_BOOL} >= set(STUDY_FLAGS)
    on = load_config(path=Path("/nonexistent"), env={"RSG__COMMANDER__CODED_RESULTS": "1", "RSG__COMMANDER__JSON": '{"progress": {"fruitless_max": 3}}'})
    assert on.study_flags() == {"coded_results"} and on.progress.fruitless_max == 3
    assert (c.progress.fruitless_max, c.progress.break_slack, c.resume.max_move_b, c.resume.max_age_s, c.stuck.route_no_nearer) == (5, 4, 16.0, 120.0, 3)
