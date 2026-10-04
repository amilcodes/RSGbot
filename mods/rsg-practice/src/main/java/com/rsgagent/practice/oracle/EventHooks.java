package com.rsgagent.practice.oracle;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.PracticeEvents;
import net.minecraft.advancement.Advancement;
import net.minecraft.block.BlockState;
import net.minecraft.block.RespawnAnchorBlock;
import net.minecraft.entity.Entity;
import net.minecraft.entity.ItemEntity;
import net.minecraft.entity.LivingEntity;
import net.minecraft.entity.TntEntity;
import net.minecraft.entity.boss.dragon.EnderDragonEntity;
import net.minecraft.entity.boss.dragon.phase.PhaseType;
import net.minecraft.entity.damage.DamageSource;
import net.minecraft.entity.decoration.EndCrystalEntity;
import net.minecraft.entity.effect.StatusEffectInstance;
import net.minecraft.entity.mob.CreeperEntity;
import net.minecraft.entity.player.PlayerEntity;
import net.minecraft.entity.projectile.FireballEntity;
import net.minecraft.entity.vehicle.TntMinecartEntity;
import net.minecraft.item.Item;
import net.minecraft.item.ItemStack;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.text.Text;
import net.minecraft.text.TranslatableText;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;
import net.minecraft.util.registry.RegistryKey;
import net.minecraft.world.GameRules;
import net.minecraft.world.World;
import net.minecraft.world.explosion.Explosion;
import net.minecraft.world.explosion.ExplosionBehavior;

import java.util.ArrayDeque;
import java.util.HashMap;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * Static entry points called from the {@code mixin.oracle.*} hooks. Each hook builds the payload
 * from PROTOCOL.md section 7 and calls {@code PracticeEvents.post(server, "server", event, data)}.
 *
 * <p>Every hook returns immediately unless {@link #active()} ({@code dev_mode} on and no ruleset
 * sentinel): with dev_mode off the mixins only read one volatile field per call and change
 * nothing, so a world played with the mod loaded behaves exactly like vanilla. Hooks only read
 * game state; none of them changes it or consumes randomness.
 *
 * <p>All server hooks run on the server thread (the mixins check {@code world.isClient}). Client
 * screen events live in {@code oracle.client.ClientEventHooks}.
 *
 * <p>Owner: oracle (called only by the oracle mixins and {@link OracleComponent}).
 */
public final class EventHooks {
    private static volatile PracticeConfig config;

    private EventHooks() {}

    static void init(PracticeConfig cfg) {
        config = cfg;
    }

    /** True when events should be produced. Cheap; safe on any thread. */
    public static boolean active() {
        return SafetyGate.devMode() && !SafetyGate.rulesetSentinelPresent();
    }

    private static boolean blockEvents() {
        PracticeConfig c = config;
        return c == null || c.events == null || c.events.blocks;
    }

    private static boolean itemEvents() {
        PracticeConfig c = config;
        return c == null || c.events == null || c.events.items;
    }

    private static void post(MinecraftServer s, String event, JsonObject data) {
        PracticeEvents.post(s, "server", event, data);
    }

    private static String dim(World w) {
        return StateQueries.dim(w);
    }

    private static JsonElement ref(Entity e) {
        return StateQueries.ref(e);
    }

    private static JsonElement playerRef(PlayerEntity p) {
        return StateQueries.playerRef(p);
    }

    private static JsonElement num(double d) {
        return StateQueries.num(d);
    }

    private static String itemId(Item item) {
        return Registry.ITEM.getId(item).toString();
    }

    private static JsonArray inventory(PlayerEntity p) {
        JsonArray a = new JsonArray();
        for (int i = 0; i < p.inventory.main.size(); i++) {
            ItemStack s = p.inventory.main.get(i);
            if (!s.isEmpty()) a.add(Json.stack(s, i));
        }
        for (int i = 0; i < p.inventory.armor.size(); i++) {
            ItemStack s = p.inventory.armor.get(i);
            if (!s.isEmpty()) a.add(Json.stack(s, 100 + i)); // vanilla armor slot numbers 100-103
        }
        ItemStack off = p.inventory.offHand.get(0);
        if (!off.isEmpty()) a.add(Json.stack(off, 150)); // vanilla offhand slot number
        return a;
    }

    // ------------------------------------------------------------------------------------------
    // damage / death / effects (LivingEntityMixin, ServerPlayerEntityMixin)
    // ------------------------------------------------------------------------------------------

    /** Raw (pre-difficulty-scaling) amount of the current player damage call, per thread. */
    private static final ThreadLocal<RawDamage> RAW = ThreadLocal.withInitial(RawDamage::new);

    private static final class RawDamage {
        Entity target;
        float amount;
    }

    /** ServerPlayerEntity#damage HEAD: remembers the amount before PlayerEntity's difficulty scaling. */
    public static void notePlayerDamageRaw(ServerPlayerEntity p, float amount) {
        RawDamage r = RAW.get();
        r.target = p;
        r.amount = amount;
    }

    private static Float takeRaw(LivingEntity target) {
        RawDamage r = RAW.get();
        if (r.target != target) return null;
        r.target = null;
        return r.amount;
    }

    /**
     * LivingEntity#damage RETURN (or the death flush). {@code applied} is damage()'s return value.
     * Not-applied attempts are only posted for players hit by an attacker (e.g. a blaze fireball
     * absorbed by Fire Resistance), to keep tick damage noise out of the stream.
     */
    public static void onDamage(LivingEntity target, DamageSource src, float requested, float healthBefore,
                                float absorptionBefore, boolean blockedByShield, boolean applied) {
        if (!active()) return;
        Float raw = takeRaw(target);
        boolean isPlayer = target instanceof PlayerEntity;
        if (!applied && !(isPlayer && (src.getAttacker() != null || blockedByShield))) return;
        float ha = target.getHealth(), aa = target.getAbsorptionAmount();
        JsonObject t = (JsonObject) ref(target);
        t.addProperty("is_player", isPlayer);
        JsonObject d = new JsonObject();
        if (isPlayer) d.add("player", playerRef((PlayerEntity) target));
        else if (src.getAttacker() instanceof PlayerEntity) d.add("player", playerRef((PlayerEntity) src.getAttacker()));
        d.add("target", t);
        d.addProperty("source", src.getName());
        d.add("attacker", ref(src.getAttacker()));
        d.add("direct", ref(src.getSource()));
        d.addProperty("is_projectile", src.isProjectile());
        d.addProperty("is_explosive", src.isExplosive());
        d.addProperty("is_fire", src.isFire());
        d.addProperty("bypasses_armor", src.bypassesArmor());
        d.addProperty("scaled_with_difficulty", src.isScaledWithDifficulty());
        d.add("amount_requested", num(requested));
        d.add("amount_raw", raw == null ? JsonNull.INSTANCE : num(raw));
        d.add("health_before", num(healthBefore));
        d.add("health_after", num(ha));
        d.add("absorption_before", num(absorptionBefore));
        d.add("absorption_after", num(aa));
        d.add("health_lost", num(healthBefore - ha));
        d.add("absorption_lost", num(absorptionBefore - aa));
        d.addProperty("blocked_by_shield", blockedByShield);
        d.addProperty("applied", applied);
        d.add("pos", StateQueries.vec(target.getPos()));
        Vec3d srcPos = src.getPosition();
        d.add("source_pos", srcPos == null ? JsonNull.INSTANCE : StateQueries.vec(srcPos));
        d.addProperty("dimension", dim(target.world));
        d.addProperty("difficulty", target.world.getDifficulty().getName());
        ExplosionCtx ex = EXPLOSIONS.get().peek();
        if (ex != null) {
            d.addProperty("explosion_seq", ex.seq);
            if (applied) {
                JsonObject e = Json.obj(
                        "entity", ref(target),
                        "amount", num(requested),
                        "health_lost", num(healthBefore - ha),
                        "absorption_lost", num(absorptionBefore - aa),
                        "blocked_by_shield", blockedByShield,
                        "health_after", num(ha));
                ex.damaged.add(new Object[] {target, e});
            }
        }
        post(target.getServer(), PracticeEvents.DAMAGE, d);
    }

    /** LivingEntity#onDeath HEAD for non-players. */
    public static void onEntityKilled(LivingEntity victim, DamageSource src) {
        if (!active()) return;
        JsonObject v = (JsonObject) ref(victim);
        v.add("pos", StateQueries.vec(victim.getPos()));
        Entity killer = src == null ? null : src.getAttacker();
        if (killer == null && victim.getAttacker() != null) killer = victim.getAttacker();
        JsonObject d = Json.obj(
                "victim", v,
                "killer", ref(killer),
                "cause", src == null ? null : src.getName(),
                "direct", src == null ? null : ref(src.getSource()),
                "by_player", killer instanceof PlayerEntity,
                "dimension", dim(victim.world));
        post(victim.getServer(), PracticeEvents.ENTITY_KILLED, d);
    }

    /** ServerPlayerEntity#onDeath HEAD. */
    public static void onPlayerDeath(ServerPlayerEntity p, DamageSource src) {
        if (!active()) return;
        String message;
        try {
            message = p.getDamageTracker().getDeathMessage().getString();
        } catch (RuntimeException e) {
            message = null;
        }
        boolean keep = p.world.getGameRules().getBoolean(GameRules.KEEP_INVENTORY);
        JsonArray inv = inventory(p);
        JsonObject d = Json.obj(
                "player", playerRef(p),
                "cause", src.getName(),
                "message", message,
                "attacker", ref(src.getAttacker()),
                "direct", ref(src.getSource()),
                "pos", StateQueries.vec(p.getPos()),
                "dimension", dim(p.world),
                "xp_level", p.experienceLevel,
                "keep_inventory", keep,
                "items_dropped", keep || p.isSpectator() ? 0 : inv.size(),
                "inventory", inv);
        post(p.getServer(), PracticeEvents.DEATH, d);
    }

    public static void onEffect(LivingEntity e, StatusEffectInstance effect, boolean added, boolean upgraded) {
        if (!active() || e.world.isClient) return;
        JsonObject d = new JsonObject();
        if (e instanceof PlayerEntity) d.add("player", playerRef((PlayerEntity) e));
        d.add("entity", ref(e));
        d.addProperty("effect", String.valueOf(Registry.STATUS_EFFECT.getId(effect.getEffectType())));
        d.addProperty("amplifier", effect.getAmplifier());
        d.addProperty("duration_ticks", effect.getDuration());
        d.addProperty("ambient", effect.isAmbient());
        if (added) d.addProperty("upgraded", upgraded);
        post(e.getServer(), added ? PracticeEvents.EFFECT_ADDED : PracticeEvents.EFFECT_REMOVED, d);
    }

    // ------------------------------------------------------------------------------------------
    // respawn / dimension / spawn point / drops / chat (PlayerManagerMixin, ServerPlayerEntityMixin)
    // ------------------------------------------------------------------------------------------

    private static final ThreadLocal<int[]> IN_RESPAWN = ThreadLocal.withInitial(() -> new int[1]);

    public static final class RespawnCapture {
        BlockPos spawnPos;
        RegistryKey<World> spawnDim;
        boolean spawnForced;
        RegistryKey<World> fromDim;
        Vec3d fromPos;
    }

    /** PlayerManager#respawnPlayer HEAD. Returns the capture the RETURN hook passes back (null = inactive). */
    public static RespawnCapture onRespawnStart(ServerPlayerEntity old) {
        IN_RESPAWN.get()[0]++;
        if (!active()) return null;
        RespawnCapture c = new RespawnCapture();
        c.spawnPos = old.getSpawnPointPosition();
        c.spawnDim = old.getSpawnPointDimension();
        c.spawnForced = old.isSpawnPointSet();
        c.fromDim = old.world.getRegistryKey();
        c.fromPos = old.getPos();
        return c;
    }

    /** PlayerManager#respawnPlayer RETURN. */
    public static void onRespawnEnd(RespawnCapture c, ServerPlayerEntity player, boolean alive) {
        int[] depth = IN_RESPAWN.get();
        if (depth[0] > 0) depth[0]--;
        if (c == null || player == null || !active()) return;
        boolean used = false;
        if (c.spawnPos != null && player.world.getRegistryKey() == c.spawnDim) {
            used = player.getPos().squaredDistanceTo(Vec3d.ofBottomCenter(c.spawnPos)) <= 3.0 * 3.0;
        }
        JsonObject d = Json.obj(
                "player", playerRef(player),
                "pos", StateQueries.vec(player.getPos()),
                "dimension", dim(player.world),
                "alive", alive,
                "spawn_point_used", used,
                "spawn_point", c.spawnPos == null ? null : Json.obj(
                        "pos", Json.pos(c.spawnPos),
                        "dimension", c.spawnDim.getValue().toString(),
                        "forced", c.spawnForced),
                "from_dimension", c.fromDim.getValue().toString(),
                "from_pos", StateQueries.vec(c.fromPos));
        post(player.getServer(), PracticeEvents.RESPAWN, d);
        if (alive && c.fromDim != player.world.getRegistryKey()) {
            postDimensionChange(player, c.fromDim, c.fromPos, c.fromDim == World.END ? "end_portal" : "other");
        }
    }

    public static final class DimCapture {
        RegistryKey<World> from;
        Vec3d pos;
        boolean inNetherPortal;
    }

    /** ServerPlayerEntity#changeDimension / #teleport(ServerWorld, ...) HEAD. */
    public static DimCapture onDimensionStart(ServerPlayerEntity p, boolean inNetherPortal) {
        if (!active()) return null;
        DimCapture c = new DimCapture();
        c.from = p.world.getRegistryKey();
        c.pos = p.getPos();
        c.inNetherPortal = inNetherPortal;
        return c;
    }

    /** RETURN of the same methods. {@code command} is true for teleport(ServerWorld, ...). */
    public static void onDimensionEnd(DimCapture c, ServerPlayerEntity p, ServerWorld destination, boolean command) {
        if (c == null || !active()) return;
        RegistryKey<World> to = p.world.getRegistryKey();
        if (to == c.from) return; // End -> Overworld exit: posted from the alive respawn instead
        String via;
        if (command) via = "command";
        else if (c.inNetherPortal) via = "nether_portal";
        else if (to == World.END || c.from == World.END) via = "end_portal";
        else via = "other";
        postDimensionChange(p, c.from, c.pos, via);
    }

    private static void postDimensionChange(ServerPlayerEntity p, RegistryKey<World> from, Vec3d fromPos, String via) {
        JsonObject d = Json.obj(
                "player", playerRef(p),
                "from", from.getValue().toString(),
                "to", dim(p.world),
                "pos_from", StateQueries.vec(fromPos),
                "pos_to", StateQueries.vec(p.getPos()),
                "via", via);
        post(p.getServer(), PracticeEvents.DIMENSION_CHANGE, d);
    }

    public static final class SpawnCapture {
        BlockPos pos;
        RegistryKey<World> dim;
        boolean forced;
    }

    /** ServerPlayerEntity#setSpawnPoint HEAD. */
    public static SpawnCapture onSpawnPointStart(ServerPlayerEntity p) {
        if (!active() || IN_RESPAWN.get()[0] > 0) return null;
        SpawnCapture c = new SpawnCapture();
        c.pos = p.getSpawnPointPosition();
        c.dim = p.getSpawnPointDimension();
        c.forced = p.isSpawnPointSet();
        return c;
    }

    /** ServerPlayerEntity#setSpawnPoint RETURN; posts only when the spawn point changed. */
    public static void onSpawnPointEnd(SpawnCapture c, ServerPlayerEntity p, boolean sendMessage) {
        if (c == null || !active()) return;
        BlockPos now = p.getSpawnPointPosition();
        boolean same = (now == null ? c.pos == null : now.equals(c.pos))
                && p.getSpawnPointDimension() == c.dim && p.isSpawnPointSet() == c.forced;
        if (same) return;
        JsonObject d = Json.obj(
                "player", playerRef(p),
                "pos", now == null ? null : Json.pos(now),
                "previous", c.pos == null ? null : Json.pos(c.pos),
                "dimension", p.getSpawnPointDimension().getValue().toString(),
                "forced", p.isSpawnPointSet(),
                "cleared", now == null,
                "message", sendMessage && now != null ? "block.minecraft.set_spawn" : null,
                "day_time", p.getServerWorld().getTimeOfDay() % 24000L);
        post(p.getServer(), PracticeEvents.SPAWN_POINT_SET, d);
    }

    /** ServerPlayerEntity#dropItem(ItemStack, boolean, boolean) RETURN. */
    public static void onDrop(ServerPlayerEntity p, ItemEntity entity, boolean retainOwnership) {
        if (entity == null || !active() || !itemEvents()) return;
        ItemStack s = entity.getStack();
        String reason = p.isDead() || p.getHealth() <= 0.0F ? "death" : retainOwnership ? "player" : "other";
        JsonObject d = Json.obj(
                "player", playerRef(p),
                "item", s.isEmpty() ? null : itemId(s.getItem()),
                "count", s.getCount(),
                "entity", ref(entity),
                "pos", StateQueries.vec(entity.getPos()),
                "dimension", dim(p.world),
                "reason", reason);
        post(p.getServer(), PracticeEvents.ITEM_DROP, d);
    }

    /** ItemEntity#onPlayerCollision RETURN, with the count observed at HEAD. */
    public static void onPickup(ServerPlayerEntity p, ItemEntity entity, Item item, int countBefore, boolean removedBefore) {
        if (!active() || !itemEvents()) return;
        int picked = entity.removed && !removedBefore ? countBefore : countBefore - entity.getStack().getCount();
        if (picked <= 0) return;
        UUID thrower = entity.getThrower();
        JsonObject d = Json.obj(
                "player", playerRef(p),
                "item", itemId(item),
                "count", picked,
                "entity", ref(entity),
                "thrower", thrower == null ? null : thrower.toString(),
                "pos", StateQueries.vec(entity.getPos()),
                "dimension", dim(p.world));
        post(p.getServer(), PracticeEvents.ITEM_PICKUP, d);
    }

    /** ServerPlayerEntity#sendMessage HEAD (both overloads). */
    public static void onChat(ServerPlayerEntity p, Text text, String type, boolean overlay) {
        if (!active() || text == null) return;
        String key = text instanceof TranslatableText ? ((TranslatableText) text).getKey() : null;
        String rendered;
        try {
            rendered = text.getString();
        } catch (RuntimeException e) {
            rendered = null;
        }
        JsonObject d = Json.obj("player", playerRef(p), "text", rendered, "key", key, "overlay", overlay, "type", type);
        post(p.getServer(), PracticeEvents.CHAT, d);
    }

    // ------------------------------------------------------------------------------------------
    // advancements, blocks, buckets, flint and steel
    // ------------------------------------------------------------------------------------------

    /** PlayerAdvancementTracker#grantCriterion RETURN when it completed the advancement. */
    public static void onAdvancement(ServerPlayerEntity p, Advancement adv, String criterion) {
        if (!active() || p == null) return;
        String id = adv.getId().toString();
        if (id.startsWith("minecraft:recipes/")) return; // recipe unlocks are noise
        JsonObject d = Json.obj("player", playerRef(p), "id", id, "criterion", criterion,
                "title", adv.getDisplay() == null ? null : adv.getDisplay().getTitle().getString());
        post(p.getServer(), PracticeEvents.ADVANCEMENT, d);
    }

    public static void onBlockBroken(ServerPlayerEntity p, ServerWorld w, BlockPos pos, BlockState state, ItemStack tool, String via) {
        if (!active() || !blockEvents()) return;
        JsonObject d = Json.obj(
                "player", playerRef(p),
                "pos", Json.pos(pos),
                "block", StateQueries.blockId(state),
                "state", StateQueries.properties(state),
                "dimension", dim(w),
                "tool", tool == null || tool.isEmpty() ? null : itemId(tool.getItem()),
                "via", via);
        post(w.getServer(), PracticeEvents.BLOCK_BROKEN, d);
    }

    public static void onBlockPlaced(PlayerEntity p, World w, BlockPos pos, Item item, String via) {
        if (!active() || !blockEvents() || w.isClient) return;
        BlockState state = w.getBlockState(pos);
        JsonObject d = Json.obj(
                "player", playerRef(p),
                "pos", Json.pos(pos),
                "block", StateQueries.blockId(state),
                "state", StateQueries.properties(state),
                "dimension", dim(w),
                "item", item == null ? null : itemId(item),
                "via", via);
        post(w.getServer(), PracticeEvents.BLOCK_PLACED, d);
    }

    // ------------------------------------------------------------------------------------------
    // explosions (ExplosionMixin)
    // ------------------------------------------------------------------------------------------

    private static final ThreadLocal<ArrayDeque<ExplosionCtx>> EXPLOSIONS = ThreadLocal.withInitial(ArrayDeque::new);
    private static long explosionSeq;

    private static final class ExplosionCtx {
        final long seq;
        final java.util.List<Object[]> damaged = new java.util.ArrayList<>(); // {LivingEntity, JsonObject}

        ExplosionCtx(long seq) {
            this.seq = seq;
        }
    }

    /** Explosion#collectBlocksAndDamageEntities HEAD (server worlds only). */
    public static void onExplosionStart() {
        if (!active()) return;
        ArrayDeque<ExplosionCtx> stack = EXPLOSIONS.get();
        if (stack.size() > 8) stack.clear(); // an explosion threw before RETURN; drop stale contexts
        stack.push(new ExplosionCtx(++explosionSeq));
    }

    /** Explosion#collectBlocksAndDamageEntities RETURN. */
    public static void onExplosionEnd(Explosion explosion, World world, double x, double y, double z, float power,
                                      Entity entity, DamageSource damageSource, ExplosionBehavior behavior,
                                      boolean createFire, Explosion.DestructionType destruction, List<BlockPos> affected) {
        ArrayDeque<ExplosionCtx> stack = EXPLOSIONS.get();
        ExplosionCtx ctx = stack.poll();
        if (ctx == null || !active()) return;
        Vec3d center = new Vec3d(x, y, z);
        String kind;
        if (entity instanceof EndCrystalEntity) kind = "end_crystal";
        else if (entity instanceof CreeperEntity) kind = "creeper";
        else if (entity instanceof FireballEntity) kind = "ghast_fireball";
        else if (entity instanceof TntEntity || entity instanceof TntMinecartEntity) kind = "tnt";
        else if (entity == null && damageSource != null && "badRespawnPoint".equals(damageSource.getName())) {
            kind = behavior != null && behavior.getClass().getEnclosingClass() == RespawnAnchorBlock.class
                    ? "respawn_anchor" : "bed";
        } else kind = "other";
        JsonArray damaged = new JsonArray();
        for (Object[] row : ctx.damaged) {
            LivingEntity le = (LivingEntity) row[0];
            JsonObject e = (JsonObject) row[1];
            e.add("distance", num(Math.sqrt(le.squaredDistanceTo(center))));
            e.add("exposure", num(Explosion.getExposure(center, le)));
            damaged.add(e);
        }
        JsonObject d = Json.obj(
                "explosion_seq", ctx.seq,
                "center", StateQueries.vec(center),
                "power", num(power),
                "dimension", dim(world),
                "source", Json.obj("kind", kind, "entity", ref(entity)),
                "damage_source", damageSource == null ? null : damageSource.getName(),
                "creates_fire", createFire,
                "destruction_type", destruction == null ? null : destruction.name().toLowerCase(java.util.Locale.ROOT),
                "affected_blocks", affected == null ? 0 : affected.size(),
                "damaged", damaged);
        post(world.getServer(), PracticeEvents.EXPLOSION, d);
    }

    // ------------------------------------------------------------------------------------------
    // dragon fight (EnderDragonFightMixin, server tick poll)
    // ------------------------------------------------------------------------------------------

    public static void onCrystalDestroyed(ServerWorld world, EndCrystalEntity crystal, DamageSource src, int aliveVanilla) {
        if (!active()) return;
        int alive = StateQueries.endLoaded(world) ? StateQueries.crystals(world).size() : -1;
        JsonObject d = Json.obj(
                "pos", StateQueries.vec(crystal.getPos()),
                "entity", ref(crystal),
                "cause", src == null ? null : src.getName(),
                "attacker", src == null ? null : ref(src.getAttacker()),
                "caged", StateQueries.crystalCaged(crystal),
                "crystals_alive", alive < 0 ? null : alive,
                "crystals_alive_vanilla", aliveVanilla);
        post(world.getServer(), PracticeEvents.CRYSTAL_DESTROYED, d);
    }

    /** EnderDragonFight#dragonKilled HEAD: the dragon finished dying (the 200-tick death animation). */
    public static void onDragonKilled(ServerWorld world, EnderDragonEntity dragon) {
        if (!active()) return;
        JsonObject v = (JsonObject) ref(dragon);
        v.add("pos", StateQueries.vec(dragon.getPos()));
        LivingEntity killer = dragon.getAttacker();
        JsonObject d = Json.obj(
                "victim", v,
                "killer", ref(killer),
                "cause", "dragon_death",
                "by_player", killer instanceof PlayerEntity,
                "dimension", dim(world));
        post(world.getServer(), PracticeEvents.ENTITY_KILLED, d);
    }

    private static final Map<UUID, PhaseType<?>> DRAGON_PHASES = new HashMap<>();

    /** Server tick END: posts dragon_phase on every phase change of a loaded dragon. Server thread. */
    static void pollDragon(MinecraftServer s) {
        if (!active()) {
            if (!DRAGON_PHASES.isEmpty()) DRAGON_PHASES.clear();
            return;
        }
        ServerWorld end = StateQueries.end(s);
        if (end == null) return;
        // getAliveEnderDragons scans every End entity: only do it while the main island is loaded.
        if (!StateQueries.endLoaded(end)) {
            if (!DRAGON_PHASES.isEmpty()) DRAGON_PHASES.clear();
            return;
        }
        List<EnderDragonEntity> dragons = end.getAliveEnderDragons();
        if (dragons.isEmpty()) {
            if (!DRAGON_PHASES.isEmpty()) DRAGON_PHASES.clear();
            return;
        }
        for (EnderDragonEntity dr : dragons) {
            PhaseType<?> now = dr.getPhaseManager().getCurrent().getType();
            PhaseType<?> before = DRAGON_PHASES.put(dr.getUuid(), now);
            if (before == now) continue;
            JsonObject d = Json.obj(
                    "dragon", ref(dr),
                    "from", before == null ? null : StateQueries.phaseName(before),
                    "to", StateQueries.phaseName(now),
                    "health", num(dr.getHealth()),
                    "crystals_alive", StateQueries.endLoaded(end) ? StateQueries.crystals(end).size() : null,
                    "pos", StateQueries.vec(dr.getPos()),
                    "head_pos", StateQueries.vec(dr.partHead.getPos()));
            post(s, PracticeEvents.DRAGON_PHASE, d);
        }
        if (DRAGON_PHASES.size() > dragons.size()) {
            for (Iterator<UUID> it = DRAGON_PHASES.keySet().iterator(); it.hasNext(); ) {
                UUID u = it.next();
                boolean found = false;
                for (EnderDragonEntity dr : dragons) if (dr.getUuid().equals(u)) found = true;
                if (!found) it.remove();
            }
        }
    }

    /** World unload: forget per-world state. */
    static void reset() {
        DRAGON_PHASES.clear();
    }

    /** Helper for mixins: JSON-safe float. */
    public static JsonElement f(float v) {
        return Float.isNaN(v) || Float.isInfinite(v) ? JsonNull.INSTANCE : new JsonPrimitive(v);
    }
}
