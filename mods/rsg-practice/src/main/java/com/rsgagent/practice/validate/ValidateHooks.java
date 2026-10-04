package com.rsgagent.practice.validate;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.PracticeEvents;
import net.minecraft.entity.EyeOfEnderEntity;
import net.minecraft.entity.ItemEntity;
import net.minecraft.entity.SpawnGroup;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.entity.mob.PiglinEntity;
import net.minecraft.item.ItemStack;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;

import java.util.List;
import java.util.Map;
import java.util.WeakHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.function.Consumer;

/**
 * Static entry points for the {@code mixin.validate.*} hooks (eye of ender, natural spawning,
 * piglin bartering). Every hook returns immediately unless {@link #active()} (dev_mode on, no
 * ruleset sentinel), so with the mod idle the hooks only cost a volatile read and never change
 * gameplay: they observe, publish events, and notify in-process listeners. Server thread only.
 * Owner: validate.
 */
public final class ValidateHooks {
    private ValidateHooks() {}

    /** Natural (SpawnHelper) mob spawn listeners: experiments V08. */
    public static final List<Consumer<MobEntity>> SPAWN_LISTENERS = new CopyOnWriteArrayList<>();
    /** Eye flight listeners: called on moveTowards (outcome "pending") and on removal ("drop"/"shatter"). */
    public static final List<Consumer<JsonObject>> EYE_LISTENERS = new CopyOnWriteArrayList<>();

    private static final Map<EyeOfEnderEntity, JsonObject> EYES = new WeakHashMap<>();
    private static final Map<PiglinEntity, ItemStack> LAST_INPUT = new WeakHashMap<>();
    /** First natural monster spawn seen since the server started (null until one happens). */
    private static volatile JsonObject firstMonsterSpawn;

    public static boolean active() {
        return SafetyGate.devMode() && !SafetyGate.rulesetSentinelPresent();
    }

    public static JsonObject firstMonsterSpawn() {
        return firstMonsterSpawn;
    }

    /** Called by the validate component when a server stops. */
    public static void reset() {
        firstMonsterSpawn = null;
        synchronized (EYES) {
            EYES.clear();
        }
        synchronized (LAST_INPUT) {
            LAST_INPUT.clear();
        }
    }

    // --- SpawnHelperMixin ----------------------------------------------------------------------

    public static void onNaturalSpawn(MobEntity mob) {
        if (!active() || mob == null || !(mob.world instanceof ServerWorld)) return;
        try {
            if (mob.getType().getSpawnGroup() == SpawnGroup.MONSTER && firstMonsterSpawn == null) {
                ServerWorld w = (ServerWorld) mob.world;
                BlockPos p = mob.getBlockPos();
                firstMonsterSpawn = Json.obj(
                        "type", Registry.ENTITY_TYPE.getId(mob.getType()).toString(),
                        "pos", mob.getPos(), "dimension", Lab.dimensionId(w),
                        "world_time", w.getServer().getOverworld().getTime(),
                        "day_time", w.getServer().getOverworld().getTimeOfDay() % 24000L,
                        "sky_visible", w.isSkyVisible(p), "server_tick", w.getServer().getTicks());
            }
            for (Consumer<MobEntity> l : SPAWN_LISTENERS) l.accept(mob);
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] validate spawn hook failed: {}", t.toString());
        }
    }

    // --- EyeOfEnderEntityMixin -----------------------------------------------------------------

    public static void onEyeMoveTowards(EyeOfEnderEntity eye, BlockPos target) {
        if (!active() || eye == null || eye.world.isClient || !(eye.world instanceof ServerWorld)) return;
        try {
            EyeOfEnderAccess a = (EyeOfEnderAccess) eye;
            Vec3d from = eye.getPos();
            double dx = target.getX() - from.x, dz = target.getZ() - from.z;
            double horiz = Math.sqrt(dx * dx + dz * dz);
            JsonObject d = Json.obj(
                    "entity", Lab.ref(eye),
                    "from", from,
                    "target", target,
                    "target_chunk", new int[] {target.getX() >> 4, target.getZ() >> 4},
                    "target_chunk_offset", new int[] {target.getX() & 15, target.getZ() & 15},
                    "horizontal_distance", Stats.round(horiz),
                    "flight_target", new double[] {a.rsgp$targetX(), a.rsgp$targetY(), a.rsgp$targetZ()},
                    "sinks", a.rsgp$targetY() < from.y,
                    "drops_item", a.rsgp$dropsItem(),
                    "outcome", "pending");
            synchronized (EYES) {
                EYES.put(eye, d);
            }
            ServerWorld w = (ServerWorld) eye.world;
            PracticeEvents.post(w.getServer(), "server", PracticeEvents.EYE_THROWN, d);
            for (Consumer<JsonObject> l : EYE_LISTENERS) l.accept(d);
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] validate eye hook failed: {}", t.toString());
        }
    }

    public static void onEyeTickEnd(EyeOfEnderEntity eye) {
        if (!eye.removed || eye.world.isClient || !active()) return;
        JsonObject start;
        synchronized (EYES) {
            start = EYES.remove(eye);
        }
        if (start == null) return;
        try {
            EyeOfEnderAccess a = (EyeOfEnderAccess) eye;
            JsonObject d = new JsonObject();
            for (Map.Entry<String, com.google.gson.JsonElement> e : start.entrySet()) d.add(e.getKey(), e.getValue());
            d.add("end", Json.of(eye.getPos()));
            d.addProperty("flight_ticks", a.rsgp$useCount());
            d.addProperty("outcome", a.rsgp$dropsItem() ? "drop" : "shatter");
            PracticeEvents.post(((ServerWorld) eye.world).getServer(), "server", PracticeEvents.EYE_THROWN, d);
            for (Consumer<JsonObject> l : EYE_LISTENERS) l.accept(d);
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] validate eye end hook failed: {}", t.toString());
        }
    }

    // --- PiglinBrainMixin ----------------------------------------------------------------------

    /** A piglin picks up an item entity (PiglinBrain#loot HEAD). Posts nothing; feeds the barter input. */
    public static void onPiglinLoot(PiglinEntity piglin, ItemEntity drop) {
        if (!active() || piglin == null || drop == null || piglin.world.isClient) return;
        try {
            JsonObject d = Json.obj(
                    "piglin", piglinRef(piglin),
                    "item_entity", Lab.ref(drop),
                    "item", Registry.ITEM.getId(drop.getStack().getItem()).toString(),
                    "count", drop.getStack().getCount(),
                    "thrower", drop.getThrower() == null ? null : drop.getThrower().toString(),
                    "pos", drop.getPos());
            BarterLog.onLoot(d);
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] validate piglin loot hook failed: {}", t.toString());
        }
    }

    /** PiglinBrain#consumeOffHandItem HEAD: remembers the input item of the barter that follows. */
    public static void onPiglinConsumeOffHand(PiglinEntity piglin, boolean barter) {
        if (!active() || piglin == null || piglin.world.isClient) return;
        try {
            ItemStack in = piglin.getOffHandStack().copy();
            synchronized (LAST_INPUT) {
                LAST_INPUT.put(piglin, in);
            }
            BarterLog.onConsume(Json.obj("piglin", piglinRef(piglin),
                    "item", in.isEmpty() ? null : Registry.ITEM.getId(in.getItem()).toString(),
                    "barter", barter, "adult", piglin.isAdult()));
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] validate piglin consume hook failed: {}", t.toString());
        }
    }

    /** PiglinBrain#doBarter HEAD: the outputs of one barter -> "barter" event (PROTOCOL.md). */
    public static void onPiglinBarter(PiglinEntity piglin, List<ItemStack> outputs) {
        if (!active() || piglin == null || piglin.world.isClient || !(piglin.world instanceof ServerWorld)) return;
        try {
            ItemStack in;
            synchronized (LAST_INPUT) {
                in = LAST_INPUT.remove(piglin);
            }
            JsonArray outs = new JsonArray();
            for (ItemStack s : outputs) {
                if (s == null || s.isEmpty()) continue;
                outs.add(Json.obj("item", Registry.ITEM.getId(s.getItem()).toString(), "count", s.getCount()));
            }
            JsonObject d = Json.obj(
                    "piglin", piglinRef(piglin),
                    "input", in == null || in.isEmpty() ? null : Registry.ITEM.getId(in.getItem()).toString(),
                    "outputs", outs,
                    "pos", piglin.getPos());
            PracticeEvents.post(((ServerWorld) piglin.world).getServer(), "server", PracticeEvents.BARTER, d);
            BarterLog.onBarter(d);
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] validate barter hook failed: {}", t.toString());
        }
    }

    private static JsonObject piglinRef(PiglinEntity p) {
        JsonObject r = Lab.ref(p);
        r.addProperty("baby", p.isBaby());
        return r;
    }

    /** Listener fan-out for the barter observer experiment (V12). */
    public static final class BarterLog {
        public static final List<Consumer<JsonObject>> LOOT = new CopyOnWriteArrayList<>();
        public static final List<Consumer<JsonObject>> CONSUME = new CopyOnWriteArrayList<>();
        public static final List<Consumer<JsonObject>> BARTER = new CopyOnWriteArrayList<>();

        private BarterLog() {}

        static void onLoot(JsonObject d) {
            for (Consumer<JsonObject> l : LOOT) l.accept(d);
        }

        static void onConsume(JsonObject d) {
            for (Consumer<JsonObject> l : CONSUME) l.accept(d);
        }

        static void onBarter(JsonObject d) {
            for (Consumer<JsonObject> l : BARTER) l.accept(d);
        }
    }
}
