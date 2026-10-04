package com.rsgagent.practice.core.api;

import com.rsgagent.practice.core.SafetyGate;

/**
 * Declaration of one oracle op. Exactly one of {@link #sync} / {@link #async} is set.
 * Owner: core.
 */
public final class OpSpec {
    public final String name;
    public final SafetyGate.Level level;
    public final OpThread thread;
    public final OpHandler sync;
    public final AsyncOpHandler async;
    /** 0 = config oracle.request_timeout_ms. */
    public final long timeoutMs;
    /** Owning component id (scenario, oracle, label, tick, validate, core). */
    public final String owner;
    public final String summary;

    private OpSpec(String name, SafetyGate.Level level, OpThread thread, OpHandler sync, AsyncOpHandler async,
                   long timeoutMs, String owner, String summary) {
        if (!name.matches("[a-z][a-z0-9_]*(\\.[a-z][a-z0-9_]*)*")) throw new IllegalArgumentException("bad op name " + name);
        this.name = name;
        this.level = level;
        this.thread = thread;
        this.sync = sync;
        this.async = async;
        this.timeoutMs = timeoutMs;
        this.owner = owner;
        this.summary = summary;
    }

    public static OpSpec sync(String owner, String name, SafetyGate.Level level, OpThread thread, String summary, OpHandler h) {
        return new OpSpec(name, level, thread, h, null, 0, owner, summary);
    }

    public static OpSpec async(String owner, String name, SafetyGate.Level level, long timeoutMs, String summary, AsyncOpHandler h) {
        return new OpSpec(name, level, OpThread.IO, null, h, timeoutMs, owner, summary);
    }

    /** Declares an op whose handler is not written yet (responds not_implemented). */
    public static OpSpec todo(String owner, String name, SafetyGate.Level level, OpThread thread, String summary) {
        return new OpSpec(name, level, thread, (c, a) -> {
            throw OpException.notImplemented(name);
        }, null, 0, owner, summary + " [NOT IMPLEMENTED]");
    }
}
