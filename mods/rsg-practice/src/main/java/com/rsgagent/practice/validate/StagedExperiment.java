package com.rsgagent.practice.validate;

import java.util.ArrayList;
import java.util.List;

/**
 * Base class for experiments written as a linear plan of steps executed one per server tick
 * (or several per tick when a step asks for no wait). A step returns how many ticks to wait
 * before the next step, or {@link #AGAIN} to be called again next tick (polling; the second
 * argument counts the ticks spent in the step, so steps implement their own timeouts).
 * Steps can be inserted right after the current one ({@link #next}) for retries.
 * Owner: validate.
 */
public abstract class StagedExperiment implements Experiment {
    /** Call this step again next tick. */
    public static final int AGAIN = -1;

    @FunctionalInterface
    public interface Step {
        int run(ExperimentRun run, int ticksInStep) throws Exception;
    }

    @FunctionalInterface
    public interface Action {
        void run(ExperimentRun run) throws Exception;
    }

    private final List<String> names = new ArrayList<>();
    private final List<Step> steps = new ArrayList<>();
    private int index;
    private int wait;
    private int ticksInStep;
    private int inserted;

    /** Builds the plan (and does setup that must happen first). */
    protected abstract void plan(ExperimentRun run) throws Exception;

    /** Computes summary, measured values and verdict after the plan ran (or was stopped). */
    protected abstract void summarize(ExperimentRun run) throws Exception;

    protected final void step(String name, Step s) {
        names.add(name);
        steps.add(s);
    }

    /** One-shot action followed by {@code waitTicks}. */
    protected final void action(String name, int waitTicks, Action a) {
        step(name, (r, t) -> {
            a.run(r);
            return waitTicks;
        });
    }

    protected final void sleep(int ticks) {
        step("wait " + ticks, (r, t) -> ticks);
    }

    /** Inserts a step to run right after the current one (in insertion order). */
    protected final void next(String name, Step s) {
        int at = Math.min(steps.size(), index + 1 + inserted);
        names.add(at, name);
        steps.add(at, s);
        inserted++;
    }

    public final String currentStep() {
        return index < names.size() ? names.get(index) : null;
    }

    public final int stepsTotal() {
        return steps.size();
    }

    public final int stepIndex() {
        return index;
    }

    @Override
    public final void begin(ExperimentRun run) throws Exception {
        plan(run);
    }

    @Override
    public final boolean tick(ExperimentRun run) throws Exception {
        if (run.stopRequested) return false;
        if (wait > 0) {
            wait--;
            return true;
        }
        int budget = 256;
        while (index < steps.size() && budget-- > 0) {
            inserted = 0;
            int r = steps.get(index).run(run, ticksInStep);
            if (r == AGAIN) {
                ticksInStep++;
                return true;
            }
            index++;
            ticksInStep = 0;
            inserted = 0;
            if (r > 0) {
                wait = r - 1;
                return index < steps.size() || wait > 0;
            }
        }
        return index < steps.size();
    }

    @Override
    public final void finish(ExperimentRun run) throws Exception {
        summarize(run);
    }
}
