"""Offline importers: FACT_WRITE tokens, NotConfigured, lint-clean output, data-pack math."""

from __future__ import annotations

import json
import os
import random
from pathlib import Path

import pytest
import yaml

from rsg.core.errors import AssetVersionMismatch, CapabilityError, FactLintError, NotConfigured, PrivilegedChannelForbidden
from rsg.core.knowledge import FactBase, FactStatus
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
from rsg.knowledge.facts import lint_fact_files, load_fact_base
from rsg.knowledge.foods import FoodTable, food_points
from rsg.knowledge.goal_graph import GoalGraph
from rsg.knowledge.importers import FactDraft, FactFileWriter, ImportMismatch, jar, mcmeta, minecraft_data
from rsg.knowledge.importers.datapack import (
    DirectoryDataPack,
    ZipDataPack,
    cross_check_datapack,
    normalize_recipe,
    parse_recipe_unlocks,
    recipe_closure,
    resolve_item_tags,
    summarize_loot_table,
)
from rsg.knowledge.importers.fixtures import (
    SYNTHETIC_FOODS,
    SYNTHETIC_LOOT,
    write_synthetic_datapack,
    write_synthetic_jar,
    write_synthetic_minecraft_data,
)
from rsg.knowledge.schema import RecipeValue


# --- capability tokens ---------------------------------------------------------------------------------------------


def test_importers_refuse_without_fact_write_token(tmp_settings, tmp_path):
    root = write_synthetic_datapack(tmp_path / "mcmeta")
    with pytest.raises(CapabilityError):
        mcmeta.run(tmp_settings, None, root=root)  # type: ignore[arg-type]
    with pytest.raises(CapabilityError):
        jar.run(tmp_settings, "not a token", jar_path=write_synthetic_jar(tmp_path / "x.jar"))  # type: ignore[arg-type]
    with pytest.raises(CapabilityError):
        minecraft_data.run(tmp_settings, object(), root=write_synthetic_minecraft_data(tmp_path / "md"))  # type: ignore[arg-type]
    assert not any((tmp_settings.paths.data_dir / "facts").iterdir())  # nothing written


def test_wrong_channel_token_is_refused(tmp_settings, tmp_path, reviewer):
    with pytest.raises(CapabilityError):
        mcmeta.run(tmp_settings, reviewer.require(Channel.LESSONS_READ), root=write_synthetic_datapack(tmp_path / "m"))


def test_agent_and_test_roles_cannot_mint_fact_write():
    for rs in (
        Ruleset.ruleset_run(TimingTier.PAUSE),
        Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.TEST),
        Ruleset.for_mode(RunMode.REHEARSAL, ProcessRole.AGENT),
    ):
        with pytest.raises(PrivilegedChannelForbidden):
            rs.require(Channel.FACT_WRITE)


def test_token_from_another_ruleset_is_refused(tmp_settings, tmp_path):
    other = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    token = other.require(Channel.FACT_WRITE)
    install_ruleset(Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.REVIEWER))
    with pytest.raises(CapabilityError):
        FactFileWriter(token, tmp_path)


def test_validator_token_may_write(tmp_path):
    rs = install_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR))
    w = FactFileWriter(rs.require(Channel.FACT_WRITE), tmp_path)
    n = w.write("x.yaml", [FactDraft(id="test.value", title="t", value=1, source_url="https://example.org/a")], header="h", provenance={})
    assert n == 1


# --- NotConfigured --------------------------------------------------------------------------------------------------------


def test_importers_raise_not_configured_without_paths(tmp_settings, fact_token):
    with pytest.raises(NotConfigured) as e1:
        mcmeta.run(tmp_settings, fact_token)
    assert e1.value.config_key == "paths.mcmeta_dir"
    with pytest.raises(NotConfigured) as e2:
        jar.run(tmp_settings, fact_token)
    assert e2.value.config_key == "paths.client_jar_path"
    with pytest.raises(NotConfigured) as e3:
        minecraft_data.run(tmp_settings, fact_token)
    assert e3.value.config_key == "paths.mc_data_dir"


def test_importers_raise_not_configured_on_bad_paths(tmp_settings, fact_token, tmp_path):
    with pytest.raises(NotConfigured):
        mcmeta.run(tmp_settings, fact_token, root=tmp_path / "missing")
    with pytest.raises(NotConfigured):
        minecraft_data.run(tmp_settings, fact_token, root=tmp_path)
    with pytest.raises(NotConfigured):
        jar.run(tmp_settings, fact_token, jar_path=tmp_path / "nope.jar")


def test_jar_version_is_checked(tmp_settings, fact_token, tmp_path):
    with pytest.raises(AssetVersionMismatch):
        jar.run(tmp_settings, fact_token, jar_path=write_synthetic_jar(tmp_path / "old.jar", version="1.16.5"))


def test_mcmeta_version_is_checked(tmp_settings, fact_token, tmp_path):
    root = write_synthetic_datapack(tmp_path / "mm")
    (root / "version.json").write_text(json.dumps({"id": "1.17"}))
    with pytest.raises(AssetVersionMismatch):
        mcmeta.run(tmp_settings, fact_token, root=root)


def test_mcmeta_without_version_json_fails_closed(tmp_settings, fact_token, tmp_path):
    out = tmp_settings.paths.data_dir / "facts"
    root = write_synthetic_datapack(tmp_path / "nv")
    (root / "version.json").unlink()
    with pytest.raises(AssetVersionMismatch):
        mcmeta.run(tmp_settings, fact_token, root=root)
    assert not list(out.glob("*.yaml"))
    rep = mcmeta.run(tmp_settings, fact_token, root=root, trust_version=True)  # fingerprint matches 1.16.1
    assert rep.written and any("version.json" in w for w in rep.warnings)


def test_trusted_checkout_must_match_the_1_16_1_fingerprint(tmp_settings, fact_token, tmp_path):
    out = tmp_settings.paths.data_dir / "facts"
    root = write_synthetic_datapack(tmp_path / "v2")
    (root / "version.json").unlink()
    barter = root / "data" / "minecraft" / "loot_tables" / "gameplay" / "piglin_bartering.json"
    doc = json.loads(barter.read_text())
    doc["pools"][0]["entries"][0]["weight"] = 10  # 1.16.2 pearl weight: total no longer 423
    barter.write_text(json.dumps(doc))
    with pytest.raises(AssetVersionMismatch):
        mcmeta.run(tmp_settings, fact_token, root=root, trust_version=True)
    root2 = write_synthetic_datapack(tmp_path / "brute")
    (root2 / "version.json").unlink()
    brute = root2 / "data" / "minecraft" / "loot_tables" / "entities" / "piglin_brute.json"
    brute.write_text(json.dumps({"type": "minecraft:entity", "pools": []}))
    with pytest.raises(AssetVersionMismatch):
        mcmeta.run(tmp_settings, fact_token, root=root2, trust_version=True)
    assert not list(out.glob("*.yaml"))


def test_datapack_core_mismatch_writes_nothing(tmp_settings, fact_token, tmp_path):
    out = tmp_settings.paths.data_dir / "facts"
    root = write_synthetic_datapack(tmp_path / "mm")
    barter = root / "data" / "minecraft" / "loot_tables" / "gameplay" / "piglin_bartering.json"
    doc = json.loads(barter.read_text())
    doc["pools"][0]["entries"][0]["functions"][0]["count"] = {"min": 2.0, "max": 4.0, "type": "minecraft:uniform"}
    barter.write_text(json.dumps(doc))
    with pytest.raises(ImportMismatch) as exc:
        mcmeta.run(tmp_settings, fact_token, root=root)
    assert any("pearls per barter" in c for c in exc.value.report.cross_checks)
    assert not list(out.glob("*.yaml"))
    assert mcmeta.run(tmp_settings, fact_token, root=root, accept_mismatches=True).written


def test_a_failing_later_file_leaves_the_earlier_files_untouched(tmp_settings, fact_token, tmp_path, monkeypatch):
    from rsg.knowledge.importers import datapack as dp

    out = tmp_settings.paths.data_dir / "facts"
    root = write_synthetic_datapack(tmp_path / "mm")
    mcmeta.run(tmp_settings, fact_token, root=root)
    before = {p.name: p.read_text() for p in out.glob("*.yaml")}

    def broken_loot_id(table: str) -> str:
        return "NotA.ValidId"  # lint-dirty: fails while staging the third file

    monkeypatch.setattr(dp, "loot_fact_id", broken_loot_id)
    tags = root / "data" / "minecraft" / "tags" / "items" / "planks.json"
    tags.write_text(json.dumps({"replace": False, "values": ["minecraft:oak_planks"]}))  # tags.yaml would change
    with pytest.raises(FactLintError):
        mcmeta.run(tmp_settings, fact_token, root=root)
    assert {p.name: p.read_text() for p in out.glob("*.yaml")} == before
    assert not list(out.glob("*.tmp"))


def test_cli_refuses_mismatches_with_a_nonzero_exit(tmp_path, monkeypatch, capsys):
    from rsg.core.ruleset import _unsafe_reset_active_ruleset_for_tests
    from rsg.knowledge.importers.__main__ import main as importer_main

    data = tmp_path / "data"
    (data / "facts").mkdir(parents=True)
    monkeypatch.setenv("RSG__PATHS__DATA_DIR", str(data))
    root = write_synthetic_minecraft_data(tmp_path / "md", enderman_height=3.1)
    _unsafe_reset_active_ruleset_for_tests()
    assert importer_main(["minecraft_data", "--source", str(root), "--config", str(tmp_path / "none.yaml")]) == 3
    assert "CROSS-CHECK" in capsys.readouterr().out and not list((data / "facts").glob("*.yaml"))
    _unsafe_reset_active_ruleset_for_tests()
    assert importer_main(["minecraft_data", "--source", str(root), "--config", str(tmp_path / "none.yaml"), "--accept-mismatches"]) == 0
    assert (data / "facts" / "entities.yaml").is_file()


# --- outputs are lint-clean and usable -------------------------------------------------------------------------------------


def _assert_lint_clean(out: Path) -> None:
    files = sorted(out.glob("*.yaml"))
    assert files
    rep = lint_fact_files(files, known_ids=FactBase.load_core().ids())
    assert rep.ok, rep.render()
    for f in files:
        doc = yaml.safe_load(f.read_text())
        assert doc["version"] == "1.16.1"
        assert doc["generated_by"]["importer"].startswith("rsg.knowledge.importers.")
        for fact in doc["facts"]:
            assert fact["source_url"].startswith("https://")
            assert fact["status"] in (FactStatus.CITED.value, FactStatus.CALCULATED.value)
        ids = [x["id"] for x in doc["facts"]]
        assert ids == sorted(ids)


def _assert_lint_clean_generated(out: Path, names: set[str]) -> None:
    """Like _assert_lint_clean, but only for the generated files among curated copies."""
    files = sorted(p for p in out.glob("*.yaml") if p.name in names)
    assert {p.name for p in files} == names
    rep = lint_fact_files(sorted(out.glob("*.yaml")), known_ids=FactBase.load_core().ids())
    assert rep.ok, rep.render()
    for f in files:
        doc = yaml.safe_load(f.read_text())
        assert doc["generated_by"]["importer"].startswith("rsg.knowledge.importers.")


def test_mcmeta_import_produces_lint_clean_usable_facts(tmp_settings, fact_token, tmp_path):
    root = write_synthetic_datapack(tmp_path / "mcmeta")
    out = tmp_settings.paths.data_dir / "facts"
    report = mcmeta.run(tmp_settings, fact_token, root=root)
    assert report.fact_count > 0 and not report.cross_checks, report.render()
    assert {Path(p).name for p in report.files} == {"recipes.yaml", "tags.yaml", "loot_summary.yaml"}
    assert any("blasting" not in s and "loot table" in s for s in report.skipped)  # absent route tables are listed
    _assert_lint_clean(out)

    facts = load_fact_base(tmp_settings)
    recipes = {f.id for f in facts.by_prefix("recipe.")}
    assert "recipe.iron_ingot_from_blasting" not in recipes  # blasting is not imported
    assert "recipe.armor_dye" not in recipes and "recipe.unrelated_thing" not in recipes  # outside the route closure
    assert {"recipe.bucket", "recipe.shield", "recipe.white_bed", "recipe.iron_ingot"} <= recipes
    assert facts.value("tag.items.logs").value == ["minecraft:oak_log", "minecraft:oak_wood", "minecraft:spruce_log"]

    g = GoalGraph(facts)
    kit = g.plan(["minecraft:bucket", "minecraft:flint_and_steel", "minecraft:iron_pickaxe", "minecraft:shield"])
    assert kit.total_consumed("minecraft:iron_ingot") == facts.num("kit.iron_ingots") == 8


def test_jar_import_matches_mcmeta_import(tmp_path, fact_token):
    from rsg.core.config import PathsConfig, Settings

    def settings_for(d: Path) -> Settings:
        return Settings(paths=PathsConfig(data_dir=d, lessons_dir=d / "lessons", validation_results_dir=d / "vr"))

    a, b = tmp_path / "a", tmp_path / "b"
    mcmeta.run(settings_for(a), fact_token, root=write_synthetic_datapack(tmp_path / "pack"))
    rep = jar.run(settings_for(b), fact_token, jar_path=write_synthetic_jar(tmp_path / "client.jar"))
    assert rep.source_sha256 and len(rep.source_sha256) == 64
    for name in ("recipes.yaml", "tags.yaml", "loot_summary.yaml"):
        fa = yaml.safe_load((a / "facts" / name).read_text())["facts"]
        fb = yaml.safe_load((b / "facts" / name).read_text())["facts"]
        assert fa == fb
    _assert_lint_clean(b / "facts")


def test_reimport_is_stable(tmp_settings, fact_token, tmp_path):
    root = write_synthetic_datapack(tmp_path / "pack")
    mcmeta.run(tmp_settings, fact_token, root=root)
    first = (tmp_settings.paths.data_dir / "facts" / "recipes.yaml").read_text()
    mcmeta.run(tmp_settings, fact_token, root=root)
    assert (tmp_settings.paths.data_dir / "facts" / "recipes.yaml").read_text() == first


def test_writer_refuses_lint_dirty_facts_and_leaves_no_file(tmp_path, fact_token):
    w = FactFileWriter(fact_token, tmp_path)
    bad = [FactDraft(id="NoNamespace", title="t", value=1, source_url="https://example.org")]
    with pytest.raises(FactLintError):
        w.write("bad.yaml", bad, header="h", provenance={})
    dup = [FactDraft(id="a.b", title="t", value=1, source_url="https://e.org")] * 2
    with pytest.raises(FactLintError):
        w.write("dup.yaml", dup, header="h", provenance={})
    no_src = [FactDraft(id="a.b", title="t", value=1, source_url="not-a-url")]
    with pytest.raises(FactLintError):
        w.write("nosrc.yaml", no_src, header="h", provenance={})
    assert not list(tmp_path.glob("*.yaml"))


def test_minecraft_data_import_and_food_points_use_imported_values(tmp_settings, fact_token, tmp_path):
    out = tmp_settings.paths.data_dir / "facts"
    # seed a previous foods file so the importer reports differences, plus the curated safety files
    repo_facts_dir = Path(__file__).resolve().parents[2] / "data" / "facts"
    for name in ("foods.yaml", "food_safety.yaml", "food_effects.yaml", "player.yaml"):
        (out / name).write_text((repo_facts_dir / name).read_text())
    report = minecraft_data.run(tmp_settings, fact_token, root=write_synthetic_minecraft_data(tmp_path / "md"))
    assert report.written and report.cross_checks == []
    assert {Path(p).name for p in report.files} == {"items.yaml", "blocks.yaml", "foods.yaml", "entities.yaml"}
    assert any("food.item.bread" in w for w in report.warnings)  # 7/7.5 differs from the seed 5/6: a warning
    _assert_lint_clean_generated(out, {"items.yaml", "blocks.yaml", "foods.yaml", "entities.yaml"})

    facts = load_fact_base(tmp_settings)
    table = FoodTable.from_facts(facts)
    bread = next(f for f in SYNTHETIC_FOODS if f["name"] == "bread")
    assert table.points("minecraft:bread") == bread["foodPoints"] + bread["saturation"] == 14.5
    assert food_points({"minecraft:bread": 2}, table) == 29.0
    assert facts.value("block.stone").value["harvest_tools"] == ["minecraft:stone_pickaxe", "minecraft:wooden_pickaxe"]
    assert facts.value("block.bedrock").value["hardness"] is None
    assert facts.value("entity.enderman").value["height"] == 2.9
    assert facts.value("item.ender_pearl").value == {"stack_size": 16}


def test_minecraft_data_cross_check_mismatch_blocks_the_write(tmp_settings, fact_token, tmp_path):
    root = write_synthetic_minecraft_data(tmp_path / "md", enderman_height=3.1)
    out = tmp_settings.paths.data_dir / "facts"
    with pytest.raises(ImportMismatch) as exc:
        minecraft_data.run(tmp_settings, fact_token, root=root)
    assert any("enderman" in c and "enderman.height" in c for c in exc.value.report.cross_checks)
    assert not exc.value.report.written and not list(out.glob("*.yaml")) and not list(out.glob("*.tmp"))
    report = minecraft_data.run(tmp_settings, fact_token, root=root, accept_mismatches=True)
    assert report.written and report.cross_checks and (out / "entities.yaml").is_file()


def test_imported_poisonous_foods_load_as_risky(tmp_settings, fact_token, tmp_path):
    """minecraft-data lists every food; the unreviewed and poisonous ones must not reach the budget."""
    out = tmp_settings.paths.data_dir / "facts"
    repo_facts_dir = Path(__file__).resolve().parents[2] / "data" / "facts"
    for name in ("food_safety.yaml", "food_effects.yaml", "player.yaml"):
        (out / name).write_text((repo_facts_dir / name).read_text())
    root = write_synthetic_minecraft_data(tmp_path / "md")
    foods_json = root / "data" / "pc" / "1.16" / "foods.json"
    foods = json.loads(foods_json.read_text()) + [
        {"id": 10, "name": "spider_eye", "foodPoints": 2, "saturation": 3.2},
        {"id": 11, "name": "chorus_fruit", "foodPoints": 4, "saturation": 2.4},
        {"id": 12, "name": "suspicious_stew", "foodPoints": 6, "saturation": 7.2},
        {"id": 13, "name": "dried_kelp", "foodPoints": 1, "saturation": 0.6},
    ]
    foods_json.write_text(json.dumps(foods))
    report = minecraft_data.run(tmp_settings, fact_token, root=root)
    assert any("food.item.dried_kelp" in w for w in report.warnings)  # unreviewed: reported, loads risky
    table = FoodTable.from_facts(load_fact_base(tmp_settings))
    inv = {"minecraft:spider_eye": 64, "minecraft:chorus_fruit": 64, "minecraft:suspicious_stew": 1, "minecraft:dried_kelp": 64}
    assert food_points(inv, table) == 0.0
    assert table.choose_to_eat(inv, hunger=10) is None
    assert table.choose_to_eat(dict(inv, **{"minecraft:bread": 1}), hunger=10) == "minecraft:bread"


def test_minecraft_data_requires_1_16_1_entry(tmp_settings, fact_token, tmp_path):
    root = write_synthetic_minecraft_data(tmp_path / "md")
    (root / "data" / "dataPaths.json").write_text(json.dumps({"pc": {"1.17": {}}}))
    with pytest.raises(NotConfigured):
        minecraft_data.run(tmp_settings, fact_token, root=root)


# --- data-pack normalisation ------------------------------------------------------------------------------------------------


def test_normalize_recipe_counts_grid_and_types():
    bucket = normalize_recipe({"type": "minecraft:crafting_shaped", "pattern": ["# #", " # "], "key": {"#": {"item": "iron_ingot"}}, "result": {"item": "minecraft:bucket"}})
    assert bucket is not None and bucket.grid == 3 and bucket.station == "crafting_table"
    assert [(i.any_of, i.count) for i in bucket.ingredients] == [(("minecraft:iron_ingot",), 3)]
    table = normalize_recipe({"type": "minecraft:crafting_shaped", "pattern": ["##", "##"], "key": {"#": {"tag": "minecraft:planks"}}, "result": {"item": "minecraft:crafting_table"}})
    assert table is not None and table.grid == 2 and table.ingredients[0].any_of == ("#minecraft:planks",)
    fas = normalize_recipe({"type": "minecraft:crafting_shapeless", "ingredients": [{"item": "minecraft:iron_ingot"}, {"item": "minecraft:flint"}], "result": {"item": "minecraft:flint_and_steel"}})
    assert fas is not None and fas.grid == 2 and len(fas.ingredients) == 2
    torch = normalize_recipe({"type": "minecraft:crafting_shaped", "pattern": ["X", "#"], "key": {"X": [{"item": "minecraft:coal"}, {"item": "minecraft:charcoal"}], "#": {"item": "minecraft:stick"}}, "result": {"item": "minecraft:torch", "count": 4}})
    assert torch is not None and torch.count == 4
    assert ("minecraft:charcoal", "minecraft:coal") in [i.any_of for i in torch.ingredients]
    smelt = normalize_recipe({"type": "minecraft:smelting", "ingredient": {"item": "minecraft:iron_ore"}, "result": "minecraft:iron_ingot", "cookingtime": 200})
    assert smelt is not None and smelt.station == "furnace" and smelt.cooking_ticks == 200
    assert normalize_recipe({"type": "minecraft:blasting", "ingredient": {"item": "a"}, "result": "b"}) is None
    assert normalize_recipe({"type": "minecraft:crafting_special_bookcloning"}) is None
    with pytest.raises(ValueError):
        RecipeValue(kind="crafting_shaped", result="x", ingredients=[{"any_of": ["y"]}])  # grid missing


def test_tags_resolve_nested_and_refuse_cycles(tmp_path):
    reader = DirectoryDataPack(write_synthetic_datapack(tmp_path / "p"))
    tags = resolve_item_tags(reader)
    assert tags["minecraft:logs"] == ("minecraft:oak_log", "minecraft:oak_wood", "minecraft:spruce_log")
    cyc = tmp_path / "c" / "data" / "minecraft" / "tags" / "items"
    cyc.mkdir(parents=True)
    (cyc / "a.json").write_text(json.dumps({"values": ["#minecraft:b"]}))
    (cyc / "b.json").write_text(json.dumps({"values": ["#minecraft:a"]}))
    with pytest.raises(ValueError):
        resolve_item_tags(DirectoryDataPack(tmp_path / "c"))


def test_recipe_unlocks_from_advancements(tmp_path):
    unlocks = parse_recipe_unlocks(DirectoryDataPack(write_synthetic_datapack(tmp_path / "p")))
    assert unlocks["minecraft:oak_planks"].items_any_of == ("#minecraft:oak_logs",)
    assert unlocks["minecraft:oak_boat"].items_any_of == () and unlocks["minecraft:oak_boat"].other == ("minecraft:enter_block minecraft:water",)
    assert unlocks["minecraft:bucket"].items_any_of == ("minecraft:iron_ingot",)


def test_recipe_closure_follows_tags_and_alternatives(tmp_path):
    reader = DirectoryDataPack(write_synthetic_datapack(tmp_path / "p"))
    tags = resolve_item_tags(reader)
    recipes = {s: r for s in reader.list("recipes") if (r := normalize_recipe(reader.read("recipes", s))) is not None}
    keep = recipe_closure(recipes, tags, ["minecraft:shield"])
    assert {"shield", "oak_planks", "spruce_planks", "iron_ingot", "iron_ingot_from_nuggets", "iron_nugget"} <= keep
    assert "bucket" not in keep and "torch" not in keep


def test_zip_reader_lists_like_directory_reader(tmp_path):
    z = ZipDataPack(write_synthetic_jar(tmp_path / "c.jar"))
    d = DirectoryDataPack(write_synthetic_datapack(tmp_path / "p"))
    try:
        for sub in ("recipes", "tags/items", "loot_tables", "advancements/recipes"):
            assert z.list(sub) == d.list(sub)
        assert z.read("recipes", "bucket") == d.read("recipes", "bucket")
    finally:
        z.close()


# --- loot summaries (closed form) -------------------------------------------------------------------------------------------


def test_loot_summary_closed_form_matches_hand_math():
    s = summarize_loot_table("chests/buried_treasure", SYNTHETIC_LOOT["chests/buried_treasure"])
    iron = s.items["minecraft:iron_ingot"]
    assert iron.mean == pytest.approx(6.5 * 20 / 35 * 2.5, abs=1e-6)  # E[rolls] * P(entry) * E[count]
    q = 20 / 35
    p_none = sum(0.25 * (1 - q) ** r for r in (5, 6, 7, 8))
    assert iron.p_any == pytest.approx(1 - p_none, abs=1e-6)
    assert s.items["minecraft:heart_of_the_sea"].p_any == 1.0
    barter = summarize_loot_table("gameplay/piglin_bartering", SYNTHETIC_LOOT["gameplay/piglin_bartering"])
    assert barter.items["minecraft:ender_pearl"].p_any == pytest.approx(20 / 423, abs=1e-6)
    assert barter.items["minecraft:ender_pearl"].mean == pytest.approx(20 / 423 * 6, abs=1e-6)
    assert "minecraft:potion[fire_resistance]" in barter.items
    blaze = summarize_loot_table("entities/blaze", SYNTHETIC_LOOT["entities/blaze"])
    assert blaze.items["minecraft:blaze_rod"].p_any == pytest.approx(0.5)
    assert any("killed_by_player" in u for u in blaze.unsupported) and any("looting" in u for u in blaze.unsupported)


def test_loot_summary_binomial_chance_and_empty_entries_match_monte_carlo():
    table = {
        "pools": [
            {
                "rolls": {"type": "minecraft:binomial", "n": 3, "p": 0.5},
                "conditions": [{"condition": "minecraft:random_chance", "chance": 0.6}],
                "entries": [
                    {"type": "minecraft:item", "name": "minecraft:string", "weight": 1, "functions": [{"function": "minecraft:set_count", "count": {"type": "minecraft:uniform", "min": 0, "max": 2}}]},
                    {"type": "minecraft:empty", "weight": 3},
                ],
            },
            {"rolls": 2, "entries": [{"type": "minecraft:item", "name": "minecraft:string"}, {"type": "minecraft:loot_table", "name": "x", "weight": 1}]},
        ]
    }
    s = summarize_loot_table("custom/test", table)
    assert any("loot_table" in u for u in s.unsupported)
    rng = random.Random(1234)
    n = 200_000
    hits = total = 0
    for _ in range(n):
        got = 0
        if rng.random() < 0.6:
            for _ in range(sum(rng.random() < 0.5 for _ in range(3))):
                if rng.random() < 0.25:
                    got += rng.randint(0, 2)
        for _ in range(2):
            if rng.random() < 0.5:  # the skipped nested table keeps its weight
                got += 1
        hits += got > 0
        total += got
    assert s.items["minecraft:string"].p_any == pytest.approx(hits / n, abs=0.005)
    assert s.items["minecraft:string"].mean == pytest.approx(total / n, abs=0.01)


def test_cross_check_reports_core_mismatch():
    core = FactBase.load_core()
    bad = dict(SYNTHETIC_LOOT["gameplay/piglin_bartering"])
    bad = json.loads(json.dumps(bad))
    bad["pools"][0]["entries"][0]["weight"] = 40  # the corrupted "40 of 469"-style value
    s = summarize_loot_table("gameplay/piglin_bartering", bad)
    msgs = cross_check_datapack({"gameplay/piglin_bartering": s}, {}, core)
    assert any("pearls per barter" in m for m in msgs)


# --- real sources (skipped unless enabled) -------------------------------------------------------------------------------------


@pytest.mark.untested_integration
@pytest.mark.skipif(not os.environ.get("RSG__PATHS__CLIENT_JAR_PATH"), reason="needs the user's 1.16.1 client jar (RSG__PATHS__CLIENT_JAR_PATH)")
def test_real_jar_import_cross_checks_clean(tmp_path, fact_token):
    from rsg.core.config import Settings

    settings = Settings.load()
    rep = jar.run(settings, fact_token, out_dir=tmp_path)
    assert rep.cross_checks == [], rep.render()
    _assert_lint_clean(tmp_path)
