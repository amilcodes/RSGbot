package com.rsgagent.practice.core.api;

/** Push channels a client can subscribe to over the oracle (PROTOCOL.md "Channels"). Owner: core. */
public enum Channel {
    /** Gameplay event stream (damage, death, respawn, items, advancements, blocks, screens, explosions...). */
    EVENTS("events"),
    /** Per-frame screen-space detector labels (client). */
    LABELS("labels"),
    /** Tick-control notifications (frozen, stepped, rate). */
    TICK("tick"),
    /** Scenario lifecycle and scoring. */
    SCENARIO("scenario"),
    /** Validation experiment progress and results. */
    VALIDATE("validate"),
    /** Mod log lines at WARN and above (diagnostics). */
    LOG("log"),
    /** Remote (background) input engagement: engaged, suspended, released, disengaged, refused. */
    INPUT("input");

    public final String wire;

    Channel(String wire) {
        this.wire = wire;
    }

    public static Channel fromWire(String s) {
        for (Channel c : values()) if (c.wire.equals(s)) return c;
        return null;
    }
}
