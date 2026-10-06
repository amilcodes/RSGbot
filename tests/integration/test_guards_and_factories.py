"""Acceptance tests 5 and 6: ``--body state`` with a ruleset run is refused, and every registry
factory imports in its allowed mode but is refused by the guards in a ruleset AGENT process."""

import json
import subprocess
import sys
import textwrap

import pytest

from rsg.core.errors import RulesetViolation
from rsg.core.registry import ALLOWED_BODIES, ARBITER_FACTORY, BODY_FACTORIES, STRATEGIST_FACTORY, body_factory, load_factory
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.runner.wiring import RunOptions, check_cli_body_policy, run_agent


@pytest.mark.parametrize("body", ["state", "sim", "hybrid"])
async def test_ruleset_run_refuses_non_pixel_bodies(body):
    with pytest.raises(RulesetViolation):
        check_cli_body_policy("ruleset", body)
    with pytest.raises(RulesetViolation):  # before any settings, directory or process guard
        await run_agent(RunOptions(mode="ruleset", body=body, run_id="refused"))


def _allowed_mode(kind: str) -> RunMode:
    return next(m for m, kinds in ALLOWED_BODIES.items() if kind in kinds)


@pytest.mark.parametrize("kind", sorted(BODY_FACTORIES))
def test_each_body_factory_imports_in_its_allowed_mode(kind):
    mode = _allowed_mode(kind)
    role = {RunMode.OFFLINE_SIM: ProcessRole.AGENT, RunMode.REHEARSAL: ProcessRole.AGENT, RunMode.TRAINING: ProcessRole.TRAINER}.get(mode, ProcessRole.AGENT)
    rs = Ruleset.for_mode(mode, role, run_id=f"fac-{kind}")
    fn = body_factory(kind, rs)
    assert callable(fn) and fn.__name__ == f"build_{kind}_body"


def test_arbiter_and_strategist_factories_import():
    assert callable(load_factory(ARBITER_FACTORY))
    assert callable(load_factory(STRATEGIST_FACTORY))


CHILD = textwrap.dedent(
    """
    import json, sys, tempfile
    from rsg.core.errors import PrivilegedImportForbidden, RulesetViolation
    from rsg.core.guards import install_process_guards
    from rsg.core.registry import ARBITER_FACTORY, BODY_FACTORIES, STRATEGIST_FACTORY, body_factory, load_factory
    from rsg.core.ruleset import Ruleset, TimingTier, install_ruleset
    import rsg.runner, rsg.cli  # the runner is loaded before the guards, as in `rsg run`

    game = tempfile.mkdtemp()
    rs = install_ruleset(Ruleset.ruleset_run(TimingTier.PAUSE, run_id="guarded"))
    install_process_guards(rs, forbidden_roots=[game])
    out = {}
    for kind, spec in BODY_FACTORIES.items():
        try:
            body_factory(kind, rs)
            out[kind + ".policy"] = "allowed"
        except RulesetViolation:
            out[kind + ".policy"] = "refused"
        try:
            load_factory(spec)
            out[kind + ".import"] = "imported"
        except PrivilegedImportForbidden:
            out[kind + ".import"] = "refused"
    for name, spec in (("arbiter", ARBITER_FACTORY), ("strategist", STRATEGIST_FACTORY)):
        load_factory(spec)
        out[name] = "imported"
    for mod in ("rsg.eval", "rsg.validation", "rsg.training", "rsg.practice"):
        try:
            __import__(mod)
            out[mod] = "imported"
        except PrivilegedImportForbidden:
            out[mod] = "refused"
    try:
        open(game + "/options.txt", "w")
        out["game_dir"] = "opened"
    except PermissionError:
        out["game_dir"] = "refused"
    print(json.dumps(out))
    """
)


@pytest.mark.subprocess_guard
def test_guards_refuse_privileged_factories_in_a_ruleset_child():
    r = subprocess.run([sys.executable, "-c", CHILD], capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["pixel.policy"] == "allowed" and out["pixel.import"] == "imported"
    for kind in ("state", "sim", "hybrid"):
        assert out[f"{kind}.policy"] == "refused"
        assert out[f"{kind}.import"] == "refused"
    assert out["arbiter"] == "imported" and out["strategist"] == "imported"
    for mod in ("rsg.eval", "rsg.validation", "rsg.training", "rsg.practice"):
        assert out[mod] == "refused", mod
    assert out["game_dir"] == "refused"
