package com.rsgagent.practice.label.client;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;

import java.io.BufferedWriter;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

/**
 * JSONL file sink for label messages: {@code <output>/labels/<yyyyMMdd-HHmmss>-<pid>.jsonl}, one
 * {@code rsg-practice/labels@1} message per line (the same object the stream pushes as
 * {@code msg}).
 *
 * <p>The render thread only enqueues (bounded queue, never blocks). Serialisation and IO happen
 * on the daemon thread {@code rsgp-labels-file}. When the queue is full the oldest message is
 * dropped and the next written line is preceded by a gap record
 * {@code {"schema":"rsg-practice/labels-gap@1","dropped":N,"before_frame":F}}, so readers must
 * skip lines whose schema is not {@code labels@1}. Owner: label.
 */
final class LabelFileSink {
    static final String GAP_SCHEMA = "rsg-practice/labels-gap@1";
    private static final int CAPACITY = 2048;

    private final Path file;
    private final BlockingQueue<JsonObject> queue = new ArrayBlockingQueue<>(CAPACITY);
    private final AtomicLong dropped = new AtomicLong();
    private final AtomicLong written = new AtomicLong();
    private final Thread thread;
    private volatile boolean closed;

    private LabelFileSink(Path file) {
        this.file = file;
        this.thread = new Thread(this::run, "rsgp-labels-file");
        this.thread.setDaemon(true);
    }

    static LabelFileSink open(Path dir) throws IOException {
        Files.createDirectories(dir);
        String name = new SimpleDateFormat("yyyyMMdd-HHmmss").format(new Date()) + "-" + pid() + ".jsonl";
        LabelFileSink s = new LabelFileSink(dir.resolve(name));
        s.thread.start();
        ModInfo.LOG.info("[rsg-practice] label file sink: {}", s.file);
        return s;
    }

    Path file() {
        return file;
    }

    long written() {
        return written.get();
    }

    long dropped() {
        return dropped.get();
    }

    /** Render thread: enqueue without blocking; drops the oldest message when full. */
    void offer(JsonObject msg) {
        if (closed) return;
        while (!queue.offer(msg)) {
            if (queue.poll() != null) dropped.incrementAndGet();
        }
    }

    void close() {
        closed = true; // no interrupt: an interrupted FileChannel write would close the file
        try {
            thread.join(2000);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private void run() {
        long reportedDrops = 0;
        try (BufferedWriter w = Files.newBufferedWriter(file, StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.APPEND)) {
            long lastFlush = System.currentTimeMillis();
            while (true) {
                JsonObject msg;
                try {
                    msg = queue.poll(250, TimeUnit.MILLISECONDS);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    break;
                }
                if (msg != null) {
                    long d = dropped.get();
                    if (d > reportedDrops) {
                        w.write(Json.WIRE.toJson(Json.obj("schema", GAP_SCHEMA, "dropped", d - reportedDrops,
                                "before_frame", msg.has("frame") ? msg.get("frame") : null)));
                        w.write('\n');
                        reportedDrops = d;
                    }
                    w.write(Json.WIRE.toJson(msg));
                    w.write('\n');
                    written.incrementAndGet();
                }
                long now = System.currentTimeMillis();
                if (msg == null || now - lastFlush > 1000) {
                    w.flush();
                    lastFlush = now;
                }
                if (closed && queue.isEmpty()) break;
            }
            w.flush();
        } catch (IOException e) {
            ModInfo.LOG.warn("[rsg-practice] label file sink {} failed: {}", file, e.toString());
            closed = true;
        }
    }

    private static String pid() {
        String n = ManagementFactory.getRuntimeMXBean().getName();
        int at = n.indexOf('@');
        return at > 0 ? n.substring(0, at) : "0";
    }
}
