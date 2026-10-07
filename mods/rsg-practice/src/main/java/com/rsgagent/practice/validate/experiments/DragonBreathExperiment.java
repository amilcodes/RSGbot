package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.Blocks;
import net.minecraft.entity.AreaEffectCloudEntity;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.boss.dragon.EnderDragonEntity;
import net.minecraft.entity.boss.dragon.phase.PhaseType;
import net.minecraft.entity.effect.StatusEffectInstance;
import net.minecraft.entity.effect.StatusEffects;
import net.minecraft.particle.ParticleTypes;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.World;

import java.util.ArrayList;
import java.util.List;

/**
 * V05 {@code dragon_breath}: damage per second inside dragon breath, the cloud radius over time
 * and its lifetime. Fully automatic.
 *
 * <p>{@code mode: "synthetic"} spawns the two vanilla 1.16.1 breath clouds with their exact
 * parameters: {@code sitting_flaming} (SittingFlamingPhase: radius 5, duration 200, Instant
 * Damage I) and {@code fireball} (DragonFireballEntity impact: radius 3 growing to 7 over 600
 * ticks, Instant Damage II). {@code mode: "perch"} (default in the catalogue) uses a live dragon:
 * forces LANDING_APPROACH, waits until it sits, forces SITTING_FLAMING and measures the cloud it
 * breathes; without a live dragon (or on timeout) it falls back to synthetic and notes it. The
 * player stands at the cloud centre for {@code exposure_s}, then steps out while the cloud is
 * tracked until it disappears. Owner: validate.
 */
public final class DragonBreathExperiment extends StagedExperiment {
    private static final int PLATFORM_RADIUS = 14;
    private ServerWorld end;
    private BlockPos origin;

    @Override
    protected void plan(ExperimentRun run) {
        end = run.lab.world(World.END);
        run.lab.setDifficulty(Lab.difficulty(run.pStr("difficulty", "easy")));
        origin = run.lab.arenaOrigin(end);
        String mode = run.pStr("mode", "perch");
        int samples = run.pInt("samples", 3);
        List<String> clouds = run.pStrings("clouds", "sitting_flaming", "fireball");
        if (mode.equals("perch")) {
            for (int i = 0; i < samples; i++) addPerch(run, i);
        } else {
            for (String c : clouds) for (int i = 0; i < samples; i++) addSynthetic(run, c, i);
        }
    }

    private AreaEffectCloudEntity spawnCloud(ExperimentRun r, String kind, Vec3d at, EnderDragonEntity owner) {
        return r.lab.spawn(end, EntityType.AREA_EFFECT_CLOUD, at, 0.0F, c -> {
            if (owner != null) c.setOwner(owner);
            c.setParticleType(ParticleTypes.DRAGON_BREATH);
            if (kind.equals("fireball")) {
                c.setRadius(3.0F);
                c.setDuration(600);
                c.setRadiusGrowth((7.0F - c.getRadius()) / (float) c.getDuration());
                c.addEffect(new StatusEffectInstance(StatusEffects.INSTANT_DAMAGE, 1, 1));
            } else {
                c.setRadius(5.0F);
                c.setDuration(200);
                c.addEffect(new StatusEffectInstance(StatusEffects.INSTANT_DAMAGE));
            }
        });
    }

    private void addSynthetic(ExperimentRun run, String kind, int i) {
        JsonObject params = Json.obj("mode", "synthetic", "cloud", kind, "sample", i);
        AreaEffectCloudEntity[] cloud = new AreaEffectCloudEntity[1];
        action("spawn " + kind + " cloud #" + i, 1, r -> {
            r.lab.platform(end, origin, PLATFORM_RADIUS, 6, Blocks.OBSIDIAN.getDefaultState());
            ServerPlayerEntity p = r.lab.requirePlayer();
            r.lab.prepareSubject(p, Support.extraHp(r), true);
            Vec3d c = Vec3d.ofBottomCenter(origin);
            Lab.teleport(p, end, c, 0.0F, 60.0F);
            cloud[0] = spawnCloud(r, kind, c, null);
        });
        step("measure " + kind + " #" + i, measure(params, cloud, false));
    }

    private void addPerch(ExperimentRun run, int i) {
        JsonObject params = Json.obj("mode", "perch", "cloud", "sitting_flaming", "sample", i);
        AreaEffectCloudEntity[] cloud = new AreaEffectCloudEntity[1];
        boolean[] synthetic = {false};
        step("perch dragon #" + i, (r, t) -> {
            List<EnderDragonEntity> ds = end.getAliveEnderDragons();
            if (ds.isEmpty()) {
                if (i == 0) r.note("perch mode: no live dragon in the End; used the synthetic sitting_flaming cloud");
                synthetic[0] = true;
                return 0;
            }
            EnderDragonEntity d = ds.get(0);
            ServerPlayerEntity p = r.lab.requirePlayer();
            if (t == 0) {
                r.lab.prepareSubject(p, Support.extraHp(r), true);
                Lab.teleport(p, end, new Vec3d(0.5, end.getTopPosition(net.minecraft.world.Heightmap.Type.MOTION_BLOCKING, new BlockPos(0, 0, 12)).getY(), 12.5), 180.0F, 0.0F);
                d.getPhaseManager().setPhase(PhaseType.LANDING_APPROACH);
            }
            String phase = d.getPhaseManager().getCurrent().getType().toString();
            if (phase.startsWith("Sitting")) {
                d.getPhaseManager().setPhase(PhaseType.SITTING_FLAMING);
                return 0;
            }
            if (t > 20 * r.pInt("perch_timeout_s", 90)) {
                r.note("perch mode: dragon did not land within the timeout; used the synthetic cloud");
                synthetic[0] = true;
                return 0;
            }
            return AGAIN;
        });
        step("await breath #" + i, (r, t) -> {
            if (synthetic[0]) {
                r.lab.platform(end, origin, PLATFORM_RADIUS, 6, Blocks.OBSIDIAN.getDefaultState());
                ServerPlayerEntity p = r.lab.requirePlayer();
                r.lab.prepareSubject(p, Support.extraHp(r), true);
                Vec3d c = Vec3d.ofBottomCenter(origin);
                Lab.teleport(p, end, c, 0.0F, 60.0F);
                cloud[0] = spawnCloud(r, "sitting_flaming", c, null);
                params.addProperty("mode", "perch_fallback_synthetic");
                return 1;
            }
            EnderDragonEntity d = end.getAliveEnderDragons().isEmpty() ? null : end.getAliveEnderDragons().get(0);
            if (d != null) {
                for (AreaEffectCloudEntity c : end.getEntities(EntityType.AREA_EFFECT_CLOUD, new Box(d.getBlockPos()).expand(16), x -> x.getOwner() == d)) {
                    cloud[0] = r.lab.track(c);
                    ServerPlayerEntity p = r.lab.requirePlayer();
                    Lab.heal(p);
                    Lab.teleport(p, end, c.getPos(), 0.0F, 60.0F);
                    return 1;
                }
            }
            if (t > 100) {
                r.sample(params, Json.obj("reason", "no breath cloud appeared"), "error");
                synthetic[0] = true;
                return 0;
            }
            return AGAIN;
        });
        Step m = measure(params, cloud, true);
        step("measure perch #" + i, (r, t) -> cloud[0] == null ? 0 : m.run(r, t));
    }

    /** Player stands in the cloud for exposure_s; then the cloud is followed until it is gone. */
    private Step measure(JsonObject params, AreaEffectCloudEntity[] cloud, boolean perch) {
        float[] last = new float[1];
        double[] lost = {0};
        int[] hits = {0};
        int[] firstHit = {-1};
        int[] inCloudTicks = {0};
        JsonArray applications = new JsonArray();
        JsonArray radius = new JsonArray();
        return (r, t) -> {
            ServerPlayerEntity p = r.lab.requirePlayer();
            AreaEffectCloudEntity c = cloud[0];
            int exposure = r.pInt("exposure_s", 6) * 20;
            if (t == 0) {
                p.timeUntilRegen = 0;
                last[0] = Lab.hp(p);
            }
            if (t <= exposure && !c.removed) {
                inCloudTicks[0]++;
                if (t % 5 == 0 && p.squaredDistanceTo(c) > 0.25) Lab.teleport(p, end, c.getPos(), 0.0F, 60.0F);
                float hp = Lab.hp(p);
                if (hp < last[0]) {
                    hits[0]++;
                    if (firstHit[0] < 0) firstHit[0] = t;
                    lost[0] += last[0] - hp;
                    applications.add(Json.obj("tick", t, "amount", Stats.round(last[0] - hp)));
                }
                last[0] = hp;
            } else if (t == exposure + 1) {
                // step out of the cloud but stay on the platform (radius + 6 used to land past its edge: the subject
                // fell into the void, the End stopped ticking and every later sample read an unticked cloud)
                Lab.teleport(p, end, c.getPos().add(Math.min(c.getRadius() + 3.0, PLATFORM_RADIUS - 2.0), 0, 0), 0.0F, 30.0F);
                Lab.heal(p);
            }
            if (t % 20 == 0 && !c.removed) radius.add(Json.obj("tick", t, "radius", Stats.round(c.getRadius()), "age", c.age));
            if (!c.removed && t < r.pInt("track_limit_s", 40) * 20) return AGAIN;
            double secondsExposed = Math.max(1, inCloudTicks[0] - Math.max(0, firstHit[0])) / 20.0;
            r.sample(params, Json.obj(
                    "damage", Stats.round(lost[0]),
                    "hits", hits[0],
                    "applications", applications,
                    "first_hit_tick", firstHit[0] < 0 ? null : firstHit[0],
                    "exposure_ticks", inCloudTicks[0],
                    "hp_per_s", firstHit[0] < 0 ? 0.0 : Stats.round(lost[0] / secondsExposed),
                    "hp_per_application", hits[0] == 0 ? null : Stats.round(lost[0] / hits[0]),
                    "radius_over_time", radius,
                    "lifetime_ticks", c.removed ? t : null,
                    "perch", perch), "ok");
            r.lab.discard(c);
            HitProbe.reset(r);
            return 10;
        };
    }

    @Override
    protected void summarize(ExperimentRun run) {
        JsonObject per = new JsonObject();
        Double sittingRate = null;
        for (String kind : new String[] {"sitting_flaming", "fireball"}) {
            List<JsonObject> s = Stats.ok(run, p -> kind.equals(Json.str(p, "cloud", "")));
            if (s.isEmpty()) continue;
            List<Double> rate = Stats.values(s, "hp_per_s");
            per.add(kind, Json.obj("hp_per_s", Stats.describe(rate), "hp_per_application", Stats.describe(Stats.values(s, "hp_per_application")),
                    "lifetime_ticks", Stats.describe(Stats.values(s, "lifetime_ticks"))));
            if (kind.equals("sitting_flaming")) sittingRate = Stats.mean(rate);
        }
        run.summary.add("clouds", per);
        if (per.entrySet().isEmpty()) return;
        run.measured("dragon.breath_damage_per_second", per);
        List<Boolean> checks = new ArrayList<>();
        if (sittingRate != null) checks.add(Math.abs(sittingRate - 6.0) < 0.75); // facts_core value 6 hp/s (perched breath)
        run.verdict = Support.verdict(checks);
    }
}
