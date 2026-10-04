package com.rsgagent.practice.scenario.procedures;

import com.google.gson.JsonArray;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.scenario.BastionType;
import com.rsgagent.practice.scenario.LocatedStructure;
import com.rsgagent.practice.scenario.ScenarioException;
import com.rsgagent.practice.scenario.ScenarioRun;
import com.rsgagent.practice.scenario.ScenarioUtil;
import com.rsgagent.practice.scenario.StructureLocator;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.mob.EndermanEntity;
import net.minecraft.entity.mob.PiglinEntity;
import net.minecraft.item.ItemStack;
import net.minecraft.item.Items;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockBox;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Direction;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.World;
import net.minecraft.world.biome.Biomes;

import java.util.ArrayList;
import java.util.List;

/**
 * Nether procedures: {@code bastion_approach}, {@code barter_booth}, {@code warped_forest},
 * {@code fortress_spawner}. Owner: scenario.
 */
public final class NetherProcedures {
    private NetherProcedures() {}

    static ServerWorld nether(ScenarioRun run) {
        ServerWorld w = run.server.getWorld(World.NETHER);
        if (w == null) throw ScenarioException.notFound("the Nether is not loaded");
        return w;
    }

    // --- bastion_approach -------------------------------------------------------------------

    public static void bastionApproach(ScenarioRun run) {
        ServerWorld n = nether(run);
        String typeName = run.paramStr("bastion_type", "any");
        BastionType type = null;
        if (!"any".equals(typeName)) {
            for (BastionType t : BastionType.values()) if (t.wire().equals(typeName)) type = t;
            if (type == null || type == BastionType.UNKNOWN) throw ScenarioException.bad("unknown bastion_type '" + typeName + "' (bridge, housing, stables, treasure, any)");
        }
        BlockPos home = Place.netherHome(run);
        int chunks = run.paramInt("search_radius_chunks", 64);
        List<LocatedStructure> list = StructureLocator.list(n, "bastion_remnant", type, home, chunks, run.variant + 1);
        if (list.size() <= run.variant) {
            throw ScenarioException.notFound("no " + (run.variant + 1) + (type == null ? "" : " " + type.wire()) + " bastion(s) within "
                    + chunks + " chunks of " + home.toShortString() + " (found " + list.size() + ")");
        }
        LocatedStructure b = list.get(run.variant);
        run.setup.add("structure", b.toJson());
        run.setup.addProperty("generated", false);
        run.anchor("bastion", n, b.center());
        Vec3d c = ScenarioUtil.center(b.bounds);
        int approach = run.paramInt("approach_distance", 40);
        double half = Math.max(b.bounds.getBlockCountX(), b.bounds.getBlockCountZ()) / 2.0;
        double towardHome = ScenarioUtil.yawTo(c, ScenarioUtil.center(home));
        int preferY = MathHelper.clamp(b.bounds.minY + 6, 34, 110);
        for (int k = 0; k < 12; k++) {
            double bearing = towardHome + (k % 2 == 0 ? 1 : -1) * ((k + 1) / 2) * 30.0;
            Vec3d d = ScenarioUtil.dirFromYaw(bearing);
            int x = MathHelper.floor(c.x + d.x * (half + approach));
            int z = MathHelper.floor(c.z + d.z * (half + approach));
            BlockPos spot = ScenarioUtil.nearbySpot(n, x, z, 4, preferY);
            if (spot != null) {
                Place.at(run, n, spot, c);
                run.setup.addProperty("approach_bearing", bearing);
                return;
            }
        }
        // No natural footing on any bearing: a small blackstone platform (recorded).
        Vec3d d = ScenarioUtil.dirFromYaw(towardHome);
        BlockPos p = new BlockPos(c.x + d.x * (half + approach), preferY, c.z + d.z * (half + approach));
        List<int[]> edits = new ArrayList<>();
        ScenarioUtil.fill(n, new BlockBox(p.getX() - 1, p.getY(), p.getZ() - 1, p.getX() + 1, p.getY() + 2, p.getZ() + 1), Blocks.AIR.getDefaultState(), edits);
        ScenarioUtil.fill(n, new BlockBox(p.getX() - 1, p.getY() - 1, p.getZ() - 1, p.getX() + 1, p.getY() - 1, p.getZ() + 1), Blocks.BLACKSTONE.getDefaultState(), edits);
        run.setup.addProperty("generated", true);
        run.setup.add("terrain_edit", Json.of(edits));
        run.note("no natural footing found around the bastion; built a 3x3 blackstone platform");
        Place.at(run, n, p, c);
    }

    // --- barter_booth -----------------------------------------------------------------------

    public static void barterBooth(ScenarioRun run) {
        ServerWorld n = nether(run);
        BlockPos origin = Place.variantOrigin(Place.netherHome(run), run.variant, 96);
        BlockPos spot = ScenarioUtil.nearbySpot(n, origin.getX(), origin.getZ(), 16, 64);
        if (spot == null) spot = new BlockPos(origin.getX(), 64, origin.getZ());
        int y = spot.getY();
        int cx = spot.getX();
        int cz = spot.getZ();
        // Enclosed 13x13 room (blackstone floor, walls and ceiling; 4 blocks of air inside) so lava,
        // ghasts and wandering mobs cannot interfere.
        List<int[]> edits = new ArrayList<>();
        BlockState wall = Blocks.BLACKSTONE.getDefaultState();
        ScenarioUtil.fill(n, new BlockBox(cx - 7, y - 1, cz - 7, cx + 7, y + 4, cz + 7), wall, edits);
        ScenarioUtil.fill(n, new BlockBox(cx - 6, y, cz - 6, cx + 6, y + 3, cz + 6), Blocks.AIR.getDefaultState(), edits);
        run.setup.addProperty("generated", true);
        run.setup.add("terrain_edit", Json.of(edits));
        BlockPos playerPos = new BlockPos(cx, y, cz - 3);
        BlockPos pen = new BlockPos(cx, y, cz + 3);
        if (run.paramBool("prebuilt_booth", false)) {
            BlockState cob = Blocks.COBBLESTONE.getDefaultState();
            for (Direction d : Direction.Type.HORIZONTAL) {
                n.setBlockState(playerPos.offset(d), cob, ScenarioUtil.FLAGS);
                n.setBlockState(playerPos.offset(d).up(), cob, ScenarioUtil.FLAGS);
            }
            n.setBlockState(playerPos.up(2), cob, ScenarioUtil.FLAGS);
            // 1-block window at foot level facing the piglins (+Z).
            n.setBlockState(playerPos.south(), Blocks.AIR.getDefaultState(), ScenarioUtil.FLAGS);
            run.setup.addProperty("booth", "1x1 cobblestone cell, window at foot level facing south (+Z)");
        }
        Place.at(run, n, ScenarioUtil.center(playerPos), 0f, 20f);
        run.anchor("booth", n, playerPos);
        run.anchor("piglin_pen", n, pen);
        int adults = Math.max(0, Math.min(16, run.paramInt("piglins", 3)));
        int babies = Math.max(0, Math.min(8, run.paramInt("babies", 0)));
        JsonArray refs = new JsonArray();
        for (int i = 0; i < adults + babies; i++) {
            double ang = i * (360.0 / Math.max(1, adults + babies));
            Vec3d d = ScenarioUtil.dirFromYaw(ang);
            Vec3d pos = new Vec3d(pen.getX() + 0.5 + d.x * 2, y, pen.getZ() + 0.5 + d.z * 2);
            PiglinEntity pg = ScenarioUtil.spawn(n, EntityType.PIGLIN, pos, ScenarioUtil.yawTo(pos, ScenarioUtil.center(playerPos)));
            pg.setBaby(i >= adults);
            pg.setImmuneToZombification(true);
            refs.add(Json.obj("ref", ScenarioUtil.ref(pg), "baby", i >= adults));
        }
        run.setup.add("piglins", refs);
        int ingots = run.paramInt("gold_ingots", 0);
        ServerPlayerEntity p = run.player();
        if (ingots > 0 && p != null) {
            while (ingots > 0) {
                int c = Math.min(64, ingots);
                p.inventory.insertStack(new ItemStack(Items.GOLD_INGOT, c));
                ingots -= c;
            }
            p.playerScreenHandler.sendContentUpdates();
        }
    }

    // --- warped_forest ----------------------------------------------------------------------

    public static void warpedForest(ScenarioRun run) {
        ServerWorld n = nether(run);
        BlockPos origin = Place.variantOrigin(Place.netherHome(run), run.variant, 400);
        BlockPos found = n.locateBiome(Biomes.WARPED_FOREST, origin, run.paramInt("search_radius", 6400), 8);
        if (found == null) throw ScenarioException.notFound("no warped forest within " + run.paramInt("search_radius", 6400) + " blocks of " + origin.toShortString());
        BlockPos spot = null;
        for (int r = 0; r <= 24 && spot == null; r += 8) {
            spot = ScenarioUtil.nearbySpot(n, found.getX() + r, found.getZ(), 6, 70);
        }
        if (spot == null) throw ScenarioException.notFound("warped forest at " + found.toShortString() + " has no standing spot");
        if (!n.getBiome(spot).equals(Biomes.WARPED_FOREST)) run.note("standing spot is at the edge of the warped forest (biome differs)");
        run.setup.addProperty("generated", false);
        run.anchor("warped_forest", n, found);
        if (run.paramBool("prebuilt_cell", false)) {
            List<int[]> edits = new ArrayList<>();
            ScenarioUtil.fill(n, new BlockBox(spot.getX() - 1, spot.getY() + 2, spot.getZ() - 1, spot.getX() + 1, spot.getY() + 2, spot.getZ() + 1),
                    Blocks.COBBLESTONE.getDefaultState(), edits);
            run.setup.addProperty("generated", true);
            run.setup.add("terrain_edit", Json.of(edits));
            run.setup.addProperty("cell", "3x3 cobblestone roof 2 blocks above the floor (endermen cannot enter)");
        }
        Place.at(run, n, ScenarioUtil.center(spot), (float) ScenarioUtil.variantBearing(run.variant), 0f);
        run.anchor("cell", n, spot);
        int count = Math.max(0, Math.min(24, run.paramInt("endermen", 6)));
        JsonArray refs = new JsonArray();
        for (int i = 0; i < count; i++) {
            double ang = i * (360.0 / Math.max(1, count)) + 15;
            Vec3d d = ScenarioUtil.dirFromYaw(ang);
            double r = 10 + (i % 3) * 3;
            BlockPos at = ScenarioUtil.nearbySpot(n, MathHelper.floor(spot.getX() + d.x * r), MathHelper.floor(spot.getZ() + d.z * r), 4, spot.getY());
            if (at == null || !n.getBlockState(at.up(2)).getCollisionShape(n, at.up(2)).isEmpty()) continue;
            Vec3d pos = ScenarioUtil.center(at);
            EndermanEntity e = ScenarioUtil.spawn(n, EntityType.ENDERMAN, pos, ScenarioUtil.yawTo(pos, ScenarioUtil.center(spot)));
            refs.add(ScenarioUtil.ref(e));
        }
        if (refs.size() < count) run.note("spawned " + refs.size() + " of " + count + " endermen (no 3-high space for the rest)");
        run.setup.add("endermen", refs);
    }

    // --- fortress_spawner -------------------------------------------------------------------

    public static void fortressSpawner(ScenarioRun run) {
        ServerWorld n = nether(run);
        BlockPos home = Place.netherHome(run);
        int chunks = run.paramInt("search_radius_chunks", 48);
        List<LocatedStructure> forts = StructureLocator.list(n, "fortress", null, home, chunks, 8);
        if (forts.isEmpty()) throw ScenarioException.notFound("no fortress within " + chunks + " chunks of " + home.toShortString());
        int seen = 0;
        BlockPos spawner = null;
        LocatedStructure fort = null;
        search:
        for (LocatedStructure f : forts) {
            for (BlockBox piece : f.spawnerPieces) {
                BlockPos s = findBlock(n, piece, Blocks.SPAWNER.getDefaultState().getBlock());
                if (s == null) continue;
                if (seen++ == run.variant) {
                    spawner = s;
                    fort = f;
                    break search;
                }
            }
        }
        if (spawner == null) {
            throw ScenarioException.notFound("only " + seen + " blaze spawner(s) in the " + forts.size() + " nearest fortresses; variant "
                    + run.variant + " needs " + (run.variant + 1));
        }
        run.setup.add("structure", fort.toJson());
        run.setup.addProperty("generated", false);
        run.anchor("spawner", n, spawner);
        run.anchor("fortress", n, fort.center());
        int approach = run.paramInt("approach_distance", 24);
        Vec3d sc = ScenarioUtil.center(spawner).add(0, 0.5, 0);
        BlockPos best = null;
        double bestScore = Double.MAX_VALUE;
        for (int bearing = 0; bearing < 360; bearing += 15) {
            Vec3d d = ScenarioUtil.dirFromYaw(bearing);
            for (int r = Math.max(6, approach - 8); r <= approach + 8; r += 2) {
                int x = MathHelper.floor(sc.x + d.x * r);
                int z = MathHelper.floor(sc.z + d.z * r);
                for (int y = spawner.getY() - 6; y <= spawner.getY() + 4; y++) {
                    BlockPos q = new BlockPos(x, y, z);
                    if (!n.getBlockState(q.down()).isOf(Blocks.NETHER_BRICKS) || !ScenarioUtil.standable(n, q)) continue;
                    double score = Math.abs(ScenarioUtil.horizDist(ScenarioUtil.center(q), sc) - approach) + Math.abs(y - spawner.getY()) * 0.5;
                    if (score < bestScore) {
                        bestScore = score;
                        best = q;
                    }
                }
            }
        }
        if (best == null) throw ScenarioException.notFound("no standing spot on fortress bricks within " + (approach + 8) + " blocks of the spawner at " + spawner.toShortString());
        if (run.paramBool("prebuilt_bunker", false)) {
            BlockState cob = Blocks.COBBLESTONE.getDefaultState();
            Direction toward = Direction.fromRotation(ScenarioUtil.yawTo(ScenarioUtil.center(best), sc));
            for (Direction d : Direction.Type.HORIZONTAL) {
                n.setBlockState(best.offset(d), cob, ScenarioUtil.FLAGS);
                if (d != toward) n.setBlockState(best.offset(d).up(), cob, ScenarioUtil.FLAGS);
            }
            n.setBlockState(best.up(2), cob, ScenarioUtil.FLAGS);
            run.setup.addProperty("generated", true);
            run.setup.addProperty("bunker", "1x1 cobblestone cell with a head-height window facing the spawner");
        }
        Place.at(run, n, best, sc);
        run.setup.addProperty("spawner_distance", Math.round(ScenarioUtil.center(best).distanceTo(sc) * 10) / 10.0);
    }

    static BlockPos findBlock(ServerWorld w, BlockBox box, net.minecraft.block.Block block) {
        for (BlockPos p : BlockPos.iterate(box.minX, box.minY, box.minZ, box.maxX, box.maxY, box.maxZ)) {
            if (w.getBlockState(p).isOf(block)) return p.toImmutable();
        }
        return null;
    }
}
