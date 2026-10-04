package com.rsgagent.practice.mixin.oracle;

import com.rsgagent.practice.oracle.EventHooks;
import net.minecraft.entity.Entity;
import net.minecraft.entity.damage.DamageSource;
import net.minecraft.util.math.BlockPos;
import net.minecraft.world.World;
import net.minecraft.world.explosion.Explosion;
import net.minecraft.world.explosion.ExplosionBehavior;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

import java.util.List;

/**
 * "explosion" (owner: oracle): {@code collectBlocksAndDamageEntities()} HEAD opens a context that
 * collects the "damage" events posted while vanilla damages entities, RETURN posts the explosion
 * with centre, power, source kind (bed / respawn_anchor / end_crystal / creeper / ghast_fireball /
 * tnt / other), affected block count and per-entity damage (plus distance and vanilla exposure,
 * recomputed with the static {@code Explosion.getExposure}, which uses no randomness). Server
 * worlds only; read-only.
 */
@Mixin(Explosion.class)
public abstract class ExplosionMixin {
    @Shadow @Final private World world;
    @Shadow @Final private double x;
    @Shadow @Final private double y;
    @Shadow @Final private double z;
    @Shadow @Final private float power;
    @Shadow @Final private Entity entity;
    @Shadow @Final private DamageSource damageSource;
    @Shadow @Final private ExplosionBehavior behavior;
    @Shadow @Final private boolean createFire;
    @Shadow @Final private Explosion.DestructionType destructionType;
    @Shadow @Final private List<BlockPos> affectedBlocks;

    @Inject(method = "collectBlocksAndDamageEntities", at = @At("HEAD"))
    private void rsgp$collectHead(CallbackInfo ci) {
        if (!world.isClient && EventHooks.active()) EventHooks.onExplosionStart();
    }

    @Inject(method = "collectBlocksAndDamageEntities", at = @At("RETURN"))
    private void rsgp$collectReturn(CallbackInfo ci) {
        if (world.isClient) return;
        EventHooks.onExplosionEnd((Explosion) (Object) this, world, x, y, z, power, entity, damageSource, behavior,
                createFire, destructionType, affectedBlocks);
    }
}
