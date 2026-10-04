package com.rsgagent.practice.core.api;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Registry of oracle ops. Components register their ops in {@code init}; the oracle dispatches
 * requests by name after checking the op's {@link com.rsgagent.practice.core.SafetyGate.Level}.
 * Owner: core.
 */
public final class OpRegistry {
    private static final Map<String, OpSpec> OPS = new ConcurrentHashMap<>();

    private OpRegistry() {}

    /** Registers an op; a later registration with the same name replaces a "todo" declaration only. */
    public static void register(OpSpec spec) {
        OpSpec prev = OPS.get(spec.name);
        if (prev != null && !prev.summary.endsWith("[NOT IMPLEMENTED]")) {
            throw new IllegalStateException("op " + spec.name + " already registered by " + prev.owner);
        }
        OPS.put(spec.name, spec);
    }

    public static OpSpec get(String name) {
        return OPS.get(name);
    }

    public static List<OpSpec> all() {
        List<OpSpec> l = new ArrayList<>(OPS.values());
        l.sort((a, b) -> a.name.compareTo(b.name));
        return Collections.unmodifiableList(l);
    }
}
