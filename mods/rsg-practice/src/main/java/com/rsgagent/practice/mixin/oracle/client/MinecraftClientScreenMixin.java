package com.rsgagent.practice.mixin.oracle.client;

import com.rsgagent.practice.oracle.EventHooks;
import com.rsgagent.practice.oracle.client.ClientEventHooks;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.gui.screen.Screen;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/**
 * "screen_open" / "screen_close" (owner: oracle, side "client"): {@code openScreen(Screen)} HEAD
 * remembers the open screen, RETURN compares it with the screen actually installed (vanilla may
 * substitute the title or death screen for null) and posts close/open. Read-only.
 */
@Mixin(MinecraftClient.class)
public abstract class MinecraftClientScreenMixin {
    @Shadow
    public Screen currentScreen;

    @Unique
    private Screen rsgp$previous;

    @Inject(method = "openScreen", at = @At("HEAD"))
    private void rsgp$openHead(Screen screen, CallbackInfo ci) {
        rsgp$previous = EventHooks.active() ? currentScreen : null;
    }

    @Inject(method = "openScreen", at = @At("RETURN"))
    private void rsgp$openReturn(Screen screen, CallbackInfo ci) {
        Screen prev = rsgp$previous;
        rsgp$previous = null;
        if (EventHooks.active()) ClientEventHooks.onScreenChanged(prev, currentScreen);
    }
}
