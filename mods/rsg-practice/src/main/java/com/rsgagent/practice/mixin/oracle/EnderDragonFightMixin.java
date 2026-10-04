package com.rsgagent.practice.mixin.oracle;

import com.rsgagent.practice.oracle.DragonFightAccess;
import com.rsgagent.practice.oracle.EventHooks;
import net.minecraft.entity.boss.dragon.EnderDragonEntity;
import net.minecraft.entity.boss.dragon.EnderDragonFight;
import net.minecraft.entity.damage.DamageSource;
import net.minecraft.entity.decoration.EndCrystalEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

import java.util.UUID;

/**
 * Dragon fight (owner: oracle): exposes {@code dragonKilled}, {@code exitPortalLocation} and
 * {@code dragonUuid} through {@link DragonFightAccess} for {@code state.dragon};
 * {@code crystalDestroyed(EndCrystalEntity, DamageSource)} RETURN posts "crystal_destroyed";
 * {@code dragonKilled(EnderDragonEntity)} HEAD posts "entity_killed" for the dragon. Phase
 * changes ("dragon_phase") are polled once per server tick by the oracle instead of a
 * PhaseManager mixin. Read-only.
 */
@Mixin(EnderDragonFight.class)
public abstract class EnderDragonFightMixin implements DragonFightAccess {
    @Shadow @Final private ServerWorld world;
    @Shadow private boolean dragonKilled;
    @Shadow private BlockPos exitPortalLocation;
    @Shadow private UUID dragonUuid;
    @Shadow private int endCrystalsAlive;

    @Override
    public boolean rsgp$dragonKilled() {
        return dragonKilled;
    }

    @Override
    public BlockPos rsgp$exitPortalLocation() {
        return exitPortalLocation;
    }

    @Override
    public UUID rsgp$dragonUuid() {
        return dragonUuid;
    }

    @Inject(method = "crystalDestroyed", at = @At("RETURN"))
    private void rsgp$crystalDestroyed(EndCrystalEntity crystal, DamageSource source, CallbackInfo ci) {
        if (EventHooks.active()) EventHooks.onCrystalDestroyed(world, crystal, source, endCrystalsAlive);
    }

    @Inject(method = "dragonKilled", at = @At("HEAD"))
    private void rsgp$dragonKilled(EnderDragonEntity dragon, CallbackInfo ci) {
        if (EventHooks.active()) EventHooks.onDragonKilled(world, dragon);
    }
}
