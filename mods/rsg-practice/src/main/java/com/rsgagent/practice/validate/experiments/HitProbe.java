package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import net.minecraft.server.network.ServerPlayerEntity;

/**
 * Measures the damage of one incoming hit on the subject player: arm it right before the
 * projectile or melee is launched, then poll it every tick. On the first tick health drops the
 * player is extinguished (so burning never adds to the figure; invulnerability frames already
 * swallow a 1-HP fire tick within 10 ticks of the hit) and the probe settles for a few ticks
 * to include same-hit components (a ghast fireball's impact plus its explosion). Owner: validate.
 */
final class HitProbe {
    private float before;
    private int firstHitTick = -1;
    private float afterFirst;
    private boolean wasOnFire;
    private final int settleTicks;

    HitProbe(int settleTicks) {
        this.settleTicks = settleTicks;
    }

    void arm(ServerPlayerEntity p) {
        p.timeUntilRegen = 0;
        p.extinguish();
        before = Lab.hp(p);
        firstHitTick = -1;
        wasOnFire = false;
    }

    /** @return true once the hit has been measured (call {@link #result} then). */
    boolean poll(ServerPlayerEntity p, int t) {
        if (firstHitTick < 0) {
            if (Lab.hp(p) < before) {
                firstHitTick = t;
                afterFirst = Lab.hp(p);
                wasOnFire = p.isOnFire();
                p.extinguish();
                p.setFireTicks(0);
            }
            return false;
        }
        p.extinguish();
        p.setFireTicks(0);
        return t - firstHitTick >= settleTicks;
    }

    boolean hit() {
        return firstHitTick >= 0;
    }

    JsonObject result(ServerPlayerEntity p) {
        return Json.obj(
                "damage", Math.round((before - Lab.hp(p)) * 1000.0) / 1000.0,
                "first_hit_damage", Math.round((before - afterFirst) * 1000.0) / 1000.0,
                "ticks_to_hit", firstHitTick,
                "set_on_fire", wasOnFire,
                "health_before", before);
    }

    static JsonObject miss(int ticks) {
        return Json.obj("damage", null, "reason", "no hit within " + ticks + " ticks");
    }

    static void reset(ExperimentRun run) {
        ServerPlayerEntity p = run.lab.player();
        if (p != null) Lab.heal(p);
    }
}
