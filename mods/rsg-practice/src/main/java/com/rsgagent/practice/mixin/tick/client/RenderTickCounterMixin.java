package com.rsgagent.practice.mixin.tick.client;

import com.rsgagent.practice.tick.client.ClientTickGate;
import net.minecraft.client.render.RenderTickCounter;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * Client half of training-only tick control (owner: tick).
 *
 * <p>{@code beginRenderTick(long)} HEAD: returns immediately (vanilla body runs) unless
 * {@link ClientTickGate#onFrameStart(Object)} says tick control is engaged for the client's own
 * counter. Then the same arithmetic as vanilla runs with {@code 1000/tps} ms per tick, and while
 * frozen the frame gets 0 client ticks, or exactly 1 for a granted lockstep step, with
 * {@code tickDelta} held at 1 so the frame shows the state right after the last client tick.
 * {@code prevTimeMillis} keeps advancing while frozen, so unfreezing never causes a burst.
 */
@Mixin(RenderTickCounter.class)
public abstract class RenderTickCounterMixin {
    @Shadow
    public float tickDelta;

    @Shadow
    public float lastFrameDuration;

    @Shadow
    private long prevTimeMillis;

    @Inject(method = "beginRenderTick", at = @At("HEAD"), cancellable = true)
    private void rsgp$beginRenderTick(long timeMillis, CallbackInfoReturnable<Integer> cir) {
        if (!ClientTickGate.onFrameStart(this)) return;
        this.lastFrameDuration = (float) (timeMillis - this.prevTimeMillis) / ClientTickGate.clientMsPerTick();
        this.prevTimeMillis = timeMillis;
        int ticks;
        if (ClientTickGate.frozen()) {
            ticks = ClientTickGate.grantTicks();
            this.tickDelta = 1.0F;
        } else {
            this.tickDelta += this.lastFrameDuration;
            ticks = (int) this.tickDelta;
            this.tickDelta -= (float) ticks;
        }
        cir.setReturnValue(ticks);
    }
}
