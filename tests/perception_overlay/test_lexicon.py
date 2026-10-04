"""Language-table reverse maps and template matching."""

from rsg.perception.text import LangLexicon, compile_template, normalise


def test_compile_template_placeholders() -> None:
    t = compile_template("k", "%1$s fell to %2$s wielding %3$s")
    assert t.arg_order == (1, 2, 3) and t.n_args == 3
    m = t.pattern.match("Steve fell to Shambler wielding Iron Sword")
    assert m is not None and m.groups() == ("Steve", "Shambler", "Iron Sword")
    seq = compile_template("k2", "{%s} %s")
    assert seq.pattern.match("{Alex} hello there").groups() == ("Alex", "hello there")
    pct = compile_template("k3", "Mood %d%%")
    assert pct.pattern.match("Mood 42%").groups() == ("42",)
    swapped = compile_template("k4", "%2$s defeated %1$s")
    assert swapped.arg_order == (2, 1)


def test_match_prefers_the_most_specific_template(lexicon: LangLexicon) -> None:
    m = lexicon.match("Steve fell to Shambler wielding Iron Sword", ("death.",))
    assert m is not None and m.key == "death.attack.mob.item" and m.args == ("Steve", "Shambler", "Iron Sword")
    m2 = lexicon.match("Steve fell to Shambler", ("death.",))
    assert m2 is not None and m2.key == "death.attack.mob" and m2.args == ("Steve", "Shambler")
    m3 = lexicon.match("Steve tried a lava bath fleeing Ember Spirit", ("death.",))
    assert m3 is not None and m3.key == "death.attack.lava.player" and m3.args == ("Steve", "Ember Spirit")
    assert lexicon.match("Steve did something new", ("death.",)) is None
    assert lexicon.match("  Steve   forgot  to breathe ", ("death.",)).key == "death.attack.drown"


def test_swapped_argument_order_is_mapped_by_index() -> None:
    lex = LangLexicon({"death.x": "%2$s defeated %1$s"})
    m = lex.match("Dragon defeated Steve", ("death.",))
    assert m is not None and m.args == ("Steve", "Dragon")


def test_subtitle_reverse_map(lexicon: LangLexicon) -> None:
    assert lexicon.subtitle_keys("Creeper fizzes") == ("entity.creeper.primed",)
    assert lexicon.subtitle_key("Creeper fizzes") == "entity.creeper.primed"
    assert set(lexicon.subtitle_keys("Feet patter")) == {"entity.generic.footsteps", "block.generic.footsteps"}
    assert lexicon.subtitle_key("Feet patter") is None  # shared by several events: no guess
    assert lexicon.subtitle_key("Creeper hisses") is None  # not in this table: never a recalled string
    assert lexicon.keys_for_text("Sky Wyrm") == ("entity.minecraft.ender_dragon",)


def test_prefix_extension_queries(lexicon: LangLexicon) -> None:
    lex = LangLexicon({"biome.minecraft.desert": "a", "biome.minecraft.desert_hills": "b", "biome.minecraft.plains": "c"})
    assert lex.has_extension("biome.minecraft.desert") and not lex.has_extension("biome.minecraft.plains")
    assert lex.keys_with_prefix("biome.minecraft.d") == ("biome.minecraft.desert", "biome.minecraft.desert_hills")


def test_normalise() -> None:
    assert normalise("  a   b\tc ") == "a b c"
