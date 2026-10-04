package com.rsgagent.practice.label.client;

/**
 * World-space AABB to screen-space pixel box, with the exact matrices of the rendered frame.
 * Owner: label.
 *
 * <p>Algorithm (DESIGN.md "Detector auto-labelling"): each of the 8 corners is taken relative to
 * the camera ({@code c - cameraPos}, which is how 1.16.1 renders everything: the view matrix is
 * rotation only) and transformed to clip space with {@code PV = projection * view}. Corners in
 * front of the near plane ({@code w >= NEAR_W}) are projected directly; for every box edge that
 * crosses the near plane the crossing point is projected instead of the corner behind it. The
 * projected polygon of the near-clipped box is the convex hull of those points, so its
 * min/max is the exact screen box (never mirrored, never silently dropped).
 *
 * <p>NDC to pixels: {@code x = (ndc.x + 1) / 2 * fbW}, {@code y = (1 - ndc.y) / 2 * fbH}
 * (framebuffer pixels, origin top-left, y down; not GUI-scaled).
 *
 * <p>Pure math with no Minecraft types, so it can be unit-tested outside the game.
 */
public final class Projector {
    /**
     * Clip-space w of the near plane. 1.16.1's {@code GameRenderer#getBasicProjectionMatrix} uses
     * a near distance of 0.05 blocks and w equals the view-space depth for a perspective matrix.
     */
    public static final double NEAR_W = 0.05;

    /** Indices into {@link #project}'s output array. */
    public static final int X0 = 0, Y0 = 1, X1 = 2, Y1 = 3, NEAR_CLIPPED = 4;

    // Box edges as pairs of corner indices; corner index bits: 1 = maxX, 2 = maxY, 4 = maxZ.
    private static final int[][] EDGES = {
            {0, 1}, {2, 3}, {4, 5}, {6, 7}, // along x
            {0, 2}, {1, 3}, {4, 6}, {5, 7}, // along y
            {0, 4}, {1, 5}, {2, 6}, {3, 7}  // along z
    };

    private Projector() {}

    /**
     * Projects a world AABB.
     *
     * @param pv     row-major 4x4 {@code projection * view} (see {@link CameraSnapshot#pv})
     * @param cx     camera x (world); likewise cy, cz
     * @param out    receives {x0, y0, x1, y1, nearClipped(0/1)}; at least 5 long
     * @return false when the box is entirely behind the near plane (out is then undefined)
     */
    public static boolean project(double[] pv, double cx, double cy, double cz,
                                  double minX, double minY, double minZ, double maxX, double maxY, double maxZ,
                                  int fbW, int fbH, double[] out) {
        double[] clipX = new double[8], clipY = new double[8], clipW = new double[8];
        for (int i = 0; i < 8; i++) {
            double x = ((i & 1) != 0 ? maxX : minX) - cx;
            double y = ((i & 2) != 0 ? maxY : minY) - cy;
            double z = ((i & 4) != 0 ? maxZ : minZ) - cz;
            clipX[i] = pv[0] * x + pv[1] * y + pv[2] * z + pv[3];
            clipY[i] = pv[4] * x + pv[5] * y + pv[6] * z + pv[7];
            clipW[i] = pv[12] * x + pv[13] * y + pv[14] * z + pv[15];
        }
        double nx0 = Double.POSITIVE_INFINITY, ny0 = Double.POSITIVE_INFINITY;
        double nx1 = Double.NEGATIVE_INFINITY, ny1 = Double.NEGATIVE_INFINITY;
        boolean any = false, clipped = false;
        for (int i = 0; i < 8; i++) {
            if (clipW[i] >= NEAR_W) {
                double nx = clipX[i] / clipW[i], ny = clipY[i] / clipW[i];
                if (nx < nx0) nx0 = nx;
                if (nx > nx1) nx1 = nx;
                if (ny < ny0) ny0 = ny;
                if (ny > ny1) ny1 = ny;
                any = true;
            } else {
                clipped = true;
            }
        }
        if (clipped) {
            for (int[] e : EDGES) {
                int a = e[0], b = e[1];
                boolean ina = clipW[a] >= NEAR_W, inb = clipW[b] >= NEAR_W;
                if (ina == inb) continue;
                double t = (NEAR_W - clipW[a]) / (clipW[b] - clipW[a]);
                double x = clipX[a] + t * (clipX[b] - clipX[a]);
                double y = clipY[a] + t * (clipY[b] - clipY[a]);
                double nx = x / NEAR_W, ny = y / NEAR_W;
                if (nx < nx0) nx0 = nx;
                if (nx > nx1) nx1 = nx;
                if (ny < ny0) ny0 = ny;
                if (ny > ny1) ny1 = ny;
                any = true;
            }
        }
        if (!any) return false;
        out[X0] = (nx0 + 1.0) * 0.5 * fbW;
        out[X1] = (nx1 + 1.0) * 0.5 * fbW;
        out[Y0] = (1.0 - ny1) * 0.5 * fbH; // top edge comes from the largest NDC y
        out[Y1] = (1.0 - ny0) * 0.5 * fbH;
        out[NEAR_CLIPPED] = clipped ? 1 : 0;
        return true;
    }

    /**
     * Intersects a pixel box with the framebuffer.
     *
     * @return {x0, y0, x1, y1} or null when the intersection has no area
     */
    public static double[] clipToScreen(double[] box, int fbW, int fbH) {
        double x0 = Math.max(0, box[X0]), y0 = Math.max(0, box[Y0]);
        double x1 = Math.min(fbW, box[X1]), y1 = Math.min(fbH, box[Y1]);
        if (!(x1 > x0) || !(y1 > y0)) return null;
        return new double[]{x0, y0, x1, y1};
    }

    /** Row-major product {@code a * b} of two 4x4 matrices. */
    public static double[] mul(double[] a, double[] b) {
        double[] r = new double[16];
        for (int i = 0; i < 4; i++) {
            for (int j = 0; j < 4; j++) {
                double s = 0;
                for (int k = 0; k < 4; k++) s += a[i * 4 + k] * b[k * 4 + j];
                r[i * 4 + j] = s;
            }
        }
        return r;
    }
}
