package com.rsgagent.practice.scenario;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.SpawnGroup;
import net.minecraft.entity.boss.dragon.EnderDragonFight;
import net.minecraft.entity.decoration.EndCrystalEntity;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.Identifier;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;
import net.minecraft.world.World;

import java.util.Locale;

/**
 * One scoring predicate of a scenario (DESIGN.md "Scoring predicates"). State predicates are
 * re-evaluated on every check; {@code event} predicates are sticky once a matching event was
 * posted after setup. {@code met_at_tick} is the first server tick the predicate held.
 * Server thread only. Owner: scenario.
 */
public final class ScenarioPredicate {
    public final JsonObject spec;
    public final String kind;
    public boolean met;
    public long metAtTick = -1;
    /** Event predicates only: a matching event has been seen. */
    boolean eventSeen;

    public ScenarioPredicate(JsonObject spec) {
        this.spec = spec;
        this.kind = Json.str(spec, "kind", "unknown");
    }

    public boolean isEvent() {
        return "event".equals(kind);
    }

    public JsonObject toJson() {
        JsonObject o = new JsonObject();
        for (java.util.Map.Entry<String, JsonElement> e : spec.entrySet()) o.add(e.getKey(), e.getValue());
        o.addProperty("met", met);
        o.add("met_at_tick", metAtTick < 0 ? null : Json.of(metAtTick));
        return o;
    }

    /** Called for every server-side event after setup; marks matching event predicates. */
    void onEvent(String event, JsonObject data) {
        if (!isEvent() || eventSeen) return;
        if (!event.equals(Json.str(spec, "event", null))) return;
        String src = Json.str(spec, "source", null);
        if (src != null && !src.equals(Json.str(data, "source", Json.str(data, "cause", null)))) return;
        String attacker = Json.str(spec, "source_attacker", null);
        if (attacker != null && !attackerMatches(attacker, data)) return;
        eventSeen = true;
    }

    static boolean attackerMatches(String spec, JsonObject data) {
        JsonElement a = data.get("attacker");
        if (a == null || !a.isJsonObject()) return false;
        String type = Json.str(a.getAsJsonObject(), "type", null);
        if (type == null) return false;
        for (String alt : spec.split("\\|")) {
            String s = alt.trim();
            if (s.equals("#hostile")) {
                EntityType<?> t = Registry.ENTITY_TYPE.get(new Identifier(type));
                if (t.getSpawnGroup() == SpawnGroup.MONSTER) return true;
            } else if (type.equals(s.indexOf(':') < 0 ? "minecraft:" + s : s)) {
                return true;
            }
        }
        return false;
    }

    /** Re-evaluates; returns true when this call flipped {@link #met} to true for the first time. */
    boolean check(ScenarioRun run, long tick) {
        boolean now;
        try {
            now = evaluate(run);
        } catch (RuntimeException e) {
            now = false;
        }
        met = now;
        if (now && metAtTick < 0) {
            metAtTick = tick;
            return true;
        }
        return false;
    }

    private boolean evaluate(ScenarioRun run) {
        ServerPlayerEntity p = run.player();
        switch (kind) {
            case "event":
                return eventSeen;
            case "inventory_count":
                return p != null && ScenarioUtil.count(p, Json.str(spec, "item", "")) >= Json.i(spec, "min", 1);
            case "inventory_all": {
                if (p == null) return false;
                JsonArray items = spec.has("items") ? spec.getAsJsonArray("items") : new JsonArray();
                for (JsonElement e : items) {
                    JsonObject it = e.getAsJsonObject();
                    if (ScenarioUtil.count(p, Json.str(it, "item", "")) < Json.i(it, "min", 1)) return false;
                }
                return true;
            }
            case "dimension":
                return p != null && ScenarioUtil.dimId(p.world).equals(dimNorm(Json.str(spec, "is", "")));
            case "within_anchor":
            case "distance_from_anchor": {
                if (p == null) return false;
                String name = Json.str(spec, "anchor", "");
                Vec3d a = run.anchorPos(name);
                String dim = run.anchorDimension(name);
                if (a == null || dim == null || !dim.equals(ScenarioUtil.dimId(p.world))) {
                    // Different dimension: infinitely far.
                    return "distance_from_anchor".equals(kind) && a != null;
                }
                boolean horizontal = Json.b(spec, "horizontal", "distance_from_anchor".equals(kind));
                double d = horizontal ? ScenarioUtil.horizDist(p.getPos(), a) : p.getPos().distanceTo(a);
                return "within_anchor".equals(kind) ? d <= Json.d(spec, "radius", 4) : d >= Json.d(spec, "min", 32);
            }
            case "within_xz": {
                if (p == null) return false;
                String dim = Json.str(spec, "dimension", run.definition.dimension);
                if (dim != null && !ScenarioUtil.dimId(p.world).equals(dimNorm(dim))) return false;
                JsonArray c = spec.getAsJsonArray("center");
                double dx = p.getX() - c.get(0).getAsDouble();
                double dz = p.getZ() - c.get(1).getAsDouble();
                return Math.sqrt(dx * dx + dz * dz) <= Json.d(spec, "radius", 8);
            }
            case "block_near_anchor":
            case "blocks_around_anchor": {
                String name = Json.str(spec, "anchor", "");
                Vec3d a = run.anchorPos(name);
                String dim = run.anchorDimension(name);
                if (a == null || dim == null) return false;
                ServerWorld w = ScenarioUtil.world(run.server, dim);
                int r = "block_near_anchor".equals(kind) ? Json.i(spec, "radius", 8) : 3;
                int need = "block_near_anchor".equals(kind) ? 1 : Json.i(spec, "min", 1);
                String block = Json.str(spec, "block", "");
                BlockPos c = new BlockPos(a);
                int n = 0;
                for (BlockPos q : BlockPos.iterate(c.add(-r, -r, -r), c.add(r, r, r))) {
                    if (!w.isChunkLoaded(q)) continue;
                    if (ScenarioUtil.isBlock(w.getBlockState(q), block) && ++n >= need) return true;
                }
                return false;
            }
            case "elapsed":
                return run.startServerTick >= 0 && run.server.getTicks() - run.startServerTick >= Json.d(spec, "seconds", 0) * 20.0;
            case "health_below":
                return p != null && p.getHealth() < Json.d(spec, "hp", 1);
            case "health_at_least":
                return p != null && p.isAlive() && p.getHealth() >= Json.d(spec, "hp", 1);
            case "day_time_reached": {
                long t = Json.l(spec, "t", 0) % 24000L;
                long startMod = Math.floorMod(run.startTimeOfDay, 24000L);
                long target = run.startTimeOfDay + Math.floorMod(t - startMod, 24000L);
                return run.server.getOverworld().getTimeOfDay() >= target;
            }
            case "dragon": {
                ServerWorld end = run.server.getWorld(World.END);
                if (end == null) return false;
                boolean ok = true;
                if (spec.has("crystals_max")) ok = crystalsAlive(end) <= Json.i(spec, "crystals_max", 0);
                if (spec.has("dead") && Json.b(spec, "dead", true)) {
                    EnderDragonFight fight = end.getEnderDragonFight();
                    ok &= end.getAliveEnderDragons().isEmpty() && fight != null && fight.hasPreviouslyKilled();
                }
                return ok;
            }
            case "recovered_items_frac": {
                if (p == null || !p.isAlive()) return false;
                int before = Json.i(run.setup, "pre_death_item_count", 0);
                if (before <= 0) return false;
                return ScenarioUtil.totalItems(p) / (double) before >= Json.d(spec, "min", 0.9);
            }
            default:
                return false;
        }
    }

    /** End crystals alive within 150 blocks of the End origin (the pillar ring). */
    public static int crystalsAlive(ServerWorld end) {
        return end.getEntities(EndCrystalEntity.class, new Box(-150, 0, -150, 150, 256, 150), e -> e.isAlive()).size();
    }

    static String dimNorm(String d) {
        String s = d.toLowerCase(Locale.ROOT);
        if (s.indexOf(':') < 0) s = "minecraft:" + s;
        if (s.equals("minecraft:nether")) return "minecraft:the_nether";
        if (s.equals("minecraft:end")) return "minecraft:the_end";
        return s;
    }
}
