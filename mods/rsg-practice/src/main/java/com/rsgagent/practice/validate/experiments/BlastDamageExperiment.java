package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.Blocks;
import net.minecraft.block.RespawnAnchorBlock;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.LivingEntity;
import net.minecraft.entity.damage.DamageSource;
import net.minecraft.entity.decoration.EndCrystalEntity;
import net.minecraft.entity.mob.HuskEntity;
import net.minecraft.item.ItemStack;
import net.minecraft.item.Items;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.Hand;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Direction;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.Difficulty;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * V02 {@code blast_damage}: bed (Nether, End), respawn anchor (Overworld) and End crystal blasts
 * against a subject at 0-6 blocks, with and without a raised shield, with and without an
 * obsidian column between. Fully automatic.
 *
 * <p>Subjects: the real player (survival, no armour, Health Boost) for unshielded samples, and a
 * proxy husk ({@link Support#proxy}) for shielded and comparison samples, because a server-forced
 * shield on a real client is released by the client within a tick. The proxy receives the raw
 * explosion damage; {@code easy_equivalent} applies the player's Easy scaling. Every sample also
 * records the vanilla calculator's prediction ({@link Support#explosionRaw}) so Python can apply
 * the "within 1 HP" pass criterion.
 *
 * <p>Detonation is synchronous (the vanilla use/damage path runs inside the step), so the health
 * delta read right after it is the blast damage alone. Owner: validate.
 */
public final class BlastDamageExperiment extends StagedExperiment {
    private static final class Config {
        String source;
        double distance;
        boolean shield;
        String cover;
        String subject;
        int repeat;

        JsonObject json() {
            return Json.obj("source", source, "distance", distance, "shield", shield, "cover", cover, "subject", subject, "repeat", repeat);
        }
    }

    private final Map<String, BlockPos> arenas = new LinkedHashMap<>();

    @Override
    protected void plan(ExperimentRun run) {
        Difficulty diff = Lab.difficulty(run.pStr("difficulty", "easy"));
        run.lab.setDifficulty(diff);
        String shieldSubject = run.pStr("shield_subject", "proxy");
        boolean proxyUnshielded = run.pBool("proxy_unshielded", true);
        List<Config> configs = new ArrayList<>();
        for (String source : run.pStrings("sources", "bed_nether", "bed_end", "respawn_anchor_overworld", "end_crystal")) {
            for (double d : run.pDoubles("distances", 0, 1, 2, 3, 4, 6)) {
                for (boolean shield : run.pBools("shield", false, true)) {
                    for (String cover : run.pStrings("cover", "none", "obsidian")) {
                        List<String> subjects = new ArrayList<>();
                        if (shield) subjects.add(shieldSubject);
                        else {
                            subjects.add("player");
                            if (proxyUnshielded) subjects.add("proxy");
                        }
                        for (String subject : subjects) {
                            for (int r = 0; r < run.pInt("repeats", 5); r++) {
                                Config c = new Config();
                                c.source = source;
                                c.distance = d;
                                c.shield = shield;
                                c.cover = cover;
                                c.subject = subject;
                                c.repeat = r;
                                configs.add(c);
                            }
                        }
                    }
                }
            }
        }
        for (Config c : configs) addSample(run, c, diff);
    }

    private static String dimensionFor(ExperimentRun run, String source) {
        switch (source) {
            case "bed_nether":
                return "the_nether";
            case "bed_end":
                return "the_end";
            case "respawn_anchor_overworld":
                return "overworld";
            default:
                return run.pStr("crystal_dimension", "the_end");
        }
    }

    private BlockPos arena(ExperimentRun run, ServerWorld w) {
        String key = Lab.dimensionId(w);
        BlockPos o = arenas.get(key);
        if (o == null) {
            o = run.lab.arenaOrigin(w);
            arenas.put(key, o);
        }
        run.lab.platform(w, o, 16, 9, Blocks.OBSIDIAN.getDefaultState());
        return o;
    }

    private void addSample(ExperimentRun run, Config c, Difficulty diff) {
        final Object[] st = new Object[6]; // world, center block, subject, hpBefore, center vec, power
        step("setup " + c.source + " d=" + c.distance + " shield=" + c.shield + " cover=" + c.cover + " " + c.subject, (r, t) -> {
            ServerWorld w = r.lab.world(dimensionFor(r, c.source));
            BlockPos o = arena(r, w);
            ServerPlayerEntity p = r.lab.requirePlayer();
            boolean crystal = c.source.equals("end_crystal");
            if (crystal && c.distance < 1) {
                r.sample(c.json(), Json.obj("reason", "subject would overlap the crystal"), "skipped");
                return SKIP;
            }
            if (c.cover.equals("obsidian") && c.distance < 2) {
                r.sample(c.json(), Json.obj("reason", "no room for a cover block below 2 blocks"), "skipped");
                return SKIP;
            }
            BlockPos center = o; // explosion block (bed head / anchor / crystal base)
            double topY = o.getY();
            Vec3d centerVec;
            float power;
            if (c.source.startsWith("bed")) {
                Support.placeBed(r.lab, w, center, Direction.SOUTH);
                centerVec = Vec3d.ofCenter(center);
                power = 5.0F;
                topY = o.getY() + 0.5625;
            } else if (c.source.startsWith("respawn_anchor")) {
                r.lab.set(w, center, Blocks.RESPAWN_ANCHOR.getDefaultState().with(RespawnAnchorBlock.CHARGES, 1));
                centerVec = Vec3d.ofCenter(center);
                power = 5.0F;
                topY = o.getY() + 1.0;
            } else {
                EndCrystalEntity e = r.lab.spawn(w, EntityType.END_CRYSTAL, new Vec3d(center.getX() + 0.5, center.getY(), center.getZ() + 0.5), 0, x -> x.setShowBottom(false));
                centerVec = e.getPos();
                power = 6.0F;
                st[5] = e;
            }
            if (c.cover.equals("obsidian")) {
                int cx = center.getX() + (int) Math.floor(c.distance / 2.0);
                r.lab.set(w, new BlockPos(cx, center.getY(), center.getZ()), Blocks.OBSIDIAN.getDefaultState());
                r.lab.set(w, new BlockPos(cx, center.getY() + 1, center.getZ()), Blocks.OBSIDIAN.getDefaultState());
            }
            Vec3d subjectPos = c.distance < 1
                    ? new Vec3d(center.getX() + 0.5, topY, center.getZ() + 0.5)
                    : new Vec3d(center.getX() + 0.5 + c.distance, o.getY(), center.getZ() + 0.5);
            float yaw = Lab.yawTowards(subjectPos, centerVec);
            LivingEntity subject;
            r.lab.prepareSubject(p, Support.extraHp(r), true);
            if (c.subject.equals("player")) {
                Lab.teleport(p, w, subjectPos, yaw, 0.0F);
                if (c.shield) {
                    p.equipStack(net.minecraft.entity.EquipmentSlot.OFFHAND, new ItemStack(Items.SHIELD));
                    p.setCurrentHand(Hand.OFF_HAND);
                }
                subject = p;
            } else {
                Lab.teleport(p, w, new Vec3d(o.getX() - 13.5, o.getY(), o.getZ() - 13.5), yaw, 0.0F);
                subject = Support.proxy(r.lab, w, subjectPos, yaw, c.shield);
            }
            st[0] = w;
            st[1] = center;
            st[2] = subject;
            st[4] = centerVec;
            st[3] = power;
            return 1;
        });
        step("raise and detonate", (r, t) -> {
            if (st[0] == null) return 0; // skipped
            ServerWorld w = (ServerWorld) st[0];
            LivingEntity subject = (LivingEntity) st[2];
            if (subject instanceof ServerPlayerEntity) subject = r.lab.requirePlayer();
            if (c.shield) {
                if (!subject.isBlocking()) {
                    if (subject instanceof ServerPlayerEntity && !subject.isUsingItem()) subject.setCurrentHand(Hand.OFF_HAND);
                    if (t < 20) return AGAIN;
                    r.sample(c.json(), Json.obj("reason", "shield not raised after 20 ticks (a real client releases a server-forced use)",
                            "subject_type", subject instanceof ServerPlayerEntity ? "player" : "proxy"), "invalid");
                    cleanupSample(r, w);
                    return 2;
                }
            } else if (t < 5) {
                return AGAIN; // let the client settle at the teleport target
            }
            subject.timeUntilRegen = 0;
            Vec3d centerVec = (Vec3d) st[4];
            float power = (Float) st[3];
            float before = Lab.hp(subject);
            boolean blocking = subject.isBlocking();
            Vec3d subjectPosAt = subject.getPos();
            BlockPos center = (BlockPos) st[1];
            r.lab.remember(w, center);
            r.lab.remember(w, center.north());
            ServerPlayerEntity p = r.lab.requirePlayer();
            p.setStackInHand(Hand.MAIN_HAND, ItemStack.EMPTY);
            if (c.source.startsWith("bed") || c.source.startsWith("respawn_anchor")) {
                Support.use(p, w, center);
            } else {
                ((EndCrystalEntity) st[5]).damage(DamageSource.player(p), 1.0F);
            }
            double lost = Support.lost(subject, before);
            double raw = Support.explosionRaw(centerVec, power, subject);
            Difficulty inForce = r.server.getSaveProperties().getDifficulty();
            JsonObject m = Json.obj(
                    "damage", lost,
                    "subject_type", subject instanceof ServerPlayerEntity ? "player" : "proxy",
                    "blocking_at_detonation", blocking,
                    "shield_blocked", blocking && lost == 0.0,
                    "exposure", Stats.round(Lab.exposure(centerVec, subject)),
                    "center", centerVec,
                    "subject_pos", subjectPosAt,
                    "distance_actual", Stats.round(Math.sqrt(subjectPosAt.squaredDistanceTo(centerVec))),
                    "calc_raw", raw,
                    "calc_player", Support.scaleForPlayer(raw, inForce),
                    "easy_equivalent", subject instanceof ServerPlayerEntity ? lost : Support.scaleForPlayer(lost, Difficulty.EASY),
                    "difficulty", inForce.getName(),
                    "health_after", Lab.hp(subject));
            r.sample(c.json(), m, "ok");
            cleanupSample(r, w);
            return 2;
        });
    }

    /** Marker: the setup step skipped this sample (the next step sees st[0] == null). */
    private static final int SKIP = 0;

    private void cleanupSample(ExperimentRun r, ServerWorld w) {
        BlockPos o = arenas.get(Lab.dimensionId(w));
        if (o != null) {
            r.lab.clearDebris(w, new Box(o.add(-17, -2, -17), o.add(17, 10, 17)));
            for (net.minecraft.entity.Entity e : w.getEntities((net.minecraft.entity.Entity) null, new Box(o.add(-17, -2, -17), o.add(17, 10, 17)),
                    e -> e instanceof HuskEntity || e instanceof EndCrystalEntity)) {
                e.remove();
            }
        }
        ServerPlayerEntity p = r.lab.player();
        if (p != null) {
            p.stopUsingItem();
            p.inventory.clear();
            Lab.heal(p);
        }
    }

    @Override
    protected void summarize(ExperimentRun run) {
        JsonArray table = new JsonArray();
        Map<String, List<JsonObject>> groups = new LinkedHashMap<>();
        for (JsonObject s : Stats.ok(run, null)) {
            JsonObject p = Json.o(s, "params");
            String key = Json.str(p, "source", "") + "|" + Json.d(p, "distance", 0) + "|" + Json.b(p, "shield", false) + "|"
                    + Json.str(p, "cover", "") + "|" + Json.str(p, "subject", "");
            groups.computeIfAbsent(key, k -> new ArrayList<>()).add(s);
        }
        for (Map.Entry<String, List<JsonObject>> g : groups.entrySet()) {
            String[] k = g.getKey().split("\\|");
            table.add(Json.obj("source", k[0], "distance", Double.parseDouble(k[1]), "shield", Boolean.parseBoolean(k[2]),
                    "cover", k[3], "subject", k[4],
                    "damage", Stats.describe(Stats.values(g.getValue(), "damage")),
                    "easy_equivalent", Stats.describe(Stats.values(g.getValue(), "easy_equivalent")),
                    "calc_player", Stats.describe(Stats.values(g.getValue(), "calc_player"))));
        }
        run.summary.add("table", table);
        Boolean bed = shieldBlocks(run, "bed");
        Boolean crystal = shieldBlocks(run, "end_crystal");
        run.summary.add("shield_blocks_bed", Json.of(bed));
        run.summary.add("shield_blocks_crystal", Json.of(crystal));
        if (bed != null) run.measured("shield.blocks_bed_explosion", bed);
        if (crystal != null) run.measured("shield.blocks_crystal_explosion", crystal);
        // Obsidian cover informs V06 (bed.damage_fully_blocked, owned by V06): summary only.
        List<Double> covered = Stats.values(Stats.ok(run, p -> Json.str(p, "source", "").startsWith("bed")
                && "obsidian".equals(Json.str(p, "cover", "")) && "player".equals(Json.str(p, "subject", ""))), "damage");
        run.summary.add("bed_obsidian_cover_player_damage", Stats.describe(covered));
        // Calculator agreement (pass criterion: within 1 HP), player samples only.
        int within = 0, total = 0;
        for (JsonObject s : Stats.ok(run, p -> "player".equals(Json.str(p, "subject", "")))) {
            JsonObject m = Json.o(s, "measured");
            total++;
            if (Math.abs(Json.d(m, "damage", 0) - Json.d(m, "calc_player", 0)) <= 1.0) within++;
        }
        run.summary.add("calculator_within_1hp", Json.obj("within", within, "total", total));
        List<Boolean> checks = new ArrayList<>();
        if (bed != null) checks.add(!bed); // facts_core: shield.blocks_bed_explosion = false
        run.verdict = Support.verdict(checks);
    }

    /** True if shielded samples took no damage where unshielded proxies at the same config did. */
    private static Boolean shieldBlocks(ExperimentRun run, String sourcePrefix) {
        int compared = 0, blocked = 0;
        for (JsonObject s : Stats.ok(run, p -> Json.str(p, "source", "").startsWith(sourcePrefix) && Json.b(p, "shield", false))) {
            JsonObject p = Json.o(s, "params");
            JsonObject m = Json.o(s, "measured");
            if (!Json.b(m, "blocking_at_detonation", false)) continue;
            List<Double> ref = Stats.values(Stats.ok(run, q -> Json.str(q, "source", "").equals(Json.str(p, "source", ""))
                    && Json.d(q, "distance", -1) == Json.d(p, "distance", -2) && !Json.b(q, "shield", true)
                    && Json.str(q, "cover", "").equals(Json.str(p, "cover", "")) && "proxy".equals(Json.str(q, "subject", ""))), "damage");
            Double refMean = Stats.mean(ref);
            if (refMean == null || refMean <= 0.0) continue;
            compared++;
            if (Json.d(m, "damage", 0) == 0.0) blocked++;
        }
        if (compared == 0) return null;
        return blocked * 2 > compared;
    }
}
