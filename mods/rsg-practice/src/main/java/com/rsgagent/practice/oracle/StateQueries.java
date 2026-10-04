package com.rsgagent.practice.oracle;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import com.rsgagent.practice.core.Json;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EyeOfEnderEntity;
import net.minecraft.entity.ItemEntity;
import net.minecraft.entity.LivingEntity;
import net.minecraft.entity.attribute.EntityAttributes;
import net.minecraft.entity.boss.dragon.EnderDragonEntity;
import net.minecraft.entity.boss.dragon.EnderDragonFight;
import net.minecraft.entity.boss.dragon.phase.PhaseType;
import net.minecraft.entity.decoration.EndCrystalEntity;
import net.minecraft.entity.effect.StatusEffectInstance;
import net.minecraft.entity.ai.brain.MemoryModuleType;
import net.minecraft.entity.mob.BlazeEntity;
import net.minecraft.entity.mob.EndermanEntity;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.entity.mob.PiglinEntity;
import net.minecraft.entity.player.PlayerEntity;
import net.minecraft.entity.player.PlayerInventory;
import net.minecraft.entity.projectile.ProjectileEntity;
import net.minecraft.item.ItemStack;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.screen.ScreenHandler;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.state.property.Property;
import net.minecraft.stat.Stats;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;
import net.minecraft.world.GameRules;
import net.minecraft.world.Heightmap;
import net.minecraft.world.World;
import net.minecraft.world.chunk.ChunkSection;
import net.minecraft.world.chunk.WorldChunk;
import net.minecraft.world.gen.feature.EndPortalFeature;
import net.minecraft.world.gen.feature.StructureFeature;

import java.lang.reflect.Field;
import java.lang.reflect.Modifier;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.function.Predicate;

/**
 * Ground-truth JSON builders, shared by the oracle ops, scenario scoring and validation
 * experiments. All methods must be called on the server thread. Schemas: PROTOCOL.md section 6.1.
 * Angles use the F3 convention: yaw in (-180, 180], 0 = south (+Z), 90 = west (-X); pitch
 * positive looking down. Unknown values are JSON null, never 0.
 *
 * <p>No method here loads or generates chunks: block and entity reads only look at loaded
 * chunks, and the dragon/End reads report {@code end_loaded: false} instead of loading the End.
 *
 * <p>Owner: oracle (public API for other components).
 */
public final class StateQueries {
    /** Max cube radius for {@code state.blocks}. */
    public static final int MAX_BLOCK_RADIUS = 48;
    /** Max block volume for a min/max box query (same as a radius-48 cube). */
    public static final long MAX_BLOCK_VOLUME = 97L * 97L * 97L;

    private StateQueries() {}

    // ------------------------------------------------------------------------------------------
    // small helpers
    // ------------------------------------------------------------------------------------------

    /** F3 yaw: wrapped to (-180, 180]. */
    public static double f3Yaw(float yaw) {
        double w = ((double) yaw) % 360.0;
        if (w > 180.0) w -= 360.0;
        if (w <= -180.0) w += 360.0;
        return w;
    }

    /** Finite number or null (Gson refuses NaN / infinity on the wire). */
    public static JsonElement num(double d) {
        return Double.isNaN(d) || Double.isInfinite(d) ? JsonNull.INSTANCE : new JsonPrimitive(d);
    }

    public static JsonArray vec(Vec3d v) {
        if (v == null) return null;
        JsonArray a = new JsonArray();
        a.add(num(v.x));
        a.add(num(v.y));
        a.add(num(v.z));
        return a;
    }

    public static JsonElement pos(BlockPos p) {
        return p == null ? JsonNull.INSTANCE : Json.pos(p);
    }

    public static String dim(World w) {
        return w == null ? null : w.getRegistryKey().getValue().toString();
    }

    public static String id(Entity e) {
        return Registry.ENTITY_TYPE.getId(e.getType()).toString();
    }

    public static String itemId(ItemStack s) {
        return s == null || s.isEmpty() ? null : Registry.ITEM.getId(s.getItem()).toString();
    }

    public static String blockId(BlockState s) {
        return s == null ? null : Registry.BLOCK.getId(s.getBlock()).toString();
    }

    /** {@code {"uuid","type","id"}} or JSON null. */
    public static JsonElement ref(Entity e) {
        if (e == null) return JsonNull.INSTANCE;
        return Json.obj("uuid", e.getUuid().toString(), "type", id(e), "id", e.getEntityId());
    }

    /** {@code {"name","uuid"}} or JSON null. */
    public static JsonElement playerRef(PlayerEntity p) {
        if (p == null) return JsonNull.INSTANCE;
        return Json.obj("name", p.getEntityName(), "uuid", p.getUuid().toString());
    }

    @SuppressWarnings({"rawtypes", "unchecked"})
    public static JsonObject properties(BlockState s) {
        JsonObject o = new JsonObject();
        for (Map.Entry<Property<?>, Comparable<?>> e : s.getEntries().entrySet()) {
            Property p = e.getKey();
            o.addProperty(p.getName(), p.name((Comparable) e.getValue()));
        }
        return o;
    }

    public static JsonArray effects(Collection<StatusEffectInstance> effects) {
        JsonArray a = new JsonArray();
        for (StatusEffectInstance i : effects) a.add(effect(i));
        return a;
    }

    public static JsonObject effect(StatusEffectInstance i) {
        return Json.obj(
                "id", String.valueOf(Registry.STATUS_EFFECT.getId(i.getEffectType())),
                "amplifier", i.getAmplifier(),
                "duration_ticks", i.getDuration(),
                "ambient", i.isAmbient());
    }

    // ------------------------------------------------------------------------------------------
    // player
    // ------------------------------------------------------------------------------------------

    /** {@code PlayerState} schema, with inventory. */
    public static JsonObject player(ServerPlayerEntity p) {
        return player(p, true);
    }

    /** {@code PlayerState} schema. */
    public static JsonObject player(ServerPlayerEntity p, boolean inventory) {
        JsonObject o = new JsonObject();
        o.addProperty("name", p.getEntityName());
        o.addProperty("uuid", p.getUuid().toString());
        o.addProperty("dimension", dim(p.world));
        o.add("pos", vec(p.getPos()));
        o.add("eye_pos", vec(p.getCameraPosVec(1.0F)));
        o.add("velocity", vec(p.getVelocity()));
        o.add("yaw", num(f3Yaw(p.yaw)));
        o.add("pitch", num(p.pitch));
        o.addProperty("on_ground", p.isOnGround());
        o.addProperty("sneaking", p.isSneaking());
        o.addProperty("sprinting", p.isSprinting());
        o.addProperty("swimming", p.isSwimming());
        o.addProperty("in_lava", p.isInLava());
        o.addProperty("in_water", p.isTouchingWater());
        o.addProperty("on_fire", p.isOnFire());
        o.addProperty("fire_ticks", p.getFireTicks());
        o.add("fall_distance", num(p.fallDistance));
        o.addProperty("air", p.getAir());
        o.add("health", num(p.getHealth()));
        o.add("max_health", num(p.getMaxHealth()));
        o.add("absorption", num(p.getAbsorptionAmount()));
        o.addProperty("food", p.getHungerManager().getFoodLevel());
        o.add("saturation", num(p.getHungerManager().getSaturationLevel()));
        o.add("exhaustion", exhaustion(p));
        o.addProperty("armor", p.getArmor());
        o.add("armor_toughness", num(p.getAttributeValue(EntityAttributes.GENERIC_ARMOR_TOUGHNESS)));
        o.addProperty("xp_level", p.experienceLevel);
        o.add("effects", effects(p.getStatusEffects()));
        o.addProperty("selected_slot", p.inventory.selectedSlot);
        o.addProperty("gamemode", p.interactionManager.getGameMode().getName());
        o.addProperty("sleeping", p.isSleeping());
        o.addProperty("blocking", p.isBlocking());
        o.add("using_item", p.isUsingItem() ? new JsonPrimitive(String.valueOf(itemId(p.getActiveItem()))) : JsonNull.INSTANCE);
        o.add("attack_cooldown", num(p.getAttackCooldownProgress(0.0F)));
        o.add("igt_ticks", igtTicks(p));
        BlockPos sp = p.getSpawnPointPosition();
        o.add("spawn_point", sp == null ? JsonNull.INSTANCE : Json.obj(
                "pos", Json.pos(sp),
                "dimension", p.getSpawnPointDimension().getValue().toString(),
                "forced", p.isSpawnPointSet()));
        o.add("screen", serverScreen(p));
        if (inventory) {
            PlayerInventory inv = p.inventory;
            JsonArray main = new JsonArray();
            for (int i = 0; i < inv.main.size(); i++) {
                ItemStack s = inv.main.get(i);
                if (!s.isEmpty()) main.add(Json.stack(s, i));
            }
            o.add("inventory", main);
            // PlayerInventory.armor: 0 feet, 1 legs, 2 chest, 3 head
            o.add("armor_slots", Json.obj(
                    "head", Json.stack(inv.armor.get(3), -1),
                    "chest", Json.stack(inv.armor.get(2), -1),
                    "legs", Json.stack(inv.armor.get(1), -1),
                    "feet", Json.stack(inv.armor.get(0), -1)));
            o.add("offhand", Json.stack(inv.offHand.get(0), -1));
            o.add("cursor", Json.stack(inv.getCursorStack(), -1));
        }
        return o;
    }

    private static JsonElement exhaustion(ServerPlayerEntity p) {
        try {
            CompoundTag t = new CompoundTag();
            p.getHungerManager().toTag(t);
            return t.contains("foodExhaustionLevel") ? num(t.getFloat("foodExhaustionLevel")) : JsonNull.INSTANCE;
        } catch (RuntimeException e) {
            return JsonNull.INSTANCE;
        }
    }

    /** The player's {@code minecraft:play_one_minute} statistic (ticks). */
    public static JsonElement igtTicks(ServerPlayerEntity p) {
        if (p == null) return JsonNull.INSTANCE;
        try {
            return new JsonPrimitive(p.getStatHandler().getStat(Stats.CUSTOM.getOrCreateStat(Stats.PLAY_ONE_MINUTE)));
        } catch (RuntimeException e) {
            return JsonNull.INSTANCE;
        }
    }

    private static JsonElement serverScreen(ServerPlayerEntity p) {
        ScreenHandler h = p.currentScreenHandler;
        if (h == null || h == p.playerScreenHandler) return JsonNull.INSTANCE;
        String type;
        try {
            type = String.valueOf(Registry.SCREEN_HANDLER.getId(h.getType()));
        } catch (UnsupportedOperationException e) {
            type = h.getClass().getSimpleName();
        }
        return Json.obj("server_handler", type, "sync_id", h.syncId, "slots", h.slots.size());
    }

    // ------------------------------------------------------------------------------------------
    // world
    // ------------------------------------------------------------------------------------------

    /** {@code WorldState} schema (time, day_time, igt_ticks, difficulty, weather, seed, cheats). */
    public static JsonObject world(MinecraftServer s, ServerPlayerEntity p) {
        ServerWorld ow = s.getOverworld();
        JsonObject o = new JsonObject();
        o.addProperty("server_tick", s.getTicks());
        o.add("world_time", ow == null ? JsonNull.INSTANCE : new JsonPrimitive(ow.getTime()));
        o.add("day_time", ow == null ? JsonNull.INSTANCE : new JsonPrimitive(ow.getTimeOfDay() % 24000L));
        o.add("total_day_time", ow == null ? JsonNull.INSTANCE : new JsonPrimitive(ow.getTimeOfDay()));
        o.add("igt_ticks", igtTicks(p));
        o.addProperty("difficulty", s.getSaveProperties().getDifficulty().getName());
        o.addProperty("difficulty_locked", s.getSaveProperties().isDifficultyLocked());
        o.addProperty("cheats_allowed", s.getSaveProperties().areCommandsAllowed());
        o.addProperty("hardcore", s.getSaveProperties().isHardcore());
        o.add("weather", ow == null ? JsonNull.INSTANCE : Json.obj("raining", ow.isRaining(), "thundering", ow.isThundering()));
        o.addProperty("seed", s.getSaveProperties().getGeneratorOptions().getSeed());
        o.addProperty("level_name", s.getSaveProperties().getLevelName());
        o.addProperty("dedicated", s.isDedicated());
        o.add("paused", OracleClientAccess.paused(s));
        JsonArray dims = new JsonArray();
        for (ServerWorld w : s.getWorlds()) dims.add(dim(w));
        o.add("loaded_dimensions", dims);
        GameRules r = s.getGameRules();
        o.add("game_rules", Json.obj(
                "doDaylightCycle", r.getBoolean(GameRules.DO_DAYLIGHT_CYCLE),
                "doMobSpawning", r.getBoolean(GameRules.DO_MOB_SPAWNING),
                "keepInventory", r.getBoolean(GameRules.KEEP_INVENTORY),
                "doFireTick", r.getBoolean(GameRules.DO_FIRE_TICK),
                "doImmediateRespawn", r.getBoolean(GameRules.DO_IMMEDIATE_RESPAWN),
                "naturalRegeneration", r.getBoolean(GameRules.NATURAL_REGENERATION),
                "doWeatherCycle", r.getBoolean(GameRules.DO_WEATHER_CYCLE),
                "doInsomnia", r.getBoolean(GameRules.DO_INSOMNIA),
                "doEntityDrops", r.getBoolean(GameRules.DO_ENTITY_DROPS)));
        o.addProperty("player_count", s.getPlayerManager().getCurrentPlayerCount());
        return o;
    }

    // ------------------------------------------------------------------------------------------
    // entities
    // ------------------------------------------------------------------------------------------

    /** {@code EntityState} schema for one entity. */
    public static JsonObject entity(Entity e) {
        JsonObject o = new JsonObject();
        o.addProperty("id", e.getEntityId());
        o.addProperty("uuid", e.getUuid().toString());
        o.addProperty("type", id(e));
        o.addProperty("dimension", dim(e.world));
        o.add("pos", vec(e.getPos()));
        o.add("velocity", vec(e.getVelocity()));
        o.add("yaw", num(f3Yaw(e.yaw)));
        o.add("pitch", num(e.pitch));
        o.add("head_yaw", num(f3Yaw(e.getHeadYaw())));
        o.add("aabb", Json.box(e.getBoundingBox()));
        o.add("eye_height", num(e.getStandingEyeHeight()));
        if (e instanceof LivingEntity) {
            LivingEntity l = (LivingEntity) e;
            o.add("health", num(l.getHealth()));
            o.add("max_health", num(l.getMaxHealth()));
        } else {
            o.add("health", JsonNull.INSTANCE);
            o.add("max_health", JsonNull.INSTANCE);
        }
        o.addProperty("alive", e.isAlive());
        o.addProperty("on_ground", e.isOnGround());
        o.add("custom_name", e.hasCustomName() && e.getCustomName() != null
                ? new JsonPrimitive(e.getCustomName().getString()) : JsonNull.INSTANCE);
        o.add("attrs", attrs(e));
        return o;
    }

    private static JsonObject attrs(Entity e) {
        JsonObject a = new JsonObject();
        if (e instanceof LivingEntity) {
            LivingEntity l = (LivingEntity) e;
            a.addProperty("baby", l.isBaby());
            a.add("held", itemOrNull(l.getMainHandStack()));
        }
        if (e instanceof MobEntity) {
            MobEntity m = (MobEntity) e;
            LivingEntity t = m.getTarget();
            a.add("target", t == null ? JsonNull.INSTANCE : new JsonPrimitive(t.getUuid().toString()));
            a.addProperty("persistent", m.isPersistent());
        }
        if (e instanceof PiglinEntity) {
            PiglinEntity p = (PiglinEntity) e;
            a.addProperty("admiring", p.getActivity() == PiglinEntity.Activity.ADMIRING_ITEM);
            Optional<UUID> angry = p.getBrain().getOptionalMemory(MemoryModuleType.ANGRY_AT);
            a.add("angry_at", angry.isPresent() ? new JsonPrimitive(angry.get().toString()) : JsonNull.INSTANCE);
        } else if (e instanceof EndermanEntity) {
            EndermanEntity en = (EndermanEntity) e;
            a.addProperty("angry", en.isAngry());
            BlockState carried = en.getCarriedBlock();
            a.add("carried_block", carried == null ? JsonNull.INSTANCE : new JsonPrimitive(blockId(carried)));
        } else if (e instanceof BlazeEntity) {
            a.addProperty("charged", e.isOnFire());
        } else if (e instanceof EnderDragonEntity) {
            EnderDragonEntity d = (EnderDragonEntity) e;
            a.addProperty("phase", phaseName(d.getPhaseManager().getCurrent().getType()));
        }
        if (e instanceof ItemEntity) {
            ItemEntity it = (ItemEntity) e;
            a.add("item", itemOrNull(it.getStack()));
            a.addProperty("item_count", it.getStack().getCount());
            a.addProperty("age_ticks", it.getAge());
            UUID thrower = it.getThrower();
            a.add("thrower", thrower == null ? JsonNull.INSTANCE : new JsonPrimitive(thrower.toString()));
        } else {
            a.add("item", JsonNull.INSTANCE);
            a.add("item_count", JsonNull.INSTANCE);
        }
        if (e instanceof EndCrystalEntity) {
            EndCrystalEntity c = (EndCrystalEntity) e;
            a.add("beam_target", pos(c.getBeamTarget()));
            a.addProperty("shows_bottom", c.getShowBottom());
            a.addProperty("caged", crystalCaged(c));
        }
        if (e instanceof EyeOfEnderEntity) {
            EyeFields f = EyeFields.read((EyeOfEnderEntity) e);
            a.add("target", f == null ? JsonNull.INSTANCE : vec(f.target));
            a.add("life_ticks", f == null ? JsonNull.INSTANCE : new JsonPrimitive(f.life));
            a.add("drops_item", f == null ? JsonNull.INSTANCE : new JsonPrimitive(f.dropsItem));
        }
        if (e instanceof ProjectileEntity) {
            a.add("owner", ref(((ProjectileEntity) e).getOwner()));
        }
        return a;
    }

    private static JsonElement itemOrNull(ItemStack s) {
        String id = itemId(s);
        return id == null ? JsonNull.INSTANCE : new JsonPrimitive(id);
    }

    /** Entities within {@code radius} of {@code center} (sphere), nearest first. Loaded chunks only. */
    public static JsonArray entities(ServerWorld w, Vec3d center, double radius, Predicate<Entity> filter) {
        List<Entity> list = entityList(w, center, radius, filter);
        JsonArray a = new JsonArray();
        for (Entity e : list) a.add(entity(e));
        return a;
    }

    public static List<Entity> entityList(ServerWorld w, Vec3d center, double radius, Predicate<Entity> filter) {
        final double r2 = radius * radius;
        Box box = new Box(center.x - radius, center.y - radius, center.z - radius,
                center.x + radius, center.y + radius, center.z + radius);
        List<Entity> list = new ArrayList<>(w.getEntities((Entity) null, box,
                e -> e.squaredDistanceTo(center) <= r2 && (filter == null || filter.test(e))));
        list.sort((x, y) -> Double.compare(x.squaredDistanceTo(center), y.squaredDistanceTo(center)));
        return list;
    }

    // ------------------------------------------------------------------------------------------
    // blocks
    // ------------------------------------------------------------------------------------------

    /**
     * Blocks in the box [min, max] whose id is in {@code ids} (null or empty: any non-air block).
     * Kept for callers of the scaffold signature; see {@link #blockQuery} for the full query.
     */
    public static JsonArray blocks(ServerWorld w, BlockPos min, BlockPos max, Set<String> ids, int limit) {
        return blockQuery(w, min, max, ids, null, null, limit).getAsJsonArray("blocks");
    }

    /**
     * Full {@code state.blocks} query. Matches when the id is in {@code ids} or the state is in one
     * of {@code categories} ({@link BlockCategories}); both null/empty means any non-air block.
     * Only loaded chunks are read. With a {@code center} the result is nearest first, so
     * truncation keeps the nearest blocks.
     *
     * @return {@code {"blocks":[{"pos","id","state","category"}], "truncated", "unloaded_chunks", "matched"}}
     */
    public static JsonObject blockQuery(ServerWorld w, BlockPos min, BlockPos max, Set<String> ids,
                                        Set<String> categories, Vec3d center, int limit) {
        int x0 = Math.min(min.getX(), max.getX()), x1 = Math.max(min.getX(), max.getX());
        int y0 = Math.max(0, Math.min(min.getY(), max.getY())), y1 = Math.min(255, Math.max(min.getY(), max.getY()));
        int z0 = Math.min(min.getZ(), max.getZ()), z1 = Math.max(min.getZ(), max.getZ());
        long volume = (long) (x1 - x0 + 1) * (long) Math.max(0, y1 - y0 + 1) * (long) (z1 - z0 + 1);
        if (volume > MAX_BLOCK_VOLUME) {
            throw new IllegalArgumentException("box volume " + volume + " exceeds " + MAX_BLOCK_VOLUME + " blocks");
        }
        boolean any = (ids == null || ids.isEmpty()) && (categories == null || categories.isEmpty());
        List<Object[]> hits = new ArrayList<>(); // {BlockPos, BlockState, String category}
        int unloaded = 0;
        for (int cx = x0 >> 4; cx <= x1 >> 4; cx++) {
            for (int cz = z0 >> 4; cz <= z1 >> 4; cz++) {
                if (!w.getChunkManager().isChunkLoaded(cx, cz)) {
                    unloaded++;
                    continue;
                }
                WorldChunk chunk = w.getChunk(cx, cz);
                ChunkSection[] sections = chunk.getSectionArray();
                int bx0 = Math.max(x0, cx << 4), bx1 = Math.min(x1, (cx << 4) + 15);
                int bz0 = Math.max(z0, cz << 4), bz1 = Math.min(z1, (cz << 4) + 15);
                for (int sy = y0 >> 4; sy <= y1 >> 4; sy++) {
                    if (sy < 0 || sy >= sections.length) continue;
                    ChunkSection sec = sections[sy];
                    if (ChunkSection.isEmpty(sec)) continue;
                    int by0 = Math.max(y0, sy << 4), by1 = Math.min(y1, (sy << 4) + 15);
                    for (int y = by0; y <= by1; y++) {
                        for (int z = bz0; z <= bz1; z++) {
                            for (int x = bx0; x <= bx1; x++) {
                                BlockState s = sec.getBlockState(x & 15, y & 15, z & 15);
                                if (s.isAir()) continue;
                                String cat = null;
                                boolean match = any;
                                if (!match && ids != null && !ids.isEmpty() && ids.contains(blockId(s))) match = true;
                                if (categories != null) {
                                    for (String c : categories) {
                                        if (BlockCategories.matchesState(c, s)) {
                                            BlockPos bp = new BlockPos(x, y, z);
                                            if (BlockCategories.confirm(c, w, bp)) {
                                                cat = c;
                                                match = true;
                                                break;
                                            }
                                        }
                                    }
                                }
                                if (match) hits.add(new Object[] {new BlockPos(x, y, z), s, cat});
                            }
                        }
                    }
                }
            }
        }
        if (center != null) {
            final Vec3d c = center;
            hits.sort((a, b) -> Double.compare(sqDist((BlockPos) a[0], c), sqDist((BlockPos) b[0], c)));
        }
        JsonArray arr = new JsonArray();
        int n = Math.min(hits.size(), Math.max(0, limit));
        for (int i = 0; i < n; i++) {
            Object[] h = hits.get(i);
            BlockState s = (BlockState) h[1];
            JsonObject b = Json.obj("pos", Json.pos((BlockPos) h[0]), "id", blockId(s), "state", properties(s));
            b.add("category", h[2] == null ? JsonNull.INSTANCE : new JsonPrimitive((String) h[2]));
            arr.add(b);
        }
        return Json.obj("blocks", arr, "truncated", hits.size() > n, "matched", hits.size(), "unloaded_chunks", unloaded);
    }

    private static double sqDist(BlockPos p, Vec3d c) {
        double dx = p.getX() + 0.5 - c.x, dy = p.getY() + 0.5 - c.y, dz = p.getZ() + 0.5 - c.z;
        return dx * dx + dy * dy + dz * dz;
    }

    // ------------------------------------------------------------------------------------------
    // dragon
    // ------------------------------------------------------------------------------------------

    private static final PhaseType<?>[] PHASES = {
            PhaseType.HOLDING_PATTERN, PhaseType.STRAFE_PLAYER, PhaseType.LANDING_APPROACH, PhaseType.LANDING,
            PhaseType.TAKEOFF, PhaseType.SITTING_FLAMING, PhaseType.SITTING_SCANNING, PhaseType.SITTING_ATTACKING,
            PhaseType.CHARGING_PLAYER, PhaseType.DYING, PhaseType.HOVER};
    private static final String[] PHASE_NAMES = {
            "holding_pattern", "strafe_player", "landing_approach", "landing", "takeoff", "sitting_flaming",
            "sitting_scanning", "sitting_attacking", "charging_player", "dying", "hover"};

    /** Snake_case 1.16.1 phase name (PROTOCOL.md DragonState). */
    public static String phaseName(PhaseType<?> t) {
        for (int i = 0; i < PHASES.length; i++) if (PHASES[i] == t) return PHASE_NAMES[i];
        return t == null ? null : "unknown_" + t.getTypeId();
    }

    /** The End world, or null. */
    public static ServerWorld end(MinecraftServer s) {
        return s.getWorld(World.END);
    }

    /** The End is "loaded" when the chunk holding the exit portal is loaded (someone is there). */
    public static boolean endLoaded(ServerWorld end) {
        return end != null && end.getChunkManager().isChunkLoaded(0, 0);
    }

    /** {@code DragonState} schema; null fields when the End is not loaded or no dragon exists. */
    public static JsonObject dragon(MinecraftServer s) {
        ServerWorld end = end(s);
        boolean loaded = endLoaded(end);
        JsonObject o = new JsonObject();
        o.addProperty("end_loaded", loaded);
        EnderDragonEntity d = null;
        if (end != null) {
            List<EnderDragonEntity> dragons = end.getAliveEnderDragons();
            if (!dragons.isEmpty()) d = dragons.get(0);
        }
        o.addProperty("dragon_alive", d != null && d.isAlive());
        o.add("uuid", d == null ? JsonNull.INSTANCE : new JsonPrimitive(d.getUuid().toString()));
        o.add("phase", d == null ? JsonNull.INSTANCE : new JsonPrimitive(phaseName(d.getPhaseManager().getCurrent().getType())));
        o.add("health", d == null ? JsonNull.INSTANCE : num(d.getHealth()));
        o.add("max_health", d == null ? JsonNull.INSTANCE : num(d.getMaxHealth()));
        o.add("pos", d == null ? JsonNull.INSTANCE : vec(d.getPos()));
        o.add("velocity", d == null ? JsonNull.INSTANCE : vec(d.getVelocity()));
        o.add("yaw", d == null ? JsonNull.INSTANCE : num(f3Yaw(d.yaw)));
        o.add("head_pos", d == null ? JsonNull.INSTANCE : vec(d.partHead.getPos()));
        o.add("head_aabb", d == null ? JsonNull.INSTANCE : Json.box(d.partHead.getBoundingBox()));
        o.add("connected_crystal", d == null ? JsonNull.INSTANCE : ref(d.connectedCrystal));

        JsonArray crystals = new JsonArray();
        int alive = 0;
        if (loaded) {
            for (EndCrystalEntity c : crystals(end)) {
                alive++;
                BlockPos below = c.getBlockPos().down();
                crystals.add(Json.obj(
                        "pos", vec(c.getPos()),
                        "id", c.getEntityId(),
                        "caged", crystalCaged(c),
                        "pillar_top_y", end.getBlockState(below).getBlock() == Blocks.BEDROCK ? below.getY() : null));
            }
        }
        o.add("crystals_alive", loaded ? new JsonPrimitive(alive) : JsonNull.INSTANCE);
        o.add("crystals", loaded ? crystals : JsonNull.INSTANCE);

        EnderDragonFight fight = end == null ? null : end.getEnderDragonFight();
        if (fight != null) {
            DragonFightAccess acc = (DragonFightAccess) (Object) fight;
            o.add("fight", Json.obj(
                    "dragon_killed", acc.rsgp$dragonKilled(),
                    "previously_killed", fight.hasPreviouslyKilled(),
                    "exit_portal", pos(acc.rsgp$exitPortalLocation()),
                    "dragon_uuid", acc.rsgp$dragonUuid() == null ? null : acc.rsgp$dragonUuid().toString(),
                    "crystals_alive_vanilla", fight.getAliveEndCrystals()));
        } else {
            o.add("fight", JsonNull.INSTANCE);
        }
        // Where a landing dragon perches: the top of the exit portal column (vanilla
        // LandingApproachPhase/LandingPhase target). Only read when the chunk is loaded.
        o.add("perch_target", loaded
                ? Json.pos(end.getTopPosition(Heightmap.Type.MOTION_BLOCKING_NO_LEAVES, EndPortalFeature.ORIGIN))
                : JsonNull.INSTANCE);
        return o;
    }

    /** Crystals within the main-island pillar ring (loaded chunks only). */
    public static List<EndCrystalEntity> crystals(ServerWorld end) {
        if (end == null) return Collections.emptyList();
        Box ring = new Box(-64, 0, -64, 64, 256, 64);
        return end.getEntities(EndCrystalEntity.class, ring, c -> c.isAlive());
    }

    /**
     * A crystal is caged when its pillar's iron-bar cage is (still) there. 1.16.1 EndSpikeFeature
     * builds the cage from the bedrock level (crystal y - 1) to crystal y + 2, as a 5x5 ring at
     * horizontal distance 2 plus a full roof at crystal y + 2.
     */
    public static boolean crystalCaged(EndCrystalEntity c) {
        BlockPos p = c.getBlockPos();
        World w = c.world;
        return w.getBlockState(p.up(2)).getBlock() == Blocks.IRON_BARS
                || w.getBlockState(p.north(2)).getBlock() == Blocks.IRON_BARS
                || w.getBlockState(p.south(2)).getBlock() == Blocks.IRON_BARS;
    }

    // ------------------------------------------------------------------------------------------
    // eye of ender
    // ------------------------------------------------------------------------------------------

    /**
     * {@code EyeTarget} schema, computed exactly as vanilla 1.16.1 {@code EnderEyeItem#use} does:
     * {@code chunkGenerator.locateStructure(world, StructureFeature.STRONGHOLD, playerBlockPos, 100, false)}.
     * The returned point is reported unchanged with its chunk-relative offset (expected (8, 8),
     * which is validation fact V11, so it is measured, not assumed). {@code sinks} replicates
     * {@code EyeOfEnderEntity#moveTowards}: the eye drops toward the target instead of flying 12
     * blocks ahead when the horizontal distance is at most 12.
     *
     * @param from the thrower's feet position (the eye spawns at the thrower's x/z)
     */
    public static JsonObject eyeTarget(ServerWorld world, Vec3d from) {
        BlockPos origin = new BlockPos(from);
        BlockPos t = world.getChunkManager().getChunkGenerator()
                .locateStructure(world, StructureFeature.STRONGHOLD, origin, 100, false);
        JsonObject o = new JsonObject();
        o.add("from", vec(from));
        o.addProperty("dimension", dim(world));
        o.addProperty("stronghold_found", t != null);
        if (t == null) {
            o.add("target", JsonNull.INSTANCE);
            o.add("target_chunk", JsonNull.INSTANCE);
            o.add("chunk_offset", JsonNull.INSTANCE);
            o.add("horizontal_distance", JsonNull.INSTANCE);
            o.add("bearing_yaw", JsonNull.INSTANCE);
            o.add("sinks", JsonNull.INSTANCE);
        } else {
            double dx = t.getX() - from.x, dz = t.getZ() - from.z;
            double h = Math.sqrt(dx * dx + dz * dz);
            o.add("target", Json.pos(t));
            o.add("target_chunk", Json.of(new int[] {t.getX() >> 4, t.getZ() >> 4}));
            o.add("chunk_offset", Json.of(new int[] {t.getX() & 15, t.getZ() & 15}));
            o.add("horizontal_distance", num(h));
            // F3 yaw that faces the target: yaw = atan2(-dx, dz)
            o.add("bearing_yaw", num(f3Yaw((float) Math.toDegrees(Math.atan2(-dx, dz)))));
            o.addProperty("sinks", (float) h <= 12.0F);
        }
        o.addProperty("method", "ChunkGenerator#locateStructure(STRONGHOLD, 100, false)");
        return o;
    }

    /** Scaffold signature kept for other callers. */
    public static JsonObject eyeTarget(ServerWorld overworld, BlockPos from) {
        return eyeTarget(overworld, new Vec3d(from.getX() + 0.5, from.getY(), from.getZ() + 0.5));
    }

    /**
     * Private EyeOfEnderEntity state, read reflectively by field type (yarn 1.16.1 names the target
     * fields velocityX/Y/Z; intermediary names differ), so it works in dev and production. Declared
     * instance fields of EyeOfEnderEntity: 3 doubles (target x, y, z), 1 int (life), 1 boolean
     * (drops item), in that order.
     */
    static final class EyeFields {
        private static volatile Field[] fields; // tx, ty, tz, life, drops
        private static volatile boolean failed;
        Vec3d target;
        int life;
        boolean dropsItem;

        static EyeFields read(EyeOfEnderEntity e) {
            Field[] f = resolve();
            if (f == null) return null;
            try {
                EyeFields r = new EyeFields();
                r.target = new Vec3d(f[0].getDouble(e), f[1].getDouble(e), f[2].getDouble(e));
                r.life = f[3].getInt(e);
                r.dropsItem = f[4].getBoolean(e);
                return r;
            } catch (IllegalAccessException ex) {
                return null;
            }
        }

        private static Field[] resolve() {
            if (fields != null || failed) return fields;
            List<Field> d = new ArrayList<>(), i = new ArrayList<>(), b = new ArrayList<>();
            for (Field f : EyeOfEnderEntity.class.getDeclaredFields()) {
                if (Modifier.isStatic(f.getModifiers())) continue;
                if (f.getType() == double.class) d.add(f);
                else if (f.getType() == int.class) i.add(f);
                else if (f.getType() == boolean.class) b.add(f);
            }
            if (d.size() != 3 || i.size() != 1 || b.size() != 1) {
                failed = true;
                return null;
            }
            Field[] r = {d.get(0), d.get(1), d.get(2), i.get(0), b.get(0)};
            for (Field f : r) f.setAccessible(true);
            fields = r;
            return r;
        }
    }
}
