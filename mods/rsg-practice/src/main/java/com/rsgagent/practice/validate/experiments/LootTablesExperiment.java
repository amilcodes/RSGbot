package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.Experiment;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.enchantment.Enchantment;
import net.minecraft.enchantment.EnchantmentHelper;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.mob.PiglinEntity;
import net.minecraft.inventory.SimpleInventory;
import net.minecraft.item.ItemStack;
import net.minecraft.item.Items;
import net.minecraft.loot.LootTable;
import net.minecraft.loot.context.LootContext;
import net.minecraft.loot.context.LootContextParameters;
import net.minecraft.loot.context.LootContextType;
import net.minecraft.loot.context.LootContextTypes;
import net.minecraft.potion.PotionUtil;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.Identifier;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.registry.Registry;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.TreeMap;

/**
 * V21 {@code loot_tables}: Monte Carlo of the 1.16.1 loot tables exactly as the running game
 * rolls them. The tables come from the integrated server's {@code LootManager}, i.e. the data
 * pack inside the 1.16.1 jar, never from the current wiki. Chest tables are rolled the way
 * {@code LootableContainerBlockEntity#checkLootInteraction} does (CHEST context with
 * {@code POSITION}, {@code LootTable#supplyInventory} into a 27-slot inventory, so stack
 * splitting and over-fill behave as in a real chest); the barter table the way
 * {@code PiglinBrain#getBarteredItem} does (BARTER context with a piglin as {@code THIS_ENTITY}).
 *
 * <p>Each table gives one sample: per item key (item id, plus the potion id for potions and the
 * enchantments for enchanted books) the presence probability, the mean count and the full count
 * histogram (zeros included), so Python can recompute every route figure ("7+ iron in a
 * shipwreck treasure chest", "both chests together", "pearls per barter") and compare it with
 * its exact calculation from the jar's JSON. Read-only: no world changes, no player needed.
 * Work is spread over ticks ({@code rolls_per_tick}). Owner: validate.
 */
public final class LootTablesExperiment implements Experiment {
    /** Tables the route reads odds from (playbook: Overworld kit, portal, bastion, fortress, stronghold). */
    static final String[] DEFAULT_TABLES = {
            "minecraft:chests/shipwreck_treasure",
            "minecraft:chests/shipwreck_supply",
            "minecraft:chests/buried_treasure",
            "minecraft:chests/village/village_weaponsmith",
            "minecraft:chests/village/village_toolsmith",
            "minecraft:chests/ruined_portal",
            "minecraft:chests/bastion_bridge",
            "minecraft:chests/bastion_other",
            "minecraft:chests/bastion_treasure",
            "minecraft:chests/bastion_hoglin_stable",
            "minecraft:chests/nether_bridge",
            "minecraft:chests/stronghold_corridor",
            "minecraft:chests/stronghold_crossing",
            "minecraft:chests/stronghold_library",
            "minecraft:chests/desert_pyramid",
            "minecraft:gameplay/piglin_bartering"};

    private final List<String> tables = new ArrayList<>();
    private int tableIdx;
    private int rollsDone;
    private int rollsPerTable;
    private int rollsPerTick;
    private Random random;
    private ServerWorld world;
    private PiglinEntity piglin;
    private LootTable current;
    /** item key -> (count -> rolls with that count), counts > 0 only. */
    private final Map<String, TreeMap<Integer, Integer>> hist = new TreeMap<>();
    private int emptyRolls;
    private int overfills;
    private final JsonArray summaryRows = new JsonArray();

    @Override
    public boolean needsPlayer() {
        return false;
    }

    @Override
    public void begin(ExperimentRun run) {
        world = run.server.getOverworld();
        tables.addAll(run.pStrings("tables", DEFAULT_TABLES));
        rollsPerTable = Math.max(1, run.pInt("rolls", 20000));
        rollsPerTick = Math.max(1, run.pInt("rolls_per_tick", 2000));
        random = new Random(run.pLong("seed", 1161L));
        run.summary.addProperty("source", "integrated server LootManager (data pack inside the 1.16.1 jar)");
        run.summary.addProperty("rolls_per_table", rollsPerTable);
        run.summary.addProperty("seed", run.pLong("seed", 1161L));
        tableIdx = -1;
        nextTable(run);
    }

    private void nextTable(ExperimentRun run) {
        tableIdx++;
        rollsDone = 0;
        hist.clear();
        emptyRolls = 0;
        overfills = 0;
        current = null;
        while (tableIdx < tables.size()) {
            Identifier id = new Identifier(tables.get(tableIdx));
            if (!run.server.getLootManager().getTableIds().contains(id)) {
                run.sample(Json.obj("table", id.toString()), Json.obj("reason", "no such loot table in this game version"), "error");
                tableIdx++;
                continue;
            }
            current = run.server.getLootManager().getTable(id);
            LootContextType t = current.getType();
            if (t != LootContextTypes.CHEST && t != LootContextTypes.BARTER) {
                run.sample(Json.obj("table", id.toString()), Json.obj("reason", "unsupported loot context type (chest and barter tables only)"), "skipped");
                current = null;
                tableIdx++;
                continue;
            }
            return;
        }
    }

    @Override
    public boolean tick(ExperimentRun run) {
        if (current == null) return false;
        boolean barter = current.getType() == LootContextTypes.BARTER;
        for (int k = 0; k < rollsPerTick && rollsDone < rollsPerTable; k++, rollsDone++) {
            List<ItemStack> stacks = new ArrayList<>();
            if (barter) {
                if (piglin == null) piglin = EntityType.PIGLIN.create(world); // never spawned
                LootContext ctx = new LootContext.Builder(world).parameter(LootContextParameters.THIS_ENTITY, piglin)
                        .random(random).build(LootContextTypes.BARTER);
                stacks.addAll(current.generateLoot(ctx));
            } else {
                LootContext ctx = new LootContext.Builder(world).parameter(LootContextParameters.POSITION, BlockPos.ORIGIN)
                        .random(random.nextLong()).build(LootContextTypes.CHEST);
                SimpleInventory inv = new SimpleInventory(27);
                current.supplyInventory(inv, ctx);
                for (int i = 0; i < inv.size(); i++) {
                    ItemStack s = inv.getStack(i);
                    if (!s.isEmpty()) stacks.add(s);
                }
                if (stacks.size() >= inv.size()) overfills++; // every slot used: vanilla may have dropped stacks
            }
            Map<String, Integer> roll = new TreeMap<>();
            for (ItemStack s : stacks) {
                if (s.isEmpty()) continue;
                roll.merge(key(s), s.getCount(), Integer::sum);
            }
            if (roll.isEmpty()) emptyRolls++;
            for (Map.Entry<String, Integer> e : roll.entrySet()) {
                hist.computeIfAbsent(e.getKey(), x -> new TreeMap<>()).merge(e.getValue(), 1, Integer::sum);
            }
        }
        if (rollsDone >= rollsPerTable) {
            emitTable(run);
            nextTable(run);
        }
        return current != null;
    }

    private void emitTable(ExperimentRun run) {
        String table = tables.get(tableIdx);
        JsonObject items = new JsonObject();
        for (Map.Entry<String, TreeMap<Integer, Integer>> e : hist.entrySet()) {
            int present = 0;
            long total = 0;
            JsonObject h = new JsonObject();
            for (Map.Entry<Integer, Integer> c : e.getValue().entrySet()) {
                present += c.getValue();
                total += (long) c.getKey() * c.getValue();
            }
            h.addProperty("0", rollsPerTable - present);
            for (Map.Entry<Integer, Integer> c : e.getValue().entrySet()) h.addProperty(String.valueOf(c.getKey()), c.getValue());
            items.add(e.getKey(), Json.obj(
                    "p_present", Stats.round(present / (double) rollsPerTable),
                    "mean_count", Stats.round(total / (double) rollsPerTable),
                    "hist", h));
        }
        boolean barter = current.getType() == LootContextTypes.BARTER;
        run.sample(Json.obj("table", table, "context", barter ? "barter" : "chest"),
                Json.obj("rolls", rollsPerTable, "empty_frac", Stats.round(emptyRolls / (double) rollsPerTable),
                        "overfilled_rolls", barter ? null : overfills, "items", items), "ok");
        JsonObject row = Json.obj("table", table, "items", hist.size());
        TreeMap<Integer, Integer> iron = hist.get("minecraft:iron_ingot");
        if (iron != null) row.add("p_iron_ingot_at_least", atLeast(iron, rollsPerTable, 1, 3, 5, 7, 8));
        TreeMap<Integer, Integer> pearls = hist.get("minecraft:ender_pearl");
        if (pearls != null) row.add("p_ender_pearl_at_least", atLeast(pearls, rollsPerTable, 1, 4, 8));
        summaryRows.add(row);
    }

    private static JsonObject atLeast(TreeMap<Integer, Integer> h, int rolls, int... ks) {
        JsonObject o = new JsonObject();
        for (int k : ks) {
            int n = 0;
            for (Map.Entry<Integer, Integer> e : h.tailMap(k, true).entrySet()) n += e.getValue();
            o.addProperty(String.valueOf(k), Stats.round(n / (double) rolls));
        }
        return o;
    }

    /** Item id, plus the potion id for potions and the enchantments for enchanted books / enchanted gear. */
    static String key(ItemStack s) {
        String id = Registry.ITEM.getId(s.getItem()).toString();
        if (s.getItem() == Items.POTION || s.getItem() == Items.SPLASH_POTION || s.getItem() == Items.LINGERING_POTION
                || s.getItem() == Items.TIPPED_ARROW) {
            return id + "{" + Registry.POTION.getId(PotionUtil.getPotion(s)) + "}";
        }
        if (s.getItem() == Items.ENCHANTED_BOOK) {
            StringBuilder b = new StringBuilder(id).append('{');
            boolean first = true;
            for (Map.Entry<Enchantment, Integer> e : EnchantmentHelper.get(s).entrySet()) {
                if (!first) b.append(',');
                b.append(Registry.ENCHANTMENT.getId(e.getKey())).append('=').append(e.getValue());
                first = false;
            }
            return b.append('}').toString();
        }
        return id;
    }

    @Override
    public void finish(ExperimentRun run) {
        run.summary.add("tables", summaryRows);
        if (summaryRows.size() > 0) {
            run.measured("loot.chest_odds_source", Json.obj(
                    "source", "1.16.1 jar data pack via the integrated server LootManager (Monte Carlo)",
                    "rolls_per_table", rollsPerTable,
                    "tables", summaryRows,
                    "note", "per-item histograms are in the samples; Python's exact computation from the jar JSON is the reference"));
        }
        run.verdict = "inconclusive"; // the fact is about provenance; Python compares these against its exact odds
    }

    @Override
    public void cleanup(ExperimentRun run) {
        piglin = null;
        run.lab.restoreAll();
    }
}
