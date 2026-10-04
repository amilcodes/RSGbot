package com.rsgagent.practice.oracle.client;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.api.PracticeEvents;
import com.rsgagent.practice.oracle.EventHooks;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.gui.screen.ChatScreen;
import net.minecraft.client.gui.screen.DeathScreen;
import net.minecraft.client.gui.screen.DownloadingTerrainScreen;
import net.minecraft.client.gui.screen.GameMenuScreen;
import net.minecraft.client.gui.screen.Screen;
import net.minecraft.client.gui.screen.TitleScreen;
import net.minecraft.client.gui.screen.ingame.AnvilScreen;
import net.minecraft.client.gui.screen.ingame.BlastFurnaceScreen;
import net.minecraft.client.gui.screen.ingame.CraftingScreen;
import net.minecraft.client.gui.screen.ingame.CreativeInventoryScreen;
import net.minecraft.client.gui.screen.ingame.FurnaceScreen;
import net.minecraft.client.gui.screen.ingame.GenericContainerScreen;
import net.minecraft.client.gui.screen.ingame.HandledScreen;
import net.minecraft.client.gui.screen.ingame.InventoryScreen;
import net.minecraft.client.gui.screen.ingame.ShulkerBoxScreen;
import net.minecraft.client.gui.screen.ingame.SmokerScreen;
import net.minecraft.client.gui.screen.options.OptionsScreen;
import net.minecraft.screen.GenericContainerScreenHandler;
import net.minecraft.screen.ScreenHandler;
import net.minecraft.server.MinecraftServer;
import net.minecraft.util.registry.Registry;

/**
 * Client-side event producers (side "client"): screen_open / screen_close from
 * {@code mixin.oracle.client.MinecraftClientScreenMixin}. Render thread only. Owner: oracle.
 */
public final class ClientEventHooks {
    private ClientEventHooks() {}

    /** MinecraftClient#openScreen TAIL, with the screen that was open at HEAD. */
    public static void onScreenChanged(Screen previous, Screen current) {
        if (previous == current || !EventHooks.active()) return;
        MinecraftServer server = MinecraftClient.getInstance().getServer(); // integrated server, for tick stamps
        if (previous != null) {
            PracticeEvents.post(server, "client", PracticeEvents.SCREEN_CLOSE, Json.obj(
                    "screen", name(previous),
                    "class", previous.getClass().getName(),
                    "next", current == null ? null : name(current)));
        }
        if (current != null) {
            JsonObject d = Json.obj(
                    "screen", name(current),
                    "class", current.getClass().getName(),
                    "title", safeTitle(current),
                    "previous", previous == null ? null : name(previous));
            if (current instanceof HandledScreen) {
                ScreenHandler h = ((HandledScreen<?>) current).getScreenHandler();
                String type;
                try {
                    type = String.valueOf(Registry.SCREEN_HANDLER.getId(h.getType()));
                } catch (UnsupportedOperationException e) {
                    type = null; // player inventory and horse handlers have no registered type
                }
                d.addProperty("handler_type", type);
                d.addProperty("slots", h.slots.size());
                d.addProperty("sync_id", h.syncId);
            } else {
                d.add("handler_type", null);
                d.add("slots", null);
            }
            PracticeEvents.post(server, "client", PracticeEvents.SCREEN_OPEN, d);
        }
    }

    private static String safeTitle(Screen s) {
        try {
            return s.getTitle() == null ? null : s.getTitle().getString();
        } catch (RuntimeException e) {
            return null;
        }
    }

    /** Stable wire names (PROTOCOL.md section 7); anything else is the runtime class simple name. */
    static String name(Screen s) {
        if (s instanceof InventoryScreen) return "inventory";
        if (s instanceof CreativeInventoryScreen) return "creative_inventory";
        if (s instanceof CraftingScreen) return "crafting";
        if (s instanceof FurnaceScreen) return "furnace";
        if (s instanceof BlastFurnaceScreen) return "blast_furnace";
        if (s instanceof SmokerScreen) return "smoker";
        if (s instanceof AnvilScreen) return "anvil";
        if (s instanceof ShulkerBoxScreen) return "shulker_box";
        if (s instanceof GenericContainerScreen) {
            GenericContainerScreenHandler h = ((GenericContainerScreen) s).getScreenHandler();
            return "generic_9x" + h.getRows();
        }
        if (s instanceof GameMenuScreen) return "game_menu";
        if (s instanceof DeathScreen) return "death";
        if (s instanceof ChatScreen) return "chat";
        if (s instanceof OptionsScreen) return "options";
        if (s instanceof TitleScreen) return "title";
        if (s instanceof DownloadingTerrainScreen) return "downloading_terrain";
        return s.getClass().getSimpleName();
    }
}
