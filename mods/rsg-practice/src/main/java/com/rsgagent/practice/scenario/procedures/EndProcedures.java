package com.rsgagent.practice.scenario.procedures;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.scenario.ScenarioException;
import com.rsgagent.practice.scenario.ScenarioPredicate;
import com.rsgagent.practice.scenario.ScenarioRun;
import com.rsgagent.practice.scenario.ScenarioUtil;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.boss.dragon.EnderDragonEntity;
import net.minecraft.entity.boss.dragon.EnderDragonFight;
import net.minecraft.entity.boss.dragon.phase.PhaseType;
import net.minecraft.entity.decoration.EndCrystalEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockBox;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.World;
import net.minecraft.world.gen.feature.EndSpikeFeature;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * End procedures: {@code end_arrival} (platform variants) and {@code end_fight} (crystals intact,
 * dragon perch). Owner: scenario.
 *
 * <p>Platform geometry is vanilla 1.16.1 ({@code ServerWorld#createEndSpawnPlatform}): obsidian
 * 5x5 at y 48 around (100, 0), a 5x5x3 air pocket above it, the player at (100.5, 49, 0.5) facing
 * west (yaw 90). Variants other than {@code natural} edit the terrain around the platform after
 * arrival and are recorded as {@code generated}.
 */
public final class EndProcedures {
    private EndProcedures() {}

    public static final String[] PLATFORMS = {"open", "gap", "overhang", "buried_shallow", "buried_deep"};

    static ServerWorld end(ScenarioRun run) {
        ServerWorld w = run.server.getWorld(World.END);
        if (w == null) throw ScenarioException.notFound("the End is not loaded in this world");
        return w;
    }

    // --- end_arrival --------------------------------------------------------------------------

    public static void endArrival(ScenarioRun run) {
        ServerWorld end = end(run);
        String platform = run.paramStr("platform", "auto").toLowerCase(Locale.ROOT);
        if ("auto".equals(platform)) platform = PLATFORMS[Math.floorMod(run.variant, PLATFORMS.length)];
        final String variant = platform;
        if (!"natural".equals(variant) && !java.util.Arrays.asList(PLATFORMS).contains(variant)) {
            throw ScenarioException.bad("platform must be auto, natural, open, gap, overhang, buried_shallow or buried_deep");
        }
        ServerWorld.createEndSpawnPlatform(end);
        Place.at(run, end, new Vec3d(100.5, 49.0, 0.5), 90f, 0f);
        run.anchor("platform", end, new BlockPos(100, 48, 0));
        run.setup.addProperty("platform", variant);
        run.setup.addProperty("generated", !"natural".equals(variant));
        run.then("shape terrain around the platform (" + variant + ")", 1, () -> shapePlatform(run, end, variant));
    }

    private static void shapePlatform(ScenarioRun run, ServerWorld end, String variant) {
        List<int[]> edits = new ArrayList<>();
        BlockState air = Blocks.AIR.getDefaultState();
        BlockState stone = Blocks.END_STONE.getDefaultState();
        switch (variant) {
            case "natural":
                break;
            case "open":
                ScenarioUtil.fill(end, new BlockBox(93, 49, -7, 107, 60, 7), air, edits);
                break;
            case "gap": {
                // A void gap of 20-30 blocks between the platform and the island (playbook "The End",
                // T_Wagz arrival split): everything from the island's edge to past the platform is
                // removed down to y 0, the platform is restored, and the gap width is recorded.
                int gap = Math.max(20, Math.min(30, run.paramInt("gap_width", 22)));
                int edgeX = 98 - gap;
                ScenarioUtil.fill(end, new BlockBox(edgeX, 0, -12, 112, 47, 12), air, edits);
                ScenarioUtil.fill(end, new BlockBox(edgeX, 48, -12, 112, 70, 12), air, edits);
                run.setup.addProperty("gap_width", gap);
                run.setup.addProperty("island_edge_x", edgeX - 1);
                ScenarioUtil.fill(end, new BlockBox(98, 48, -2, 102, 48, 2), Blocks.OBSIDIAN.getDefaultState(), null);
                break;
            }
            case "overhang":
                ScenarioUtil.fill(end, new BlockBox(93, 49, -7, 107, 58, 7), air, edits);
                ScenarioUtil.fill(end, new BlockBox(93, 53, -7, 107, 54, 7), stone, edits);
                break;
            case "buried_shallow":
            case "buried_deep": {
                int top = "buried_shallow".equals(variant) ? 54 : 66;
                for (BlockPos q : BlockPos.iterate(95, 48, -5, 105, top, 5)) {
                    boolean platform = q.getY() == 48 && q.getX() >= 98 && q.getX() <= 102 && q.getZ() >= -2 && q.getZ() <= 2;
                    boolean pocket = q.getY() >= 49 && q.getY() <= 51 && q.getX() >= 98 && q.getX() <= 102 && q.getZ() >= -2 && q.getZ() <= 2;
                    if (!platform && !pocket) end.setBlockState(q, stone, ScenarioUtil.FLAGS_QUIET);
                }
                edits.add(new int[] {95, 48, -5, 105, top, 5});
                run.setup.addProperty("cover_blocks", top - 51);
                break;
            }
            default:
                throw ScenarioException.bad("unknown platform " + variant);
        }
        run.setup.add("terrain_edit", Json.of(edits));
    }

    // --- end_fight ----------------------------------------------------------------------------

    public static void endFight(ScenarioRun run) {
        ServerWorld end = end(run);
        int x = 20, z = 20;
        Integer fixedY = null;
        JsonElement sp = run.params.get("start_pos");
        if (sp != null && sp.isJsonArray() && sp.getAsJsonArray().size() == 3) {
            JsonArray a = sp.getAsJsonArray();
            x = a.get(0).getAsInt();
            z = a.get(2).getAsInt();
            JsonElement y = a.get(1);
            if (y.isJsonPrimitive() && y.getAsJsonPrimitive().isNumber()) fixedY = y.getAsInt();
        }
        BlockPos feet;
        if (fixedY != null) {
            feet = new BlockPos(x, fixedY, z);
        } else {
            feet = islandGround(end, x, z);
            if (feet == null) throw ScenarioException.notFound("no End island ground (y 50..70) within 8 blocks of " + x + ", " + z);
            if (feet.getX() != x || feet.getZ() != z) run.note("start_pos moved to " + feet.toShortString() + " (pillar or void at the requested column)");
        }
        Place.at(run, end, feet, new Vec3d(0.5, 70, 0.5));
        run.anchor("fountain", end, new BlockPos(0, 64, 0));
        EnderDragonFight fight = end.getEnderDragonFight();
        run.setup.addProperty("previously_killed_at_start", fight != null && fight.hasPreviouslyKilled());
        run.setup.addProperty("generated", false);
        final int[] waited = {0};
        run.waitFor("dragon present", 400, r -> {
            if (!end.getAliveEnderDragons().isEmpty()) {
                r.setup.addProperty("dragon_spawned_by_scenario", false);
                return true;
            }
            EnderDragonFight f = end.getEnderDragonFight();
            if (++waited[0] >= 380 || (f != null && f.hasPreviouslyKilled())) {
                EnderDragonEntity d = EntityType.ENDER_DRAGON.create(end);
                if (d == null) throw new ScenarioException("internal", "could not create the ender dragon");
                d.refreshPositionAndAngles(0.5, 128, 0.5, 0f, 0f);
                d.getPhaseManager().setPhase(PhaseType.HOLDING_PATTERN);
                end.spawnEntity(d);
                r.setup.addProperty("dragon_spawned_by_scenario", true);
                r.setup.addProperty("generated", true);
                r.note("no natural dragon (fight already won or not started); a dragon was summoned");
                return true;
            }
            return false;
        });
        run.then("arrange crystals and dragon", 1, () -> arrange(run, end));
    }

    /** Island ground (not a pillar top, not void) at or near (x, z): surface y in [50, 70]. */
    static BlockPos islandGround(ServerWorld end, int x, int z) {
        for (int r = 0; r <= 8; r++) {
            for (int dx = -r; dx <= r; dx++) {
                for (int dz = -r; dz <= r; dz++) {
                    if (Math.max(Math.abs(dx), Math.abs(dz)) != r) continue;
                    BlockPos p = ScenarioUtil.surface(end, x + dx, z + dz);
                    if (p.getY() >= 50 && p.getY() <= 70 && ScenarioUtil.standable(end, p)) return p;
                }
            }
        }
        return null;
    }

    private static void arrange(ScenarioRun run, ServerWorld end) {
        String crystals = run.paramStr("crystals", "all");
        Box ring = new Box(-150, 0, -150, 150, 256, 150);
        int removed = 0, respawned = 0;
        if ("none".equals(crystals)) {
            for (EndCrystalEntity c : end.getEntities(EndCrystalEntity.class, ring, e -> e.isAlive())) {
                c.remove();
                removed++;
            }
            if (removed > 0) run.setup.addProperty("generated", true);
        } else if ("all".equals(crystals)) {
            for (EndSpikeFeature.Spike spike : EndSpikeFeature.getSpikes(end)) {
                Vec3d top = new Vec3d(spike.getCenterX() + 0.5, spike.getHeight() + 1, spike.getCenterZ() + 0.5);
                Box near = new Box(top.x - 2, top.y - 2, top.z - 2, top.x + 2, top.y + 3, top.z + 2);
                if (!end.getEntities(EndCrystalEntity.class, near, e -> e.isAlive()).isEmpty()) continue;
                BlockPos base = new BlockPos(spike.getCenterX(), spike.getHeight(), spike.getCenterZ());
                end.setBlockState(base, Blocks.BEDROCK.getDefaultState(), ScenarioUtil.FLAGS);
                EndCrystalEntity c = new EndCrystalEntity(end, top.x, top.y, top.z);
                c.setShowBottom(true);
                end.spawnEntity(c);
                respawned++;
            }
            if (respawned > 0) {
                run.setup.addProperty("generated", true);
                run.note(respawned + " missing crystal(s) restored on their pillars (cages are not rebuilt)");
            }
        } else {
            throw ScenarioException.bad("crystals must be all or none");
        }
        run.setup.addProperty("crystals_removed", removed);
        run.setup.addProperty("crystals_respawned", respawned);
        run.setup.addProperty("crystals_alive", ScenarioPredicate.crystalsAlive(end));
        List<EnderDragonEntity> dragons = end.getAliveEnderDragons();
        if (dragons.isEmpty()) return;
        EnderDragonEntity d = dragons.get(0);
        if (run.params.has("dragon_health") && !run.params.get("dragon_health").isJsonNull()) {
            d.setHealth(MathHelper.clamp((float) run.paramDouble("dragon_health", 200), 1f, d.getMaxHealth()));
        }
        String phase = run.paramStr("dragon_phase", "holding_pattern");
        PhaseType<?> type = phase(phase);
        if (type == null) throw ScenarioException.bad("unknown dragon_phase '" + phase + "'");
        d.getPhaseManager().setPhase(type);
        run.setup.add("dragon", Json.obj("ref", ScenarioUtil.ref(d), "phase", phase, "health", (double) d.getHealth()));
    }

    static PhaseType<?> phase(String name) {
        switch (name) {
            case "holding_pattern": return PhaseType.HOLDING_PATTERN;
            case "strafe_player": return PhaseType.STRAFE_PLAYER;
            case "landing_approach": return PhaseType.LANDING_APPROACH;
            case "landing": return PhaseType.LANDING;
            case "takeoff": return PhaseType.TAKEOFF;
            case "sitting_flaming": return PhaseType.SITTING_FLAMING;
            case "sitting_scanning": return PhaseType.SITTING_SCANNING;
            case "sitting_attacking": return PhaseType.SITTING_ATTACKING;
            case "charging_player": return PhaseType.CHARGING_PLAYER;
            case "hover": return PhaseType.HOVER;
            default: return null;
        }
    }
}
