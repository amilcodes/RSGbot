package com.rsgagent.practice.control;

import com.google.gson.JsonObject;
import com.rsgagent.practice.control.client.ClientControl;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeComponent;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.core.api.OpRegistry;
import com.rsgagent.practice.core.api.OpSpec;
import com.rsgagent.practice.core.api.OpThread;
import com.rsgagent.practice.oracle.OracleClientAccess;

import static com.rsgagent.practice.core.SafetyGate.Level.READ;

/**
 * Scripted restarts of the practice client (dev_mode only; never in a ruleset run, where the
 * sentinel stops the game from starting at all).
 *
 * <ul>
 *   <li><b>{@code autoload_world}</b> (config, folder name under {@code saves/}): when the title
 *       screen first appears after launch (resource loading finished), the client opens that
 *       singleplayer world exactly as the world list's Play button does, so a restart needs only the
 *       launcher's Play click. Once per launch: quitting to the title later does not reload it.
 *       Logged at WARN.</li>
 *   <li><b>{@code client.quit}</b> (op, READ gate plus {@code allow_client_quit: true}): the Quit
 *       button's path ({@code MinecraftClient#scheduleStop}: the loop ends, the world is saved and the
 *       integrated server stopped by {@code MinecraftClient#stop}, then the process exits).</li>
 * </ul>
 *
 * <p>Owner: control.
 */
public final class ClientControlComponent implements PracticeComponent {
    public static final String ID = "control";
    public static final String QUIT_DISABLED = "client_quit_disabled";

    private PracticeContext ctx;

    @Override
    public String id() {
        return ID;
    }

    @Override
    public void init(PracticeContext ctx) {
        this.ctx = ctx;
        OpRegistry.register(OpSpec.sync(ID, "client.quit", READ, OpThread.IO,
                "save the world and quit the game like the Quit button {reason?} (needs allow_client_quit)",
                (o, a) -> {
                    PracticeConfig c = o.config();
                    if (!c.allowClientQuit) {
                        throw new OpException(QUIT_DISABLED, "client.quit is off (set \"allow_client_quit\": true in config/rsg-practice.json and restart the game)");
                    }
                    if (!OracleClientAccess.PHYSICAL_CLIENT) throw new OpException(OpException.NOT_AVAILABLE, "client.quit needs the physical client");
                    String reason = Json.str(a, "reason", "client.quit");
                    ModInfo.LOG.warn("[rsg-practice] client.quit from oracle session {} ({}): saving the world and quitting the game", o.sessionId(), reason);
                    ClientControl.quit();
                    return Json.obj("quitting", true, "reason", reason);
                }));
    }

    @Override
    public void initClient(PracticeContext ctx) {
        PracticeConfig c = ctx.config();
        String world = c.autoloadWorld == null ? "" : c.autoloadWorld;
        if (world.isEmpty()) return;
        if (!c.devMode) {
            ModInfo.LOG.info("[rsg-practice] autoload_world is set but dev_mode is off; not loading {}", world);
            return;
        }
        if (SafetyGate.rulesetSentinelPresent()) return;
        ClientControl.installAutoload(world);
        ModInfo.LOG.warn("[rsg-practice] AUTOLOAD: the singleplayer world '{}' will be opened when the title screen first appears (autoload_world, dev_mode)", world);
    }

    @Override
    public JsonObject status() {
        PracticeConfig c = ctx == null ? null : ctx.config();
        JsonObject o = OracleClientAccess.PHYSICAL_CLIENT ? ClientControl.status() : new JsonObject();
        o.addProperty("autoload_world", c == null || c.autoloadWorld.isEmpty() ? null : c.autoloadWorld);
        o.addProperty("allow_client_quit", c != null && c.allowClientQuit);
        return o;
    }
}
