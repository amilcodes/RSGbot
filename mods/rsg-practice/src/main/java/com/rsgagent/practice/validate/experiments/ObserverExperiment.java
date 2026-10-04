package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.ComponentRegistry;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.scenario.ScenarioComponent;
import com.rsgagent.practice.scenario.ScenarioDefinition;
import com.rsgagent.practice.scenario.ScenarioRun;
import com.rsgagent.practice.validate.Experiment;
import com.rsgagent.practice.validate.ExperimentRun;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.util.math.Vec3d;

/**
 * Base for semi-automatic and observe-only experiments: optional scenario setup, then
 * {@link #observe} every {@code interval_ticks} (and {@link #everyTick} each tick) while the
 * operator (agent or human) plays, until {@code max_samples} (default: the definition's
 * sample_size) samples, a {@code done} mark ({@code validate.mark} / {@code /rsgp validate mark done})
 * or the time limit. The subject's state is restored afterwards like any experiment; world
 * changes the operator makes are theirs. Owner: validate.
 */
abstract class ObserverExperiment implements Experiment {
    protected ScenarioRun scenario;
    protected long ticks;

    /** Setup after the optional scenario ran. */
    protected abstract void setup(ExperimentRun run) throws Exception;

    /** Called every interval; append samples here. */
    protected abstract void observe(ExperimentRun run) throws Exception;

    protected void everyTick(ExperimentRun run) throws Exception {}

    /** Summary, measured values, verdict. */
    protected abstract void summarize(ExperimentRun run) throws Exception;

    protected int targetSamples(ExperimentRun run) {
        return run.pInt("max_samples", Math.max(1, run.definition.sampleSize));
    }

    @Override
    public void begin(ExperimentRun run) throws Exception {
        String scen = run.pStr("scenario", run.definition.scenario);
        if (scen != null && run.pBool("use_scenario", true)) scenario = startScenario(run, scen);
        setup(run);
    }

    @Override
    public boolean tick(ExperimentRun run) throws Exception {
        ticks++;
        everyTick(run);
        int interval = Math.max(1, run.pInt("interval_ticks", 20));
        if (ticks % interval == 0) observe(run);
        return !run.stopRequested && run.samples.size() < targetSamples(run);
    }

    @Override
    public void finish(ExperimentRun run) throws Exception {
        summarize(run);
    }

    @Override
    public void cleanup(ExperimentRun run) {
        if (scenario != null && run.pBool("stop_scenario", true)) {
            try {
                ScenarioComponent sc = ComponentRegistry.get(ScenarioComponent.class);
                if (sc.runner().active() == scenario) sc.runner().stop("validation experiment finished");
            } catch (Throwable ignored) {
                // scenario already over or runner unavailable
            }
        }
        run.lab.restoreAll();
    }

    /**
     * Starts the scenario through the scenario component's public runner; on failure (not
     * implemented, no site found) notes it and lets the operator set the situation up by hand.
     */
    static ScenarioRun startScenario(ExperimentRun run, String id) {
        ServerPlayerEntity p = run.lab.player();
        if (p == null) return null;
        try {
            ScenarioComponent sc = ComponentRegistry.get(ScenarioComponent.class);
            ScenarioDefinition def = sc.registry().scenario(id);
            if (def == null) {
                run.note("scenario " + id + " is not defined; set the situation up by hand");
                return null;
            }
            ScenarioRun sr = sc.runner().start(run.server, p, def, run.pInt("variant", 0), null, Json.o(run.params, "scenario_params"));
            run.summary.addProperty("scenario", id);
            run.summary.addProperty("scenario_run_id", sr == null ? null : sr.runId);
            if (sr != null) run.summary.add("scenario_anchors", sr.anchors);
            return sr;
        } catch (Throwable t) {
            run.note("scenario " + id + " could not start (" + t.getMessage() + "); the operator sets the situation up by hand");
            return null;
        }
    }

    /** A scenario anchor's position ({@code {"pos": [x, y, z]}}), or null. */
    protected Vec3d anchor(String name) {
        if (scenario == null) return null;
        JsonElement a = scenario.anchors.get(name);
        if (a == null || !a.isJsonObject()) return null;
        JsonElement pos = a.getAsJsonObject().get("pos");
        if (pos == null || !pos.isJsonArray() || pos.getAsJsonArray().size() < 3) return null;
        return new Vec3d(pos.getAsJsonArray().get(0).getAsDouble(), pos.getAsJsonArray().get(1).getAsDouble(), pos.getAsJsonArray().get(2).getAsDouble());
    }

    protected static JsonObject marksCount(ExperimentRun run, String key) {
        int n = 0;
        JsonElement last = null;
        for (JsonElement m : run.marks) {
            if (key.equals(Json.str(m.getAsJsonObject(), "key", null))) {
                n++;
                last = m.getAsJsonObject().get("value");
            }
        }
        return Json.obj("count", n, "last_value", last);
    }
}
