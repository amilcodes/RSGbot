package com.rsgagent.practice.scenario;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.mojang.brigadier.exceptions.CommandSyntaxException;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.Channel;
import com.rsgagent.practice.core.api.PracticeEvents;
import com.rsgagent.practice.core.api.Streams;
import net.minecraft.entity.effect.StatusEffect;
import net.minecraft.entity.effect.StatusEffectInstance;
import net.minecraft.item.Item;
import net.minecraft.item.ItemStack;
import net.minecraft.item.Items;
import net.minecraft.nbt.StringNbtReader;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.stat.Stats;
import net.minecraft.util.Identifier;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;
import net.minecraft.world.Difficulty;
import net.minecraft.world.GameMode;

import java.io.IOException;
import java.nio.file.Path;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TimeZone;

/**
 * Starts, scores and stops scenario runs. Server thread only. Owner: scenario.
 *
 * <p>{@link #start}: check the MUTATE gate; stop any active run ({@code aborted}); set difficulty
 * (unlocked), time of day (keeping the day count, like {@code /time set}), weather; reset the player
 * (health, food, saturation, fire, effects, gamemode, velocity, fall distance); clear the inventory and
 * apply the kit; apply effects; run the procedure. Procedures may queue deferred steps; when the queue
 * is empty the run is recorded ({@code scenario-record@1}), {@code noteFeatureUsed} is called,
 * {@code scenario_started} is published and the clock starts.
 *
 * <p>Scoring: event predicates listen to {@link PracticeEvents}; all predicates are re-checked every
 * 20 server ticks (and the fail predicates after every relevant event). Any fail predicate ends the run
 * as {@code failure}; all success predicates together end it as {@code success}; {@code time_limit_s}
 * seconds of server ticks end it as {@code timeout}. The record is written to
 * {@code <output>/scenarios/<run_id>.json} at start and finish.
 */
public final class ScenarioRunner {
    private ScenarioRun active;
    private ScenarioRun last;
    private final List<ScenarioPredicate> success = new ArrayList<>();
    private final List<ScenarioPredicate> fail = new ArrayList<>();
    private JsonObject stats = new JsonObject();
    private PracticeContext ctx;
    private ScenarioRegistry registry;
    private boolean checkFailSoon;

    void bind(PracticeContext ctx, ScenarioRegistry registry) {
        this.ctx = ctx;
        this.registry = registry;
    }

    public ScenarioRun active() {
        return active;
    }

    /** The most recent run (active or finished), or null. */
    public ScenarioRun last() {
        return last;
    }

    // --- start ----------------------------------------------------------------------------------

    public ScenarioRun start(MinecraftServer server, ServerPlayerEntity player, ScenarioDefinition def,
                             int variant, String kitOverride, JsonObject paramOverrides) {
        if (!server.isOnThread()) throw new IllegalStateException("ScenarioRunner.start off the server thread");
        String refusal = SafetyGate.refusal(SafetyGate.Level.MUTATE, server);
        if (refusal != null) throw new ScenarioException(refusal, SafetyGate.explain(refusal));
        if (player == null) throw new ScenarioException("conflict", "no player to put in the scenario");
        if (!player.isAlive() || player.removed) throw new ScenarioException("conflict", "the player is dead; respawn first");
        if (def == null) throw ScenarioException.bad("unknown scenario");
        if (variant < 0) throw ScenarioException.bad("variant must be >= 0");
        if (def.variants > 0 && variant >= def.variants) {
            ModInfo.LOG.info("[rsg-practice] scenario {} variant {} beyond the {} catalogued variants (allowed; procedures are deterministic per variant)",
                    def.id, variant, def.variants);
        }
        if (active != null) stop("replaced by " + def.id);

        String kitId = kitOverride != null ? kitOverride : def.kit;
        KitPreset kit = kitId == null || kitId.equals("none") ? null : registry.kit(kitId);
        if (kitId != null && !kitId.equals("none") && kit == null) throw ScenarioException.bad("unknown kit '" + kitId + "'");

        JsonObject params = new JsonObject();
        if (def.params != null) for (Map.Entry<String, JsonElement> e : def.params.entrySet()) params.add(e.getKey(), e.getValue());
        if (paramOverrides != null) for (Map.Entry<String, JsonElement> e : paramOverrides.entrySet()) params.add(e.getKey(), e.getValue());

        String runId = "sc-" + stamp() + "-" + def.id + "-v" + variant;
        ScenarioRun run = new ScenarioRun(runId, def, variant, kitId == null ? "none" : kitId, params, server, player);

        // Record the feature in the world marker BEFORE changing anything: a setup that fails
        // half-way has still changed the world and the player.
        if (ctx != null) ctx.noteFeatureUsed(server, "scenario", def.id + " v" + variant);

        // World state.
        Difficulty diff = Difficulty.byName(def.difficulty == null ? "easy" : def.difficulty.toLowerCase(Locale.ROOT));
        if (diff == null) diff = Difficulty.EASY;
        server.setDifficultyLocked(false);
        server.setDifficulty(diff, true);
        if (def.dayTime != null) setTimeOfDay(server, def.dayTime);
        applyWeather(server, def.weather);

        // Player state.
        resetPlayer(player, def.player);
        if (def.player == null || def.player.clearInventory) player.inventory.clear();
        if (kit != null) applyKit(player, kit, false);
        for (ScenarioDefinition.Effect ef : def.effects) {
            StatusEffect se = Registry.STATUS_EFFECT.get(new Identifier(ef.id));
            if (se == null) throw ScenarioException.bad("unknown effect " + ef.id);
            player.addStatusEffect(new StatusEffectInstance(se, ef.seconds * 20, ef.amplifier));
        }

        // Procedure.
        ScenarioProcedure proc = Procedures.get(def.procedure == null ? "static" : def.procedure);
        if (proc == null) throw ScenarioException.bad("scenario " + def.id + " names unknown procedure '" + def.procedure + "'");
        active = run;
        last = run;
        success.clear();
        fail.clear();
        for (JsonObject o : def.success) success.add(new ScenarioPredicate(o));
        for (JsonObject o : def.fail) fail.add(new ScenarioPredicate(o));
        stats = Json.obj("deaths", 0, "damage_taken", 0.0, "events", new JsonObject());
        buildRecord(run);
        try {
            proc.setup(run);
        } catch (ScenarioException e) {
            setupFailed(run, e);
            throw e;
        } catch (Exception e) {
            ModInfo.LOG.error("[rsg-practice] scenario {} setup failed", def.id, e);
            ScenarioException se = new ScenarioException("internal", def.id + " setup failed: " + e);
            setupFailed(run, se);
            throw se;
        }
        if (run.pending.isEmpty()) completeSetup(run);
        return run;
    }

    /** Restarts the last run with the same id, variant, kit and params. */
    public ScenarioRun reset(MinecraftServer server) {
        ScenarioRun r = active != null ? active : last;
        if (r == null) throw new ScenarioException("conflict", "no scenario to reset");
        ScenarioDefinition def = registry.scenario(r.definition.id);
        ServerPlayerEntity p = r.player();
        if (p == null) p = firstPlayer(server);
        return start(server, p, def == null ? r.definition : def, r.variant, r.kit, r.params);
    }

    public void stop(String reason) {
        ScenarioRun r = active;
        if (r == null) return;
        if (!r.setupComplete) {
            setupFailed(r, new ScenarioException("conflict", "aborted during setup: " + reason));
            return;
        }
        finish(r, "aborted", reason);
    }

    public static ServerPlayerEntity firstPlayer(MinecraftServer server) {
        List<ServerPlayerEntity> l = server.getPlayerManager().getPlayerList();
        return l.isEmpty() ? null : l.get(0);
    }

    // --- world / player helpers --------------------------------------------------------------

    /** Sets the time of day in every world, keeping the day count (like {@code /time set}). */
    public static void setTimeOfDay(MinecraftServer server, long dayTime) {
        long t = server.getOverworld().getTimeOfDay();
        long base = t - Math.floorMod(t, 24000L);
        for (ServerWorld w : server.getWorlds()) w.setTimeOfDay(base + Math.floorMod(dayTime, 24000L));
    }

    static void applyWeather(MinecraftServer server, String weather) {
        if (weather == null) return;
        ServerWorld ow = server.getOverworld();
        switch (weather.toLowerCase(Locale.ROOT)) {
            case "clear":
                ow.setWeather(12000, 0, false, false);
                break;
            case "rain":
                ow.setWeather(0, 6000, true, false);
                break;
            case "thunder":
                ow.setWeather(0, 6000, true, true);
                break;
            default:
                break;
        }
    }

    public static void resetPlayer(ServerPlayerEntity p, ScenarioDefinition.PlayerSetup ps) {
        if (ps == null) ps = new ScenarioDefinition.PlayerSetup();
        if (p.isSleeping()) p.wakeUp(true, true);
        GameMode gm = GameMode.byName(ps.gamemode == null ? "survival" : ps.gamemode, GameMode.SURVIVAL);
        p.setGameMode(gm);
        p.clearStatusEffects();
        p.extinguish();
        p.setFireTicks(0);
        p.fallDistance = 0f;
        p.setAir(p.getMaxAir());
        p.setVelocity(Vec3d.ZERO);
        p.velocityModified = true;
        p.setHealth(Math.max(1f, Math.min(ps.health, p.getMaxHealth())));
        p.getHungerManager().setFoodLevel(Math.max(0, Math.min(20, ps.food)));
        p.getHungerManager().setSaturationLevelClient(Math.max(0f, Math.min(ps.saturation, ps.food)));
        p.inventory.setCursorStack(ItemStack.EMPTY);
        p.closeHandledScreen();
    }

    /** Applies a kit to the player (clearing first when {@code clear}). */
    public void applyKit(ServerPlayerEntity player, KitPreset kit, boolean clear) {
        if (clear) player.inventory.clear();
        List<String> problems = new ArrayList<>();
        for (KitPreset.Entry e : kit.items) {
            Item item = Registry.ITEM.get(new Identifier(e.item));
            if (item == Items.AIR) {
                problems.add("unknown item " + e.item);
                continue;
            }
            ItemStack stack = new ItemStack(item, Math.max(1, e.count));
            if (e.nbt != null && !e.nbt.isEmpty()) {
                try {
                    stack.setTag(StringNbtReader.parse(e.nbt));
                } catch (CommandSyntaxException ex) {
                    problems.add("bad nbt for " + e.item + ": " + ex.getMessage());
                }
            }
            if (!place(player, e.slot == null ? "any" : e.slot, stack)) problems.add("no room for " + e.item + " in " + e.slot);
        }
        player.playerScreenHandler.sendContentUpdates();
        player.currentScreenHandler.sendContentUpdates();
        if (!problems.isEmpty()) throw ScenarioException.bad("kit " + kit.id + ": " + String.join("; ", problems));
    }

    private static boolean place(ServerPlayerEntity p, String slot, ItemStack stack) {
        String s = slot.toLowerCase(Locale.ROOT);
        if (s.equals("any")) return p.inventory.insertStack(stack);
        if (s.equals("offhand")) {
            p.inventory.offHand.set(0, stack);
            return true;
        }
        if (s.startsWith("hotbar.")) {
            int i = Integer.parseInt(s.substring(7));
            if (i < 0 || i > 8) return false;
            p.inventory.main.set(i, stack);
            return true;
        }
        if (s.startsWith("main.")) {
            int i = Integer.parseInt(s.substring(5));
            if (i < 0 || i > 26) return false;
            p.inventory.main.set(9 + i, stack);
            return true;
        }
        if (s.startsWith("armor.")) {
            int i;
            switch (s.substring(6)) {
                case "feet": i = 0; break;
                case "legs": i = 1; break;
                case "chest": i = 2; break;
                case "head": i = 3; break;
                default: return false;
            }
            p.inventory.armor.set(i, stack);
            return true;
        }
        return false;
    }

    // --- record -------------------------------------------------------------------------------

    private void buildRecord(ScenarioRun run) {
        MinecraftServer server = run.server;
        JsonObject r = run.record;
        r.addProperty("schema", ModInfo.SCHEMA_SCENARIO_RECORD);
        r.addProperty("run_id", run.runId);
        r.addProperty("scenario", run.definition.id);
        r.addProperty("title", run.definition.title);
        r.addProperty("phase", run.definition.phase);
        r.addProperty("procedure", run.definition.procedure);
        r.addProperty("variant", run.variant);
        r.addProperty("kit", run.kit);
        r.add("params", run.params);
        r.add("world", Json.obj(
                "seed", server.getOverworld().getSeed(),
                "level_name", server.getSaveProperties().getLevelName(),
                "difficulty", server.getSaveProperties().getDifficulty().getName(),
                "dedicated", server.isDedicated()));
        r.addProperty("player", run.player.getGameProfile().getName());
        r.add("started_at", null);
        r.add("start_server_tick", null);
        r.add("start_igt_ticks", null);
        r.add("anchors", run.anchors);
        r.add("setup", run.setup);
        r.add("outcome", null);
        r.add("outcome_reason", null);
        r.add("finished_at", null);
        r.add("duration_ticks", null);
        r.add("duration_igt_ticks", null);
        r.addProperty("time_limit_s", run.definition.timeLimitS);
        r.add("fact_ids", Json.of(run.definition.factIds));
        r.addProperty("set_piece", run.definition.setPiece);
        r.addProperty("setup_complete", false);
        refreshRecord(run);
    }

    private void refreshRecord(ScenarioRun run) {
        JsonArray s = new JsonArray();
        for (ScenarioPredicate p : success) s.add(p.toJson());
        JsonArray f = new JsonArray();
        for (ScenarioPredicate p : fail) f.add(p.toJson());
        run.record.add("success", s);
        run.record.add("fail", f);
        run.record.add("stats", stats);
        run.record.add("notes", Json.of(run.notes));
        run.record.addProperty("setup_complete", run.setupComplete);
    }

    private void completeSetup(ScenarioRun run) {
        run.setupComplete = true;
        MinecraftServer server = run.server;
        run.startServerTick = server.getTicks();
        run.startWallMs = System.currentTimeMillis();
        run.startTimeOfDay = server.getOverworld().getTimeOfDay();
        ServerPlayerEntity p = run.player();
        run.startIgtTicks = p == null ? -1 : p.getStatHandler().getStat(Stats.CUSTOM.getOrCreateStat(Stats.PLAY_ONE_MINUTE));
        if (p != null && !run.anchors.has("player_start")) {
            run.anchor("player_start", p.getServerWorld(), p.getPos(), p.yaw, p.pitch);
        }
        if (p != null && p.isAlive() && run.definition.player != null && run.definition.player.setSpawn) {
            p.setSpawnPoint(p.getServerWorld().getRegistryKey(), p.getBlockPos(), true, false);
            run.setup.addProperty("spawn_point_set_to_start", true);
        }
        run.record.addProperty("started_at", iso(run.startWallMs));
        run.record.addProperty("start_server_tick", run.startServerTick);
        run.record.add("start_igt_ticks", run.startIgtTicks < 0 ? null : Json.of(run.startIgtTicks));
        run.record.addProperty("generated", Json.b(run.setup, "generated", false));
        refreshRecord(run);
        if (ctx != null) ctx.noteFeatureUsed(server, "scenario", run.definition.id + " v" + run.variant);
        write(run);
        Streams.publish(Channel.SCENARIO, Json.obj("kind", "scenario_started", "record", copy(run.record)));
        ModInfo.LOG.info("[rsg-practice] scenario {} started (run {})", run.definition.id, run.runId);
        run.setupFuture.complete(run.record);
    }

    private void setupFailed(ScenarioRun run, ScenarioException e) {
        run.finished = true;
        run.pending.clear();
        run.record.addProperty("outcome", "aborted");
        run.record.addProperty("outcome_reason", "setup failed: " + e.getMessage());
        run.record.addProperty("finished_at", iso(System.currentTimeMillis()));
        refreshRecord(run);
        if (active == run) active = null;
        write(run);
        Streams.publish(Channel.SCENARIO, Json.obj("kind", "scenario_finished", "record", copy(run.record)));
        if (!run.setupFuture.isDone()) run.setupFuture.completeExceptionally(e);
    }

    private void finish(ScenarioRun run, String outcome, String reason) {
        if (run.finished) return;
        run.finished = true;
        long now = run.server.getTicks();
        ServerPlayerEntity p = run.player();
        // Final predicate snapshot (state predicates as they are now).
        for (ScenarioPredicate pr : success) pr.check(run, now);
        for (ScenarioPredicate pr : fail) pr.check(run, now);
        run.record.addProperty("outcome", outcome);
        run.record.addProperty("outcome_reason", reason);
        run.record.addProperty("finished_at", iso(System.currentTimeMillis()));
        run.record.addProperty("duration_ticks", now - run.startServerTick);
        if (p != null && run.startIgtTicks >= 0) {
            int igt = p.getStatHandler().getStat(Stats.CUSTOM.getOrCreateStat(Stats.PLAY_ONE_MINUTE));
            run.record.addProperty("duration_igt_ticks", igt - run.startIgtTicks);
        }
        refreshRecord(run);
        if (active == run) active = null;
        write(run);
        Streams.publish(Channel.SCENARIO, Json.obj("kind", "scenario_finished", "record", copy(run.record)));
        ModInfo.LOG.info("[rsg-practice] scenario {} finished: {} ({})", run.definition.id, outcome, reason);
    }

    private void write(ScenarioRun run) {
        if (ctx == null) return;
        Path file = ctx.output("scenarios").resolve(run.runId + ".json");
        try {
            Json.writeAtomic(file, run.record);
        } catch (IOException e) {
            ModInfo.LOG.warn("[rsg-practice] could not write {}: {}", file, e.toString());
        }
    }

    // --- tick / events ------------------------------------------------------------------------

    /** Server END tick. */
    void tick(MinecraftServer server) {
        ScenarioRun run = active;
        if (run == null || run.server != server) return;
        long now = server.getTicks();
        if (!run.setupComplete) {
            tickSetup(run);
            return;
        }
        if (now % 20 == 0 && !SafetyGate.allowed(SafetyGate.Level.MUTATE, server)) {
            finish(run, "aborted", "gate: " + SafetyGate.refusal(SafetyGate.Level.MUTATE, server));
            return;
        }
        boolean periodic = (now - run.startServerTick) % 20 == 0;
        if (periodic || checkFailSoon) {
            checkFailSoon = false;
            if (evaluate(run, now)) return;
        }
        if (run.definition.timeLimitS > 0 && now - run.startServerTick >= run.definition.timeLimitS * 20L) {
            finish(run, "timeout", "time limit " + run.definition.timeLimitS + " s of server ticks");
        }
    }

    /** Evaluates predicates; returns true when the run finished. */
    private boolean evaluate(ScenarioRun run, long now) {
        for (ScenarioPredicate p : fail) {
            if (p.check(run, now)) publishPredicate(run, p, now);
            if (p.met) {
                finish(run, "failure", "fail predicate " + p.spec);
                return true;
            }
        }
        boolean all = !success.isEmpty();
        for (ScenarioPredicate p : success) {
            if (p.check(run, now)) publishPredicate(run, p, now);
            all &= p.met;
        }
        if (all) {
            finish(run, "success", "all success predicates held");
            return true;
        }
        return false;
    }

    private void publishPredicate(ScenarioRun run, ScenarioPredicate p, long now) {
        Streams.publish(Channel.SCENARIO, Json.obj("kind", "scenario_predicate", "run_id", run.runId,
                "predicate", p.toJson(), "met", true, "server_tick", now));
    }

    private void tickSetup(ScenarioRun run) {
        ScenarioRun.Pending step = run.pending.peek();
        if (step == null) {
            completeSetup(run);
            return;
        }
        if (step.delay > 0) {
            step.delay--;
            return;
        }
        try {
            boolean done = step.step.run(run);
            step.waited++;
            if (done) {
                run.pending.poll();
                if (run.pending.isEmpty()) completeSetup(run);
            } else if (step.waited >= step.timeoutTicks) {
                setupFailed(run, new ScenarioException("timeout", "setup step '" + step.what + "' did not complete within " + step.timeoutTicks + " ticks"));
            }
        } catch (ScenarioException e) {
            setupFailed(run, e);
        } catch (Exception e) {
            ModInfo.LOG.error("[rsg-practice] scenario setup step '{}' failed", step.what, e);
            setupFailed(run, new ScenarioException("internal", "setup step '" + step.what + "' failed: " + e));
        }
    }

    /** Event bus listener (any thread; only server-side events on the server thread are scored). */
    void onEvent(JsonObject env) {
        ScenarioRun run = active;
        if (run == null || !run.setupComplete || run.finished || !run.server.isOnThread()) return;
        if (!"server".equals(Json.str(env, "side", ""))) return;
        String event = Json.str(env, "event", "");
        JsonObject data = Json.o(env, "data");
        if (!concernsPlayer(run, data)) return;
        JsonObject counts = stats.getAsJsonObject("events");
        counts.addProperty(event, Json.i(counts, event, 0) + 1);
        if (PracticeEvents.DEATH.equals(event)) stats.addProperty("deaths", Json.i(stats, "deaths", 0) + 1);
        if (PracticeEvents.DAMAGE.equals(event)) {
            double lost = Json.d(data, "health_lost", Json.d(data, "amount_requested", 0));
            stats.addProperty("damage_taken", Json.d(stats, "damage_taken", 0) + lost);
        }
        for (ScenarioPredicate p : success) p.onEvent(event, data);
        for (ScenarioPredicate p : fail) {
            p.onEvent(event, data);
            if (p.eventSeen) checkFailSoon = true;
        }
    }

    /** True when the event is about the scenario player (or names no player at all). */
    private static boolean concernsPlayer(ScenarioRun run, JsonObject data) {
        String uuid = run.playerUuid.toString();
        JsonElement target = data.get("target");
        if (target != null && target.isJsonObject()) {
            return uuid.equals(Json.str(target.getAsJsonObject(), "uuid", null));
        }
        JsonElement player = data.get("player");
        if (player != null && player.isJsonObject()) {
            return uuid.equals(Json.str(player.getAsJsonObject(), "uuid", null));
        }
        return true;
    }

    void onServerStopping(MinecraftServer server) {
        if (active != null && active.server == server) stop("server stopping");
    }

    // --- misc ---------------------------------------------------------------------------------

    /** Deep copy (Gson 2.8.0 has no public deepCopy) so queued pushes never see later mutation. */
    /** Deep copy via a serialise/parse round trip (Gson 2.8.0 has no public deepCopy). */
    public static JsonObject copy(JsonObject o) {
        return Json.parseObject(Json.WIRE.toJson(o));
    }

    static String stamp() {
        SimpleDateFormat f = new SimpleDateFormat("yyyyMMdd-HHmmss", Locale.ROOT);
        return f.format(new Date());
    }

    static String iso(long ms) {
        SimpleDateFormat f = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.ROOT);
        f.setTimeZone(TimeZone.getTimeZone("UTC"));
        return f.format(new Date(ms));
    }

    /** The LIVE record of the active (or last) run with fresh predicate state. Server thread; callers that hand it to another thread must {@link #copy} it. */
    public JsonObject statusJson() {
        ScenarioRun r = active != null ? active : last;
        if (r == null) return null;
        refreshRecord(r);
        return r.record;
    }

    /** Current block position of the run's player in its world, for messages. */
    static String where(ServerPlayerEntity p) {
        BlockPos b = p.getBlockPos();
        return ScenarioUtil.dimId(p.world) + " " + b.getX() + " " + b.getY() + " " + b.getZ();
    }
}
