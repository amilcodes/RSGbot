package com.rsgagent.practice.scenario;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.SpawnReason;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.item.Item;
import net.minecraft.item.ItemStack;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.tag.ItemTags;
import net.minecraft.tag.Tag;
import net.minecraft.util.Identifier;
import net.minecraft.util.math.BlockBox;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;
import net.minecraft.util.registry.RegistryKey;
import net.minecraft.world.Heightmap;
import net.minecraft.world.World;

import java.util.ArrayList;
import java.util.List;
import java.util.Random;

/**
 * World, geometry and inventory helpers shared by the runner, predicates and procedures.
 * Server thread only. Owner: scenario.
 *
 * <p>Angles follow Minecraft (and F3): yaw 0 = south (+Z), 90 = west (-X), -90 = east (+X),
 * 180 = north (-Z); pitch positive = looking down.
 */
public final class ScenarioUtil {
    private ScenarioUtil() {}

    /** Block-update flags: notify clients and neighbours (vanilla setBlockState default). */
    public static final int FLAGS = 3;
    /** Notify clients only, no neighbour updates (for portal blocks and terrain edits). */
    public static final int FLAGS_QUIET = 2 | 16;

    // --- worlds ---------------------------------------------------------------------------------

    public static ServerWorld world(MinecraftServer server, String dimension) {
        String id = dimension == null ? "minecraft:overworld" : dimension;
        if (id.indexOf(':') < 0) id = "minecraft:" + id;
        if (id.equals("minecraft:nether")) id = "minecraft:the_nether";
        if (id.equals("minecraft:end")) id = "minecraft:the_end";
        ServerWorld w = server.getWorld(RegistryKey.of(Registry.DIMENSION, new Identifier(id)));
        if (w == null) throw ScenarioException.notFound("dimension " + id + " is not loaded");
        return w;
    }

    public static String dimId(World w) {
        return w.getRegistryKey().getValue().toString();
    }

    public static boolean isNether(ServerWorld w) {
        return w.getRegistryKey() == World.NETHER;
    }

    public static boolean isEnd(ServerWorld w) {
        return w.getRegistryKey() == World.END;
    }

    // --- geometry -------------------------------------------------------------------------------

    /** Yaw (degrees, MC convention) to look from {@code from} towards {@code to}. */
    public static float yawTo(Vec3d from, Vec3d to) {
        double dx = to.x - from.x;
        double dz = to.z - from.z;
        return (float) MathHelper.wrapDegrees(Math.toDegrees(Math.atan2(-dx, dz)));
    }

    /** Pitch (degrees, positive down) to look from an eye position towards {@code to}. */
    public static float pitchTo(Vec3d eye, Vec3d to) {
        double dx = to.x - eye.x;
        double dy = to.y - eye.y;
        double dz = to.z - eye.z;
        double h = Math.sqrt(dx * dx + dz * dz);
        return (float) -Math.toDegrees(Math.atan2(dy, h));
    }

    /** Unit horizontal direction for a compass bearing in degrees (0 = south/+Z, 90 = west/-X). */
    public static Vec3d dirFromYaw(double yawDeg) {
        double r = Math.toRadians(yawDeg);
        return new Vec3d(-Math.sin(r), 0, Math.cos(r));
    }

    /** Deterministic bearing for variant n (golden-angle spread so neighbouring variants differ). */
    public static double variantBearing(int variant) {
        return MathHelper.wrapDegrees(variant * 137.50776405);
    }

    /** Deterministic RNG for (world seed, scenario, variant). */
    public static Random rng(ScenarioRun run) {
        long seed = run.server.getOverworld().getSeed();
        return new Random(seed ^ (run.definition.id.hashCode() * 0x9E3779B97F4A7C15L) ^ (run.variant * 0xC2B2AE3D27D4EB4FL));
    }

    public static double horizDist(Vec3d a, Vec3d b) {
        double dx = a.x - b.x;
        double dz = a.z - b.z;
        return Math.sqrt(dx * dx + dz * dz);
    }

    public static Vec3d center(BlockPos p) {
        return new Vec3d(p.getX() + 0.5, p.getY(), p.getZ() + 0.5);
    }

    public static Vec3d center(BlockBox b) {
        return new Vec3d((b.minX + b.maxX + 1) / 2.0, (b.minY + b.maxY + 1) / 2.0, (b.minZ + b.maxZ + 1) / 2.0);
    }

    // --- terrain --------------------------------------------------------------------------------

    /** Forces the chunk containing (x, z) to full status. */
    public static void load(ServerWorld w, int x, int z) {
        w.getChunk(x >> 4, z >> 4);
    }

    /** Surface standing position at (x, z) (first air block above the motion-blocking top, leaves ignored). */
    public static BlockPos surface(ServerWorld w, int x, int z) {
        load(w, x, z);
        int y = w.getTopY(Heightmap.Type.MOTION_BLOCKING_NO_LEAVES, x, z);
        return new BlockPos(x, y, z);
    }

    /** True when a player can stand at {@code feet}: solid floor, two passable blocks without fluid or fire. */
    public static boolean standable(ServerWorld w, BlockPos feet) {
        BlockState below = w.getBlockState(feet.down());
        if (!below.isSolidBlock(w, feet.down()) || !below.getFluidState().isEmpty()) return false;
        if (below.isOf(Blocks.MAGMA_BLOCK) || below.isOf(Blocks.CACTUS)) return false;
        for (int i = 0; i < 2; i++) {
            BlockPos p = feet.up(i);
            BlockState s = w.getBlockState(p);
            if (!s.getCollisionShape(w, p).isEmpty() || !s.getFluidState().isEmpty()) return false;
            if (s.isOf(Blocks.FIRE) || s.isOf(Blocks.SOUL_FIRE) || s.isOf(Blocks.NETHER_PORTAL) || s.isOf(Blocks.SWEET_BERRY_BUSH)) return false;
        }
        return true;
    }

    /** True when the surface at (x, z) is dry land (no fluid on top). */
    public static BlockPos dryLand(ServerWorld w, int x, int z) {
        BlockPos p = surface(w, x, z);
        if (p.getY() <= 1) return null;
        if (!w.getBlockState(p.down()).getFluidState().isEmpty()) return null;
        return standable(w, p) ? p : null;
    }

    /**
     * A standable position in a cave-like dimension (Nether) in column (x, z), searching from
     * {@code preferY} outwards in [minY, maxY]; no lava within one block below the floor. Null if none.
     */
    public static BlockPos cavernSpot(ServerWorld w, int x, int z, int preferY, int minY, int maxY) {
        load(w, x, z);
        for (int d = 0; d <= Math.max(preferY - minY, maxY - preferY); d++) {
            for (int s = -1; s <= 1; s += 2) {
                int y = preferY + s * d;
                if (y < minY || y > maxY) continue;
                BlockPos p = new BlockPos(x, y, z);
                if (standable(w, p) && w.getBlockState(p.down(2)).getFluidState().isEmpty()) return p;
                if (d == 0) break;
            }
        }
        return null;
    }

    /** Spot near (x, z): the column itself, then rings of radius 1..r (deterministic order). */
    public static BlockPos nearbySpot(ServerWorld w, int x, int z, int r, int preferY) {
        for (int rad = 0; rad <= r; rad++) {
            for (int dx = -rad; dx <= rad; dx++) {
                for (int dz = -rad; dz <= rad; dz++) {
                    if (Math.max(Math.abs(dx), Math.abs(dz)) != rad) continue;
                    BlockPos p = isNether(w) || preferY >= 0
                            ? cavernSpot(w, x + dx, z + dz, preferY >= 0 ? preferY : 64, isNether(w) ? 32 : 1, isNether(w) ? 120 : 250)
                            : dryLand(w, x + dx, z + dz);
                    if (p != null) return p;
                }
            }
        }
        return null;
    }

    public static void fill(ServerWorld w, BlockBox b, BlockState s, List<int[]> log) {
        for (BlockPos p : BlockPos.iterate(b.minX, b.minY, b.minZ, b.maxX, b.maxY, b.maxZ)) w.setBlockState(p, s, FLAGS_QUIET);
        if (log != null) log.add(LocatedStructure.box(b));
    }

    public static void set(ServerWorld w, BlockPos p, BlockState s) {
        w.setBlockState(p, s, FLAGS);
    }

    // --- entities -------------------------------------------------------------------------------

    /** Spawns a mob the way a spawn egg does (equipment, attributes), persistent, facing {@code yaw}. */
    public static <T extends Entity> T spawn(ServerWorld w, EntityType<T> type, Vec3d pos, float yaw) {
        T e = type.create(w, null, null, null, new BlockPos(pos), SpawnReason.COMMAND, false, false);
        if (e == null) throw new ScenarioException("internal", "could not create " + EntityType.getId(type));
        e.refreshPositionAndAngles(pos.x, pos.y, pos.z, yaw, 0f);
        if (e instanceof MobEntity) {
            ((MobEntity) e).setPersistent();
            ((MobEntity) e).headYaw = yaw;
            ((MobEntity) e).bodyYaw = yaw;
        }
        w.spawnEntity(e);
        return e;
    }

    public static JsonObject ref(Entity e) {
        return Json.obj("uuid", e.getUuid().toString(), "type", EntityType.getId(e.getType()).toString(),
                "id", e.getEntityId(), "pos", Json.vec(e.getPos()));
    }

    // --- player ---------------------------------------------------------------------------------

    public static void teleport(ServerPlayerEntity p, ServerWorld w, Vec3d pos, float yaw, float pitch) {
        load(w, MathHelper.floor(pos.x), MathHelper.floor(pos.z));
        p.stopRiding();
        if (p.isSleeping()) p.wakeUp(true, true);
        p.teleport(w, pos.x, pos.y, pos.z, yaw, pitch);
        p.setHeadYaw(yaw);
        p.setVelocity(Vec3d.ZERO);
        p.velocityModified = true;
        p.fallDistance = 0f;
    }

    // --- items ----------------------------------------------------------------------------------

    /** Matches an item spec: {@code minecraft:x}, {@code a|b} alternatives, {@code #tag}, or {@code any}. */
    public static boolean matches(String spec, Item item) {
        if (spec == null || item == null) return false;
        for (String alt : spec.split("\\|")) {
            String s = alt.trim();
            if (s.isEmpty()) continue;
            if (s.equals("any")) return true;
            if (s.startsWith("#")) {
                Tag<Item> tag = ItemTags.getContainer().get(new Identifier(s.substring(1)));
                if (tag != null && tag.contains(item)) return true;
            } else if (Registry.ITEM.getId(item).equals(new Identifier(s))) {
                return true;
            }
        }
        return false;
    }

    /** All stacks the player holds (main, armor, offhand). */
    public static List<ItemStack> stacks(ServerPlayerEntity p) {
        List<ItemStack> out = new ArrayList<>();
        out.addAll(p.inventory.main);
        out.addAll(p.inventory.armor);
        out.addAll(p.inventory.offHand);
        return out;
    }

    public static int count(ServerPlayerEntity p, String spec) {
        int n = 0;
        for (ItemStack s : stacks(p)) if (!s.isEmpty() && matches(spec, s.getItem())) n += s.getCount();
        return n;
    }

    public static int totalItems(ServerPlayerEntity p) {
        int n = 0;
        for (ItemStack s : stacks(p)) if (!s.isEmpty()) n += s.getCount();
        return n;
    }

    public static boolean isBlock(BlockState s, String id) {
        return Registry.BLOCK.getId(s.getBlock()).toString().equals(id.indexOf(':') < 0 ? "minecraft:" + id : id);
    }
}
