package com.rsgagent.practice.core.api;

/**
 * An oracle request failure with a wire error code (PROTOCOL.md "Errors"). Owner: core.
 */
public class OpException extends Exception {
    public static final String BAD_REQUEST = "bad_request";
    public static final String UNKNOWN_OP = "unknown_op";
    public static final String FORBIDDEN = "forbidden";
    public static final String NOT_AVAILABLE = "not_available";
    public static final String NOT_IMPLEMENTED = "not_implemented";
    public static final String TIMEOUT = "timeout";
    public static final String BUSY = "busy";
    public static final String CONFLICT = "conflict";
    public static final String INTERNAL = "internal";

    public final String code;

    public OpException(String code, String message) {
        super(message);
        this.code = code;
    }

    public static OpException badRequest(String msg) {
        return new OpException(BAD_REQUEST, msg);
    }

    public static OpException notImplemented(String op) {
        return new OpException(NOT_IMPLEMENTED, op + " is declared but not implemented yet");
    }
}
