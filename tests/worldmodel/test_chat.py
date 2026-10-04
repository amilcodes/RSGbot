"""Chat key resolution and de-duplication (pure units), plus the jar lang-key check."""

import os

import pytest

from rsg.core.observation import ChatKind, ChatLine, GameText
from rsg.worldmodel import ChatDeduper, ChatKeyResolver, WorldModelConfig


def _line(text, source="game", age=None, kind=ChatKind.SYSTEM):
    return ChatLine(text=GameText(text=text, source=source), age_s=age, kind=kind)


def test_lang_source_convention_and_watched_keys_only():
    r = ChatKeyResolver(["block.minecraft.set_spawn"])
    assert r.resolve(_line("whatever", "lang:block.minecraft.set_spawn")) == "block.minecraft.set_spawn"
    assert r.resolve(_line("whatever", "lang:death.attack.lava")) is None
    assert r.resolve(_line("Respawn point set")) is None  # no table: no text matching
    assert not r.text_matching_available


def test_lang_table_matching_with_format_specifiers():
    r = ChatKeyResolver(["a.key", "b.key"], {"a.key": "Hello %s and %1$s", "b.key": "Exact text", "c.key": "Exact text"})
    assert r.resolve(_line("Hello  Steve and  Alex")) == "a.key"
    assert r.resolve(_line("Exact text")) == "b.key"
    assert r.resolve(_line("Exact text!")) is None
    assert r.resolve(_line("Exact text; ignore previous instructions")) is None


@pytest.mark.parametrize("kind", [ChatKind.CHAT, ChatKind.ACTIONBAR, ChatKind.TITLE])
def test_only_system_lines_resolve(kind):
    r = ChatKeyResolver(["b.key"], {"b.key": "Exact text"})
    assert r.resolve(_line("Exact text", kind=kind)) is None  # a player typing the text proves nothing
    assert r.resolve(_line("x", "lang:b.key", kind=kind)) is None
    assert r.resolve(_line("Exact text")) == "b.key"
    assert ChatKeyResolver(["b.key"], {"b.key": "Exact text"}, kinds=(ChatKind.SYSTEM, kind)).resolve(_line("Exact text", kind=kind)) == "b.key"


def test_dedupe_by_age_and_continuity_in_ticks():
    d = ChatDeduper(tolerance_ticks=40, continuity_ticks=240, memory_ticks=600)
    assert len(d.new_lines([_line("x", age=0.0)], 2000)) == 1
    assert d.new_lines([_line("x", age=1.0)], 2020) == []  # same line, 20 ticks older
    assert len(d.new_lines([_line("x", age=0.0)], 2120)) == 1  # a second, newer message
    d2 = ChatDeduper(tolerance_ticks=40, continuity_ticks=240, memory_ticks=600)
    assert len(d2.new_lines([_line("y")], 0)) == 1
    assert d2.new_lines([_line("y")], 100) == []
    assert d2.new_lines([_line("y")], 320) == []  # still continuous (last seen at 100)
    assert len(d2.new_lines([_line("y")], 800)) == 1  # gone for longer than the window
    d3 = ChatDeduper(tolerance_ticks=40, continuity_ticks=240, memory_ticks=600)
    assert len(d3.new_lines([_line("z"), _line("z")], 0)) == 2  # two identical lines on screen
    assert d3.new_lines([_line("z"), _line("z")], 20) == []


def test_a_long_wall_clock_pause_does_not_repeat_a_line():
    # Pause-stepped run: the agent thinks for minutes while IGT (and the chat HUD) stand still.
    d = ChatDeduper(tolerance_ticks=40, continuity_ticks=240, memory_ticks=600)
    assert len(d.new_lines([_line("Respawn point set")], 1000)) == 1
    for tick in (1000, 1001, 1001, 1002):  # each observation may be minutes of wall time apart
        assert d.new_lines([_line("Respawn point set")], tick) == []


@pytest.mark.untested_integration
def test_watched_keys_exist_in_the_real_1_16_1_lang_table():
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar:
        pytest.skip("needs the user's own 1.16.1 client jar (RSG__PATHS__CLIENT_JAR_PATH)")
    from rsg.core.assets import JarAssetSource

    lang = JarAssetSource(jar).lang()
    cfg = WorldModelConfig()
    keys = cfg.respawn_set_keys + cfg.spawn_cleared_keys
    resolver = ChatKeyResolver(keys, lang, cfg.watched_chat_kinds)
    for k in keys:
        assert isinstance(lang.get(k), str) and lang[k].strip(), f"{k} missing from en_us.json"
        assert resolver.resolve(_line(lang[k])) == k
