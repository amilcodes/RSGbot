package com.rsgagent.practice.label.client;

import net.minecraft.client.render.Camera;
import net.minecraft.client.util.math.MatrixStack;
import net.minecraft.util.math.Matrix4f;
import net.minecraft.util.math.Vec3d;

import java.nio.FloatBuffer;

/**
 * Camera state of the frame being rendered, captured by mixin.label.WorldRendererMixin at the
 * head of {@code WorldRenderer#render(...)}:
 * <ul>
 *   <li>{@link #view}: the view-rotation matrix (top of the MatrixStack GameRenderer#renderWorld
 *       passes in: pitch about +X, then yaw + 180 about +Y; no translation);</li>
 *   <li>{@link #projection}: the projection argument exactly as rendered (FOV including sprint,
 *       speed and FOV-effect changes, view bobbing, hurt tilt and nausea are all baked in);</li>
 *   <li>{@link #cameraPos}: {@code Camera#getPos()} (eye position, third-person aware);</li>
 *   <li>{@link #tickDelta}: the partial tick used for entity interpolation.</li>
 * </ul>
 * Render thread only. Owner: label.
 */
public final class CameraSnapshot {
    /** Row-major 4x4 view rotation. */
    public final double[] view = new double[16];
    /** Row-major 4x4 projection. */
    public final double[] projection = new double[16];
    /** Row-major {@code projection * view}. */
    public double[] pv = new double[16];
    public Vec3d cameraPos = Vec3d.ZERO;
    /** Camera yaw/pitch in Minecraft degrees (yaw unwrapped; F3 wrapping is applied on output). */
    public float yaw;
    public float pitch;
    public boolean thirdPerson;
    public float tickDelta;
    /** World-render FOV in degrees as computed by GameRenderer#getFov(camera, td, true), or NaN. */
    public double fov = Double.NaN;
    /** Frame number (Labeller.frame() + 1 at capture) this snapshot belongs to; -1 = never captured. */
    public long frame = -1;

    private final FloatBuffer scratch = FloatBuffer.allocate(16);

    void capture(long forFrame, MatrixStack matrices, float tickDelta, Camera camera, Matrix4f projectionMatrix, double fovDeg) {
        read(matrices.peek().getModel(), view);
        read(projectionMatrix, projection);
        pv = Projector.mul(projection, view);
        cameraPos = camera.getPos();
        yaw = camera.getYaw();
        pitch = camera.getPitch();
        thirdPerson = camera.isThirdPerson();
        this.tickDelta = tickDelta;
        this.fov = fovDeg;
        this.frame = forFrame;
    }

    /**
     * Copies a Matrix4f into a row-major double array. {@code Matrix4f#writeToBuffer} writes
     * column-major ({@code buf[col * 4 + row] = a<row><col>}, checked against the 1.16.1 bytecode).
     */
    private void read(Matrix4f m, double[] dst) {
        scratch.clear();
        m.writeToBuffer(scratch);
        for (int row = 0; row < 4; row++) {
            for (int col = 0; col < 4; col++) dst[row * 4 + col] = scratch.get(col * 4 + row);
        }
    }
}
