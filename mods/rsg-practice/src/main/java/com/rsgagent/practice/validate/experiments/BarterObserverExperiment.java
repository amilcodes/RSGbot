package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Stats;
import com.rsgagent.practice.validate.ValidateHooks;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.ItemEntity;
import net.minecraft.item.Item;
import net.minecraft.item.Items;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.Box;

import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.function.Consumer;

/**
 * V12 {@code barter_observer} (semi-automatic, operator: agent or human): set up by the
 * {@code pearls.barter_booth} scenario when available; the operator throws gold through the
 * booth window. Uses the {@code mixin.validate.PiglinBrainMixin} hooks: every gold pickup by a
 * piglin (adult or baby), every barter (input, outputs). Every gold ingot item the player throws
 * is followed until a piglin takes it or it disappears otherwise (despawn, lava, fire: "lost").
 * Pearls reaching the player's inventory are counted. One sample per barter. Ends after
 * {@code ingots} barters or {@code done}. Owner: validate.
 */
public final class BarterObserverExperiment extends ObserverExperiment {
    private final Map<UUID, Long> goldInFlight = new HashMap<>();
    private final Set<UUID> takenByPiglin = new HashSet<>();
    private final Set<UUID> adultsServed = new HashSet<>();
    private int thrown, takenAdult, takenBaby, lost, barters, pearlsOut, otherOut, playerPearlsStart, playerPearlsMax;
    private long firstThrowTick = -1, lastBarterTick = -1;
    private final Map<String, Integer> outputs = new HashMap<>();
    private Consumer<JsonObject> lootL, barterL;
    private ExperimentRun run;

    @Override
    protected int targetSamples(ExperimentRun run) {
        return run.pInt("ingots", 100);
    }

    @Override
    protected void setup(ExperimentRun run) {
        this.run = run;
        ServerPlayerEntity p = run.lab.requirePlayer();
        playerPearlsStart = count(p, Items.ENDER_PEARL);
        playerPearlsMax = playerPearlsStart;
        lootL = d -> {
            if (!"minecraft:gold_ingot".equals(Json.str(d, "item", null))) return;
            JsonObject pig = Json.o(d, "piglin");
            boolean baby = Json.b(pig, "baby", false);
            if (baby) takenBaby++;
            else takenAdult++;
            JsonElement ent = d.get("item_entity");
            if (ent != null && ent.isJsonObject()) {
                try {
                    takenByPiglin.add(UUID.fromString(Json.str(ent.getAsJsonObject(), "uuid", "")));
                } catch (IllegalArgumentException ignored) {
                    // no uuid
                }
            }
        };
        barterL = d -> {
            JsonObject pig = Json.o(d, "piglin");
            if (Json.b(pig, "baby", false)) return;
            barters++;
            lastBarterTick = this.run.ticks;
            try {
                adultsServed.add(UUID.fromString(Json.str(pig, "uuid", "")));
            } catch (IllegalArgumentException ignored) {
                // no uuid
            }
            int pearls = 0;
            for (JsonElement o : d.getAsJsonArray("outputs")) {
                String item = Json.str(o.getAsJsonObject(), "item", "");
                int n = Json.i(o.getAsJsonObject(), "count", 0);
                outputs.merge(item, n, Integer::sum);
                if (item.equals("minecraft:ender_pearl")) pearls += n;
                else otherOut += n;
            }
            pearlsOut += pearls;
            this.run.sample(Json.obj("barter", barters), Json.obj("piglin", pig, "input", d.get("input"), "outputs", d.get("outputs"),
                    "pearls", pearls, "seconds_since_first_throw", firstThrowTick < 0 ? null : Stats.round((this.run.ticks - firstThrowTick) / 20.0)), "ok");
        };
        ValidateHooks.BarterLog.LOOT.add(lootL);
        ValidateHooks.BarterLog.BARTER.add(barterL);
    }

    private static int count(ServerPlayerEntity p, Item item) {
        int n = 0;
        for (int i = 0; i < p.inventory.size(); i++) if (p.inventory.getStack(i).getItem() == item) n += p.inventory.getStack(i).getCount();
        return n;
    }

    @Override
    protected void everyTick(ExperimentRun run) {
        ServerPlayerEntity p = run.lab.player();
        if (p == null) return;
        ServerWorld w = p.getServerWorld();
        Set<UUID> seen = new HashSet<>();
        for (ItemEntity it : w.getEntities(EntityType.ITEM, new Box(p.getBlockPos()).expand(run.pInt("watch_radius", 24)),
                e -> e.getStack().getItem() == Items.GOLD_INGOT && p.getUuid().equals(e.getThrower()))) {
            seen.add(it.getUuid());
            if (!goldInFlight.containsKey(it.getUuid())) {
                goldInFlight.put(it.getUuid(), run.ticks);
                thrown += it.getStack().getCount();
                if (firstThrowTick < 0) firstThrowTick = run.ticks;
            }
        }
        goldInFlight.entrySet().removeIf(e -> {
            if (seen.contains(e.getKey())) return false;
            if (!takenByPiglin.contains(e.getKey())) lost++;
            return true;
        });
        playerPearlsMax = Math.max(playerPearlsMax, count(p, Items.ENDER_PEARL));
    }

    @Override
    protected void observe(ExperimentRun run) {
        // barters are recorded as they happen (everyTick + hooks)
    }

    @Override
    public void cleanup(ExperimentRun run) {
        if (lootL != null) ValidateHooks.BarterLog.LOOT.remove(lootL);
        if (barterL != null) ValidateHooks.BarterLog.BARTER.remove(barterL);
        super.cleanup(run);
    }

    @Override
    protected void summarize(ExperimentRun run) {
        double seconds = firstThrowTick < 0 || lastBarterTick < 0 ? 0 : (lastBarterTick - firstThrowTick) / 20.0;
        JsonObject outs = new JsonObject();
        for (Map.Entry<String, Integer> e : outputs.entrySet()) outs.addProperty(e.getKey(), e.getValue());
        JsonObject m = Json.obj(
                "ingots_thrown", thrown,
                "barters", barters,
                "piglins_served", adultsServed.size(),
                "pearls_out", pearlsOut,
                "pearls_collected_by_player", playerPearlsMax - playerPearlsStart,
                "other_items_out", otherOut,
                "seconds", Stats.round(seconds),
                "seconds_per_ingot", barters == 0 ? null : Stats.round(seconds / barters),
                "minutes_per_100_ingots", barters == 0 ? null : Stats.round(seconds / barters * 100.0 / 60.0),
                "losses", Json.obj("baby_pickups", takenBaby, "lost_otherwise", lost),
                "adult_pickups", takenAdult,
                "outputs", outs);
        run.summary.add("throughput", m);
        run.summary.add("marks", run.marks);
        if (barters > 0) run.measured("booth.barter_throughput", m);
        run.verdict = "inconclusive"; // the fact is a planning estimate; Python compares the rate with its budget
    }
}
