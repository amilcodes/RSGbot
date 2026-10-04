package com.rsgagent.practice.validate;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.tick.TickComponent;
import com.rsgagent.practice.tick.TickController;
import net.minecraft.block.BlockState;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.ItemEntity;
import net.minecraft.entity.LivingEntity;
import net.minecraft.entity.effect.StatusEffectInstance;
import net.minecraft.entity.effect.StatusEffects;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.ListTag;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;
import net.minecraft.util.registry.RegistryKey;
import net.minecraft.world.Difficulty;
import net.minecraft.world.GameMode;
import net.minecraft.world.GameRules;
import net.minecraft.world.World;

import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.function.Consumer;

/**
 * The experiment "laboratory": every change an experiment makes to the world or the subject
 * player goes through here, so {@link #restoreAll()} can undo it (blocks, spawned entities,
 * difficulty, game rules, time of day, weather, the player's position / inventory / health /
 * effects / game mode / spawn point). Server thread only. Owner: validate.
 *
 * <p>Damage measurement conventions used by the experiments:
 * <ul>
 *   <li>The subject is in survival, without armour, with Health Boost so a lethal-at-20-HP hit is
 *       measured instead of killing the player (Health Boost changes max health, not damage).</li>
 *   <li>Food 17 and saturation 0: natural regeneration is off below 18 food, so health deltas
 *       equal damage taken.</li>
 *   <li>{@code timeUntilRegen} is reset before each sample so invulnerability frames from a
 *       previous sample never swallow a hit.</li>
 * </ul>
 */
public final class Lab {
    /** Flags for setBlockState: notify clients, no neighbour shape updates (2 | 16). */
    public static final int SET_FLAGS = 2 | 16;

    private final MinecraftServer server;
    private final ExperimentRun run;
    private UUID playerId;
    private PlayerState playerState;
    private final Map<RegistryKey<World>, LinkedHashMap<BlockPos, BlockState>> blocks = new LinkedHashMap<>();
    private final List<Entity> spawned = new ArrayList<>();
    private Difficulty originalDifficulty;
    private final Map<GameRules.Key<GameRules.BooleanRule>, Boolean> originalRules = new LinkedHashMap<>();
    private final Map<ServerWorld, Long> originalTime = new IdentityHashMap<>();
    private CompoundTag originalWeather;
    private Double originalTps;
    /** The rate this lab last applied; restore only while the controller still runs it. */
    private Double appliedTps;
    private boolean restored;

    Lab(MinecraftServer server, ExperimentRun run) {
        this.server = server;
        this.run = run;
    }

    public MinecraftServer server() {
        return server;
    }

    // --- subject player ----------------------------------------------------------------------

    /** Binds the subject player and snapshots its full state for restoration. */
    public void bindPlayer(ServerPlayerEntity p) {
        if (p == null) return;
        playerId = p.getUuid();
        if (playerState == null) playerState = PlayerState.capture(p);
    }

    public UUID playerId() {
        return playerId;
    }

    /** The subject player as currently registered (the entity object changes on respawn), or null. */
    public ServerPlayerEntity player() {
        return playerId == null || server == null ? null : server.getPlayerManager().getPlayer(playerId);
    }

    public ServerPlayerEntity requirePlayer() {
        ServerPlayerEntity p = player();
        if (p == null) throw new IllegalStateException("subject player is not online");
        return p;
    }

    /** Start position of the subject (before any teleport), or null. */
    public Vec3d startPos() {
        return playerState == null ? null : playerState.pos;
    }

    public RegistryKey<World> startDimension() {
        return playerState == null ? World.OVERWORLD : playerState.dimension;
    }

    // --- worlds, rules, difficulty, time -----------------------------------------------------

    public ServerWorld world(RegistryKey<World> key) {
        ServerWorld w = server.getWorld(key);
        if (w == null) throw new IllegalStateException("dimension not loaded: " + key.getValue());
        return w;
    }

    /** "overworld" | "the_nether" | "the_end" (with or without "minecraft:"), or null = the player's. */
    public ServerWorld world(String dim) {
        if (dim == null || dim.isEmpty() || dim.equals("current")) {
            ServerPlayerEntity p = player();
            return p != null ? p.getServerWorld() : server.getOverworld();
        }
        return world(dimensionKey(dim));
    }

    public static RegistryKey<World> dimensionKey(String dim) {
        String d = dim.startsWith("minecraft:") ? dim.substring(10) : dim;
        switch (d) {
            case "nether":
            case "the_nether":
                return World.NETHER;
            case "end":
            case "the_end":
                return World.END;
            default:
                return World.OVERWORLD;
        }
    }

    public static String dimensionId(World w) {
        return w.getRegistryKey().getValue().toString();
    }

    public void setDifficulty(Difficulty d) {
        if (originalDifficulty == null) originalDifficulty = server.getSaveProperties().getDifficulty();
        server.setDifficulty(d, true);
    }

    public static Difficulty difficulty(String name) {
        Difficulty d = Difficulty.byName(name == null ? "easy" : name);
        return d == null ? Difficulty.EASY : d;
    }

    public void setRule(GameRules.Key<GameRules.BooleanRule> key, boolean value) {
        GameRules.BooleanRule rule = server.getGameRules().get(key);
        if (!originalRules.containsKey(key)) originalRules.put(key, rule.get());
        rule.set(value, server);
    }

    public void setTimeOfDay(ServerWorld w, long timeOfDay) {
        if (!originalTime.containsKey(w)) originalTime.put(w, w.getTimeOfDay());
        w.setTimeOfDay(timeOfDay);
    }

    /**
     * Speeds up (or slows down) the server tick rate for this run through the tick component,
     * restored by {@link #restoreAll()}. Only works when the TICK safety level is allowed
     * ({@code tick.enabled} in the config, dev mode, integrated server, no ruleset sentinel) and
     * the world is not frozen; otherwise returns a reason string and changes nothing.
     *
     * @return null on success, else why the rate was left alone
     */
    public String setTickRate(double tps) {
        String refusal = SafetyGate.refusal(SafetyGate.Level.TICK, server);
        if (refusal != null) return refusal;
        TickController tc = TickComponent.controller();
        if (tc.isFrozen()) return "frozen";
        try {
            double before = tc.tps();
            tc.setRate(server, tps);
            if (originalTps == null) originalTps = before;
            appliedTps = tps;
            return null;
        } catch (Throwable t) {
            return t.getMessage() == null ? t.toString() : t.getMessage();
        }
    }

    /** Clear weather for the whole run (restored afterwards). */
    public void clearWeather() {
        ServerWorld ow = server.getOverworld();
        if (originalWeather == null) {
            originalWeather = new CompoundTag();
            originalWeather.putBoolean("raining", ow.getLevelProperties().isRaining());
            originalWeather.putBoolean("thundering", ow.getLevelProperties().isThundering());
        }
        ow.setWeather(1_000_000, 0, false, false);
    }

    // --- blocks ------------------------------------------------------------------------------

    /** Sets a block, remembering the original state for {@link #restoreAll()}. */
    public void set(ServerWorld w, BlockPos pos, BlockState state) {
        LinkedHashMap<BlockPos, BlockState> m = blocks.computeIfAbsent(w.getRegistryKey(), k -> new LinkedHashMap<>());
        BlockPos key = pos.toImmutable();
        if (!m.containsKey(key)) m.put(key, w.getBlockState(key));
        if (w.getBlockState(key) != state) w.setBlockState(key, state, SET_FLAGS);
    }

    /** Remembers the original state of a block an experiment lets vanilla change (explosions, beds). */
    public void remember(ServerWorld w, BlockPos pos) {
        LinkedHashMap<BlockPos, BlockState> m = blocks.computeIfAbsent(w.getRegistryKey(), k -> new LinkedHashMap<>());
        BlockPos key = pos.toImmutable();
        if (!m.containsKey(key)) m.put(key, w.getBlockState(key));
    }

    public void fill(ServerWorld w, BlockPos a, BlockPos b, BlockState state) {
        int x0 = Math.min(a.getX(), b.getX()), x1 = Math.max(a.getX(), b.getX());
        int y0 = Math.max(0, Math.min(a.getY(), b.getY())), y1 = Math.min(255, Math.max(a.getY(), b.getY()));
        int z0 = Math.min(a.getZ(), b.getZ()), z1 = Math.max(a.getZ(), b.getZ());
        BlockPos.Mutable m = new BlockPos.Mutable();
        for (int x = x0; x <= x1; x++) {
            for (int y = y0; y <= y1; y++) {
                for (int z = z0; z <= z1; z++) {
                    m.set(x, y, z);
                    set(w, m, state);
                }
            }
        }
    }

    /**
     * Builds (or rebuilds) a flat test platform: {@code floor} at {@code origin.y - 1} over
     * [-r, r]^2 and air from origin.y to origin.y + height - 1. Returns origin (the first air layer).
     */
    public BlockPos platform(ServerWorld w, BlockPos origin, int r, int height, BlockState floor) {
        forceLoad(w, origin, r);
        fill(w, origin.add(-r, 0, -r), origin.add(r, height - 1, r), net.minecraft.block.Blocks.AIR.getDefaultState());
        fill(w, origin.add(-r, -1, -r), origin.add(r, -1, r), floor);
        return origin;
    }

    /** Synchronously loads (generating if needed) the chunks covering origin +- r. */
    public static void forceLoad(ServerWorld w, BlockPos origin, int r) {
        for (int cx = (origin.getX() - r) >> 4; cx <= (origin.getX() + r) >> 4; cx++) {
            for (int cz = (origin.getZ() - r) >> 4; cz <= (origin.getZ() + r) >> 4; cz++) {
                w.getChunk(cx, cz);
            }
        }
    }

    /**
     * Default arena origin for a dimension: above the build-up area so terrain never interferes
     * (y 200; in the Nether above the bedrock roof), at the subject's chunk column, or the
     * {@code arena} param {@code [x, y, z]} when given.
     */
    public BlockPos arenaOrigin(ServerWorld w) {
        if (run.params.has("arena") && run.params.get("arena").isJsonArray()) {
            com.google.gson.JsonArray a = run.params.getAsJsonArray("arena");
            return new BlockPos(a.get(0).getAsInt(), a.get(1).getAsInt(), a.get(2).getAsInt());
        }
        Vec3d s = startPos();
        int x = s == null ? 0 : MathHelper.floor(s.x);
        int z = s == null ? 0 : MathHelper.floor(s.z);
        if (playerState != null && playerState.dimension != w.getRegistryKey()) {
            if (w.getRegistryKey() == World.NETHER && playerState.dimension == World.OVERWORLD) {
                x >>= 3;
                z >>= 3;
            } else if (w.getRegistryKey() == World.OVERWORLD && playerState.dimension == World.NETHER) {
                x <<= 3;
                z <<= 3;
            } else if (w.getRegistryKey() == World.END) {
                x = 0;
                z = 64;
            }
        }
        x = (x & ~15) + 8;
        z = (z & ~15) + 8;
        return new BlockPos(x, 200, z);
    }

    // --- entities ----------------------------------------------------------------------------

    /** Spawns a tracked entity (removed by {@link #restoreAll()}). {@code init} runs before spawning. */
    public <T extends Entity> T spawn(ServerWorld w, EntityType<T> type, Vec3d pos, float yaw, Consumer<T> init) {
        T e = type.create(w);
        if (e == null) throw new IllegalStateException("cannot create " + Registry.ENTITY_TYPE.getId(type));
        e.refreshPositionAndAngles(pos.x, pos.y, pos.z, yaw, 0.0F);
        if (e instanceof LivingEntity) {
            ((LivingEntity) e).headYaw = yaw;
            ((LivingEntity) e).bodyYaw = yaw;
        }
        if (e instanceof MobEntity) ((MobEntity) e).setPersistent();
        if (init != null) init.accept(e);
        w.spawnEntity(e);
        spawned.add(e);
        return e;
    }

    /** Tracks an entity created elsewhere (projectiles) so it is removed at the end. */
    public <T extends Entity> T track(T e) {
        spawned.add(e);
        return e;
    }

    public void discard(Entity e) {
        if (e != null && !e.removed) e.remove();
    }

    /** Removes item entities (and XP orbs, arrows, fireballs) inside a box: debris of a sample. */
    public int clearDebris(ServerWorld w, Box box) {
        int n = 0;
        for (Entity e : w.getEntities((Entity) null, box, x -> !(x instanceof net.minecraft.entity.player.PlayerEntity)
                && (x instanceof ItemEntity || x instanceof net.minecraft.entity.ExperienceOrbEntity
                || x instanceof net.minecraft.entity.projectile.ProjectileEntity
                || x instanceof net.minecraft.entity.AreaEffectCloudEntity
                || x instanceof net.minecraft.entity.vehicle.BoatEntity
                || x instanceof net.minecraft.entity.FallingBlockEntity))) {
            e.remove();
            n++;
        }
        return n;
    }

    // --- subject preparation and measurement -------------------------------------------------

    /** Teleports the player (any dimension); resets fall distance and velocity. */
    public static void teleport(ServerPlayerEntity p, ServerWorld w, Vec3d pos, float yaw, float pitch) {
        p.stopRiding();
        p.teleport(w, pos.x, pos.y, pos.z, yaw, pitch);
        p.fallDistance = 0.0F;
        p.setVelocity(Vec3d.ZERO);
        p.velocityModified = true;
    }

    /**
     * Prepares the subject for a damage sample: survival, empty inventory (unless keepInventory),
     * Health Boost giving {@code extraHp} extra max health, full health, food 17 / saturation 0,
     * no fire, no other effects, no invulnerability frames.
     */
    public void prepareSubject(ServerPlayerEntity p, int extraHp, boolean clearInventory) {
        if (p.interactionManager.getGameMode() != GameMode.SURVIVAL) p.setGameMode(GameMode.SURVIVAL);
        if (clearInventory) p.inventory.clear();
        p.clearStatusEffects();
        if (extraHp >= 4) {
            int amp = Math.min(255, extraHp / 4 - 1);
            p.addStatusEffect(new StatusEffectInstance(StatusEffects.HEALTH_BOOST, 20 * 60 * 60, amp, false, false));
        }
        heal(p);
    }

    /** Full health, food 17 / saturation 0 (no natural regeneration), no fire, no i-frames. */
    public static void heal(LivingEntity e) {
        e.setHealth(e.getMaxHealth());
        e.extinguish();
        e.setFireTicks(0);
        e.fallDistance = 0.0F;
        e.timeUntilRegen = 0;
        e.hurtTime = 0;
        if (e instanceof ServerPlayerEntity) setFood((ServerPlayerEntity) e, 17, 0.0F);
    }

    /** Sets food and saturation through the NBT round trip (the saturation setter is client-only). */
    public static void setFood(ServerPlayerEntity p, int food, float saturation) {
        CompoundTag t = new CompoundTag();
        p.getHungerManager().toTag(t);
        t.putInt("foodLevel", food);
        t.putFloat("foodSaturationLevel", saturation);
        t.putFloat("foodExhaustionLevel", 0.0F);
        t.putInt("foodTickTimer", 0);
        p.getHungerManager().fromTag(t);
    }

    /** Health plus absorption: what a hit removes. */
    public static float hp(LivingEntity e) {
        return e.getHealth() + e.getAbsorptionAmount();
    }

    /** Yaw (degrees, Minecraft convention) looking from {@code from} to {@code to}. */
    public static float yawTowards(Vec3d from, Vec3d to) {
        double dx = to.x - from.x, dz = to.z - from.z;
        return (float) (-Math.toDegrees(Math.atan2(dx, dz)));
    }

    /** F3 yaw convention, wrapped to (-180, 180]. */
    public static double f3Yaw(double yaw) {
        double y = MathHelper.wrapDegrees(yaw);
        return y == -180.0 ? 180.0 : y;
    }

    /** Fraction of rays from points of the entity's box to {@code center} not blocked (vanilla Explosion#getExposure). */
    public static float exposure(Vec3d center, Entity e) {
        return net.minecraft.world.explosion.Explosion.getExposure(center, e);
    }

    public static JsonObject ref(Entity e) {
        if (e == null) return null;
        return Json.obj("uuid", e.getUuid().toString(), "type", Registry.ENTITY_TYPE.getId(e.getType()).toString(), "id", e.getEntityId());
    }

    // --- restoration -------------------------------------------------------------------------

    /** Undoes everything recorded. Safe to call twice; never throws. */
    public void restoreAll() {
        if (restored) return;
        restored = true;
        for (Entity e : spawned) {
            try {
                if (!e.removed) e.remove();
            } catch (Throwable t) {
                ModInfo.LOG.warn("[rsg-practice] validate: could not remove {}: {}", e, t.toString());
            }
        }
        spawned.clear();
        for (Map.Entry<RegistryKey<World>, LinkedHashMap<BlockPos, BlockState>> e : blocks.entrySet()) {
            ServerWorld w = server.getWorld(e.getKey());
            if (w == null) continue;
            List<Map.Entry<BlockPos, BlockState>> list = new ArrayList<>(e.getValue().entrySet());
            for (int i = list.size() - 1; i >= 0; i--) {
                try {
                    Map.Entry<BlockPos, BlockState> b = list.get(i);
                    if (w.getBlockState(b.getKey()) != b.getValue()) w.setBlockState(b.getKey(), b.getValue(), SET_FLAGS);
                } catch (Throwable t) {
                    ModInfo.LOG.warn("[rsg-practice] validate: block restore failed: {}", t.toString());
                }
            }
        }
        blocks.clear();
        try {
            if (originalDifficulty != null) server.setDifficulty(originalDifficulty, true);
            for (Map.Entry<GameRules.Key<GameRules.BooleanRule>, Boolean> r : originalRules.entrySet()) {
                server.getGameRules().get(r.getKey()).set(r.getValue(), server);
            }
            for (Map.Entry<ServerWorld, Long> t : originalTime.entrySet()) t.getKey().setTimeOfDay(t.getValue());
            if (originalTps != null) {
                // Only undo our own change: if the controller was reset meanwhile (world unloading,
                // gate lost) or someone else set another rate, leave it alone. Restoring after the
                // tick component's stop-time reset would carry a non-vanilla rate past the world.
                TickController tc = TickComponent.controller();
                if (appliedTps != null && tc.tps() == appliedTps && !tc.isFrozen() && server.isRunning()) {
                    try {
                        tc.setRate(server, originalTps);
                    } catch (Throwable t) {
                        ModInfo.LOG.warn("[rsg-practice] validate: tick rate restore failed: {}", t.toString());
                    }
                }
                originalTps = null;
                appliedTps = null;
            }
            if (originalWeather != null) {
                boolean rain = originalWeather.getBoolean("raining");
                server.getOverworld().setWeather(rain ? 0 : 6000, rain ? 6000 : 0, rain, originalWeather.getBoolean("thundering"));
            }
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] validate: world settings restore failed: {}", t.toString());
        }
        ServerPlayerEntity p = player();
        if (p != null && playerState != null) {
            try {
                if (p.isAlive()) playerState.restore(p, server);
                else run.note("subject was dead at the end of the run; player state not restored");
            } catch (Throwable t) {
                ModInfo.LOG.warn("[rsg-practice] validate: player restore failed: {}", t.toString());
            }
        }
    }

    /** Full snapshot of a player's mutable state. */
    static final class PlayerState {
        RegistryKey<World> dimension;
        Vec3d pos;
        float yaw;
        float pitch;
        GameMode gameMode;
        float health;
        CompoundTag hunger = new CompoundTag();
        ListTag inventory = new ListTag();
        int selectedSlot;
        List<StatusEffectInstance> effects = new ArrayList<>();
        RegistryKey<World> spawnDimension;
        BlockPos spawnPos;
        boolean spawnSet;
        int fireTicks;
        int air;

        static PlayerState capture(ServerPlayerEntity p) {
            PlayerState s = new PlayerState();
            s.dimension = p.world.getRegistryKey();
            s.pos = p.getPos();
            s.yaw = p.yaw;
            s.pitch = p.pitch;
            s.gameMode = p.interactionManager.getGameMode();
            s.health = p.getHealth();
            p.getHungerManager().toTag(s.hunger);
            p.inventory.serialize(s.inventory);
            s.selectedSlot = p.inventory.selectedSlot;
            for (StatusEffectInstance e : p.getStatusEffects()) s.effects.add(new StatusEffectInstance(e));
            s.spawnDimension = p.getSpawnPointDimension();
            s.spawnPos = p.getSpawnPointPosition();
            s.spawnSet = p.isSpawnPointSet();
            s.fireTicks = p.getFireTicks();
            s.air = p.getAir();
            return s;
        }

        void restore(ServerPlayerEntity p, MinecraftServer server) {
            if (p.isSleeping()) p.wakeUp(false, true);
            ServerWorld w = server.getWorld(dimension);
            if (w == null) w = server.getOverworld();
            teleport(p, w, pos, yaw, pitch);
            p.setGameMode(gameMode);
            p.clearStatusEffects();
            for (StatusEffectInstance e : effects) p.addStatusEffect(new StatusEffectInstance(e));
            p.inventory.clear();
            p.inventory.deserialize(inventory);
            p.inventory.selectedSlot = selectedSlot;
            p.getHungerManager().fromTag(hunger);
            p.setHealth(Math.min(Math.max(health, 1.0F), p.getMaxHealth()));
            p.setFireTicks(fireTicks);
            p.setAir(air);
            p.setSpawnPoint(spawnDimension == null ? World.OVERWORLD : spawnDimension, spawnPos, spawnSet, false);
            p.currentScreenHandler.sendContentUpdates();
            p.playerScreenHandler.sendContentUpdates();
        }
    }
}
