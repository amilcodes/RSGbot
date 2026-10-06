package com.rsgagent.practice.mixin.input;

import com.rsgagent.practice.input.client.RemoteInputController;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.gui.screen.Screen;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/**
 * Remote input, client loop side (owner: input).
 *
 * <ul>
 *   <li>{@code render(boolean)} HEAD: drain the remote event queue (where vanilla applies the
 *       GLFW events polled at the end of the previous frame).</li>
 *   <li>{@code render(boolean)} before {@code Mouse#updateMouse()}: apply the look counts.</li>
 *   <li>{@code onWindowFocusChanged(boolean)} HEAD: the window gaining focus suspends.</li>
 *   <li>{@code openScreen(Screen)} RETURN: a screen closed while engaged and unfocused sets
 *       {@code attackCooldown = 10000}, which vanilla's {@code lockCursor} would have done.</li>
 * </ul>
 */
@Mixin(MinecraftClient.class)
public abstract class MinecraftClientInputMixin {
    @Shadow
    protected int attackCooldown;

    @Inject(method = "render(Z)V", at = @At("HEAD"))
    private void rsgp$drainRemoteInput(boolean tick, CallbackInfo ci) {
        RemoteInputController.onRenderHead((MinecraftClient) (Object) this);
    }

    @Inject(method = "render(Z)V", at = @At(value = "INVOKE", target = "Lnet/minecraft/client/Mouse;updateMouse()V"))
    private void rsgp$applyRemoteLook(boolean tick, CallbackInfo ci) {
        RemoteInputController.onBeforeUpdateMouse((MinecraftClient) (Object) this);
    }

    @Inject(method = "onWindowFocusChanged(Z)V", at = @At("HEAD"))
    private void rsgp$focusChanged(boolean focused, CallbackInfo ci) {
        RemoteInputController.onFocusChanged((MinecraftClient) (Object) this, focused);
    }

    @Inject(method = "openScreen", at = @At("RETURN"))
    private void rsgp$screenOpened(Screen screen, CallbackInfo ci) {
        if (RemoteInputController.screenClosedUnfocused((MinecraftClient) (Object) this)) this.attackCooldown = 10000;
    }
}
