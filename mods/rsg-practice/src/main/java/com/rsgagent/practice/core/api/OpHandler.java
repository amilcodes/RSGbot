package com.rsgagent.practice.core.api;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

/** Synchronous op handler; runs on the thread declared in its {@link OpSpec}. Owner: core. */
@FunctionalInterface
public interface OpHandler {
    JsonElement handle(OpContext ctx, JsonObject args) throws Exception;
}
