"""The practice backend of the hazard collector (moved from rsg.training on 2026-10-07 so the
training side never imports rsg.practice; tests/practice/test_boundary.py)."""

import inspect

from rsg.practice.hazard_collect import LABEL_SETTINGS, PracticeCollectBackend, main
from rsg.training.hazard_collect import CollectBackend


def test_backend_implements_every_collect_backend_method():
    wanted = {n for n, v in vars(CollectBackend).items() if inspect.iscoroutinefunction(v)}
    assert wanted
    for name in wanted:
        assert inspect.iscoroutinefunction(getattr(PracticeCollectBackend, name, None)), name


def test_label_settings_cover_the_hazard_categories():
    assert set(LABEL_SETTINGS["categories"]) == {"entity", "lava", "fire"}


def test_cli_offers_only_the_live_run(capsys):
    try:
        main(["--help"])
    except SystemExit as e:
        assert e.code == 0
    out = capsys.readouterr().out
    assert "run" in out
