package com.rsgagent.practice.mixin.tick;

import com.rsgagent.practice.tick.TickComponent;
import com.rsgagent.practice.tick.TickController;
import net.minecraft.server.MinecraftServer;
import net.minecraft.util.Util;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Constant;
import org.spongepowered.asm.mixin.injection.ModifyConstant;
import org.spongepowered.asm.mixin.injection.Redirect;

import java.util.function.BooleanSupplier;

/**
 * Server half of training-only tick control (owner: tick). Inert unless
 * {@link TickController#engaged()}: then the loop below is exactly vanilla.
 *
 * <ul>
 *   <li>{@code runServer()}'s call to {@code tick(BooleanSupplier)} is redirected. While frozen the
 *       whole tick is skipped (vanilla and Fabric START/END tick events included), but the loop
 *       still drains the server task queue ({@code method_16208}), so oracle requests, commands and
 *       client packets keep being processed. A stepped tick runs the real {@code tick} (which
 *       dispatches to {@code IntegratedServer#tick}); if a vanilla pause menu swallowed it,
 *       {@code getTicks()} does not advance and the controller retries it.</li>
 *   <li>The four {@code 50L} constants of {@code runServer} (lag warning, catch-up, schedule,
 *       next-tick wait) become {@link TickController#msPerTick(long)}: 50 when vanilla,
 *       {@code 1000/tps} at another rate, 1 ms polling while frozen.</li>
 *   <li>{@code timeReference} is re-based after a change and never falls behind while frozen,
 *       so freezing or stepping never builds a "Can't keep up" backlog.</li>
 * </ul>
 * A redirect (not a HEAD inject in {@code tick}) is used so that nothing that hooks the tick
 * itself, including Fabric API tick events, runs while frozen.
 */
@Mixin(MinecraftServer.class)
public abstract class MinecraftServerMixin {
    @Shadow
    private long timeReference;

    @Shadow
    protected abstract void tick(BooleanSupplier shouldKeepTicking);

    @Redirect(method = "runServer",
            at = @At(value = "INVOKE", target = "Lnet/minecraft/server/MinecraftServer;tick(Ljava/util/function/BooleanSupplier;)V"))
    private void rsgp$gatedTick(MinecraftServer self, BooleanSupplier shouldKeepTicking) {
        TickController c = TickComponent.controller();
        if (!c.engaged()) {
            this.tick(shouldKeepTicking);
            return;
        }
        this.timeReference = c.adjustTimeReference(this.timeReference, Util.getMeasuringTimeMs());
        if (c.beforeServerTick(self)) {
            int before = self.getTicks();
            this.tick(shouldKeepTicking);
            c.afterServerTick(self, self.getTicks() != before);
        }
    }

    @ModifyConstant(method = "runServer", constant = @Constant(longValue = 50L))
    private long rsgp$msPerTick(long vanilla) {
        return TickComponent.controller().msPerTick(vanilla);
    }
}
