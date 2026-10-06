package com.rsgagent.practice.control.client;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.SafetyGate;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.fabricmc.loader.api.FabricLoader;
import net.minecraft.SharedConstants;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.gui.screen.SaveLevelScreen;
import net.minecraft.client.gui.screen.TitleScreen;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.NbtIo;
import net.minecraft.text.TranslatableText;
import net.minecraft.world.level.storage.SessionLock;

import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;

/**
 * Client half of {@code control} (world autoload, {@code client.quit}). Client only. Owner: control.
 */
public final class ClientControl {
    /** Client ticks the title screen stays up before the world opens (about 1 s: visible in the log and on screen). */
    private static final int AUTOLOAD_DELAY_TICKS = 20;

    private static volatile String autoloadWorld;
    private static volatile String autoloadState = "off";
    private static boolean done;
    private static int titleTicks;

    private ClientControl() {}

    public static void installAutoload(String world) {
        autoloadWorld = world;
        autoloadState = "waiting_for_title_screen";
        ClientTickEvents.END_CLIENT_TICK.register(ClientControl::onEndTick);
    }

    private static void onEndTick(MinecraftClient mc) {
        if (done) return;
        String world = autoloadWorld;
        if (world == null) return;
        if (!(mc.currentScreen instanceof TitleScreen) || mc.getOverlay() != null || mc.world != null) {
            titleTicks = 0;
            return;
        }
        if (++titleTicks < AUTOLOAD_DELAY_TICKS) return;
        done = true; // once per launch, whatever happens next
        if (!SafetyGate.devMode() || SafetyGate.rulesetSentinelPresent()) {
            autoloadState = "refused";
            ModInfo.LOG.warn("[rsg-practice] AUTOLOAD refused (dev_mode off or ruleset sentinel present)");
            return;
        }
        Path level = FabricLoader.getInstance().getGameDir().resolve("saves").resolve(world).resolve("level.dat");
        if (!Files.isRegularFile(level) || !mc.getLevelStorage().levelExists(world)) {
            autoloadState = "missing";
            ModInfo.LOG.error("[rsg-practice] AUTOLOAD: no singleplayer world folder '{}' ({} not found); staying on the title screen", world, level);
            return;
        }
        // The Play button asks a human before opening a locked, older or newer world; autoload never does.
        String why = refusalFor(level);
        if (why != null) {
            autoloadState = "refused: " + why;
            ModInfo.LOG.error("[rsg-practice] AUTOLOAD of '{}' refused: {}; staying on the title screen (open it by hand once)", world, why);
            return;
        }
        autoloadState = "loading";
        ModInfo.LOG.warn("[rsg-practice] AUTOLOAD: opening singleplayer world '{}' (autoload_world, dev_mode; DEV/TRAINING ONLY)", world);
        // Outside the tick, at the head of the next frame (where vanilla applies a click on Play).
        mc.send(() -> {
            try {
                if (mc.world != null || !(mc.currentScreen instanceof TitleScreen)) {
                    autoloadState = "skipped";
                    ModInfo.LOG.warn("[rsg-practice] AUTOLOAD skipped: the title screen was left before the world opened");
                    return;
                }
                mc.method_29970(new SaveLevelScreen(new TranslatableText("selectWorld.data_read")));
                mc.startIntegratedServer(world);
                autoloadState = "loaded";
            } catch (Throwable t) {
                autoloadState = "failed: " + t;
                ModInfo.LOG.error("[rsg-practice] AUTOLOAD of '{}' failed", world, t);
            }
        });
    }

    /**
     * Why autoload must not open the world at {@code levelDat} without a human, or null: the world
     * is open in another game ({@code session.lock} held), or its data version is not exactly this
     * game's (the world list then shows a backup / downgrade confirmation that autoload would skip).
     */
    private static String refusalFor(Path levelDat) {
        try {
            if (SessionLock.isLocked(levelDat.getParent())) return "the world is open in another game (session.lock held)";
        } catch (Throwable t) {
            return "cannot read its session lock (" + t + ")";
        }
        int dataVersion;
        try (InputStream in = Files.newInputStream(levelDat)) {
            CompoundTag root = NbtIo.readCompressed(in);
            CompoundTag data = root.getCompound("Data");
            dataVersion = data.contains("DataVersion", 99) ? data.getInt("DataVersion") : -1;
        } catch (Throwable t) {
            return "cannot read level.dat (" + t + ")";
        }
        int game = SharedConstants.getGameVersion().getWorldVersion();
        if (dataVersion != game) {
            return "its data version " + dataVersion + " is not this game's " + game + " (the world list would ask before converting or downgrading it)";
        }
        return null;
    }

    /** {@code client.quit}: the Quit button's path, on the render thread. */
    public static void quit() {
        MinecraftClient mc = MinecraftClient.getInstance();
        mc.execute(mc::scheduleStop);
    }

    public static JsonObject status() {
        return Json.obj("autoload_state", autoloadState);
    }
}
