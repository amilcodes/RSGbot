package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.entity.boss.dragon.EnderDragonEntity;
import net.minecraft.entity.boss.dragon.EnderDragonFight;
import net.minecraft.entity.boss.dragon.phase.PhaseType;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.structure.StrongholdGenerator;
import net.minecraft.structure.StructurePiece;
import net.minecraft.structure.StructureStart;
import net.minecraft.util.math.BlockBox;
import net.minecraft.util.math.ChunkPos;
import net.minecraft.world.World;
import net.minecraft.world.gen.feature.StructureFeature;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.Deque;
import java.util.List;

/**
 * V16 {@code guide_statements}: three guide claims against generator ground truth. Fully
 * automatic, read-only (no world changes; chunks are only loaded to STRUCTURE_STARTS).
 * <ol>
 *   <li>Stronghold portal room distance: for the {@code strongholds} nearest strongholds, the
 *       portal room's generation depth ({@code StructurePiece#getLength}, the number of pieces
 *       chained from the starter staircase) and a shortest path over face-adjacent piece boxes
 *       (piece types along the path).</li>
 *   <li>Fortress bearings: every Nether fortress start within {@code fortress_radius_chunks} of
 *       0,0, binned into 8 compass sectors, with a chi-square against uniform and the east-west
 *       share.</li>
 *   <li>Dragon perch decisions (optional, {@code dragon_observe_s} &gt; 0 with a live dragon):
 *       phase transitions out of the holding pattern with the alive crystal count.</li>
 * </ol>
 * Work is spread over ticks ({@code chunks_per_tick}). Owner: validate.
 */
public final class GuideStatementsExperiment extends StagedExperiment {
    private static final String[] SECTORS = {"E", "SE", "S", "SW", "W", "NW", "N", "NE"};

    @Override
    public boolean needsPlayer() {
        return false;
    }

    @Override
    protected void plan(ExperimentRun run) throws Exception {
        ServerWorld ow = run.server.getOverworld();
        List<ChunkPos> all = Structures.strongholdChunks(ow);
        all.sort(Comparator.comparingDouble(c -> (double) c.x * c.x + (double) c.z * c.z));
        List<ChunkPos> strongholds = all.subList(0, Math.min(all.size(), run.pInt("strongholds", 50)));
        int perTick = Math.max(1, run.pInt("chunks_per_tick", 8));
        int[] si = {0};
        step("strongholds", (r, t) -> {
            for (int k = 0; k < Math.max(1, perTick / 4) && si[0] < strongholds.size(); k++, si[0]++) measureStronghold(r, ow, strongholds.get(si[0]));
            return si[0] < strongholds.size() ? AGAIN : 0;
        });
        ServerWorld nether = run.server.getWorld(World.NETHER);
        if (nether != null) {
            List<ChunkPos> cands = Structures.candidates(nether, StructureFeature.FORTRESS, 0, 0, run.pInt("fortress_radius_chunks", 256));
            int[] fi = {0};
            int[] counts = new int[9]; // 8 sectors + bastion count
            step("fortresses", (r, t) -> {
                for (int k = 0; k < perTick && fi[0] < cands.size(); k++, fi[0]++) {
                    ChunkPos cp = cands.get(fi[0]);
                    StructureStart<?> f = Structures.start(nether, StructureFeature.FORTRESS, cp);
                    if (f == null) {
                        if (Structures.start(nether, StructureFeature.BASTION_REMNANT, cp) != null) counts[8]++;
                        continue;
                    }
                    BlockBox b = f.getBoundingBox();
                    double x = (b.minX + b.maxX) / 2.0, z = (b.minZ + b.maxZ) / 2.0;
                    double bearing = Math.toDegrees(Math.atan2(z, x)); // 0 = east (+X), 90 = south (+Z)
                    int sector = (int) Math.floor(((bearing + 360.0 + 22.5) % 360.0) / 45.0);
                    counts[sector]++;
                    r.sample(Json.obj("kind", "fortress", "chunk", new int[] {cp.x, cp.z}),
                            Json.obj("center", new double[] {x, z}, "distance", Stats.round(Math.sqrt(x * x + z * z)),
                                    "bearing_deg", Stats.round(bearing), "sector", SECTORS[sector], "east_west", Math.abs(x) > Math.abs(z)), "ok");
                }
                if (fi[0] < cands.size()) return AGAIN;
                summarizeFortresses(r, counts, cands.size());
                return 0;
            });
        } else {
            run.note("the Nether is not loaded: fortress bearings skipped");
        }
        int observe = run.pInt("dragon_observe_s", 0) * 20;
        if (observe > 0) {
            String[] last = {null};
            step("dragon decisions", (r, t) -> {
                ServerWorld end = r.server.getWorld(World.END);
                List<EnderDragonEntity> dragons = end == null ? new ArrayList<>() : end.getAliveEnderDragons();
                if (dragons.isEmpty()) {
                    if (t == 0) r.note("no live dragon: perch observation skipped");
                    return 0;
                }
                EnderDragonEntity d = dragons.get(0);
                PhaseType<?> type = d.getPhaseManager().getCurrent().getType();
                String now = type.toString();
                if (last[0] != null && !last[0].equals(now)) {
                    EnderDragonFight fight = end.getEnderDragonFight();
                    ServerPlayerEntity p = r.lab.player();
                    double pd = p == null || p.world != end ? -1 : Math.sqrt(p.getX() * p.getX() + p.getZ() * p.getZ());
                    r.sample(Json.obj("kind", "dragon_phase"), Json.obj("from", last[0], "to", now,
                            "crystals_alive", fight == null ? null : fight.getAliveEndCrystals(),
                            "player_distance_to_fountain", pd < 0 ? null : Stats.round(pd),
                            "dragon_pos", d.getPos()), "ok");
                }
                last[0] = now;
                return t < observe ? AGAIN : 0;
            });
        }
    }

    private void measureStronghold(ExperimentRun r, ServerWorld ow, ChunkPos cp) {
        StructureStart<?> s = Structures.start(ow, StructureFeature.STRONGHOLD, cp);
        JsonObject params = Json.obj("kind", "stronghold", "chunk", new int[] {cp.x, cp.z});
        if (s == null) {
            r.sample(params, Json.obj("reason", "no stronghold start at this chunk"), "error");
            return;
        }
        List<StructurePiece> pieces = s.getChildren();
        int startIdx = -1, roomIdx = -1;
        for (int i = 0; i < pieces.size(); i++) {
            if (pieces.get(i) instanceof StrongholdGenerator.Start) startIdx = i;
            if (pieces.get(i) instanceof StrongholdGenerator.PortalRoom) roomIdx = i;
        }
        if (startIdx < 0 || roomIdx < 0) {
            r.sample(params, Json.obj("reason", "start or portal room piece missing", "pieces", pieces.size()), "error");
            return;
        }
        int[] prev = new int[pieces.size()];
        Arrays.fill(prev, -2);
        Deque<Integer> q = new ArrayDeque<>();
        q.add(startIdx);
        prev[startIdx] = -1;
        while (!q.isEmpty()) {
            int a = q.poll();
            if (a == roomIdx) break;
            for (int b = 0; b < pieces.size(); b++) {
                if (prev[b] != -2) continue;
                if (Structures.touching(pieces.get(a).getBoundingBox(), pieces.get(b).getBoundingBox())) {
                    prev[b] = a;
                    q.add(b);
                }
            }
        }
        JsonArray path = new JsonArray();
        int hops = -1;
        if (prev[roomIdx] != -2) {
            List<String> names = new ArrayList<>();
            for (int at = roomIdx; at != -1; at = prev[at]) names.add(0, pieces.get(at).getClass().getSimpleName());
            for (String n : names) path.add(n);
            hops = names.size() - 1;
        }
        BlockBox room = pieces.get(roomIdx).getBoundingBox();
        BlockBox start = pieces.get(startIdx).getBoundingBox();
        r.sample(params, Json.obj(
                "portal_room_depth", pieces.get(roomIdx).getLength(),
                "bfs_hops", hops < 0 ? null : hops,
                "bfs_path", path,
                "pieces", pieces.size(),
                "start_box", Structures.box(start),
                "portal_room_box", Structures.box(room),
                "distance_from_origin", Stats.round(Math.sqrt((double) (cp.x << 4) * (cp.x << 4) + (double) (cp.z << 4) * (cp.z << 4)))), "ok");
    }

    private void summarizeFortresses(ExperimentRun r, int[] counts, int candidates) {
        int n = 0;
        for (int i = 0; i < 8; i++) n += counts[i];
        JsonObject sectors = new JsonObject();
        double chi2 = 0;
        int ew = 0;
        for (int i = 0; i < 8; i++) {
            sectors.addProperty(SECTORS[i], counts[i]);
            double e = n / 8.0;
            if (e > 0) chi2 += (counts[i] - e) * (counts[i] - e) / e;
        }
        for (JsonObject s : Stats.ok(r, p -> "fortress".equals(Json.str(p, "kind", "")))) {
            if (Json.b(Json.o(s, "measured"), "east_west", false)) ew++;
        }
        r.summary.add("fortress_sectors", sectors);
        r.summary.addProperty("fortresses", n);
        r.summary.addProperty("bastions_at_candidates", counts[8]);
        r.summary.addProperty("candidate_regions", candidates);
        r.summary.addProperty("chi2_uniform_8_sectors", Stats.round(chi2));
        r.summary.addProperty("chi2_critical_p05_df7", 14.067);
        r.summary.addProperty("east_west_share", n == 0 ? 0 : Stats.round(ew / (double) n));
    }

    @Override
    protected void summarize(ExperimentRun run) {
        List<JsonObject> sh = Stats.ok(run, p -> "stronghold".equals(Json.str(p, "kind", "")));
        List<Boolean> checks = new ArrayList<>();
        if (!sh.isEmpty()) {
            List<Double> depth = Stats.values(sh, "portal_room_depth");
            List<Double> hops = Stats.values(sh, "bfs_hops");
            int eq6 = 0, within10 = 0;
            double min = Double.MAX_VALUE;
            for (double d : depth) {
                if (d == 6) eq6++;
                if (d <= 10) within10++;
                min = Math.min(min, d);
            }
            run.summary.add("portal_room_depth", Stats.describe(depth));
            run.summary.add("bfs_hops", Stats.describe(hops));
            JsonObject m = Json.obj("n", depth.size(), "min_depth", min, "exactly_6_pct", Stats.round(100.0 * eq6 / depth.size()),
                    "within_10_pct", Stats.round(100.0 * within10 / depth.size()), "never_within_5", min > 5,
                    "measure", "generation depth of the portal room piece (pieces chained from the starter staircase)");
            run.measured("stronghold.portal_room_distance", m);
            checks.add(min > 5); // facts_core: never within 5
        }
        if (run.summary.has("fortresses") && run.summary.get("fortresses").getAsInt() > 0) {
            double chi2 = run.summary.get("chi2_uniform_8_sectors").getAsDouble();
            boolean independent = chi2 < 14.067;
            run.measured("nether.fortress_generation_direction_independent", Json.obj("independent", independent,
                    "chi2", chi2, "sectors", run.summary.get("fortress_sectors"), "east_west_share", run.summary.get("east_west_share"),
                    "n", run.summary.get("fortresses")));
            checks.add(independent); // facts_core value: true
        }
        List<JsonObject> dragon = Stats.ok(run, p -> "dragon_phase".equals(Json.str(p, "kind", "")));
        if (!dragon.isEmpty()) {
            int landing = 0, strafe = 0, fromHolding = 0;
            for (JsonObject s : dragon) {
                JsonObject m = Json.o(s, "measured");
                String from = Json.str(m, "from", ""), to = Json.str(m, "to", "");
                if (from.contains("HoldingPattern")) {
                    fromHolding++;
                    if (to.contains("LandingApproach")) landing++;
                    if (to.contains("StrafePlayer")) strafe++;
                }
            }
            run.measured("dragon.perch_probability", Json.obj("holding_exits", fromHolding, "to_landing_approach", landing,
                    "to_strafe", strafe, "transitions", dragon.size()));
        }
        run.verdict = Support.verdict(checks);
    }
}
