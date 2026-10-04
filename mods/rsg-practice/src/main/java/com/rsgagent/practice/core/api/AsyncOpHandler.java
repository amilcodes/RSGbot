package com.rsgagent.practice.core.api;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.util.concurrent.CompletableFuture;

/**
 * Asynchronous op handler: called on the session's IO thread, returns a future the oracle
 * awaits (with the spec's timeout). Used for long operations such as "tick.step" with wait.
 * The handler is responsible for touching game state only on the owning thread.
 * Owner: core.
 */
@FunctionalInterface
public interface AsyncOpHandler {
    CompletableFuture<JsonElement> handle(OpContext ctx, JsonObject args) throws Exception;
}
