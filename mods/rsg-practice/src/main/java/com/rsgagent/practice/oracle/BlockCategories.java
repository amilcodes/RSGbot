package com.rsgagent.practice.oracle;

import net.minecraft.block.Block;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.tag.BlockTags;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Direction;

import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.Set;

/**
 * Block categories accepted by {@code state.blocks} ({@code "categories": [...]}). The names
 * match the label classes in PROTOCOL.md section 8 where they overlap, plus a few that are only
 * useful as ground truth ({@code water}, {@code obsidian}). Server thread only.
 *
 * <p>Owner: oracle.
 */
public final class BlockCategories {
    public static final Set<String> ALL = Collections.unmodifiableSet(new LinkedHashSet<>(Arrays.asList(
            "lava", "water", "fire", "nether_portal", "end_portal", "chest", "spawner", "obsidian",
            "obsidian_frame", "end_portal_frame", "bed")));

    private BlockCategories() {}

    /**
     * Cheap per-state test (no neighbour lookups). {@code obsidian_frame} only pre-selects obsidian
     * here; {@link #confirm} then checks the neighbourhood for the few candidates.
     */
    public static boolean matchesState(String category, BlockState s) {
        Block b = s.getBlock();
        switch (category) {
            case "lava":
                return b == Blocks.LAVA;
            case "water":
                return b == Blocks.WATER;
            case "fire":
                return b == Blocks.FIRE || b == Blocks.SOUL_FIRE;
            case "nether_portal":
                return b == Blocks.NETHER_PORTAL;
            case "end_portal":
                return b == Blocks.END_PORTAL;
            case "chest":
                return b == Blocks.CHEST || b == Blocks.TRAPPED_CHEST || b == Blocks.BARREL || b == Blocks.ENDER_CHEST;
            case "spawner":
                return b == Blocks.SPAWNER;
            case "obsidian":
                return b == Blocks.OBSIDIAN || b == Blocks.CRYING_OBSIDIAN;
            case "obsidian_frame":
                return b == Blocks.OBSIDIAN || b == Blocks.CRYING_OBSIDIAN;
            case "end_portal_frame":
                return b == Blocks.END_PORTAL_FRAME;
            case "bed":
                return s.isIn(BlockTags.BEDS);
            default:
                return false;
        }
    }

    /** Second stage for categories that need neighbours. */
    public static boolean confirm(String category, ServerWorld w, BlockPos pos) {
        if (!"obsidian_frame".equals(category)) return true;
        for (Direction d : Direction.values()) {
            BlockPos n = pos.offset(d);
            if (!w.getChunkManager().isChunkLoaded(n.getX() >> 4, n.getZ() >> 4)) continue;
            if (w.getBlockState(n).getBlock() == Blocks.NETHER_PORTAL) return true;
        }
        return false;
    }
}
