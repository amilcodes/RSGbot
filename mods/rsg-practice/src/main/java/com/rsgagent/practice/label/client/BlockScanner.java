package com.rsgagent.practice.label.client;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.label.LabelCategory;
import com.rsgagent.practice.label.LabelSettings;
import net.minecraft.block.BedBlock;
import net.minecraft.block.Block;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.block.EndPortalFrameBlock;
import net.minecraft.block.entity.BlockEntity;
import net.minecraft.block.entity.MobSpawnerBlockEntity;
import net.minecraft.client.world.ClientWorld;
import net.minecraft.entity.Entity;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Direction;
import net.minecraft.util.registry.Registry;
import net.minecraft.util.shape.VoxelShape;
import net.minecraft.world.chunk.ChunkSection;
import net.minecraft.world.chunk.ChunkStatus;
import net.minecraft.world.chunk.WorldChunk;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.EnumMap;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Predicate;

/**
 * Finds the block-category targets in a cube around the camera on the client world.
 *
 * <p>Blocks change at most once per tick, so the scan is cached and only redone when the client
 * world time, the camera block position, the world or the settings change. Chunk sections that
 * contain none of the wanted blocks are skipped through their palette
 * ({@code ChunkSection#method_19523}, "hasAny"), so the cost in ordinary terrain is tiny.
 *
 * <p>Only blocks with at least one face that is not hidden by an opaque full cube or by a block
 * of the same category are kept (a detector can only see those). Render thread only.
 * Owner: label.
 */
final class BlockScanner {
    static final class Target {
        final LabelCategory category;
        final BlockPos pos;
        final String blockId;
        Box box;
        final JsonObject attrs;
        int members = 1;
        double dist2;

        Target(LabelCategory category, BlockPos pos, String blockId, Box box, JsonObject attrs) {
            this.category = category;
            this.pos = pos;
            this.blockId = blockId;
            this.box = box;
            this.attrs = attrs;
        }
    }

    private ClientWorld cachedWorld;
    private long cachedTime = Long.MIN_VALUE;
    private BlockPos cachedCenter;
    private LabelSettings cachedSettings;
    private List<Target> cached = Collections.emptyList();
    int lastScannedBlocks;

    List<Target> scan(ClientWorld world, BlockPos center, LabelSettings s) {
        long t = world.getTime();
        if (world == cachedWorld && t == cachedTime && center.equals(cachedCenter) && s == cachedSettings) return cached;
        cachedWorld = world;
        cachedTime = t;
        cachedCenter = center.toImmutable();
        cachedSettings = s;
        cached = doScan(world, cachedCenter, s);
        return cached;
    }

    void invalidate() {
        cachedWorld = null;
        cached = Collections.emptyList();
    }

    static LabelCategory categoryOf(BlockState st) {
        Block b = st.getBlock();
        if (b == Blocks.LAVA) return LabelCategory.LAVA;
        if (b == Blocks.FIRE || b == Blocks.SOUL_FIRE) return LabelCategory.FIRE;
        if (b == Blocks.NETHER_PORTAL) return LabelCategory.NETHER_PORTAL;
        if (b == Blocks.END_PORTAL) return LabelCategory.END_PORTAL;
        if (b == Blocks.CHEST || b == Blocks.TRAPPED_CHEST || b == Blocks.BARREL || b == Blocks.ENDER_CHEST) return LabelCategory.CHEST;
        if (b == Blocks.SPAWNER) return LabelCategory.SPAWNER;
        if (b == Blocks.OBSIDIAN || b == Blocks.CRYING_OBSIDIAN) return LabelCategory.OBSIDIAN_FRAME;
        if (b == Blocks.END_PORTAL_FRAME) return LabelCategory.END_PORTAL_FRAME;
        if (b instanceof BedBlock) return LabelCategory.BED;
        if (b == Blocks.MAGMA_BLOCK) return LabelCategory.MAGMA;
        return null;
    }

    private List<Target> doScan(ClientWorld world, BlockPos c, LabelSettings s) {
        lastScannedBlocks = 0;
        int r = s.blockRadius;
        if (r <= 0 || !s.anyBlockCategory()) return Collections.emptyList();
        final Set<LabelCategory> wanted = s.categories;
        // Obsidian needs the portal blocks too (adjacency test), even when nether_portal is not labelled.
        final boolean wantObsidian = wanted.contains(LabelCategory.OBSIDIAN_FRAME);
        Predicate<BlockState> interesting = st -> {
            LabelCategory k = categoryOf(st);
            return k != null && (wanted.contains(k) || (wantObsidian && k == LabelCategory.NETHER_PORTAL));
        };

        Map<LabelCategory, List<BlockPos>> found = new EnumMap<>(LabelCategory.class);
        Set<BlockPos> portalBlocks = new HashSet<>();
        int minX = c.getX() - r, maxX = c.getX() + r;
        int minY = Math.max(0, c.getY() - r), maxY = Math.min(255, c.getY() + r);
        int minZ = c.getZ() - r, maxZ = c.getZ() + r;
        if (minY > maxY) return Collections.emptyList();
        BlockPos.Mutable m = new BlockPos.Mutable();
        for (int cx = minX >> 4; cx <= maxX >> 4; cx++) {
            for (int cz = minZ >> 4; cz <= maxZ >> 4; cz++) {
                WorldChunk chunk = world.getChunkManager().getChunk(cx, cz, ChunkStatus.FULL, false);
                if (chunk == null) continue;
                ChunkSection[] sections = chunk.getSectionArray();
                for (int sy = minY >> 4; sy <= maxY >> 4 && sy < sections.length; sy++) {
                    ChunkSection sec = sections[sy];
                    if (ChunkSection.isEmpty(sec) || !sec.method_19523(interesting)) continue;
                    int x0 = Math.max(minX, cx << 4), x1 = Math.min(maxX, (cx << 4) + 15);
                    int y0 = Math.max(minY, sy << 4), y1 = Math.min(maxY, (sy << 4) + 15);
                    int z0 = Math.max(minZ, cz << 4), z1 = Math.min(maxZ, (cz << 4) + 15);
                    for (int y = y0; y <= y1; y++) {
                        for (int z = z0; z <= z1; z++) {
                            for (int x = x0; x <= x1; x++) {
                                lastScannedBlocks++;
                                BlockState st = sec.getBlockState(x & 15, y & 15, z & 15);
                                LabelCategory k = categoryOf(st);
                                if (k == null) continue;
                                BlockPos p = m.set(x, y, z).toImmutable();
                                if (k == LabelCategory.NETHER_PORTAL) portalBlocks.add(p);
                                if (wanted.contains(k)) found.computeIfAbsent(k, kk -> new ArrayList<>()).add(p);
                            }
                        }
                    }
                }
            }
        }

        List<Target> out = new ArrayList<>();
        double ccx = c.getX() + 0.5, ccy = c.getY() + 0.5, ccz = c.getZ() + 0.5;
        for (Map.Entry<LabelCategory, List<BlockPos>> e : found.entrySet()) {
            LabelCategory k = e.getKey();
            List<BlockPos> positions = e.getValue();
            if (k == LabelCategory.OBSIDIAN_FRAME) positions = frameObsidian(positions, portalBlocks);
            List<Target> perCat = new ArrayList<>();
            for (BlockPos p : positions) {
                BlockState st = world.getBlockState(p);
                if (!exposed(world, p, k)) continue;
                Target t = new Target(k, p, Registry.BLOCK.getId(st.getBlock()).toString(), boxOf(world, p, st, k), attrsOf(world, p, st, k));
                perCat.add(t);
            }
            if (s.mergeComponents) perCat = merge(perCat);
            for (Target t : perCat) {
                Box b = t.box;
                double dx = (b.minX + b.maxX) * 0.5 - ccx, dy = (b.minY + b.maxY) * 0.5 - ccy, dz = (b.minZ + b.maxZ) * 0.5 - ccz;
                t.dist2 = dx * dx + dy * dy + dz * dz;
            }
            perCat.sort(Comparator.comparingDouble(t -> t.dist2));
            if (perCat.size() > s.maxPerCategory) perCat = new ArrayList<>(perCat.subList(0, s.maxPerCategory));
            out.addAll(perCat);
        }
        return out;
    }

    /** True when some face is not covered by an opaque full cube or by a block of the same category. */
    private static boolean exposed(ClientWorld world, BlockPos p, LabelCategory k) {
        BlockPos.Mutable n = new BlockPos.Mutable();
        for (Direction d : Direction.values()) {
            n.set(p.getX() + d.getOffsetX(), p.getY() + d.getOffsetY(), p.getZ() + d.getOffsetZ());
            if (n.getY() < 0 || n.getY() > 255) return true;
            BlockState ns = world.getBlockState(n);
            if (categoryOf(ns) == k) continue;
            if (!ns.isOpaqueFullCube(world, n)) return true;
        }
        return false;
    }

    private static Box boxOf(ClientWorld world, BlockPos p, BlockState st, LabelCategory k) {
        if (k == LabelCategory.FIRE) return new Box(p);
        if (k == LabelCategory.LAVA) {
            float h = st.getFluidState().getHeight(world, p);
            if (!(h > 0.05f)) h = 0.05f;
            return new Box(p.getX(), p.getY(), p.getZ(), p.getX() + 1, p.getY() + Math.min(1.0, h), p.getZ() + 1);
        }
        VoxelShape shape = st.getOutlineShape(world, p);
        if (shape.isEmpty()) return new Box(p);
        return shape.getBoundingBox().offset(p);
    }

    private static JsonObject attrsOf(ClientWorld world, BlockPos p, BlockState st, LabelCategory k) {
        JsonObject a = new JsonObject();
        Block b = st.getBlock();
        switch (k) {
            case LAVA:
                a.addProperty("source", st.getFluidState().isStill());
                break;
            case FIRE:
                a.addProperty("soul", b == Blocks.SOUL_FIRE);
                break;
            case CHEST:
                a.addProperty("kind", b == Blocks.CHEST ? "chest" : b == Blocks.TRAPPED_CHEST ? "trapped_chest"
                        : b == Blocks.BARREL ? "barrel" : "ender_chest");
                break;
            case END_PORTAL_FRAME:
                a.addProperty("eye", st.get(EndPortalFrameBlock.EYE));
                a.addProperty("facing", st.get(EndPortalFrameBlock.FACING).asString());
                break;
            case BED:
                a.addProperty("part", st.get(BedBlock.PART).asString());
                a.addProperty("color", ((BedBlock) b).getColor().getName());
                break;
            case OBSIDIAN_FRAME:
                a.addProperty("crying", b == Blocks.CRYING_OBSIDIAN);
                break;
            case SPAWNER: {
                String mob = null;
                try {
                    BlockEntity be = world.getBlockEntity(p);
                    if (be instanceof MobSpawnerBlockEntity) {
                        Entity e = ((MobSpawnerBlockEntity) be).getLogic().getRenderedEntity();
                        if (e != null) mob = Registry.ENTITY_TYPE.getId(e.getType()).toString();
                    }
                } catch (RuntimeException ignored) {
                    // spawner data not synced yet
                }
                a.add("mob", Json.of(mob));
                break;
            }
            default:
                break;
        }
        return a;
    }

    /**
     * Portal-frame obsidian: next to a nether portal block, or in a 6-connected obsidian group that
     * is 1 block thin in x or z, at least 3 tall and at least 2 wide (excludes flat obsidian sheets
     * from lava + water and the fat End pillars).
     */
    private static List<BlockPos> frameObsidian(List<BlockPos> obsidian, Set<BlockPos> portals) {
        Set<BlockPos> all = new HashSet<>(obsidian);
        Set<BlockPos> seen = new HashSet<>();
        List<BlockPos> out = new ArrayList<>();
        for (BlockPos start : obsidian) {
            if (seen.contains(start)) continue;
            List<BlockPos> comp = new ArrayList<>();
            ArrayDeque<BlockPos> q = new ArrayDeque<>();
            q.add(start);
            seen.add(start);
            int x0 = start.getX(), x1 = x0, y0 = start.getY(), y1 = y0, z0 = start.getZ(), z1 = z0;
            boolean touchesPortal = false;
            while (!q.isEmpty()) {
                BlockPos p = q.poll();
                comp.add(p);
                x0 = Math.min(x0, p.getX()); x1 = Math.max(x1, p.getX());
                y0 = Math.min(y0, p.getY()); y1 = Math.max(y1, p.getY());
                z0 = Math.min(z0, p.getZ()); z1 = Math.max(z1, p.getZ());
                for (Direction d : Direction.values()) {
                    BlockPos n = p.offset(d);
                    if (portals.contains(n)) touchesPortal = true;
                    if (all.contains(n) && seen.add(n)) q.add(n);
                }
            }
            int ex = x1 - x0 + 1, ey = y1 - y0 + 1, ez = z1 - z0 + 1;
            boolean frameShape = ey >= 3 && Math.min(ex, ez) == 1 && Math.max(ex, ez) >= 2;
            if (touchesPortal || frameShape) out.addAll(comp);
        }
        return out;
    }

    /** Merges 6-connected targets of one category into one box per component (attrs of the first member, plus count). */
    private static List<Target> merge(List<Target> targets) {
        Map<BlockPos, Target> byPos = new HashMap<>();
        for (Target t : targets) byPos.put(t.pos, t);
        Set<BlockPos> seen = new HashSet<>();
        List<Target> out = new ArrayList<>();
        for (Target t : targets) {
            if (!seen.add(t.pos)) continue;
            Target head = new Target(t.category, t.pos, t.blockId, t.box, t.attrs);
            head.members = 0;
            ArrayDeque<Target> q = new ArrayDeque<>();
            q.add(t);
            while (!q.isEmpty()) {
                Target x = q.poll();
                head.box = head.box.union(x.box);
                head.members++;
                for (Direction d : Direction.values()) {
                    BlockPos n = x.pos.offset(d);
                    Target y = byPos.get(n);
                    if (y != null && seen.add(n)) q.add(y);
                }
            }
            head.attrs.addProperty("count", head.members);
            out.add(head);
        }
        return out;
    }
}
