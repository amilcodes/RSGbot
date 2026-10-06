package com.rsgagent.practice.input;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.api.OpException;

/**
 * One validated remote input event (PROTOCOL.md section 14). Parsed on the oracle IO thread,
 * applied on the render thread by {@code input.client.RemoteInputController}. Immutable.
 *
 * <pre>
 * {"t":"key","code":87,"action":"down"|"up"}      GLFW key code (32..348)
 * {"t":"button","button":0|1|2,"action":"down"|"up"}
 * {"t":"look","dx":int,"dy":int}                  mouse counts (cursorDelta units)
 * {"t":"cursor","x":double,"y":double}            window content points, origin top-left
 * {"t":"scroll","dy":double}
 * {"t":"char","cp":int}                           a Unicode code point for text fields
 * </pre>
 * Owner: input.
 */
public final class RemoteEvent {
    public enum Kind { KEY, BUTTON, LOOK, CURSOR, SCROLL, CHAR }

    /** Largest |dx|, |dy| of one look event (a full turn at sensitivity 0.5 is 2400 counts). */
    public static final int MAX_LOOK_COUNTS = 100_000;

    public final Kind kind;
    public final int code;
    public final boolean down;
    public final int dx;
    public final int dy;
    public final double x;
    public final double y;
    /**
     * The release epoch the event was queued in ({@link RemoteInputState#releaseEpoch()}; -1 before
     * it is queued). The render thread drops an event from an older epoch: a hard release happened
     * after it was queued, so it must not be applied after that release.
     */
    public final long epoch;

    private RemoteEvent(Kind kind, int code, boolean down, int dx, int dy, double x, double y) {
        this(kind, code, down, dx, dy, x, y, -1L);
    }

    private RemoteEvent(Kind kind, int code, boolean down, int dx, int dy, double x, double y, long epoch) {
        this.kind = kind;
        this.code = code;
        this.down = down;
        this.dx = dx;
        this.dy = dy;
        this.x = x;
        this.y = y;
        this.epoch = epoch;
    }

    /** This event stamped with the release epoch it is queued in. */
    RemoteEvent inEpoch(long e) {
        return new RemoteEvent(kind, code, down, dx, dy, x, y, e);
    }

    public static RemoteEvent key(int code, boolean down) {
        return new RemoteEvent(Kind.KEY, code, down, 0, 0, 0, 0);
    }

    public static RemoteEvent button(int b, boolean down) {
        return new RemoteEvent(Kind.BUTTON, b, down, 0, 0, 0, 0);
    }

    public static RemoteEvent parse(JsonElement e, int index) throws OpException {
        if (e == null || !e.isJsonObject()) throw OpException.badRequest("events[" + index + "] must be an object");
        JsonObject o = e.getAsJsonObject();
        String t = str(o, "t", index);
        try {
            switch (t) {
                case "key": {
                    int code = o.get("code").getAsInt();
                    if (!VirtualKeys.validKey(code)) throw OpException.badRequest("events[" + index + "].code " + code + " is not a GLFW key code (32..348)");
                    return key(code, action(o, index));
                }
                case "button": {
                    int b = o.get("button").getAsInt();
                    if (!VirtualKeys.validButton(b)) throw OpException.badRequest("events[" + index + "].button must be 0..7");
                    return button(b, action(o, index));
                }
                case "look": {
                    int dx = o.has("dx") ? o.get("dx").getAsInt() : 0;
                    int dy = o.has("dy") ? o.get("dy").getAsInt() : 0;
                    if (Math.abs(dx) > MAX_LOOK_COUNTS || Math.abs(dy) > MAX_LOOK_COUNTS) {
                        throw OpException.badRequest("events[" + index + "] look counts exceed " + MAX_LOOK_COUNTS);
                    }
                    return new RemoteEvent(Kind.LOOK, 0, false, dx, dy, 0, 0);
                }
                case "cursor": {
                    double x = o.get("x").getAsDouble();
                    double y = o.get("y").getAsDouble();
                    if (Double.isNaN(x) || Double.isNaN(y) || Double.isInfinite(x) || Double.isInfinite(y)) {
                        throw OpException.badRequest("events[" + index + "] cursor must be finite");
                    }
                    return new RemoteEvent(Kind.CURSOR, 0, false, 0, 0, x, y);
                }
                case "scroll": {
                    double dy = o.get("dy").getAsDouble();
                    if (Double.isNaN(dy) || Math.abs(dy) > 100) throw OpException.badRequest("events[" + index + "].dy must be in [-100, 100]");
                    return new RemoteEvent(Kind.SCROLL, 0, false, 0, 0, 0, dy);
                }
                case "char": {
                    int cp = o.get("cp").getAsInt();
                    if (!Character.isValidCodePoint(cp) || Character.isISOControl(cp)) throw OpException.badRequest("events[" + index + "].cp is not a printable code point");
                    return new RemoteEvent(Kind.CHAR, cp, true, 0, 0, 0, 0);
                }
                default:
                    throw OpException.badRequest("events[" + index + "].t must be key, button, look, cursor, scroll or char");
            }
        } catch (OpException ex) {
            throw ex;
        } catch (RuntimeException ex) {
            throw OpException.badRequest("events[" + index + "] (" + t + "): " + ex);
        }
    }

    private static String str(JsonObject o, String k, int index) throws OpException {
        JsonElement e = o.get(k);
        if (e == null || !e.isJsonPrimitive()) throw OpException.badRequest("events[" + index + "]." + k + " is required");
        return e.getAsString();
    }

    private static boolean action(JsonObject o, int index) throws OpException {
        String a = str(o, "action", index);
        if ("down".equals(a)) return true;
        if ("up".equals(a)) return false;
        throw OpException.badRequest("events[" + index + "].action must be down or up");
    }

    @Override
    public String toString() {
        switch (kind) {
            case KEY:
            case BUTTON:
                return kind.name().toLowerCase() + " " + code + (down ? " down" : " up");
            case LOOK:
                return "look " + dx + "," + dy;
            case CURSOR:
                return "cursor " + x + "," + y;
            case SCROLL:
                return "scroll " + y;
            default:
                return "char " + code;
        }
    }
}
