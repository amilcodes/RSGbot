package com.rsgagent.practice.scenario.procedures;

import com.rsgagent.practice.scenario.ScenarioException;
import com.rsgagent.practice.scenario.ScenarioRun;
import com.rsgagent.practice.scenario.ScenarioUtil;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Vec3d;

/**
 * Player placement helpers for procedures. Every placement records the {@code player_start}
 * anchor. Server thread only. Owner: scenario.
 */
public final class Place {
    private Place() {}

    /** Teleports the scenario player to {@code feet} facing {@code look} (eye-level aim) and records player_start. */
    public static void at(ScenarioRun run, ServerWorld w, BlockPos feet, Vec3d look) {
        Vec3d pos = ScenarioUtil.center(feet);
        float yaw = look == null ? 0f : ScenarioUtil.yawTo(pos, look);
        float pitch = look == null ? 0f : MathHelper.clamp(ScenarioUtil.pitchTo(pos.add(0, 1.62, 0), look), -60f, 60f);
        at(run, w, pos, yaw, pitch);
    }

    public static void at(ScenarioRun run, ServerWorld w, Vec3d pos, float yaw, float pitch) {
        ServerPlayerEntity p = run.player();
        if (p == null) throw new ScenarioException("conflict", "scenario player went offline");
        ScenarioUtil.teleport(p, w, pos, yaw, pitch);
        run.anchor("player_start", w, pos, yaw, pitch);
    }

    /**
     * Finds dry land {@code [dmin, dmax]} blocks (horizontally) from {@code target}, starting at
     * {@code bearing} and rotating in 30-degree steps; places the player there facing the target.
     * Falls back to the water surface when no land is found (recorded in the notes).
     */
    public static BlockPos near(ScenarioRun run, ServerWorld w, Vec3d target, int dmin, int dmax, double bearing) {
        dmax = Math.max(dmin, dmax);
        int step = Math.max(1, (dmax - dmin) / 4);
        for (int k = 0; k < 12; k++) {
            double b = bearing + (k % 2 == 0 ? 1 : -1) * ((k + 1) / 2) * 30.0;
            Vec3d dir = ScenarioUtil.dirFromYaw(b);
            for (int d = dmin; d <= dmax; d += step) {
                int x = MathHelper.floor(target.x + dir.x * d);
                int z = MathHelper.floor(target.z + dir.z * d);
                BlockPos spot = ScenarioUtil.dryLand(w, x, z);
                if (spot != null) {
                    at(run, w, spot, target.add(0, 1, 0));
                    run.setup.addProperty("placement_bearing", b);
                    run.setup.addProperty("placement_distance", d);
                    return spot;
                }
            }
        }
        Vec3d dir = ScenarioUtil.dirFromYaw(bearing);
        int x = MathHelper.floor(target.x + dir.x * dmin);
        int z = MathHelper.floor(target.z + dir.z * dmin);
        BlockPos s = ScenarioUtil.surface(w, x, z);
        run.note("no dry land within " + dmin + ".." + dmax + " blocks of the target; placed on the surface (possibly water)");
        at(run, w, s, target);
        return s;
    }

    /** Origin for a variant: {@code base} moved {@code spacing * variant} blocks along the variant bearing. */
    public static BlockPos variantOrigin(BlockPos base, int variant, int spacing) {
        if (variant == 0) return base;
        Vec3d dir = ScenarioUtil.dirFromYaw(ScenarioUtil.variantBearing(variant));
        return new BlockPos(base.getX() + dir.x * spacing * variant, base.getY(), base.getZ() + dir.z * spacing * variant);
    }

    /** Nether position matching the overworld spawn (x / 8, z / 8). */
    public static BlockPos netherHome(ScenarioRun run) {
        BlockPos s = run.server.getOverworld().getSpawnPos();
        return new BlockPos(s.getX() >> 3, 64, s.getZ() >> 3);
    }
}
