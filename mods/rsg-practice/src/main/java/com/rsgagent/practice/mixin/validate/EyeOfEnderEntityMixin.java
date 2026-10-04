package com.rsgagent.practice.mixin.validate;

import com.rsgagent.practice.validate.EyeOfEnderAccess;
import com.rsgagent.practice.validate.ValidateHooks;
import net.minecraft.entity.EyeOfEnderEntity;
import net.minecraft.util.math.BlockPos;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/**
 * Eye of ender observation (owner: validate; fact V11 and the "eye_thrown" event).
 *
 * <ul>
 *   <li>{@code moveTowards(BlockPos)} RETURN: the target the item (or an experiment) handed to the
 *       eye, its chunk-relative offset, and the flight target vanilla derived from it (more than
 *       12 blocks away horizontally: 12 blocks toward it and 8 up, so it rises; otherwise the
 *       target itself, so it sinks toward y = target y) -> "eye_thrown" with outcome "pending".</li>
 *   <li>{@code tick()} TAIL: when the eye was removed this tick -> "eye_thrown" with outcome
 *       "drop" or "shatter".</li>
 *   <li>Implements {@link EyeOfEnderAccess} so validate code can read the private flight state
 *       (yarn 1.16.1 names the target fields {@code velocityX/Y/Z}).</li>
 * </ul>
 * Both hooks return immediately unless {@link ValidateHooks#active()}; they never change the eye.
 */
@Mixin(EyeOfEnderEntity.class)
public abstract class EyeOfEnderEntityMixin implements EyeOfEnderAccess {
    @Shadow private double velocityX;
    @Shadow private double velocityY;
    @Shadow private double velocityZ;
    @Shadow private int useCount;
    @Shadow private boolean dropsItem;

    @Inject(method = "moveTowards", at = @At("RETURN"))
    private void rsgp$onMoveTowards(BlockPos pos, CallbackInfo ci) {
        if (ValidateHooks.active()) ValidateHooks.onEyeMoveTowards((EyeOfEnderEntity) (Object) this, pos);
    }

    @Inject(method = "tick", at = @At("TAIL"))
    private void rsgp$onTickEnd(CallbackInfo ci) {
        if (ValidateHooks.active()) ValidateHooks.onEyeTickEnd((EyeOfEnderEntity) (Object) this);
    }

    @Override
    public double rsgp$targetX() {
        return velocityX;
    }

    @Override
    public double rsgp$targetY() {
        return velocityY;
    }

    @Override
    public double rsgp$targetZ() {
        return velocityZ;
    }

    @Override
    public boolean rsgp$dropsItem() {
        return dropsItem;
    }

    @Override
    public int rsgp$useCount() {
        return useCount;
    }
}
