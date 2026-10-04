package com.rsgagent.practice.validate;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

/**
 * Java procedure of one experiment. Implementations live in {@code validate.experiments}
 * (one class per procedure) and are registered in {@link ExperimentRegistry}.
 *
 * <p>Life cycle (server thread): {@link #begin} sets up (often via a scenario), then
 * {@link #tick} is called every server tick until it returns false, then {@link #finish}
 * (summary, measured values, verdict), then always {@link #cleanup} (also after an abort or an
 * exception), which undoes world and player changes through the run's {@link Lab}.
 * Samples are appended with {@link ExperimentRun#sample}. Semi-automatic experiments wait for
 * the operator (agent or human) and for {@code validate.mark} annotations. Owner: validate.
 */
public interface Experiment {
    void begin(ExperimentRun run) throws Exception;

    /** @return true to keep running */
    boolean tick(ExperimentRun run) throws Exception;

    void finish(ExperimentRun run) throws Exception;

    /** In-process gameplay event (PracticeEvents envelope) while this experiment is active. Must be fast. */
    default void onEvent(ExperimentRun run, JsonObject envelope) {}

    /** Operator annotation ({@code validate.mark}); already appended to {@link ExperimentRun#marks}. */
    default void onMark(ExperimentRun run, String key, JsonElement value) {}

    /** False for experiments that only read generator data (no subject player needed). */
    default boolean needsPlayer() {
        return true;
    }

    /** Undo world and player changes. Default: {@link Lab#restoreAll()}. Must not throw. */
    default void cleanup(ExperimentRun run) {
        run.lab.restoreAll();
    }
}
