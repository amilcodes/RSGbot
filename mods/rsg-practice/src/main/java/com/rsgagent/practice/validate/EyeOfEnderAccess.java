package com.rsgagent.practice.validate;

/**
 * Read-only view of an {@code EyeOfEnderEntity}'s private flight state, implemented by
 * {@code mixin.validate.EyeOfEnderEntityMixin}. In yarn 1.16.1 the target point is stored in the
 * misleadingly named fields {@code velocityX/Y/Z}. Cast an eye entity to this interface
 * (validate code only). Owner: validate.
 */
public interface EyeOfEnderAccess {
    double rsgp$targetX();

    double rsgp$targetY();

    double rsgp$targetZ();

    /** True when the eye drops as an item after 80 ticks, false when it shatters (vanilla: 4/5 drop). */
    boolean rsgp$dropsItem();

    /** Ticks flown since the last moveTowards (the eye ends after 80). */
    int rsgp$useCount();
}
