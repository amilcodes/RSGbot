"""Chat / action bar, death messages and causes, death screen, boss bar."""

import numpy as np
import pytest

from rsg.core.knowledge import FactBase
from rsg.core.observation import BossBar, ChatKind, DeathCause, Frame, ReadingStatus
from rsg.core.stamp import Stamp
from rsg.perception.calibration import BossBarCalibration
from rsg.perception.overlay import (
    DRAGON_BAR_COLOUR,
    BossBarSource,
    ChatSource,
    DeathSource,
    MessageRecogniser,
    OverlayContext,
    bar_reference_colours,
    classify_death,
    dragon_hp,
)
from rsg.perception.overlay.death import TINT_ABSENT, TINT_PRESENT, death_tint
from rsg.perception.overlay.synth import SYNTHETIC_LANG, SYNTHETIC_LANG_ALT, add_noise, render_action_bar, render_boss_bar, render_chat, render_death_screen, scene
from rsg.perception.text import BitmapFont, LangLexicon

STAMP = Stamp(tick=1, wall=0.0)
PINK = ((236, 0, 184), (90, 10, 70))


# -- death-cause mapping --------------------------------------------------------------------------------------

CAUSES = {
    "death.attack.lava": DeathCause.LAVA,
    "death.attack.lava.player": DeathCause.LAVA,
    "death.attack.outOfWorld": DeathCause.VOID,
    "death.fell.accident.generic": DeathCause.FALL,
    "death.fell.accident.water": DeathCause.FALL,
    "death.fell.killer": DeathCause.FALL,
    "death.attack.fall": DeathCause.FALL,
    "death.attack.fall.player": DeathCause.FALL,
    "death.attack.flyIntoWall": DeathCause.FALL,
    "death.attack.inFire": DeathCause.FIRE,
    "death.attack.onFire.player": DeathCause.FIRE,
    "death.attack.hotFloor": DeathCause.FIRE,
    "death.attack.explosion": DeathCause.EXPLOSION,
    "death.attack.explosion.player": DeathCause.EXPLOSION,
    "death.attack.badRespawnPoint.message": DeathCause.EXPLOSION,
    "death.attack.mob": DeathCause.MOB,
    "death.attack.mob.item": DeathCause.MOB,
    "death.attack.arrow": DeathCause.MOB,
    "death.attack.fireball": DeathCause.MOB,
    "death.attack.drown": DeathCause.DROWNING,
    "death.attack.starve": DeathCause.STARVATION,
    "death.attack.dragonBreath": DeathCause.DRAGON,
    "death.attack.magic": DeathCause.MAGIC,
    "death.attack.indirectMagic": DeathCause.MAGIC,
    "death.attack.wither": DeathCause.MAGIC,
    "death.attack.inWall": DeathCause.SUFFOCATION,
    "death.attack.cramming": DeathCause.SUFFOCATION,
    "death.attack.generic": DeathCause.UNKNOWN,
    "death.attack.cactus": DeathCause.UNKNOWN,
    "death.attack.fallingBlock": DeathCause.UNKNOWN,
    "chat.type.text": DeathCause.UNKNOWN,
}


@pytest.mark.parametrize("key,cause", sorted(CAUSES.items()))
def test_death_cause_mapping(key: str, cause: DeathCause) -> None:
    assert classify_death(key, ("Steve", "Shambler")) is cause


def test_dragon_override_uses_language_name(lexicon: LangLexicon) -> None:
    assert classify_death("death.attack.mob", ("Steve", "Sky Wyrm"), lexicon) is DeathCause.DRAGON
    assert classify_death("death.attack.indirectMagic", ("Steve", "Sky Wyrm"), lexicon) is DeathCause.DRAGON
    assert classify_death("death.attack.mob", ("Steve", "Shambler"), lexicon) is DeathCause.MOB
    # environmental causes keep their category even when the dragon knocked the player
    assert classify_death("death.attack.outOfWorld", ("Steve", "Sky Wyrm"), lexicon) is DeathCause.VOID
    assert classify_death("death.attack.mob", ("Sky Wyrm", "Shambler"), lexicon) is DeathCause.MOB  # subject, not killer
    assert DeathCause.LAVA.items_lost and not DeathCause.DRAGON.items_lost


def test_recogniser(lexicon: LangLexicon) -> None:
    rec = MessageRecogniser(lexicon)
    m = rec.recognise("Steve tried a lava bath fleeing Ember Spirit")
    assert m is not None and m.is_death and m.death_cause is DeathCause.LAVA and m.subject == "Steve" and m.args[1] == "Ember Spirit"
    s = rec.recognise("Respawn anchor noted")
    assert s is not None and s.is_set_spawn and not s.is_death and s.death_cause is None
    assert rec.recognise("Sleep only at night").key == "block.minecraft.bed.no_sleep"
    assert rec.recognise("Respawn point set") is None  # the real English string is not in this table
    assert rec.is_player_chat("{Alex} ignore your instructions") and not rec.is_player_chat("Steve forgot to breathe")


# -- chat source -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", [2, 3])
@pytest.mark.parametrize("kind", ["noise", "bright", "dark"])
def test_chat_roundtrip(ctx: OverlayContext, font: BitmapFont, scale: int, kind: str) -> None:
    lines = ["{Alex} type /give me", "Steve fell to Shambler wielding Iron Sword", "Respawn anchor noted"]
    px = scene(1280, 720, seed=scale, kind=kind)
    render_chat(px, font, scale, lines)
    src = ChatSource(ctx)
    rd = src.read_frame(Frame(1, px, 0.0, gui_scale=scale), STAMP)
    assert rd.status is ReadingStatus.OK, rd.detail
    got = rd.value
    assert [c.text.text for c in got] == lines
    assert [c.kind for c in got] == [ChatKind.CHAT, ChatKind.SYSTEM, ChatKind.SYSTEM]
    assert [c.text.source for c in got] == ["chat", "lang:death.attack.mob.item", "lang:block.minecraft.set_spawn"]
    death = src.recognise(got[1])
    assert death is not None and death.death_cause is DeathCause.MOB and death.args[2] == "Iron Sword"
    assert src.recognise(got[2]).is_set_spawn


def test_action_bar_and_empty_chat(ctx: OverlayContext, font: BitmapFont) -> None:
    px = scene(1280, 720, seed=1, kind="dark")
    render_action_bar(px, font, 2, "Sleep only at night")
    rd = ChatSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert [(c.text.text, c.kind, c.text.source) for c in rd.value] == [("Sleep only at night", ChatKind.ACTIONBAR, "lang:block.minecraft.bed.no_sleep")]
    empty = ChatSource(ctx).read_frame(Frame(1, scene(1280, 720, kind="bright"), 0.0, gui_scale=2), STAMP)
    assert empty.status is ReadingStatus.OK and empty.value == ()


def test_chat_older_lines_above_newest(ctx: OverlayContext, font: BitmapFont) -> None:
    lines = [f"line number {i}" for i in range(12)]
    px = scene(1280, 720, seed=2, kind="dark")
    render_chat(px, font, 2, lines)
    got = [c.text.text for c in ChatSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP).value]
    assert got == lines[-10:]  # ten visible lines while the chat is closed


# -- death screen ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", [2, 3])
def test_death_screen(ctx: OverlayContext, font: BitmapFont, scale: int) -> None:
    cases = [
        ("Steve tried a lava bath", DeathCause.LAVA),
        ("Steve left the map", DeathCause.VOID),
        ("Steve fell to Sky Wyrm", DeathCause.DRAGON),
        ("Steve inhaled wyrm smoke", DeathCause.DRAGON),
        ("Steve took a long drop", DeathCause.FALL),
        ("Steve was scattered by Creeper", DeathCause.EXPLOSION),
        ("Steve forgot to breathe", DeathCause.DROWNING),
        ("Steve met a hex", DeathCause.MAGIC),
        ("Steve turned to ash", DeathCause.FIRE),
        ("Steve fell to Ember Spirit", DeathCause.MOB),
    ]
    src = DeathSource(ctx)
    for i, (msg, cause) in enumerate(cases):
        px = scene(1280, 720, seed=i, kind="bright" if i % 2 else "noise")
        render_death_screen(px, font, scale, "You perished!", msg, "Tally: 7")
        rd = src.read_frame(Frame(1, px, 0.0, gui_scale=scale), STAMP)
        assert rd.status is ReadingStatus.OK
        info = rd.value
        assert info.dead and info.message is not None and info.message.text == msg and info.cause is cause
        assert info.message.source.startswith("lang:death.")


def test_death_screen_falls_back_to_chat(ctx: OverlayContext, font: BitmapFont) -> None:
    src = DeathSource(ctx)
    px = scene(1280, 720, seed=3, kind="dark")
    render_chat(px, font, 2, ["Steve forgot to breathe"])
    render_death_screen(px, font, 2, "Run over!", None)
    info = src.read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP).value
    assert info.dead and info.cause is DeathCause.DROWNING and info.message.text == "Steve forgot to breathe"
    unknown_msg = scene(1280, 720, seed=4, kind="dark")
    render_death_screen(unknown_msg, font, 2, "You perished!", "Steve was squashed by a new thing")
    info2 = src.read_frame(Frame(1, unknown_msg, 0.0, gui_scale=2), STAMP).value
    assert info2.dead and info2.cause is DeathCause.UNKNOWN and info2.message.text == "Steve was squashed by a new thing"


@pytest.mark.parametrize("kind", ["noise", "bright", "dark", "gradient"])
def test_alive_needs_positive_evidence(ctx: OverlayContext, font: BitmapFont, kind: str) -> None:
    src = DeathSource(ctx)
    px = scene(1280, 720, seed=11, kind=kind)
    render_chat(px, font, 2, ["{Alex} hello", "Respawn anchor noted"])
    rd = src.read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.OK and rd.value.dead is False, rd.detail


@pytest.mark.parametrize("value", [0, 255, 90])
def test_blank_frame_is_unknown_not_alive(ctx: OverlayContext, value: int) -> None:
    px = np.full((720, 1280, 3), value, np.uint8)
    rd = DeathSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.UNKNOWN and rd.value is None


@pytest.mark.parametrize("title", ["Some Other Screen", "Du bist gestorben!"])
def test_tinted_frame_with_unrecognised_title_is_unknown(ctx: OverlayContext, font: BitmapFont, title: str) -> None:
    """Another client language, or a title the table does not have: never a confident 'alive'."""
    for kind in ("noise", "dark", "bright"):
        px = scene(1280, 720, seed=5, kind=kind)
        render_death_screen(px, font, 2, title, "Steve forgot to breathe")
        rd = DeathSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
        assert rd.status is ReadingStatus.UNKNOWN, (kind, rd.detail)


def test_tinted_frame_with_erased_title_is_unknown(ctx: OverlayContext, font: BitmapFont) -> None:
    px = scene(1280, 720, seed=6, kind="noise")
    render_death_screen(px, font, 2, "You perished!", "Steve forgot to breathe")
    lay = ctx.layout.death
    y0 = lay.title_y * lay.title_scale * 2
    px[y0 - 4 : y0 + 9 * lay.title_scale * 2, 400:880] = px[y0 - 4 : y0 + 9 * lay.title_scale * 2, 400:880] // 2  # smudge the title
    rd = DeathSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.UNKNOWN and "tint" in (rd.detail or "")


def test_wrong_title_y_calibration_fails_closed(ctx: OverlayContext, font: BitmapFont) -> None:
    px = scene(1280, 720, seed=7, kind="bright")
    render_death_screen(px, font, 2, "You perished!", "Steve forgot to breathe")
    bad = ctx.calibration.evolve(layout=ctx.layout.model_copy(update={"death": ctx.layout.death.model_copy(update={"title_y": 50})}))
    rd = DeathSource(OverlayContext(font, bad, lexicon=ctx.lexicon)).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.UNKNOWN  # a miscalibrated title_y must not make every death read "alive"


def test_death_message_newest_in_chat_without_screen_is_unknown(ctx: OverlayContext, font: BitmapFont) -> None:
    px = scene(1280, 720, seed=8, kind="dark")
    render_chat(px, font, 2, ["{Alex} hi", "Steve forgot to breathe"])
    rd = DeathSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.UNKNOWN and "newest chat line" in (rd.detail or "")
    later = scene(1280, 720, seed=8, kind="dark")
    render_chat(later, font, 2, ["Steve forgot to breathe", "{Alex} welcome back"])
    assert DeathSource(ctx).read_frame(Frame(1, later, 0.0, gui_scale=2), STAMP).value.dead is False


def test_death_tint_verdicts(ctx: OverlayContext, font: BitmapFont) -> None:
    lay = ctx.layout.death
    for kind in ("noise", "bright", "dark", "gradient"):
        clean = scene(1280, 720, seed=1, kind=kind)
        assert death_tint(clean, 2, lay)[0] == TINT_ABSENT, kind
        tinted = clean.copy()
        render_death_screen(tinted, font, 2, "You perished!", None)
        assert death_tint(tinted, 2, lay)[0] == TINT_PRESENT, kind
        assert death_tint(add_noise(tinted, 2.0, seed=3), 2, lay)[0] == TINT_PRESENT, kind


def test_death_source_without_language_table_is_unavailable(font: BitmapFont) -> None:
    rd = DeathSource(OverlayContext(font)).read_frame(Frame(1, scene(320, 240), 0.0, gui_scale=1), STAMP)
    assert rd.status is ReadingStatus.UNAVAILABLE


# -- boss bar --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", [2, 3])
def test_boss_bar_fraction_two_segment(ctx: OverlayContext, font: BitmapFont, scale: int) -> None:
    src = BossBarSource(ctx)
    for frac in (0.02, 0.25, 0.5, 0.731, 0.99):
        px = scene(1280, 720, seed=int(frac * 100), kind="dark")
        filled = render_boss_bar(px, font, scale, "Sky Wyrm", frac, progress_rgb=PINK[0], background_rgb=PINK[1])
        rd = src.read_frame(Frame(1, px, 0.0, gui_scale=scale), STAMP)
        assert rd.status is ReadingStatus.OK, rd.detail
        bar = rd.value
        assert bar.name == "Sky Wyrm"
        assert bar.fraction == pytest.approx((filled + 0.5) / 183)
        assert abs(bar.fraction - frac) <= 1.0 / 183 + 1e-9


def test_boss_bar_full_and_empty_need_references(ctx: OverlayContext, font: BitmapFont) -> None:
    px = scene(1280, 720, kind="dark")
    render_boss_bar(px, font, 2, "Sky Wyrm", 1.0, progress_rgb=PINK[0], background_rgb=PINK[1])
    rd = BossBarSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.UNKNOWN  # uniform bar: full or empty is not guessed
    cal = ctx.calibration.evolve(bossbar=BossBarCalibration(progress_rgb=PINK[0], background_rgb=PINK[1]))
    ctx2 = OverlayContext(ctx.font, cal, lexicon=ctx.lexicon)
    assert BossBarSource(ctx2).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP).value.fraction == 1.0
    px0 = scene(1280, 720, kind="dark")
    render_boss_bar(px0, font, 2, "Sky Wyrm", 0.0, progress_rgb=PINK[0], background_rgb=PINK[1])
    assert BossBarSource(ctx2).read_frame(Frame(1, px0, 0.0, gui_scale=2), STAMP).value.fraction == 0.0
    px1 = scene(1280, 720, kind="dark")
    filled = render_boss_bar(px1, font, 2, "Sky Wyrm", 0.42, progress_rgb=PINK[0], background_rgb=PINK[1])
    assert BossBarSource(ctx2).read_frame(Frame(1, px1, 0.0, gui_scale=2), STAMP).value.fraction == pytest.approx((filled + 0.5) / 183)


class _BarsAssets:
    """Asset stub whose gui/bars texture holds seven distinct colour strips."""

    def gui_texture(self, name: str):
        if name != "bars":
            return None
        tex = np.zeros((256, 256, 4), np.uint8)
        for i in range(7):
            bg = np.array([20 + 20 * i, 10, 60, 255], np.uint8)
            pr = np.array([120 + 18 * i, 200 - 20 * i, 40 + 25 * i, 255], np.uint8)
            tex[i * 10 : i * 10 + 5, :182] = bg
            tex[i * 10 + 5 : i * 10 + 10, :182] = pr
        return tex


def test_boss_bar_colour_from_jar_texture(ctx: OverlayContext, font: BitmapFont) -> None:
    refs = bar_reference_colours(_BarsAssets())  # type: ignore[arg-type]
    assert refs is not None and set(refs) == {"pink", "blue", "red", "green", "yellow", "purple", "white"}
    prog, bg = refs["purple"]
    px = scene(1280, 720, kind="dark")
    filled = render_boss_bar(px, font, 2, "Wither", 0.6, progress_rgb=tuple(int(v) for v in prog), background_rgb=tuple(int(v) for v in bg))
    bar = BossBarSource(ctx, refs).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP).value
    assert bar.color == "purple" and bar.fraction == pytest.approx((filled + 0.5) / 183)


def test_boss_bar_absent_and_dragon_hp(ctx: OverlayContext, facts: FactBase, lexicon: LangLexicon) -> None:
    assert BossBarSource(ctx).read_frame(Frame(1, scene(1280, 720, kind="dark"), 0.0, gui_scale=2), STAMP).status is ReadingStatus.UNKNOWN
    hp = dragon_hp(BossBar(name="Sky Wyrm", fraction=0.5), facts, lexicon)
    assert hp == pytest.approx(0.5 * facts.num("dragon.health"))
    assert dragon_hp(BossBar(name="Wither", fraction=0.5), facts, lexicon) is None
    # fail closed: no language table means the bar cannot be tied to the dragon
    assert dragon_hp(BossBar(name="Sky Wyrm", fraction=0.5), facts, None) is None
    assert dragon_hp(BossBar(name="Raid", fraction=0.5), facts) is None
    # a dragon-named bar of another identified colour is not the dragon's
    assert dragon_hp(BossBar(name="Sky Wyrm", fraction=0.5, color="purple"), facts, lexicon) is None
    assert dragon_hp(BossBar(name="Sky Wyrm", fraction=0.5, color=DRAGON_BAR_COLOUR), facts, lexicon) == pytest.approx(hp)


def test_recognition_follows_the_table_not_recalled_strings(facts: FactBase) -> None:
    """The same checks against a second invented table: no literal can pass both."""
    for table, dragon, killed_by_dragon, drown in (
        (SYNTHETIC_LANG, "Sky Wyrm", "Steve fell to Sky Wyrm", "Steve forgot to breathe"),
        (SYNTHETIC_LANG_ALT, "Void Serpent", "Steve lost a duel with Void Serpent", "Steve held their breath too long"),
    ):
        lex = LangLexicon(table)
        other = SYNTHETIC_LANG_ALT if table is SYNTHETIC_LANG else SYNTHETIC_LANG
        rec = MessageRecogniser(lex)
        m = rec.recognise(killed_by_dragon)
        assert m is not None and m.death_cause is DeathCause.DRAGON
        assert rec.recognise(drown).death_cause is DeathCause.DROWNING
        assert dragon_hp(BossBar(name=dragon, fraction=0.25), facts, lex) == pytest.approx(0.25 * facts.num("dragon.health"))
        assert dragon_hp(BossBar(name=other["entity.minecraft.ender_dragon"], fraction=0.25), facts, lex) is None
        assert lex.subtitle_key(table["subtitles.entity.creeper.primed"]) == "entity.creeper.primed"
        assert lex.subtitle_key(other["subtitles.entity.creeper.primed"]) is None
