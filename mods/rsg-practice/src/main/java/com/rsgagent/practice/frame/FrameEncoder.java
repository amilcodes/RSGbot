package com.rsgagent.practice.frame;

import java.nio.ByteBuffer;
import java.util.Locale;

/**
 * Turns a captured BGRA, bottom-up frame into the wire payload: crop, integer downscale, channel
 * order, top-down rows, tightly packed ({@code height * width * channels} bytes). Runs on a frame
 * session thread, never on the render thread. Pure Java (unit-testable without the game).
 *
 * <p>Owner: frame.
 */
public final class FrameEncoder {
    public enum Format {
        /** Blue, green, red: the Python side's {@code Frame.pixels} layout (OpenCV order). */
        BGR(3),
        RGB(3),
        /** Alpha is forced to 255 (the window shows the colour channels only). */
        BGRA(4),
        /** {@code (77 R + 150 G + 29 B + 128) >> 8}. */
        GRAY(1);

        public final int channels;

        Format(int channels) {
            this.channels = channels;
        }

        public String wire() {
            return name().toLowerCase(Locale.ROOT);
        }

        public static Format parse(String s) {
            if (s == null) return BGR;
            for (Format f : values()) if (f.wire().equals(s)) return f;
            throw new IllegalArgumentException("format must be one of bgr, rgb, bgra, gray");
        }
    }

    /** Per-thread scratch (one encoder per session thread). */
    private byte[] row = new byte[0];
    private int[] acc = new int[0];
    private byte[] out = new byte[0];

    public byte[] output() {
        return out;
    }

    public static int outSize(int len, int scale) {
        return len / scale;
    }

    /**
     * Encodes the region {@code rx, ry, rw, rh} (pixels from the TOP-LEFT of the source) of a source
     * of {@code srcW x srcH} BGRA pixels stored bottom-up in {@code src} (position 0). The output is
     * {@code (rw / scale) x (rh / scale)} pixels; trailing rows / columns that do not fill a whole
     * block are dropped. {@code nearest}: the block's centre pixel instead of the block mean.
     *
     * @return the number of bytes written to {@link #output()}
     */
    public int encode(ByteBuffer src, int srcW, int srcH, int rx, int ry, int rw, int rh, int scale, Format fmt, boolean nearest) {
        if (scale < 1) throw new IllegalArgumentException("scale must be >= 1");
        if (rx < 0 || ry < 0 || rw <= 0 || rh <= 0 || rx + rw > srcW || ry + rh > srcH) {
            throw new IllegalArgumentException("region outside the captured frame");
        }
        int ow = rw / scale;
        int oh = rh / scale;
        if (ow <= 0 || oh <= 0) throw new IllegalArgumentException("region smaller than one scaled pixel");
        int ch = fmt.channels;
        long total = (long) ow * oh * ch;
        if (total > Integer.MAX_VALUE - 16) throw new IllegalArgumentException("frame too large");
        if (out.length < total) out = new byte[(int) total];
        int usedW = ow * scale; // source columns actually read
        if (row.length < usedW * 4) row = new byte[usedW * 4];
        int o = 0;
        if (scale == 1 || nearest) {
            int off = nearest ? scale / 2 : 0;
            for (int oy = 0; oy < oh; oy++) {
                int sy = ry + oy * scale + off; // top-down source row
                readRow(src, srcW, srcH, sy, rx, usedW);
                o = scale == 1 ? convertRow(row, usedW, fmt, o) : convertRowStride(row, ow, scale, off, fmt, o);
            }
            return o;
        }
        if (acc.length < ow * 3) acc = new int[ow * 3];
        int n = scale * scale;
        int half = n / 2;
        for (int oy = 0; oy < oh; oy++) {
            java.util.Arrays.fill(acc, 0, ow * 3, 0);
            for (int k = 0; k < scale; k++) {
                readRow(src, srcW, srcH, ry + oy * scale + k, rx, usedW);
                int p = 0;
                for (int ox = 0; ox < ow; ox++) {
                    int b = 0, g = 0, r = 0;
                    for (int j = 0; j < scale; j++) {
                        b += row[p] & 0xff;
                        g += row[p + 1] & 0xff;
                        r += row[p + 2] & 0xff;
                        p += 4;
                    }
                    int a = ox * 3;
                    acc[a] += b;
                    acc[a + 1] += g;
                    acc[a + 2] += r;
                }
            }
            for (int ox = 0; ox < ow; ox++) {
                int a = ox * 3;
                int b = (acc[a] + half) / n;
                int g = (acc[a + 1] + half) / n;
                int r = (acc[a + 2] + half) / n;
                o = put(fmt, o, b, g, r);
            }
        }
        return o;
    }

    /** Copies {@code count} BGRA pixels of top-down row {@code sy}, starting at column {@code x0}, into {@link #row}. */
    private void readRow(ByteBuffer src, int srcW, int srcH, int sy, int x0, int count) {
        int glRow = srcH - 1 - sy; // stored bottom-up
        int pos = (glRow * srcW + x0) * 4;
        ByteBuffer d = src; // caller's private duplicate
        d.position(pos);
        d.get(row, 0, count * 4);
    }

    private int convertRow(byte[] r, int count, Format fmt, int o) {
        byte[] dst = out;
        int p = 0;
        switch (fmt) {
            case BGRA:
                for (int i = 0; i < count; i++, p += 4) {
                    dst[o++] = r[p];
                    dst[o++] = r[p + 1];
                    dst[o++] = r[p + 2];
                    dst[o++] = (byte) 0xff;
                }
                return o;
            case BGR:
                for (int i = 0; i < count; i++, p += 4) {
                    dst[o++] = r[p];
                    dst[o++] = r[p + 1];
                    dst[o++] = r[p + 2];
                }
                return o;
            case RGB:
                for (int i = 0; i < count; i++, p += 4) {
                    dst[o++] = r[p + 2];
                    dst[o++] = r[p + 1];
                    dst[o++] = r[p];
                }
                return o;
            default:
                for (int i = 0; i < count; i++, p += 4) {
                    dst[o++] = (byte) gray(r[p] & 0xff, r[p + 1] & 0xff, r[p + 2] & 0xff);
                }
                return o;
        }
    }

    private int convertRowStride(byte[] r, int ow, int scale, int off, Format fmt, int o) {
        for (int ox = 0; ox < ow; ox++) {
            int p = (ox * scale + off) * 4;
            o = put(fmt, o, r[p] & 0xff, r[p + 1] & 0xff, r[p + 2] & 0xff);
        }
        return o;
    }

    private int put(Format fmt, int o, int b, int g, int r) {
        byte[] dst = out;
        switch (fmt) {
            case BGR:
                dst[o] = (byte) b;
                dst[o + 1] = (byte) g;
                dst[o + 2] = (byte) r;
                return o + 3;
            case RGB:
                dst[o] = (byte) r;
                dst[o + 1] = (byte) g;
                dst[o + 2] = (byte) b;
                return o + 3;
            case BGRA:
                dst[o] = (byte) b;
                dst[o + 1] = (byte) g;
                dst[o + 2] = (byte) r;
                dst[o + 3] = (byte) 0xff;
                return o + 4;
            default:
                dst[o] = (byte) gray(b, g, r);
                return o + 1;
        }
    }

    static int gray(int b, int g, int r) {
        return (77 * r + 150 * g + 29 * b + 128) >> 8;
    }
}
