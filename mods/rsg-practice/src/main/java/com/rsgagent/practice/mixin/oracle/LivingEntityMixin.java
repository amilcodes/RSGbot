package com.rsgagent.practice.mixin.oracle;

import com.rsgagent.practice.oracle.EventHooks;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.LivingEntity;
import net.minecraft.entity.damage.DamageSource;
import net.minecraft.entity.effect.StatusEffectInstance;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.world.World;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * Oracle events from {@code LivingEntity} (owner: oracle):
 * <ul>
 *   <li>{@code damage(DamageSource, float)} HEAD records health and absorption, the INVOKE of
 *       {@code damageShield(F)V} marks a shield block, RETURN posts "damage" with
 *       {@code applied} = the return value. Nested damage calls on the same entity are reported
 *       once (outermost call).</li>
 *   <li>{@code onDeath(DamageSource)} HEAD posts "entity_killed" for non-players (players override
 *       onDeath without calling super; their "death" comes from ServerPlayerEntityMixin). If the
 *       death happens inside damage(), the damage event is flushed first so "damage" precedes the
 *       kill in the stream.</li>
 *   <li>{@code onStatusEffectApplied/Upgraded/Removed} post "effect_added"/"effect_removed".</li>
 * </ul>
 * Every hook is read-only and returns at once unless {@code EventHooks.active()}.
 */
@Mixin(LivingEntity.class)
public abstract class LivingEntityMixin extends Entity {
    @Shadow
    protected boolean dead;

    @Shadow
    public abstract float getHealth();

    @Shadow
    public abstract float getAbsorptionAmount();

    @Unique
    private int rsgp$damageDepth;
    @Unique
    private float rsgp$healthBefore;
    @Unique
    private float rsgp$absorptionBefore;
    @Unique
    private boolean rsgp$shieldBlocked;
    @Unique
    private boolean rsgp$flushed;
    @Unique
    private DamageSource rsgp$source;
    @Unique
    private float rsgp$amount;

    protected LivingEntityMixin(EntityType<?> type, World world) {
        super(type, world);
    }

    @Inject(method = "damage", at = @At("HEAD"))
    private void rsgp$damageHead(DamageSource source, float amount, CallbackInfoReturnable<Boolean> cir) {
        if (this.world.isClient || !EventHooks.active()) return;
        if (rsgp$damageDepth < 0 || rsgp$damageDepth > 8) rsgp$damageDepth = 0; // recover from an exception mid-damage
        if (rsgp$damageDepth++ == 0) {
            rsgp$healthBefore = getHealth();
            rsgp$absorptionBefore = getAbsorptionAmount();
            rsgp$shieldBlocked = false;
            rsgp$flushed = false;
            rsgp$source = source;
            rsgp$amount = amount;
        }
    }

    @Inject(method = "damage", at = @At(value = "INVOKE",
            target = "Lnet/minecraft/entity/LivingEntity;damageShield(F)V"))
    private void rsgp$damageShield(DamageSource source, float amount, CallbackInfoReturnable<Boolean> cir) {
        if (rsgp$damageDepth > 0) rsgp$shieldBlocked = true;
    }

    @Inject(method = "damage", at = @At("RETURN"))
    private void rsgp$damageReturn(DamageSource source, float amount, CallbackInfoReturnable<Boolean> cir) {
        if (rsgp$damageDepth <= 0) return;
        if (--rsgp$damageDepth != 0) return;
        if (!rsgp$flushed) {
            EventHooks.onDamage((LivingEntity) (Object) this, source, amount, rsgp$healthBefore,
                    rsgp$absorptionBefore, rsgp$shieldBlocked, cir.getReturnValueZ());
        }
        rsgp$source = null;
    }

    @Inject(method = "onDeath", at = @At("HEAD"))
    private void rsgp$onDeath(DamageSource source, CallbackInfo ci) {
        if (this.world.isClient || this.removed || this.dead || !EventHooks.active()) return;
        rsgp$flushDamage();
        if (!((Object) this instanceof ServerPlayerEntity)) {
            EventHooks.onEntityKilled((LivingEntity) (Object) this, source);
        }
    }

    /** Called when a death happens inside damage(): post the damage event before the kill. */
    @Unique
    private void rsgp$flushDamage() {
        if (rsgp$damageDepth > 0 && !rsgp$flushed && rsgp$source != null) {
            rsgp$flushed = true;
            EventHooks.onDamage((LivingEntity) (Object) this, rsgp$source, rsgp$amount, rsgp$healthBefore,
                    rsgp$absorptionBefore, rsgp$shieldBlocked, true);
        }
    }

    @Inject(method = "onStatusEffectApplied", at = @At("HEAD"))
    private void rsgp$effectApplied(StatusEffectInstance effect, CallbackInfo ci) {
        if (!this.world.isClient && EventHooks.active()) EventHooks.onEffect((LivingEntity) (Object) this, effect, true, false);
    }

    @Inject(method = "onStatusEffectUpgraded", at = @At("HEAD"))
    private void rsgp$effectUpgraded(StatusEffectInstance effect, boolean reapplyEffect, CallbackInfo ci) {
        if (!this.world.isClient && EventHooks.active()) EventHooks.onEffect((LivingEntity) (Object) this, effect, true, true);
    }

    @Inject(method = "onStatusEffectRemoved", at = @At("HEAD"))
    private void rsgp$effectRemoved(StatusEffectInstance effect, CallbackInfo ci) {
        if (!this.world.isClient && EventHooks.active()) EventHooks.onEffect((LivingEntity) (Object) this, effect, false, false);
    }
}
