package com.rsgagent.practice.scenario;

/**
 * A scenario setup or request failure carrying an oracle error code (PROTOCOL.md "Errors"):
 * {@code bad_request} (unknown id, bad parameter), {@code not_available} (no such structure within
 * the search radius, dimension not loaded), {@code conflict} (state does not allow it),
 * {@code no_world}. Unchecked so it can cross {@code Supplier}s on the server thread. Owner: scenario.
 */
public class ScenarioException extends RuntimeException {
    public final String code;

    public ScenarioException(String code, String message) {
        super(message);
        this.code = code;
    }

    public static ScenarioException bad(String msg) {
        return new ScenarioException("bad_request", msg);
    }

    public static ScenarioException notFound(String msg) {
        return new ScenarioException("not_available", msg);
    }
}
