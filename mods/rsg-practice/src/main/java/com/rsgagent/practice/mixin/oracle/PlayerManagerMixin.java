package com.rsgagent.practice.mixin.oracle;

import com.rsgagent.practice.oracle.EventHooks;
import net.minecraft.server.PlayerManager;
import net.minecraft.server.network.ServerPlayerEntity;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * "respawn" (owner: oracle): {@code respawnPlayer(ServerPlayerEntity, boolean)} HEAD captures the
 * old player's spawn point and position, RETURN posts the new player's position, dimension,
 * whether the bed/anchor spawn was used, and {@code alive} (true when leaving the End through the
 * exit portal, which also posts a "dimension_change"). Spawn-point writes inside respawnPlayer are
 * not reported as "spawn_point_set". Read-only.
 */
@Mixin(PlayerManager.class)
public abstract class PlayerManagerMixin {
    @Unique
    private EventHooks.RespawnCapture rsgp$respawn;

    @Inject(method = "respawnPlayer", at = @At("HEAD"))
    private void rsgp$respawnHead(ServerPlayerEntity player, boolean alive, CallbackInfoReturnable<ServerPlayerEntity> cir) {
        rsgp$respawn = EventHooks.onRespawnStart(player);
    }

    @Inject(method = "respawnPlayer", at = @At("RETURN"))
    private void rsgp$respawnReturn(ServerPlayerEntity player, boolean alive, CallbackInfoReturnable<ServerPlayerEntity> cir) {
        EventHooks.RespawnCapture c = rsgp$respawn;
        rsgp$respawn = null;
        EventHooks.onRespawnEnd(c, cir.getReturnValue(), alive);
    }
}
