package com.rsgagent.practice.input;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicIntegerArray;

/**
 * Which GLFW keys and mouse buttons remote input currently holds down, as APPLIED on the render
 * thread (the order the client saw the events). {@code mixin.input.InputUtilMixin} ORs this into
 * {@code InputUtil.isKeyPressed}, so Shift-click, F3 combinations and modifier checks see a
 * virtually held key exactly like a physically held one.
 *
 * <p>Written on the render thread only; read from any thread. Owner: input.
 */
public final class VirtualKeys {
    /** GLFW_KEY_LAST (348) + 1. */
    public static final int KEY_LIMIT = 349;
    /** GLFW_MOUSE_BUTTON_LAST (7) + 1. */
    public static final int BUTTON_LIMIT = 8;

    public static final int MOD_SHIFT = 1;
    public static final int MOD_CONTROL = 2;
    public static final int MOD_ALT = 4;
    public static final int MOD_SUPER = 8;

    private static final AtomicIntegerArray KEYS = new AtomicIntegerArray(KEY_LIMIT);
    private static final AtomicIntegerArray BUTTONS = new AtomicIntegerArray(BUTTON_LIMIT);
    private static volatile int count;

    private VirtualKeys() {}

    public static boolean validKey(int code) {
        return code >= 32 && code < KEY_LIMIT;
    }

    public static boolean validButton(int b) {
        return b >= 0 && b < BUTTON_LIMIT;
    }

    public static void setKey(int code, boolean down) {
        if (!validKey(code)) return;
        int prev = KEYS.getAndSet(code, down ? 1 : 0);
        if (prev != (down ? 1 : 0)) count += down ? 1 : -1;
    }

    public static void setButton(int b, boolean down) {
        if (!validButton(b)) return;
        int prev = BUTTONS.getAndSet(b, down ? 1 : 0);
        if (prev != (down ? 1 : 0)) count += down ? 1 : -1;
    }

    /** Fast path for the InputUtil hook: nothing held. */
    public static boolean any() {
        return count > 0;
    }

    public static boolean keyDown(int code) {
        return validKey(code) && KEYS.get(code) != 0;
    }

    public static boolean buttonDown(int b) {
        return validButton(b) && BUTTONS.get(b) != 0;
    }

    public static void clear() {
        for (int i = 0; i < KEY_LIMIT; i++) KEYS.set(i, 0);
        for (int i = 0; i < BUTTON_LIMIT; i++) BUTTONS.set(i, 0);
        count = 0;
    }

    /** GLFW modifier bits of the virtually held modifier keys. */
    public static int mods() {
        int m = 0;
        if (keyDown(340) || keyDown(344)) m |= MOD_SHIFT;
        if (keyDown(341) || keyDown(345)) m |= MOD_CONTROL;
        if (keyDown(342) || keyDown(346)) m |= MOD_ALT;
        if (keyDown(343) || keyDown(347)) m |= MOD_SUPER;
        return m;
    }

    public static List<Integer> heldKeys() {
        List<Integer> l = new ArrayList<>();
        for (int i = 0; i < KEY_LIMIT; i++) if (KEYS.get(i) != 0) l.add(i);
        return l;
    }

    public static List<Integer> heldButtons() {
        List<Integer> l = new ArrayList<>();
        for (int i = 0; i < BUTTON_LIMIT; i++) if (BUTTONS.get(i) != 0) l.add(i);
        return l;
    }

    /**
     * The character a US-layout key press produces (what macOS text input would deliver to the
     * GLFW char callback), or -1. No character while Control or Command is held.
     */
    public static int usChar(int code, int mods) {
        if ((mods & (MOD_CONTROL | MOD_SUPER)) != 0) return -1;
        boolean shift = (mods & MOD_SHIFT) != 0;
        if (code >= 65 && code <= 90) return shift ? code : code + 32;
        if (code >= 48 && code <= 57) return shift ? ")!@#$%^&*(".charAt(code - 48) : code;
        switch (code) {
            case 32: return ' ';
            case 39: return shift ? '"' : '\'';
            case 44: return shift ? '<' : ',';
            case 45: return shift ? '_' : '-';
            case 46: return shift ? '>' : '.';
            case 47: return shift ? '?' : '/';
            case 59: return shift ? ':' : ';';
            case 61: return shift ? '+' : '=';
            case 91: return shift ? '{' : '[';
            case 92: return shift ? '|' : '\\';
            case 93: return shift ? '}' : ']';
            case 96: return shift ? '~' : '`';
            default: return -1;
        }
    }
}
