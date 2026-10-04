package com.rsgagent.practice.oracle;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.api.OpContext;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.scenario.BastionType;
import com.rsgagent.practice.scenario.LocatedStructure;
import com.rsgagent.practice.scenario.StructureLocator;
import com.rsgagent.practice.tick.TickComponent;
import net.minecraft.entity.Entity;
import net.minecraft.entity.ItemEntity;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.command.CommandOutput;
import net.minecraft.server.command.ServerCommandSource;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.text.LiteralText;
import net.minecraft.text.Text;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Vec2f;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.World;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.function.Predicate;

/**
 * Handlers for the oracle's state ops and {@code world.command} (PROTOCOL.md section 6). Every
 * handler here runs on the server thread ({@code OpThread.SERVER}); argument errors throw
 * {@link OpException#badRequest}. Owner: oracle.
 */
final class OracleOps {
    static final List<String> DEFAULT_STRUCTURE_KINDS = Collections.unmodifiableList(
            Arrays.asList("bastion_remnant", "fortress", "stronghold"));
    private static final Set<String> NETHER_KINDS = new HashSet<>(Arrays.asList(
            "bastion_remnant", "fortress", "nether_fossil", "ruined_portal_nether"));
    private static final Set<String> SNAPSHOT_PARTS = new HashSet<>(Arrays.asList(
            "player", "world", "entities", "dragon", "tick", "eye_target", "scenario"));

    private final PracticeContext ctx;

    OracleOps(PracticeContext ctx) {
        this.ctx = ctx;
    }

    // ------------------------------------------------------------------------------------------
    // argument helpers
    // ------------------------------------------------------------------------------------------

    static MinecraftServer server(OpContext c) throws OpException {
        MinecraftServer s = c.server();
        if (s == null) throw new OpException("no_world", "no world is loaded");
        return s;
    }

    /** {@code args.player} by name, else the first player (singleplayer: the only one). */
    static ServerPlayerEntity player(MinecraftServer s, JsonObject a, boolean required) throws OpException {
        String name = Json.str(a, "player", null);
        ServerPlayerEntity p;
        if (name != null) {
            p = s.getPlayerManager().getPlayer(name);
            if (p == null && required) throw new OpException(OpException.NOT_AVAILABLE, "no player named " + name);
        } else {
            List<ServerPlayerEntity> list = s.getPlayerManager().getPlayerList();
            p = list.isEmpty() ? null : list.get(0);
            if (p == null && required) throw new OpException(OpException.NOT_AVAILABLE, "no player is connected");
        }
        return p;
    }

    static ServerWorld world(MinecraftServer s, String dimension) throws OpException {
        for (ServerWorld w : s.getWorlds()) {
            if (StateQueries.dim(w).equals(dimension)) return w;
        }
        throw OpException.badRequest("unknown dimension " + dimension);
    }

    /** {@code args.dimension}, else the player's world, else the overworld. */
    static ServerWorld worldArg(MinecraftServer s, JsonObject a, ServerPlayerEntity p) throws OpException {
        String d = Json.str(a, "dimension", null);
        if (d != null) return world(s, d);
        return p != null ? p.getServerWorld() : s.getOverworld();
    }

    static Vec3d vec3(JsonObject a, String key) throws OpException {
        JsonElement e = a.get(key);
        if (e == null || e.isJsonNull()) return null;
        if (!e.isJsonArray() || e.getAsJsonArray().size() != 3) throw OpException.badRequest(key + " must be [x, y, z]");
        JsonArray arr = e.getAsJsonArray();
        try {
            return new Vec3d(arr.get(0).getAsDouble(), arr.get(1).getAsDouble(), arr.get(2).getAsDouble());
        } catch (RuntimeException ex) {
            throw OpException.badRequest(key + " must be [x, y, z] numbers");
        }
    }

    static Set<String> strings(JsonObject a, String key) throws OpException {
        JsonElement e = a.get(key);
        if (e == null || e.isJsonNull()) return null;
        if (!e.isJsonArray()) throw OpException.badRequest(key + " must be an array of strings");
        Set<String> s = new LinkedHashSet<>();
        for (JsonElement x : e.getAsJsonArray()) s.add(x.getAsString());
        return s;
    }

    private static Vec3d defaultCenter(ServerPlayerEntity p, ServerWorld w) {
        if (p != null && p.world == w) return p.getPos();
        return Vec3d.ZERO;
    }

    // ------------------------------------------------------------------------------------------
    // ops
    // ------------------------------------------------------------------------------------------

    JsonElement statePlayer(OpContext c, JsonObject a) throws OpException {
        MinecraftServer s = server(c);
        return StateQueries.player(player(s, a, true), Json.b(a, "inventory", true));
    }

    JsonElement stateWorld(OpContext c, JsonObject a) throws OpException {
        MinecraftServer s = server(c);
        return StateQueries.world(s, player(s, a, false));
    }

    JsonElement stateBlocks(OpContext c, JsonObject a) throws OpException {
        MinecraftServer s = server(c);
        ServerPlayerEntity p = player(s, a, false);
        ServerWorld w = worldArg(s, a, p);
        Vec3d center = vec3(a, "center");
        Vec3d min = vec3(a, "min");
        Vec3d max = vec3(a, "max");
        int limit = Math.max(0, Math.min(65536, Json.i(a, "limit", 4096)));
        Set<String> ids = strings(a, "ids");
        Set<String> cats = strings(a, "categories");
        if (cats != null) {
            for (String cat : cats) {
                if (!BlockCategories.ALL.contains(cat)) {
                    throw OpException.badRequest("unknown category " + cat + "; known: " + BlockCategories.ALL);
                }
            }
        }
        BlockPos lo, hi;
        if (min != null || max != null) {
            if (min == null || max == null) throw OpException.badRequest("min and max must be given together");
            lo = new BlockPos(min);
            hi = new BlockPos(max);
        } else {
            if (center == null) center = defaultCenter(p, w);
            int r = Json.i(a, "radius", 8);
            if (r < 0 || r > StateQueries.MAX_BLOCK_RADIUS) {
                throw OpException.badRequest("radius must be in [0, " + StateQueries.MAX_BLOCK_RADIUS + "]");
            }
            BlockPos cp = new BlockPos(center);
            lo = cp.add(-r, -r, -r);
            hi = cp.add(r, r, r);
        }
        JsonObject res = StateQueries.blockQuery(w, lo, hi, ids, cats, center, limit);
        res.addProperty("dimension", StateQueries.dim(w));
        res.add("min", Json.pos(lo));
        res.add("max", Json.pos(hi));
        return res;
    }

    JsonElement stateEntities(OpContext c, JsonObject a) throws OpException {
        MinecraftServer s = server(c);
        return entitiesJson(s, a, Json.d(a, "radius", 64.0));
    }

    private JsonObject entitiesJson(MinecraftServer s, JsonObject a, double radius) throws OpException {
        ServerPlayerEntity p = player(s, a, false);
        ServerWorld w = worldArg(s, a, p);
        Vec3d center = vec3(a, "center");
        if (center == null) center = defaultCenter(p, w);
        if (!(radius > 0) || radius > 512) throw OpException.badRequest("radius must be in (0, 512]");
        Set<String> types = strings(a, "types");
        boolean includeItems = Json.b(a, "include_items", true);
        boolean excludeSelf = Json.b(a, "exclude_self", true);
        final ServerPlayerEntity self = p;
        Predicate<Entity> filter = e -> {
            if (excludeSelf && e == self) return false;
            if (!includeItems && e instanceof ItemEntity) return false;
            return types == null || types.isEmpty() || types.contains(StateQueries.id(e));
        };
        JsonArray arr = StateQueries.entities(w, center, radius, filter);
        return Json.obj("entities", arr, "dimension", StateQueries.dim(w), "center", StateQueries.vec(center), "radius", radius);
    }

    JsonElement stateStructures(OpContext c, JsonObject a) throws OpException {
        MinecraftServer s = server(c);
        ServerPlayerEntity p = player(s, a, false);
        Set<String> kinds = strings(a, "kinds");
        if (kinds == null || kinds.isEmpty()) kinds = new LinkedHashSet<>(DEFAULT_STRUCTURE_KINDS);
        int radius = Math.max(1, Math.min(256, Json.i(a, "radius_chunks", 64)));
        int max = Math.max(1, Math.min(64, Json.i(a, "max", 8)));
        String bt = Json.str(a, "bastion_type", null);
        BastionType bastionType = null;
        if (bt != null) {
            try {
                bastionType = BastionType.valueOf(bt.toUpperCase(java.util.Locale.ROOT));
            } catch (IllegalArgumentException e) {
                throw OpException.badRequest("bastion_type must be bridge, housing, stables, treasure or unknown");
            }
        }
        String dimArg = Json.str(a, "dimension", null);
        Vec3d fromArg = vec3(a, "from");
        JsonArray out = new JsonArray();
        JsonObject froms = new JsonObject();
        for (String kind : kinds) {
            ServerWorld w = dimArg != null ? world(s, dimArg)
                    : s.getWorld(NETHER_KINDS.contains(kind) ? World.NETHER : World.OVERWORLD);
            if (w == null) continue;
            Vec3d from = fromArg != null ? fromArg : scaledFrom(p, w);
            froms.add(StateQueries.dim(w), StateQueries.vec(from));
            List<LocatedStructure> found;
            try {
                found = StructureLocator.list(w, kind, "bastion_remnant".equals(kind) ? bastionType : null,
                        new BlockPos(from), radius, max);
            } catch (UnsupportedOperationException e) {
                throw new OpException(OpException.NOT_IMPLEMENTED,
                        "state.structures needs scenario.StructureLocator, which is not implemented yet");
            }
            if (found == null) continue;
            for (LocatedStructure ls : found) out.add(ls.toJson());
        }
        return Json.obj("structures", out, "from", froms);
    }

    /** Player position converted into {@code w}'s coordinates (nether = overworld / 8). */
    private static Vec3d scaledFrom(ServerPlayerEntity p, ServerWorld w) {
        if (p == null) return Vec3d.ZERO;
        Vec3d pos = p.getPos();
        boolean pNether = p.world.getRegistryKey() == World.NETHER;
        boolean wNether = w.getRegistryKey() == World.NETHER;
        if (pNether == wNether) return pos;
        return wNether ? new Vec3d(pos.x / 8.0, pos.y, pos.z / 8.0) : new Vec3d(pos.x * 8.0, pos.y, pos.z * 8.0);
    }

    JsonElement stateEyeTarget(OpContext c, JsonObject a) throws OpException {
        MinecraftServer s = server(c);
        ServerPlayerEntity p = player(s, a, false);
        Vec3d from = vec3(a, "from");
        ServerWorld w;
        if (from == null) {
            if (p == null) throw OpException.badRequest("no player: give args.from");
            from = p.getPos();
            w = Json.str(a, "dimension", null) != null ? world(s, Json.str(a, "dimension", null)) : p.getServerWorld();
        } else {
            w = Json.str(a, "dimension", null) != null ? world(s, Json.str(a, "dimension", null)) : s.getOverworld();
        }
        return StateQueries.eyeTarget(w, from);
    }

    JsonElement stateDragon(OpContext c, JsonObject a) throws OpException {
        return StateQueries.dragon(server(c));
    }

    JsonElement stateSnapshot(OpContext c, JsonObject a) throws OpException {
        MinecraftServer s = server(c);
        Set<String> include = strings(a, "include");
        if (include == null) include = new LinkedHashSet<>(Arrays.asList("player", "world", "entities", "dragon", "tick"));
        for (String part : include) {
            if (!SNAPSHOT_PARTS.contains(part)) throw OpException.badRequest("unknown snapshot part " + part + "; known: " + SNAPSHOT_PARTS);
        }
        ServerPlayerEntity p = player(s, a, false);
        JsonObject o = new JsonObject();
        o.addProperty("server_tick", s.getTicks());
        o.addProperty("wall_ms", System.currentTimeMillis());
        o.addProperty("mono_ns", System.nanoTime());
        if (include.contains("player")) o.add("player", p == null ? JsonNull.INSTANCE : StateQueries.player(p, Json.b(a, "inventory", true)));
        if (include.contains("world")) o.add("world", StateQueries.world(s, p));
        if (include.contains("entities")) {
            o.add("entities", p == null && !a.has("center") ? new JsonArray()
                    : entitiesJson(s, a, Json.d(a, "entities_radius", 32.0)).get("entities"));
        }
        if (include.contains("dragon")) o.add("dragon", StateQueries.dragon(s));
        if (include.contains("eye_target")) o.add("eye_target", p == null ? JsonNull.INSTANCE : StateQueries.eyeTarget(p.getServerWorld(), p.getPos()));
        if (include.contains("tick")) o.add("tick", tickStatus());
        if (include.contains("scenario")) o.add("scenario", scenarioStatus());
        return o;
    }

    /** Deep copy of the active (or last) scenario record, or JSON null. Server thread. */
    static JsonElement scenarioStatus() {
        try {
            com.rsgagent.practice.scenario.ScenarioComponent sc = com.rsgagent.practice.scenario.ScenarioComponent.get();
            if (sc == null) return JsonNull.INSTANCE;
            JsonObject r = sc.runner().statusJson();
            return r == null ? JsonNull.INSTANCE : com.rsgagent.practice.scenario.ScenarioRunner.copy(r);
        } catch (RuntimeException e) {
            return Json.obj("error", e.toString());
        }
    }

    static JsonElement tickStatus() {
        try {
            JsonObject t = TickComponent.controller().status();
            return t == null ? JsonNull.INSTANCE : t;
        } catch (Throwable t) { // tick component absent, failed or not implemented
            return JsonNull.INSTANCE;
        }
    }

    /** {@code world.command}: runs a vanilla command at permission level 2, capturing feedback. */
    JsonElement worldCommand(OpContext c, JsonObject a) throws OpException {
        MinecraftServer s = server(c);
        String cmd = Json.str(a, "command", null);
        if (cmd == null || cmd.trim().isEmpty()) throw OpException.badRequest("args.command is required");
        if (cmd.startsWith("/")) cmd = cmd.substring(1);
        ServerPlayerEntity p = player(s, a, false);
        boolean asPlayer = Json.b(a, "as_player", p != null);
        if (asPlayer && p == null) throw new OpException(OpException.NOT_AVAILABLE, "as_player: no player is connected");
        final List<String> feedback = Collections.synchronizedList(new ArrayList<>());
        CommandOutput out = new CommandOutput() {
            @Override
            public void sendSystemMessage(Text message, UUID senderUuid) {
                feedback.add(message.getString());
            }

            @Override
            public boolean shouldReceiveFeedback() {
                return true;
            }

            @Override
            public boolean shouldTrackOutput() {
                return true;
            }

            @Override
            public boolean shouldBroadcastConsoleToOps() {
                return false;
            }
        };
        ServerCommandSource src;
        if (asPlayer) {
            src = new ServerCommandSource(out, p.getPos(), new Vec2f(p.pitch, p.yaw), p.getServerWorld(), 2,
                    p.getEntityName(), p.getDisplayName(), s, p);
        } else {
            ServerWorld ow = s.getOverworld();
            src = new ServerCommandSource(out, Vec3d.of(ow.getSpawnPos()), Vec2f.ZERO, ow, 2,
                    "rsg-practice-oracle", new LiteralText("rsg-practice-oracle"), s, null);
        }
        ctx.noteFeatureUsed(s, "command", cmd.length() > 200 ? cmd.substring(0, 200) : cmd);
        int result = s.getCommandManager().execute(src, cmd);
        return Json.obj("result", result, "feedback", Json.of(new ArrayList<>(feedback)), "as_player", asPlayer);
    }
}
