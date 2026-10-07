# Starting practice instance 2

Instance 2 lives in `/Users/AmilAgrawal/Library/Application Support/minecraft-rsg-practice-2` (made by `scripts/make_instance.py --n 2 --profile practice_lean`).
Its mod listens on oracle port 47625 and frame port 47626; instance 1 keeps 47615 / 47616.
The same entry as JSON: `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/instance2_launcher_entry.json`.

Commands below run in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent` (the rsg-agent folder).

## Before you click Play

1. Check memory: `.venv/bin/python -m rsg instances guard`. It must print `"ok": true`
   (memory free at least 20 % and swap free at least 1.5 GB). If it does not, close something first
   (Chrome tabs, Discord, PyCharm), or wait until instance 1 is idle.
2. Do not edit `launcher_profiles.json` by hand while the launcher is open (it rewrites the file).

## Add the installation (once)

In the Minecraft Launcher:

1. **Installations** (top tab) > **New installation**.
2. **Name**: `RSG Practice 2 (Fabric)`.
3. **Version**: `fabric-loader-0.19.5-1.16.1`, the same one "RSG Practice (Fabric)" uses (the list may show it as
   "release fabric-loader-0.19.5-1.16.1" or under modded versions).
4. **Game directory**: click **Browse** and choose `/Users/AmilAgrawal/Library/Application Support/minecraft-rsg-practice-2`
   (or paste the path).
5. **Resolution**: width `1496`, height `900` (the same window size as instance 1: an A/B needs both windows the same size).
6. Click **More options**. In **JVM arguments**, replace the whole line with:

   ```
   -Xmx1280M -Xms512M -XX:+UseG1GC -XX:MaxGCPauseMillis=50
   ```

7. Click **Create**.

## Start it

1. Do this on a different desktop (Space) from instance 1's window: open Mission Control (Ctrl+Up),
   drag the launcher window onto another desktop at the top (or add one with +), switch to that
   desktop, then continue. A run on instance 1 without `--instance`
   finds its window by title on the current desktop and refuses the attempt when it sees two
   Minecraft windows there, so instance 2's window must open on another desktop.
2. Select **RSG Practice 2 (Fabric)** and click **Play** (on the Play tab, pick it in the installation list next to the Play button).
   If the launcher says the game is already running, choose to start another one (instance 1 keeps running).
3. Do not click into the new window. The mod opens "New World" by itself (`autoload_world`); it is a
   copy of instance 1's world, so the same seed and the same scenarios.
4. Once the world is loaded, run `.venv/bin/python -m rsg instances status` and check instance 2's fps.
   It should be close to its cap. Below 20 fps, macOS is throttling the hidden window (App Nap)
   and the agent's input guard will stop runs on it. In that case, keep a corner of the window visible
   on a desktop that is not instance 1's.

## Check it (no game input)

```
.venv/bin/python -m rsg instances status          # both instances, profile, heap, fps, memory
.venv/bin/python -m rsg.practice.oracle_cli --game-dir "/Users/AmilAgrawal/Library/Application Support/minecraft-rsg-practice-2" hello
.venv/bin/python -m rsg instances measure         # the footprint measurement (once instance 2 runs)
```

## Parallel A/B

Both instances must run the same settings profile. Instance 2 runs `practice_lean`. If instance 1 still runs
`practice`, switch it at its next restart: quit it (`oracle_cli call client.quit --mutate`), then
`.venv/bin/python -m rsg instances set-profile --instance 1 --profile practice_lean`, set its launcher
installation's JVM arguments to the same line as above, and start it again. Then:

```
.venv/bin/python -m rsg segment ab S1_wood_to_stone --arms commander,direct --instances 1,2 --n 4 --dry-run
.venv/bin/python -m rsg segment ab S1_wood_to_stone --arms commander,direct --instances 1,2 --n 4
```

## Stop it

`.venv/bin/python -m rsg.practice.oracle_cli --game-dir "/Users/AmilAgrawal/Library/Application Support/minecraft-rsg-practice-2" call client.quit '{}' --mutate`
(a clean exit; a SIGTERM makes the launcher show a crash screen). The operator pause hotkey pauses both instances.
