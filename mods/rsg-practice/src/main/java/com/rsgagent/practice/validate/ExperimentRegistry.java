package com.rsgagent.practice.validate;

import java.util.Map;
import java.util.TreeMap;
import java.util.function.Supplier;

/**
 * Procedure name -> experiment factory (a fresh instance per run). Owner: validate.
 */
public final class ExperimentRegistry {
    private static final Map<String, Supplier<Experiment>> FACTORIES = new TreeMap<>();

    private ExperimentRegistry() {}

    public static void register(String procedure, Supplier<Experiment> factory) {
        FACTORIES.put(procedure, factory);
    }

    public static Experiment create(String procedure) {
        Supplier<Experiment> f = FACTORIES.get(procedure);
        return f == null ? null : f.get();
    }

    public static boolean has(String procedure) {
        return FACTORIES.containsKey(procedure);
    }
}
