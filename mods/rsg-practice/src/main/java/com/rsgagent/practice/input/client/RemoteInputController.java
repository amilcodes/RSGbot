package com.rsgagent.practice.input.client;

import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.ServerHolder;
import com.rsgagent.practice.input.RemoteEvent;
import com.rsgagent.practice.input.RemoteInputState;
import com.rsgagent.practice.input.VirtualKeys;
import com.rsgagent.practice.mixin.input.KeyboardInvoker;
import com.rsgagent.practice.mixin.input.MouseInvoker;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.options.KeyBinding;
import net.minecraft.client.util.InputUtil;

/**
 * Render-thread half of remote input (client only; reached from the {@code mixin.input} hooks).
 *
 * <p>{@link #onRenderHead} runs at the HEAD of {@code MinecraftClient#render(boolean)}: where
 * vanilla's GLFW callbacks would have queued their effects for this frame (they are applied in
 * {@code runTasks}, after {@code glfwPollEvents} at the end of the previous frame). It publishes
 * the frame snapshot, applies a pending hard release, re-checks the gate and the heartbeat, then
 * delivers the queued events through the vanilla handlers ({@code Keyboard#onKey},
 * {@code Mouse#onMouseButton/onCursorPos/onMouseScroll}, {@code Keyboard#onChar}), so key
 * bindings, screens, F3 combinations and the pause menu behave exactly as with real input.
 * {@link #onBeforeUpdateMouse} applies the accumulated look counts with
 * {@code Mouse#updateMouse}'s own arithmetic just before vanilla's call.
 *
 * <p>Focus: nothing fakes {@code isWindowFocused}. While engaged and unfocused,
 * {@code Mouse#isCursorLocked()} reports true in game (so holding attack mines), the pause-on-
 * lost-focus timer is held back, physical presses / moves / scrolls reaching the covered window
 * are dropped, and the window gaining focus or a real key / button press in the focused window
 * suspends remote input (the operator takes over). See DESIGN.md "Remote input".
 *
 * <p>Owner: input.
 */
public final class RemoteInputController {
    public static final int PHYSICAL_KEY = 0;
    public static final int PHYSICAL_BUTTON = 1;
    public static final int PHYSICAL_CURSOR = 2;
    public static final int PHYSICAL_SCROLL = 3;
    public static final int PHYSICAL_CHAR = 4;

    private static final long GATE_CHECK_MS = 250L;
    private static final long BINDINGS_CHECK_MS = 1000L;

    private static volatile boolean installed;
    private static RemoteInputState state;
    private static PracticeConfig.RemoteInput cfg;
    /** True while this controller calls a vanilla input handler (render thread only). */
    private static boolean injecting;
    private static long appliedEpoch;
    private static long lastGateCheck;
    private static long lastBindingsCheck;
    private static long lastFrameNs;
    private static long lastHookErrorLog;
    private static double pendingX;
    private static double pendingY;

    private RemoteInputController() {}

    public static void install(RemoteInputState s) {
        state = s;
        cfg = s.cfg();
        appliedEpoch = s.releaseEpoch();
        installed = true;
        s.markClientInstalled();
    }

    public static boolean installed() {
        return installed;
    }

    private static boolean engaged() {
        return installed && state.engaged();
    }

    // -- hooks ----------------------------------------------------------------------------------------

    /** {@code MinecraftClient#render} HEAD (render thread). */
    public static void onRenderHead(MinecraftClient mc) {
        if (!installed) return;
        try {
            renderHead(mc);
        } catch (RuntimeException ex) {
            // never crash the game from here: suspend (the client re-engages) and release everything
            state.applyErrors.incrementAndGet();
            long now = System.currentTimeMillis();
            if (now - lastHookErrorLog >= 5000L) {
                lastHookErrorLog = now;
                ModInfo.LOG.warn("[rsg-practice] remote input: render-thread hook failed, suspending: {}", ex.toString());
            }
            state.suspend("controller_error");
            try {
                hardRelease(mc);
            } catch (RuntimeException ignored) {
                // VirtualKeys.clear() ran first; nothing else to do
            }
        }
    }

    private static void renderHead(MinecraftClient mc) {
        snapshot(mc);
        if (state.releaseEpoch() != appliedEpoch) hardRelease(mc);
        if (!state.engaged()) return;
        long now = System.currentTimeMillis();
        if (now - lastGateCheck >= GATE_CHECK_MS) {
            lastGateCheck = now;
            String refusal = SafetyGate.refusal(SafetyGate.Level.REMOTE_INPUT, ServerHolder.get());
            if (refusal != null) {
                state.disengage(refusal);
                hardRelease(mc);
                return;
            }
            state.checkTimeouts(now);
            if (state.releaseEpoch() != appliedEpoch) hardRelease(mc);
            if (!state.engaged()) return;
        }
        int budget = cfg.maxEventsPerFrame;
        RemoteEvent e;
        while (budget-- > 0 && state.engaged() && (e = state.poll()) != null) {
            // A release (suspend, release_all, re-engage) can land on an IO thread while this loop
            // drains: release what was applied before it first, and never apply an event queued
            // before it (the release cleared the queue, but this one was already polled).
            if (state.releaseEpoch() != appliedEpoch) hardRelease(mc);
            // appliedEpoch is the epoch hardRelease read BEFORE clearing: a release after that read
            // is seen again (and released again) on the next event or frame.
            if (e.epoch != appliedEpoch) {
                state.staleDropped.incrementAndGet();
                continue;
            }
            if (!apply(mc, e)) {
                // a vanilla handler threw part way through an event: the key state is unknown
                state.suspend("apply_error");
                hardRelease(mc);
                return;
            }
        }
    }

    /** {@code MinecraftClient#render}, just before {@code Mouse#updateMouse()} (render thread). */
    public static void onBeforeUpdateMouse(MinecraftClient mc) {
        if (!installed || (pendingX == 0.0 && pendingY == 0.0)) return;
        double x = pendingX;
        double y = pendingY;
        pendingX = 0.0;
        pendingY = 0.0;
        if (!state.engaged() || mc.player == null || mc.currentScreen != null || mc.overlay != null || mc.options.smoothCameraEnabled) {
            // vanilla drops cursor motion while the cursor is not captured; smooth camera breaks the gain
            state.lookDropped.incrementAndGet();
            return;
        }
        double f = mc.options.mouseSensitivity * 0.6F + 0.2F;
        double g = f * f * f * 8.0;
        int inv = mc.options.invertYMouse ? -1 : 1;
        mc.getTutorialManager().onUpdateMouse(x * g, y * g);
        mc.player.changeLookDirection(x * g, y * g * inv);
    }

    /** {@code Mouse#isCursorLocked()} override: in game, engaged and unfocused (so attack-hold mines). */
    public static boolean cursorLockedOverride(MinecraftClient mc) {
        return engaged() && !mc.isWindowFocused() && mc.currentScreen == null && mc.overlay == null;
    }

    /** Hold back the pause-on-lost-focus timer while engaged. */
    public static boolean suppressFocusPause() {
        return engaged() && cfg.suppressFocusPause;
    }

    /**
     * Physical (GLFW) event filter at the HEAD of the vanilla handlers. Returns true to drop it.
     * Releases always pass (a release is never harmful). Unfocused: presses, moves, scrolls and
     * characters are dropped. Moves and scrolls are dropped while focused too (the agent owns the
     * camera and the cursor until the operator takes over; a hand resting on the mouse of a
     * focused window must not turn the camera). Focused: a real key or button press suspends
     * remote input (after a hard release) and passes through: the operator takes over.
     */
    public static boolean filterPhysical(MinecraftClient mc, int kind, boolean press) {
        if (!installed || injecting || !state.engaged()) return false;
        if (!press && (kind == PHYSICAL_KEY || kind == PHYSICAL_BUTTON)) return false;
        if (!mc.isWindowFocused() || kind == PHYSICAL_CURSOR || kind == PHYSICAL_SCROLL) {
            state.physicalDropped.incrementAndGet();
            return true;
        }
        if ((kind == PHYSICAL_KEY || kind == PHYSICAL_BUTTON) && cfg.suspendOnPhysicalInput) {
            state.suspend("operator_input");
            hardRelease(mc);
        }
        return false;
    }

    /** {@code MinecraftClient#onWindowFocusChanged} HEAD. */
    public static void onFocusChanged(MinecraftClient mc, boolean focused) {
        if (!installed) return;
        state.focused = focused;
        if (focused && state.engaged() && cfg.suspendOnFocusGain) {
            state.suspend("operator_focus");
            hardRelease(mc);
        }
    }

    /** {@code MinecraftClient#openScreen} RETURN: true when the skipped {@code lockCursor} would have set attackCooldown. */
    public static boolean screenClosedUnfocused(MinecraftClient mc) {
        return engaged() && mc.currentScreen == null && !mc.isWindowFocused();
    }

    // -- internals ------------------------------------------------------------------------------------

    private static void snapshot(MinecraftClient mc) {
        long ns = System.nanoTime();
        if (lastFrameNs != 0L) {
            double dt = (ns - lastFrameNs) / 1e9;
            if (dt > 0) {
                double inst = 1.0 / dt;
                state.fps = state.fps == 0.0 ? inst : state.fps * 0.9 + inst * 0.1;
            }
        }
        lastFrameNs = ns;
        state.frames++;
        state.lastFrameMs = System.currentTimeMillis();
        state.focused = mc.isWindowFocused();
        state.screenOpen = mc.currentScreen != null;
        state.screen = mc.currentScreen == null ? null : mc.currentScreen.getClass().getSimpleName();
        state.windowW = mc.getWindow().getWidth();
        state.windowH = mc.getWindow().getHeight();
        state.fbW = mc.getWindow().getFramebufferWidth();
        state.fbH = mc.getWindow().getFramebufferHeight();
        state.guiScale = mc.getWindow().getScaleFactor();
        state.mouseSensitivity = mc.options.mouseSensitivity;
        state.invertY = mc.options.invertYMouse;
        state.smoothCamera = mc.options.smoothCameraEnabled;
        state.maxFps = mc.options.maxFps;
        state.vsync = mc.options.enableVsync;
        state.cursorX = mc.mouse.getX();
        state.cursorY = mc.mouse.getY();
        long now = state.lastFrameMs;
        if (now - lastBindingsCheck >= BINDINGS_CHECK_MS) {
            lastBindingsCheck = now;
            state.keyChat = boundKeyboardCode(mc.options.keyChat);
            state.keyCommand = boundKeyboardCode(mc.options.keyCommand);
            state.keyFullscreen = boundKeyboardCode(mc.options.keyFullscreen);
        }
    }

    private static int boundKeyboardCode(KeyBinding kb) {
        try {
            InputUtil.Key k = InputUtil.fromTranslationKey(kb.getBoundKeyTranslationKey());
            return k.getCategory() == InputUtil.Type.KEYSYM ? k.getCode() : -1;
        } catch (RuntimeException e) {
            return -1;
        }
    }

    /** Silent release: no screen callbacks, no F3 toggles (render thread). */
    private static void hardRelease(MinecraftClient mc) {
        appliedEpoch = state.releaseEpoch();
        VirtualKeys.clear();
        KeyBinding.unpressAll();
        try {
            ((MouseInvoker) mc.mouse).rsgp$setActiveButton(-1);
        } catch (RuntimeException e) {
            ModInfo.LOG.warn("[rsg-practice] remote input: could not reset the active mouse button: {}", e.toString());
        }
        pendingX = 0.0;
        pendingY = 0.0;
    }

    /** Applies one event through the vanilla handlers; false when one of them threw. */
    private static boolean apply(MinecraftClient mc, RemoteEvent e) {
        long handle = mc.getWindow().getHandle();
        injecting = true;
        try {
            switch (e.kind) {
                case KEY: {
                    VirtualKeys.setKey(e.code, e.down);
                    int mods = VirtualKeys.mods();
                    mc.keyboard.onKey(handle, e.code, 0, e.down ? 1 : 0, mods);
                    if (e.down && mc.currentScreen != null) {
                        int cp = VirtualKeys.usChar(e.code, mods);
                        if (cp >= 0) ((KeyboardInvoker) mc.keyboard).rsgp$onChar(handle, cp, mods);
                    }
                    break;
                }
                case BUTTON:
                    VirtualKeys.setButton(e.code, e.down);
                    ((MouseInvoker) mc.mouse).rsgp$onMouseButton(handle, e.code, e.down ? 1 : 0, VirtualKeys.mods());
                    break;
                case LOOK:
                    pendingX += e.dx;
                    pendingY += e.dy;
                    break;
                case CURSOR: {
                    double x = Math.max(0.0, Math.min(e.x, Math.max(0, mc.getWindow().getWidth() - 1)));
                    double y = Math.max(0.0, Math.min(e.y, Math.max(0, mc.getWindow().getHeight() - 1)));
                    ((MouseInvoker) mc.mouse).rsgp$onCursorPos(handle, x, y);
                    break;
                }
                case SCROLL:
                    ((MouseInvoker) mc.mouse).rsgp$onMouseScroll(handle, 0.0, e.y);
                    break;
                case CHAR:
                    ((KeyboardInvoker) mc.keyboard).rsgp$onChar(handle, e.code, VirtualKeys.mods());
                    break;
                default:
                    break;
            }
            state.applied.incrementAndGet();
            return true;
        } catch (RuntimeException ex) {
            state.applyErrors.incrementAndGet();
            ModInfo.LOG.warn("[rsg-practice] remote input: applying {} failed (suspending): {}", e, ex.toString());
            return false;
        } finally {
            injecting = false;
        }
    }
}
