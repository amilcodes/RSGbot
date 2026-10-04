package com.rsgagent.practice.label.client;

import net.minecraft.client.world.ClientWorld;
import net.minecraft.entity.Entity;
import net.minecraft.util.hit.BlockHitResult;
import net.minecraft.util.hit.HitResult;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.RayTraceContext;

/**
 * Visibility estimate for a label box: the fraction of sample points inside the box that a ray
 * from the camera reaches without hitting a block first. Client world,
 * {@code RayTraceContext.ShapeType.VISUAL} (glass and other see-through blocks have an empty
 * visual shape in 1.16) and {@code FluidHandling.NONE} (water does not occlude). Not a pixel mask.
 *
 * <p>Sample order (the first {@code n} are used, n <= 27): centre, the 8 corners, the 6 face
 * centres, the 12 edge midpoints, each pulled 10% towards the centre so points stay inside.
 * Render thread only. Owner: label.
 */
final class Occlusion {
    private static final int[][] SAMPLES = new int[27][];

    static {
        int i = 0;
        SAMPLES[i++] = new int[]{0, 0, 0};
        for (int sx = -1; sx <= 1; sx += 2) for (int sy = -1; sy <= 1; sy += 2) for (int sz = -1; sz <= 1; sz += 2) SAMPLES[i++] = new int[]{sx, sy, sz};
        int[][] faces = {{1, 0, 0}, {-1, 0, 0}, {0, 1, 0}, {0, -1, 0}, {0, 0, 1}, {0, 0, -1}};
        for (int[] f : faces) SAMPLES[i++] = f;
        for (int a = -1; a <= 1; a += 2) {
            for (int b = -1; b <= 1; b += 2) {
                SAMPLES[i++] = new int[]{0, a, b};
                SAMPLES[i++] = new int[]{a, 0, b};
                SAMPLES[i++] = new int[]{a, b, 0};
            }
        }
    }

    int raysThisFrame;
    boolean budgetHit;

    void beginFrame() {
        raysThisFrame = 0;
        budgetHit = false;
    }

    /**
     * @param target block position of a block label (a hit on it counts as reaching it), or null
     * @return visible fraction in [0, 1], or null when sampling is off or the frame's ray budget is spent
     */
    Double visibility(ClientWorld world, Entity viewer, Vec3d cam, Box box, BlockPos target, Box targetBlocks,
                      int samples, int maxRays) {
        if (samples <= 0 || viewer == null) return null;
        int n = Math.min(samples, SAMPLES.length);
        if (raysThisFrame + n > maxRays) {
            budgetHit = true;
            return null;
        }
        double cx = (box.minX + box.maxX) * 0.5, cy = (box.minY + box.maxY) * 0.5, cz = (box.minZ + box.maxZ) * 0.5;
        double hx = (box.maxX - box.minX) * 0.45, hy = (box.maxY - box.minY) * 0.45, hz = (box.maxZ - box.minZ) * 0.45;
        int visible = 0;
        for (int i = 0; i < n; i++) {
            int[] s = SAMPLES[i];
            Vec3d p = new Vec3d(cx + s[0] * hx, cy + s[1] * hy, cz + s[2] * hz);
            raysThisFrame++;
            BlockHitResult hit = world.rayTrace(new RayTraceContext(cam, p, RayTraceContext.ShapeType.VISUAL,
                    RayTraceContext.FluidHandling.NONE, viewer));
            if (hit == null || hit.getType() == HitResult.Type.MISS) {
                visible++;
                continue;
            }
            BlockPos hp = hit.getBlockPos();
            if (target != null && hp.equals(target)) {
                visible++;
                continue;
            }
            if (targetBlocks != null && targetBlocks.contains(hp.getX() + 0.5, hp.getY() + 0.5, hp.getZ() + 0.5)) {
                visible++; // a member of a merged component
                continue;
            }
            if (hit.getPos().squaredDistanceTo(cam) >= p.squaredDistanceTo(cam) - 1e-4) visible++;
        }
        return visible / (double) n;
    }
}
