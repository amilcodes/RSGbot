# AltoClef deep dive: history, forks, architecture, reliability, control surface, and fit as an rsg-agent plug-in (as of 2026-10-06)

Scope note. This file extends section 2 of `research_notes/Minecraft RSG AI agent design/scripted_bots_and_harness_tooling.md` and does not repeat it. That earlier section already covers the `BeatMinecraft2Task` config defaults, the MiranCZ priority-task resource list, eye triangulation, portal-room handling, bed dragon kills, and an earlier list of issue titles. Everything here comes from (1) shallow and full git clones of the repositories, read locally on 2026-10-06, (2) the GitHub REST API, and (3) YouTube video metadata pulled from each watch page's `ytInitialPlayerResponse` (title, channel, length, publish date, description). Video claims are self-reported by uploaders. None is verified by any timing body.

Three claim classes are used throughout:
- **(a) Any means.** The game was beaten (credits reached) on a seed nobody chose, by any software, with any mods or state access.
- **(b) Speedrun rules.** Beaten under speedrun.com / MCSR Random Seed Glitchless rules (whitelisted mods only, no macros, no screen reading or state reading for advantage, no seed cracking, non-Peaceful, default worldgen).
- **(c) Pixels in, keyboard and mouse out.** Beaten by a system whose only input is rendered frames and whose only output is OS-level keyboard and mouse events.

---

## 1. History and every documented full completion: who, when, which fork/version/settings, time, attempts, and which claim class each satisfies

### Takeaway
AltoClef (by Adris Jautakas, "TacoTechnica") first beat a random-seed survival world with zero human input on 2021-05-24. That run used Minecraft **1.16.4** and Baritone 1.6.2, on the ninth streamed attempt after about 24 hours of streaming. Since then, at least ten more full completions by AltoClef forks have been posted on YouTube. The fastest self-reported one is **31:04** (xercer/cylvin, 2024-07-29, MiranCZ fork, apparently Minecraft 1.17.1). There are sub-1-hour claims at 59:00, 54:27 and an unrecorded 44 min. Every one satisfies class (a) only. None is verified, none is legal under speedrun.com / MCSR rules (b), and none plays from pixels with keyboard and mouse (c). So the answer to "are we sure these systems haven't beaten RSG before?" is: **yes, they have beaten random seeds, many times. No, they have never done it under RSG rules or from pixels.** The fastest is about 4.7x the human record.

### Cited Findings
**Origin**
- The repo `gaucho-matrero/altoclef` was created 2020-12-15 ("Initial commit" 2020-12-14). The commit authors with the most commits are "Adris Jautakas" (492), "TacoTechnica" (184), "adris" (84) and "adrisj7" (14). The 2021 `fabric.mod.json` lists the author as "Adris" — [git history of gaucho-matrero/altoclef](https://github.com/gaucho-matrero/altoclef/commits/main); [fabric.mod.json at commit ea2ef94](https://github.com/gaucho-matrero/altoclef/blob/ea2ef9423e0f6d3423550d04d6aa4258f4916f1c/src/main/resources/fabric.mod.json)
- The last commit before the 2021-05-24 run is `ea2ef94` (2021-05-23). It builds against `minecraft_version=1.16.4`, `yarn_mappings=1.16.4+build.9`, with `libs/baritone-1.6.2-dev.jar`. The first post-run commit (2021-05-25) is titled "BeatMinecraft: End Portal Fixes for major bugs (ender portal split by chunk border fail)" — [gradle.properties at ea2ef94](https://github.com/gaucho-matrero/altoclef/blob/ea2ef9423e0f6d3423550d04d6aa4258f4916f1c/gradle.properties); [build.gradle at ea2ef94](https://github.com/gaucho-matrero/altoclef/blob/ea2ef9423e0f6d3423550d04d6aa4258f4916f1c/build.gradle); [commit e80a41d](https://github.com/gaucho-matrero/altoclef/commit/e80a41d85cd590b113753e0a70e2dc75ed707498)
- The 2021 `BeatMinecraftTask` (path `tasks/misc/speedrun/`) hard-codes TARGET_BLAZE_RODS = 7, TARGET_ENDER_PEARLS = 14, TARGET_ENDER_EYES = 14, PIGLIN_BARTER_GOLD_INGOT_BUFFER = 32, and pre-Nether food 200 units. It gets full diamond armour, a diamond pickaxe and a sword before the Nether. It optionally stores blaze rods in a chest "for death safety", gets pearls by `KillAndLootTask(EndermanEntity)` with a piglin-barter branch, and places a bed to set spawn near the End portal — [BeatMinecraftTask.java at ea2ef94](https://github.com/gaucho-matrero/altoclef/blob/ea2ef9423e0f6d3423550d04d6aa4258f4916f1c/src/main/java/adris/altoclef/tasks/misc/speedrun/BeatMinecraftTask.java)
- The announcement video "This Robot Will Beat Minecraft" (TacoTechnica, 2021-05-21, 19:06, 50.5k views) says: "As far as I know, nobody has ever programmed a bot that can do this yet" — [YouTube q5OmcinQ2ck](https://www.youtube.com/watch?v=q5OmcinQ2ck)
- First completion video: "Bot Beats Minecraft for the First Time (Baritone Random Seed Any%)", TacoTechnica, published 2021-05-31, 12,902 s (3:35:02) long, 106.5k views. The description says: "This was the ninth attempt streamed live", "24 total hours of streaming". It sets out the "impromptu rules for Bot%": zero human input, one fixed start command, "Human input includes all forms of external input (controller, networking sockets, webcam...)", must work on an unmodified vanilla server. It also admits a gray area: "During these runs I had a spectator viewing the world... I disabled 'spectators can generate chunks' and ran the spectator on a separate computer." It states "the title is the actual time, recorded by the bot itself", but the current title contains no time — [YouTube baAa6s8tahA](https://www.youtube.com/watch?v=baAa6s8tahA)
- The tagged releases begin after the run: v0.1.0-beta (2021-06-13), v0.3.0 "1.17 + Switched to Baritone" (2021-09-03), v0.3.3 "Mr. Clean" (2022-01-19), v0.4.0 "1.18 & More" (2022-02-03), v0.4.1 (2022-04-16, the last release). The final `main` targets 1.18.2 with `baritone-unoptimized-fabric:1.18.2` — [gaucho-matrero/altoclef releases](https://github.com/gaucho-matrero/altoclef/releases); [gradle.properties on main](https://github.com/gaucho-matrero/altoclef/blob/main/gradle.properties)
- The original author was still steering `@gamer` speed work in early 2022: "Currently me and @JamesGreen31 have been making changes to `@gamer`" (TacoTechnica, 2022-02-01) — [issue #193](https://github.com/gaucho-matrero/altoclef/issues/193)

**Later completions (self-reported on YouTube, newest information first)**
- **31:04**, "WORLD RECORD: Unbelievable Minecraft Bot Speedrun in 31:04 [Bot% WR]", xercer (aka cylvin), 2024-07-29, video 32:26. The description reads: "I got a 44m run not long before this as well. It all depends on luck." It links `github.com/MiranCZ/altoclef` and "Other mods used: https://mods.tildejustin.dev/ (1.17.1)". That is the speedrun-legal mod list for 1.17.1, which implies the game version was 1.17.1. Difficulty, keepInventory and attempt count are not stated — [YouTube AQcNnlkcB5Y](https://www.youtube.com/watch?v=AQcNnlkcB5Y)
- **54:27**, "Altoclef speedrun 1.20.6 (54:27)", channel "Video Maker", 2024-06-22. The description links a JustaSqu1d gist — [YouTube lHXIN3AWwJk](https://www.youtube.com/watch?v=lHXIN3AWwJk)
- **59:00**, "The Future is Here: AI Bot Beats Minecraft Under One Hour (Bot% (Random Seed Any%))", xercer, 2023-12-11. The description claims "without ANY human interaction or intervention" and "only used the allowed mods for speedrunning, and the AltoClef/Baritone mods". It says "This is one of eight other runs that were completed somewhat quickly, the next fastest being a 1h 4m run". It links Marvion's fork (1.20.1), JustaSqu1d's fork (1.19.4) and the original (1.18.2) without saying which one was used. Timestamps: beds 0:00 → wood/tools 1:15 → iron 4:50 → hay bales for food 7:20 → shield 9:20 → diamonds and gold 10:30 → flint and steel plus 2 buckets 17:00 → water and lava-pool search 19:10 → portal built 24:09 → Nether 26:40 → Enderman hunt 28:25 → fortress 41:30 → blaze rods 43:15 → back to Overworld to triangulate 46:16 → re-enter Nether to build a portal at the stronghold coordinates 49:07 → stronghold 52:50 → End 53:42. The author's view: "sub 50 is easily possible with the right seed and *maybe* sub 40. Getting a sub 30 would need A LOT of coding... like navigating and using a bastion or not needing to get armor" — [YouTube l7LzfHnyiUM](https://www.youtube.com/watch?v=l7LzfHnyiUM)
- **1:09:14**, "AI Speedruns Minecraft [Old WR] 1:09:14 (RSG) Bot%", xercer, 2023-05-27, 1.19.2, Marvion's fork. The edit mentions a "1hr 3min run". The linked video (dxbuIJAGlAg) returned no player data on 2026-10-06, so it is unavailable — [YouTube 7kAmOTcxDnk](https://www.youtube.com/watch?v=7kAmOTcxDnk)
- **"under 2 HOURS"**, xXiloveemblemsXx, 2025-06-06, video 1:38:56, MiranCZ fork — [YouTube tEWcipIQuUM](https://www.youtube.com/watch?v=tEWcipIQuUM)
- **1:35:42**, "Altoclef speedrun 1.19.2 (1:35:42)", K0shachiya, 2022-11-27, Marvion fork releases, 7.3k views — [YouTube xbKYsB8l73A](https://www.youtube.com/watch?v=xbKYsB8l73A)
- "altoclef beats 1.19.2 with 0 deaths and *almost* by itself", K0shachiya, 2023-03-30, 1:41:14. The title admits human help, so it is not zero-input. The description says "soul sand is bariton's kryptonite" and lists a "RenderSmoothing" mod — [YouTube sJboJQJU-qI](https://www.youtube.com/watch?v=sJboJQJU-qI)
- "Alto clef beats minecraft with no deaths and human interaction.", MarvionKirito, 2022-04-03, 1:53:08. Marvion's edits: smoker, "Iron gear before diamond gear", looking up after the dragon kill — [YouTube -1q7fzfLZog](https://www.youtube.com/watch?v=-1q7fzfLZog)
- **2h 35m 48s**, badpiggies007, 2022-01-22: "keepinventory was on", "the seed was random", "difficulty was set to easy" (12x timelapse) — [YouTube D4pRiR248AM](https://www.youtube.com/watch?v=D4pRiR248AM)
- "AltoClef Beats Minecraft 1.18.2 (Baritone Random Seed Any%)", jlillas, streamed and published 2024-07-20, 5:35:36. The description copies TacoTechnica's Bot% rules — [YouTube 0I1oYiQXbf0](https://www.youtube.com/watch?v=0I1oYiQXbf0)
- Uploads whose completion status could not be confirmed from metadata: "altoclef speedrun" (Jaro Gaming, 2025-02-26, 1:03:18 stream), "best altoclef 1.18.1 hardcore speedrun attempt so far" (K0shachiya, 2022-09-20, 1:10:01), and several 2-4 h "speedrun bot altoclef" streams (fandaskal, ~2025) — [YouTube S_YJukn0il8](https://www.youtube.com/watch?v=S_YJukn0il8); [YouTube Krx3NLs4K6E](https://www.youtube.com/watch?v=Krx3NLs4K6E); YouTube search results for "altoclef speedrun" (2026-10-06)
- The popular coverage is entertainment, not records: MCBYT "I taught an A.I. to speedrun Minecraft. It made history." (2023-03-07, 405k views) links the AltoClef Discord and gives no time — [YouTube 70gs0E4yb8g](https://www.youtube.com/watch?v=70gs0E4yb8g)

**Status relative to official categories**
- A web search found no "Bot%" or "AI%" category on speedrun.com. Bot% exists only as TacoTechnica's self-defined ruleset, reused by uploaders — [speedrun.com Category Extensions](https://www.speedrun.com/mcce) (search summary); [TacoTechnica description](https://www.youtube.com/watch?v=baAa6s8tahA). xercer's description says "Now we just need a BOT%/AI% Speedrun category :)" — [YouTube l7LzfHnyiUM](https://www.youtube.com/watch?v=l7LzfHnyiUM)
- The SRC/MCSR rules ban in-run macros, "any program or macro that screen reads", "using a disallowed program to attempt to gain information about a world being speedrun" and "illegal macros to emulate human movement", and they whitelist Fabric mods. AltoClef and Baritone are not on that whitelist — [Minecraft speedrunning rules v7 PDF](https://drive.google.com/file/d/1B-u0JLwNC352rSahJIglRKW8h90TRpNh/preview) (via the earlier note `rsg_speedrun_structure_and_requirements.md`)
- Human reference: RSG 1.16+ world record 6:39.813 IGT by skycrab1 (2026-07-27) — earlier note `rsg_speedrun_structure_and_requirements.md`; "MINECRAFT WORLD RECORD 6:39" by skycrab1 also appears in YouTube results — [YouTube NemhyWVAY68](https://www.youtube.com/watch?v=NemhyWVAY68)

**Classification table** (my reading of the sources above)

| Run | Date | Fork / MC | Settings disclosed | Time | (a) | (b) | (c) |
|---|---|---|---|---|---|---|---|
| TacoTechnica first run | 2021-05-24 | original / 1.16.4 | random seed; spectator client attached; attempt 9 | not stated (VOD 3:35:02) | yes | no | no |
| badpiggies007 | 2022-01-22 | original | keepInventory ON, Easy, random | 2:35:48 | yes (with a gamerule cheat) | no | no |
| MarvionKirito | 2022-04-03 | own edits | "no deaths and human interaction" | VOD 1:53:08 | yes | no | no |
| K0shachiya | 2022-11-27 | Marvion / 1.19.2 | not stated | 1:35:42 | yes | no | no |
| xercer | 2023-05-27 | Marvion / 1.19.2 | "RSG Bot%" | 1:09:14 | yes | no | no |
| xercer | 2023-12-11 | Marvion, JustaSqu1d or original (unclear) | "allowed mods for speedrunning" + AltoClef/Baritone | 59:00 | yes | no | no |
| Video Maker | 2024-06-22 | JustaSqu1d gist / 1.20.6 | not stated | 54:27 | yes | no | no |
| jlillas | 2024-07-20 | original / 1.18.2 | Bot% rules copied | VOD 5:35:36 | yes | no | no |
| xercer | 2024-07-29 | MiranCZ / likely 1.17.1 | speedrun-legal mods for 1.17.1 | **31:04** | yes | no | no |
| xXiloveemblemsXx | 2025-06-06 | MiranCZ | not stated | < 2 h (VOD 1:38:56) | yes | no | no |

### Inferences
- The fastest documented AltoClef completion is 31:04, about 4.66x the 6:39.8 human record (1,864 s / 399.8 s). That is much closer than the ~10x gap the earlier note computed from the 1:09:14 run. The fastest run's author says the result "all depends on luck", and he had runs at 44 min, 59 min and 1:04 nearby. That fits a heavy-tailed time distribution with a ~45-70 min body, not a reliable sub-35 bot.
- "Verified" does not apply to any of these. No category, verifier or leaderboard exists. The only evidence is each uploader's VOD and description, and IGT versus RTA is never stated.
- Version matters for comparability. Only the 2021 run (1.16.4) is in the 1.16 family. The fast runs are on 1.17.1, 1.19.2 and 1.20.x, which all have post-1.16.2 piglin barter tables and bastion brutes. AltoClef's route does not depend on bartering, though (it hunts Endermen by default), so the version difference affects AltoClef less than it would affect a human 1.16.1 route.
- The 2021 run had an attached spectator client. TacoTechnica flagged this as a gray area himself. That client could not feed the bot information, because AltoClef reads only its own client.
- A YouTube video titled "Meet Clef" (CoderOne, 2026-10-04) is about Cloudflare's "Clef" decision model and has nothing to do with AltoClef. Keep the two apart in any write-up — [YouTube 5Dk3QDvy_WY](https://www.youtube.com/watch?v=5Dk3QDvy_WY)

### Gaps
- The exact IGT/RTA of the 2021 first run is not in any source I could retrieve. The title the description refers to ("the title is the actual time") has been changed. Difficulty for the 2021 run is not stated either.
- The 31:04 run's difficulty, keepInventory state, timing method and attempt count are not in the description. The 1.17.1 version is inferred from the linked mod list, not stated. I could not watch the video to check the in-game timer.
- The "1hr 3min" video (dxbuIJAGlAg) is unavailable. The 44 min run has no video I could find.
- The AltoClef Discord (where runs may be logged) is not publicly indexable and was not accessible.

---

## 2. Forks and maintenance: who maintains what, supported versions (1.16.1 / 1.16.5), loader, last activity, licence, and LLM-driven forks

### Takeaway
The original repo is archived, MIT, last targeted 1.18.2, and has 730 stars. The lineage that matters runs original → MarvionKirito (1.19.2-1.21, created `MarvionBeatMinecraftTask`) → MiranCZ (multi-version 1.16.5-1.21.1, the most maintained, last push 2025-05-20). MiranCZ's separate **`speedrun` branch is a backport of AltoClef and Baritone to Minecraft 1.16.1** (2024-07-18), with a 1.16.1 Baritone jar on his own Maven and a SeedCrackerX hook added 2025-02-19. Everything is Fabric-only (one NeoForge port exists). LLM-driven derivatives are elefant-ai/Player2's ChatClef (AGPL-3.0, 1.17.1-1.21.1) and PlayerEngine (server-side, 1.20.1), plus several small 2026 forks with external control servers. MiranCZ explicitly refuses LLM integration ("no.").

### Cited Findings
**Core lineage (GitHub API, queried 2026-10-06)**
- `gaucho-matrero/altoclef`: 730 stars, 189 forks, MIT, archived = true, created 2020-12-15, `pushed_at` 2024-08-05, description "Plays block game". Branches: `main`, `1.19.4--marvion`, `anarchy-survival`, `death-hole-blocker`, `javadoc`, `shield-develop`. `main` targets 1.18.2 (yarn 1.18.2+build.3). The last commit on main is dated 2023-12-21 ("Update README.md...") — [GitHub API repos/gaucho-matrero/altoclef](https://github.com/gaucho-matrero/altoclef); [gradle.properties](https://github.com/gaucho-matrero/altoclef/blob/main/gradle.properties). A search summary gives the archive date as 2024-06-28 — [search result citing gaucho-matrero/altoclef releases](https://github.com/gaucho-matrero/altoclef/releases) (date not independently confirmed)
- `MarvionKirito/altoclef`: 133 stars, MIT, created 2022-10-31, last push 2024-08-20. The release series runs from 1.19.2 (2022-10-31) through 1.19.3, 1.19.4, 1.20.1, 1.20.2, 1.20.4, 1.20.5 and 1.20.6 to "Altoclef 1.21-beta1" (2024-08-05). Current `gradle.properties`: `minecraft_version=1.21`. The README still says "fabric only... 1.19.2-1.19.4" — [MarvionKirito/altoclef](https://github.com/MarvionKirito/altoclef); [releases](https://github.com/MarvionKirito/altoclef/releases)
- `MiranCZ/altoclef`: 98 stars, MIT, created 2024-04-06, last push 2025-05-20. Release 0.19 (2025-05-03) ships jars for 1.16.5, 1.17.1, 1.18, 1.18.2, 1.19.4, 1.20.1 and more. The README table lists 1.16.5 through 1.21.1, built with the ReplayMod preprocessor. "I am planning to support all versions from 1.16.5 and above." "Can you add integration with LLM? no." Branches: `main`, `dev`, `speedrun`, `general_task_catalogue`, `javadoc` — [MiranCZ/altoclef README](https://github.com/MiranCZ/altoclef); [releases](https://github.com/MiranCZ/altoclef/releases)
- MiranCZ's Baritone fork `MiranCZ/baritone_altoclef` has branches 1.16.5, 1.17.1, 1.18, 1.18.2, 1.19.4, 1.20.1, 1.20.2, 1.20.4, 1.20.5, 1.21.1 and 1.21.4 (no 1.16.1 branch) — [MiranCZ/baritone_altoclef](https://github.com/MiranCZ/baritone_altoclef)

**The 1.16.1 backport (MiranCZ `speedrun` branch)**
- README: "This port is meant for speedrunning purposes... AltoClef's main purpose was to speedrun the game. This branch is aimed to fulfill that goal again. But I would still like the bot to be reliable, so finishing one of hundreds of runs is not what I want to be aiming for. Both AltoClef and Baritone on here have been backported to 1.16.1." Its wish list: "Reliably surviving in less than diamond armor", "Most of the time is spent in the nether, some (at least basic) bastion routing would help so much", "Water navigation, swimming, shipwreck looting would also help (but a whole new pathfinding system would need to be created)", "Zero cycle would be pretty dang cool... I feel like that one is not even possible" — [README on speedrun branch](https://github.com/MiranCZ/altoclef/blob/speedrun/README.md)
- `gradle.properties` on that branch: `minecraft_version=1.16.1`, `yarn_mappings=1.16.1+build.21`, `loader_version=0.15.11`. `build.gradle` pulls `baritone-unoptimized-fabric-1.16.1` from `https://mirancz.github.io/maven/` and uses JvmDowngrader "to downgrade to Java 8" — [gradle.properties](https://github.com/MiranCZ/altoclef/blob/speedrun/gradle.properties); [build.gradle](https://github.com/MiranCZ/altoclef/blob/speedrun/build.gradle). The jar at `https://mirancz.github.io/maven/cabaletta/baritone-unoptimized-fabric/1.16.1/baritone-unoptimized-fabric-1.16.1.jar` returned HTTP 200 on 2026-10-06 (checked with a status-only request; the jar was not kept or run)
- Branch history: "backported to 1.16.1" (2024-07-18, commit ded4d87), then cleanup in 2025-01/02, "removed butler" (2025-02-18), "Implemented SeedCracker API" (2025-02-19, commit 4c97736). Compared with `main` it is 14 commits ahead and 54 behind — [commits on speedrun](https://github.com/MiranCZ/altoclef/commits/speedrun); [compare main...speedrun](https://github.com/MiranCZ/altoclef/compare/main...speedrun)
- The SeedCracker hook: `build.gradle` includes `kaptainwutax:seedcrackerx:0.2.7`, and `SeedListener implements SeedCrackerAPI` stores `pushWorldSeed(long)` in a static field. In the committed code the only other reference is `SeedListener.reset()` in `AltoClef.java`, so the cracked seed is captured but not yet used for routing. The main-branch TODO lists "Maybe add some sort of system that finds and uses seed of the current world?" — [SeedListener.java](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/SeedListener.java); [TODO.md](https://github.com/MiranCZ/altoclef/blob/main/TODO.md)
- The speedrun branch's `BeatMinecraftTask` differs from `main` only in version-adaptation lines (e.g. `IRON_ORE` instead of `RAW_IRON`, `player.inventory`, binding-curse check). Its config keeps 14/12 eyes, 10 beds, 220 food units, `placeSpawnNearEndPortal=false`, `sleepThroughNight=false` — local diff of [speedrun BeatMinecraftTask.java](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/tasks/speedrun/beatgame/BeatMinecraftTask.java) against [main](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/tasks/speedrun/beatgame/BeatMinecraftTask.java); [speedrun BeatMinecraftConfig.java](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/tasks/speedrun/BeatMinecraftConfig.java)
- Official Baritone has no 1.16.1 release. v1.6.1 is "For Minecraft 1.16.2 only", v1.6.2 "For Minecraft 1.16.4 only", and v1.6.3 "For Minecraft 1.16.5 only... Fabric IS supported". The 1.5.x tags are for 1.15.2 — [Baritone v1.6.1](https://github.com/cabaletta/baritone/releases/tag/v1.6.1); [v1.6.2](https://github.com/cabaletta/baritone/releases/tag/v1.6.2); [v1.6.3](https://github.com/cabaletta/baritone/releases/tag/v1.6.3)

**Other forks and derivatives (GitHub API metadata, 2026-10-06)**
- `elefant-ai/chatclef` (Player2): 19 stars, **AGPL-3.0**, created 2025-04-07, last push 2025-09-02. Releases up to 0.18.23 (2025-05-09) with jars for 1.17.1, 1.18, 1.18.2, 1.19.4, 1.20.1, 1.20.2 (0.18.10 also had 1.20.4, 1.21, 1.21.1). "It builds on top of Player2, AltoClef [MiranCZ] and Baritone"; it claims it can "Beat the game solo" — [elefant-ai/chatclef](https://github.com/elefant-ai/chatclef); [releases](https://github.com/elefant-ai/chatclef/releases)
- `elefant-ai/PlayerEngine`: LGPL-3.0, 1.20.1. A "server-side framework" by Goodbird that moves the ChatClef task/command system onto arbitrary `LivingEntity` NPCs, using **Automatone** (a Baritone fork) for navigation, made for the Player2 AI Game Jam. "Send high-level commands like `@get diamond 5`" — [PlayerEngine README](https://github.com/elefant-ai/PlayerEngine); [Goodbird-git/Player2NPC](https://github.com/Goodbird-git/Player2NPC) (18 stars, last push 2026-01-28)
- `adevivo/ai-companion` (7 stars, LGPL-3.0, created 2026-07-21, pushed 2026-09-26): "Autonomous Minecraft companion (Fabric 1.20.1) driven by any OpenAI-compatible LLM... bundles a forked PlayerEngine" — [adevivo/ai-companion](https://github.com/adevivo/ai-companion)
- `3ndetz/autoclef` (18 stars, MIT, last push 2026-03-16): a multiplayer/SkyWars fork for an auto virtual streamer, with "Smooth mouse look (for multiplayer anticheats killaura bypass)" and "Support for connecting Python-scripts using Py4J... interface is two-way" ("You can connect your ChatGPT to the bot", translated from the Russian README) — [3ndetz/autoclef README](https://github.com/3ndetz/autoclef)
- `yuruko/burtcraft` (created 2026-08-02, last commit 2026-08-12): "Give an AI VTuber a real Minecraft body. AltoClef + Baritone driven from Node over a documented wire protocol". It vendors AltoClef and Baritone forks "patched for Minecraft 26.1.2" — [burtcraft README](https://github.com/yuruko/burtcraft)
- `23william90/altoclef-legit` (created 2026-09-29): a "Modernized Fabric fork of AltoClef" for 26.3 (its description says 1.21.1) with a "Legit Movement" mode. It claims ease-in/ease-out rotation capped at 18 deg/tick, no 1-tick snaps, "strict line-of-sight raycasting" so it cannot break or interact through walls, and it forces Baritone `legitMine=true` and `smoothLook=true` — [altoclef-legit README](https://github.com/23william90/altoclef-legit)
- Smaller 2026 forks: `ran4om/kiaclef` (26.2, Litematica building, in-game control panel), `unaveragetech/Belfegor` (1.21.4), `AlgorithmYque/Multi-clef` (multi-agent cooperation), `lsmlbw/altoclef-advancements` (all-advancements attempt), `vexrypt-rgb/TenorClef`, `sanjiuershiqi/altoclef-neoforge-1.21.1` (the only NeoForge port seen), `3ndetz/AUTOCLEF_UPD` ("AltoClef + Tungsten + Baritone"). All have 0-1 stars — [GitHub search "altoclef"](https://github.com/search?q=altoclef&type=repositories)
- Older forks referenced by runners: `JustaSqu1d/altoclef` (1.19.4, last push 2024-08-20), `Meloweh/altoclef` (schematics and macros, 2021), `suda-code/Caltoclef` (Chinese AltoClef) — [JustaSqu1d/altoclef](https://github.com/JustaSqu1d/altoclef); [forks list](https://github.com/gaucho-matrero/altoclef/forks)

### Inferences
- **1.16.1 is solved at the build level.** MiranCZ's `speedrun` branch is a 1.16.1 Fabric build of AltoClef plus Baritone, and nothing else on GitHub is. It is a dormant, single-maintainer branch ("I do not plan to work on this much"), and I found no evidence anyone has finished a run on it. Treat it as "compiles and probably runs", not "proven".
- Licensing differs by fork. Original, Marvion and MiranCZ are MIT (Baritone is LGPL-3.0). ChatClef is AGPL-3.0. Copying ChatClef code into rsg-agent would bring AGPL obligations; MiranCZ code would not.
- The "LLM + AltoClef" pattern already exists in at least four public implementations: ChatClef, PlayerEngine/ai-companion, burtcraft and autoclef (Py4J). All of them treat AltoClef `@commands` as the action vocabulary and feed a text status summary back to the LLM. None of them targets speedrunning or completion time.

### Gaps
- I did not build or run the 1.16.1 speedrun branch, so I cannot confirm that it launches or completes `@gamer` on 1.16.1.
- The JustaSqu1d gist used for the 54:27 run was not inspected.
- Download counts (Modrinth/CurseForge) for ChatClef and MiranCZ jars were not collected.

---

## 3. Architecture from the source: task system, chain priorities, BeatMinecraft decomposition, structure finding, mob handling, Baritone use, inventory, looking, and state read

### Takeaway
AltoClef runs once per client tick (20 Hz). A `TaskRunner` picks the single highest-priority `TaskChain`. Chain priorities are survival-first: lava/fire/MLG 100, water extinguish 90, mob-defense 50-80, food collection 55, user task 50. Inside a chain, a tree of `Task` objects is re-evaluated top-down every tick, and each parent returns the child it wants. That makes the bot a reactive, re-planning-every-tick behaviour tree, not a planner.

Perception is omniscient client memory: every block in every loaded chunk (including underground), every entity in the client world, inventory and container contents, and even a skeleton's bow-draw timer. Actions bypass mouse and keyboard hardware. It sets `KeyBinding` states, writes yaw and pitch directly, and sends `attackEntity`, `clickSlot`, `clickRecipe` and `interactItem` calls to the interaction manager. In the original, it attacks mobs anywhere within reach without facing them.

### Cited Findings
**Scheduling core**
- `TaskRunner.tick()` loops over all chains, keeps the one with the highest `getPriority()`, calls `onInterrupt` on the previously running chain when a different one wins, and ticks only the winner — [TaskRunner.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/tasksystem/TaskRunner.java)
- `Task.tick()` calls `onTick()`, which returns the desired subtask. If the new subtask is not `isEqual` to the old one, the old one is stopped and replaced, unless some task in the current subtree implements `ITaskCanForce` and refuses ("if we're in mid air and MUST complete the parkour movement"). Tasks have `onStart`/`onStop`/`isFinished` and a debug-state string — [Task.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/tasksystem/Task.java)
- `SingleTaskChain` holds one main task; on interrupt it marks itself and `reset()`s the task when it regains control — [SingleTaskChain.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/chains/SingleTaskChain.java)
- Ticking is driven from a `ClientTickMixin` → `ClientTickEvent` → `AltoClef.onClientTick()` → `taskRunner.tick()` — [AltoClef.java (MiranCZ speedrun)](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/AltoClef.java)
- The author's wiki describes the design as "a dichotomous tree/'20 questions game' that can tell a person what to do at any given time". It says the User chain runs by default while "Mob Defense Chain" and "Food Chain" can take higher priority. It names "Baritone breaks/places a block somewhere where it shouldn't" as a common failure, handled with `avoidBlockBreaking(...)` — [Wiki: Big Picture](https://github.com/gaucho-matrero/altoclef/wiki/1:-Documentation:-Big-Picture)

**Chains and priority values (original → MiranCZ)**
- Chains registered in the original: UserTaskChain, MobDefenseChain, DeathMenuChain, PlayerInteractionFixChain, MLGBucketFallChain, WorldSurvivalChain, FoodChain — [AltoClef.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/AltoClef.java). MiranCZ adds `UnstuckChain` and `PreEquipItemChain` — [MiranCZ chains/](https://github.com/MiranCZ/altoclef/tree/main/src/main/java/adris/altoclef/chains)
- `UserTaskChain` returns a constant 50 — [UserTaskChain.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/chains/UserTaskChain.java)
- `WorldSurvivalChain` priorities:
  - 100 for `EscapeFromLavaTask` when in lava, and 100 for putting out fire when standing in fire.
  - 90 to extinguish with a water bucket. It looks down via Baritone `LookBehavior.updateTarget` and presses use; with no bucket it walks to the nearest water at 90.
  - 60 to re-pick-up that water.
  - 60 for `SafeRandomShimmyTask` when stuck in a Nether portal.
  - Drowning is handled outside the priority system: it holds jump when underwater with air below max and not pathing.
  — [WorldSurvivalChain.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/chains/WorldSurvivalChain.java)
- `MLGBucketFallChain`: 100 while "falling oh no" (runs `MLGBucketTask`), 60 to re-collect the placed water within 5.5 blocks — [MLGBucketFallChain.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/chains/MLGBucketFallChain.java)
- `FoodChain`: eating runs outside the priority system. It force-equips the best-scoring food (a saturation/hunger-waste scoring with `foodPickRottenFleshPenalty=100`), holds right-click and pauses Baritone interaction. It refuses to eat while in lava, during mob-defense "acrobatics" or while falling. It returns 55 to run `CollectFoodTask` when the food score drops below `minimumFoodAllowed`, and keeps collecting until `foodUnitsToCollect` — [FoodChain.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/chains/FoodChain.java)
- `UnstuckChain` (MiranCZ) keeps a 500-entry position history. It checks stuck-in-water, powdered snow, an eating glitch and being stuck on an End portal frame, returns 55 with `GetOutOfWaterTask` / `SafeRandomShimmyTask`, and is disabled while furnace, smoker, chest or crafting screens are open — [UnstuckChain.java](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/chains/UnstuckChain.java)
- `DeathMenuChain` auto-respawns (`player.requestRespawn()`), counts deaths, can run a configurable `deathCommand` with `{deathmessage}` substitution, and remembers the last server entry for reconnects — [DeathMenuChain.java (MiranCZ)](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/chains/DeathMenuChain.java)

**Mob defense: what it actually does**
- Original `MobDefenseChain` decision order:
  - Put out adjacent fire by left-clicking it.
  - Yield (NEGATIVE_INFINITY) if eating is critical.
  - Always run the "force field".
  - Flee to 30 blocks (priority 70) from an angry wither skeleton within 6 blocks, or from an angry hoglin/zoglin within 7 blocks when health < 10.
  - Flee fusing creepers to 10 blocks, priority `50 + fuse*50`, i.e. 50-100.
  - Dodge projectiles predicted to pass within 2 blocks horizontally and 10 vertically (priority 65; ghast and dragon fireballs ignored).
  - When "vulnerable" (armor ≤ 15 and HP < 3, armor < 10 and HP < 10, or armor < 5 and HP < 18) and an angry non-skeleton hostile is within 8 blocks, flee to 30 blocks (70).
  - Otherwise, give each hostile a timer: skeletons and witches within 18 blocks, others within 5, and only if the mob has line of sight to the player. When the timer exceeds `killHostileWhenCloseForSeconds`, compare `canDealWith = ceil(armor*3.6/20 + swordDamage*0.8) + 1` with the number of such mobs. Fight with `KillEntitiesTask` (65) if able, else flee 30 blocks (80).
  - Keep fleeing until the run-away task finishes.
  — [MobDefenseChain.java (original)](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/chains/MobDefenseChain.java)
- **Mobs behind the player (original).** The "force field" is a kill aura. Every tick it collects every close `Monster` that is hostile and `seesPlayer` (the mob's line of sight to the player within 10 blocks), plus ghast fireballs, and calls `PlayerExtraController.attack(entity)`. That method is `interactionManager.attackEntity(player, entity)` plus `swingHand`, gated only by reach range. **It never rotates toward the target**, so mobs behind or beside the bot are hit without being looked at. Strategies are FASTEST, DELAY (waits for full attack cooldown) and SMART (≤ 2 targets or all skeletons → delayed; otherwise closest target every 0.2 s) — [KillAura.java (original)](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/control/KillAura.java); [PlayerExtraController.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/control/PlayerExtraController.java)
- MiranCZ changed this. `KillAura.attack` now calls `LookHelper.lookAt` at the target's x, y + height/1.4, z before attacking (except fireballs). Attacks happen only when on ground, falling, or in water (crit-friendly), and the sword is equipped. The aura also raises a **shield**: it looks at the nearest target's eyes, moves the shield to the offhand by slot click, and holds sneak plus right-click. Creepers, hoglins, zoglins, wardens and withers are excluded — [KillAura.java (MiranCZ)](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/control/KillAura.java)
- MiranCZ `MobDefenseChain` additions:
  - Shield-block fusing creepers when fuse > 0.5 and it is safe to cancel the path, instead of fleeing.
  - Shield-block incoming projectiles (60).
  - With HP ≤ 10 and no shield, build a `ProjectileProtectionWallTask` from throwaway blocks or dodge (65).
  - Count a hostile as threatening at 10 blocks, or 20 blocks for ranged/poisonous mobs (35 without a shield).
  - `getDangerousnessScore` adds +1 for endermen, slimes and blazes and +5 for trident drowned. `canDealWith` adds +3 with shield and sword.
  - An `ignoredMobs` list (warden, wither, enderman, blaze, wither skeleton, hoglin, zoglin, piglin brute, vindicator, magma cube) is only fought when HP ≤ 10.
  - A `DragonBreathTracker` escape.
  - Skeleton shots are anticipated by reading `skeleton.getItemUseTime() > 15` ("it takes 5 ticks to raise the shield").
  — [MobDefenseChain.java (MiranCZ)](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/chains/MobDefenseChain.java)

**Structure and resource finding**
- Original `BlockTracker` rescans asynchronously every 7 s (2 s after new blocks appear) using Baritone's `MineProcess.searchWorld` over loaded chunks, keeping at most 100 positions per block type and 10,000 total, with a 128-block cutoff and 4 unreachable attempts before blacklisting — [BlockTracker.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/trackers/BlockTracker.java)
- MiranCZ `BlockScanner` does a breadth-first walk over loaded chunks from the player's chunk. For each chunk it iterates **every x, y, z from bottom to top** and records the positions of tracked block types. It rescans chunks every 80 ticks, always rescans the 2 nearest chunk rings, and is called with unlimited count and radius — [BlockScanner.java](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/trackers/BlockScanner.java)
- `EntityTracker` iterates `MinecraftClient.getInstance().world.getEntities()`, i.e. every entity the client has loaded, regardless of line of sight — [EntityTracker.java (MiranCZ)](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/trackers/EntityTracker.java)
- Marvion's `MarvionBeatMinecraftTask` has `renderDistanceManipulation=true` by default. It periodically sets the client view distance to **32** and entity distance scaling to 5.0 while searching for logs, food or beds, to 12 during stronghold location, and to 2 otherwise. This inflates the loaded, scannable area on demand — [MarvionBeatMinecraftTask.java](https://github.com/MarvionKirito/altoclef/blob/main/src/main/java/adris/altoclef/tasks/speedrun/MarvionBeatMinecraftTask.java); [BeatMinecraftConfig.java (Marvion)](https://github.com/MarvionKirito/altoclef/blob/main/src/main/java/adris/altoclef/tasks/speedrun/BeatMinecraftConfig.java)
- Marvion's config adds `minFoodUnits=180`, `ironGearBeforeDiamondGear=true`, `getShield=true` and `buildMaterialCount=64` over the original; `WaitForDragonAndPearlTask` pillars about 42 blocks high, 30 blocks from the portal, to pearl onto the perched dragon — [BeatMinecraftConfig.java (Marvion)](https://github.com/MarvionKirito/altoclef/blob/main/src/main/java/adris/altoclef/tasks/speedrun/BeatMinecraftConfig.java); [WaitForDragonAndPearlTask.java](https://github.com/MarvionKirito/altoclef/blob/main/src/main/java/adris/altoclef/tasks/speedrun/WaitForDragonAndPearlTask.java)
- Stronghold travel: `GoToStrongholdPortalTask` runs the eye-triangulation task, then `FastTravelTask(strongholdCoordinates, 300, true)`. That task goes via the Nether and builds a portal at the /8 coordinates if it has 10 obsidian or a diamond pickaxe plus flint and steel, otherwise walking. This matches the 59:00 run's "re-enters the nether and collects obsidian to make a new portal at the stronghold location" — [GoToStrongholdPortalTask.java](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/tasks/movement/GoToStrongholdPortalTask.java); [FastTravelTask.java](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/tasks/movement/FastTravelTask.java)
- MiranCZ's `BeatMinecraftTask` debug states show the remaining control flow: "Waiting for chunks to load", "Bed strats" / "No beds, regular strats.", "Getting beds before stronghold search.", "Locating End Portal...", "Breaking silverfish spawner.", "Searching for fortress", "Getting Blaze Rods", "Going to biome", "Getting Ender Pearls", "Waiting for endermen to spawn...", "Neither fortress or warped forest found... wandering", "Priority: <score>, <resource>" — [BeatMinecraftTask.java (speedrun branch)](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/tasks/speedrun/beatgame/BeatMinecraftTask.java)

**How it uses Baritone**
- Across MiranCZ's code, the Baritone calls are mostly `getPathingBehavior().isPathing/forceCancel/isSafeToCancel/requestPause`, `getCustomGoalProcess().setGoalAndPath(goal)` (goal-directed travel), `getExploreProcess().explore`, and `getBuilderProcess().build/clearArea`. Block scanning reuses Baritone's world-search code. Mining and collection logic lives in AltoClef tasks — local grep of [MiranCZ/altoclef](https://github.com/MiranCZ/altoclef); [CustomBaritoneGoalTask.java](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/tasks/movement/CustomBaritoneGoalTask.java)
- Baritone settings AltoClef forces at start-up:
  - `freeLook=false`, so the rendered camera follows Baritone's rotations.
  - `allowParkour`/`allowParkourAscend`/`allowParkourPlace=false`, `allowDiagonalAscend`/`Descend=false`, `allowInventory=true`.
  - `blocksToAvoid` = twisting vines, sweet berry bush, warped roots, vines, grass, ferns, tall grass.
  - Never break Nether portal blocks; `mineScanDroppedItems=false`; `randomLooking=0`.
  - Water-bucket placement handled by AltoClef ("configurePlaceBucketButDontFall").
  - `legitMine` is never set, so its default `false` (X-ray mining) applies.
  — [AltoClef.java initializeBaritoneSettings (speedrun branch)](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/AltoClef.java)

**How it presses keys, looks, and handles inventory**
- `InputControls` maps abstract inputs (forward, back, left, right, attack, use, jump, sneak, sprint) to `GameOptions` key bindings and calls `KeyBinding.setPressed(true)` and `KeyBinding.onKeyPressed(...)`. A one-tick "press" auto-releases on the next tick. `forceLook(yaw, pitch)` writes `player.setYaw/setPitch` directly — [InputControls.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/control/InputControls.java)
- `LookHelper.lookAt` sets the Baritone look target **and** writes `player.setYaw/setPitch` in the same tick, i.e. an instant snap. `seesPlayer`/`cleanLineOfSight` are raycasts from the mob's eye to the player — [LookHelper.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/util/helpers/LookHelper.java)
- `SlotHandler.clickSlot` rate-limits slot actions with `containerItemMoveDelay` and sends `interactionManager.clickSlot(syncId, windowSlot, button, SlotActionType, player)` (PICKUP, SWAP, QUICK_MOVE), with no cursor motion — [SlotHandler.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/control/SlotHandler.java)
- Recipe-book crafting sends `interactionManager.clickRecipe(syncId, recipe, true)`. Container tasks close screens with `player.closeHandledScreen()` — [CraftGenericWithRecipeBooksTask.java](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/tasks/CraftGenericWithRecipeBooksTask.java); [StorageHelper.java](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/util/helpers/StorageHelper.java)

### Inferences
- Priority values give the real policy: hazards (100) > water/fire handling (90) > being outnumbered (80) > danger fleeing (70) > projectile and fight responses (65) > shielding (60) > food collection and unstuck (55) > the actual game plan (50). The same ordering is a reasonable default for rsg-agent's own reflex layer. The specific thresholds (`canDealWith`, 8/10/20/30-block radii, the vulnerability table) are hand-tuned and come with no data.
- Most of AltoClef's survival competence depends on state no pixel agent has:
  - the creeper fuse value;
  - projectile trajectories, from which it computes the closest approach;
  - mob line of sight, via a raycast from the mob;
  - skeleton bow-draw ticks;
  - "angry at player" flags;
  - the full block list of every loaded chunk.
  The original kill aura also hits targets it is not facing. A behaviour-cloned or distilled version would inherit decisions the student cannot ground. The MiranCZ aim-then-hit change and the 2026 `altoclef-legit` fork (rotation-limited, line-of-sight-gated) are the closest existing steps toward a "fair" teacher.
- The tick-level re-evaluation with interruptible subtasks is the right shape for a reflex layer under a slow LLM strategist. It is also why AltoClef loops (flee ↔ collect, drop ↔ re-pick-up): with no memory of commitment, each tick re-decides from scratch, guarded only by `ITaskCanForce` and timers.

### Gaps
- I did not trace `KillEntitiesTask`/`AbstractKillEntityTask` approach paths in full, or how Baritone pathing and the aura interact when several mobs approach from different sides.
- I did not inspect `ProjectileHelper.calculateArrowClosestApproach` numerically.
- No profiling of per-tick CPU cost was done (issues report lag on `@gamer` start; see section 4).

---

## 4. Measured or anecdotal success rates and failure modes

### Takeaway
No source gives a measured success rate for any AltoClef version on random seeds. The quantitative anecdotes:
- 2021: 1 success in 9 streamed attempts.
- xercer's late-2023 batch: "one of eight other runs that were completed somewhat quickly".
- 2024: "It all depends on luck".
- MiranCZ's stated goal: avoid "finishing one of hundreds of runs".

Failure modes cluster into three groups: (1) movement and terrain (water, soul sand, powdered snow, lava escape, voiding while pillaring); (2) combat misjudgement (skeletons ignored until close, Endermen eye contact, hitting zombified piglins, bastions); (3) inventory/crafting loops and crashes.

### Cited Findings
- First success on the 9th streamed attempt after ~24 h of streams — [TacoTechnica description](https://www.youtube.com/watch?v=baAa6s8tahA)
- xercer: "This is one of eight other runs that were completed somewhat quickly, the next fastest being a 1h 4m run" — [YouTube l7LzfHnyiUM](https://www.youtube.com/watch?v=l7LzfHnyiUM). xercer 2024: "I got a 44m run not long before this as well. It all depends on luck" — [YouTube AQcNnlkcB5Y](https://www.youtube.com/watch?v=AQcNnlkcB5Y)
- MiranCZ: "I would still like the bot to be reliable, so finishing one of hundreds of runs is not what I want to be aiming for" — [speedrun branch README](https://github.com/MiranCZ/altoclef/blob/speedrun/README.md)
- Issue #145 (2021-12-11), "Bot Dies often in Gamer run": "the bot dies often to skeletons, which it ignores unless they are within range of sword", and after death "it keeps going back to hole and falling and dyeing over and over trying to get its stuff back". The suggested workaround is `killAnnoyingHostileWhenCloseForSeconds: 5.0`. A maintainer closed it pending "major re-works" — [issue #145](https://github.com/gaucho-matrero/altoclef/issues/145)
- Other original-repo `@gamer`-related issues:
  - Stored-blaze-rod search before the Enderman hunt (#131).
  - Gear ignored (#125).
  - Failing to set spawn on non-English clients (#320).
  - Eye-of-ender crafting failures (#279, #285).
  - "Eating in Nether often does simply not work" (#242).
  - Pearls collected from piglins instead of Endermen in a warped forest (#180).
  - Crashes on `@gamer` (#326, #346).
  - "Big lag spikes" (#138).
  - "Keeps on changing player rotation" (#262).
  - Infinite loops on offhand (#271) and full inventory (#276).
  — [gaucho-matrero/altoclef issues](https://github.com/gaucho-matrero/altoclef/issues?q=gamer)
- MiranCZ issues mentioning `@gamer`: #1 crash "failed to find valid wander position in lavacasted end" (2024-04-20), #15 lag at `@gamer` start (2024-07-28), #32 "`@Gamer` command unexpectedly stops working in 1.21.1" (2025-02-25), #51 "Bot crashes gamer command (inventory bug)" (opened 2025-10-22, still open) — [MiranCZ/altoclef issues](https://github.com/MiranCZ/altoclef/issues)
- MiranCZ TODO "Common death causes": escaping from lava; looking Endermen in the eyes; hitting pigmen in the Nether; "Maybe avoid bastions somehow?" — [TODO.md](https://github.com/MiranCZ/altoclef/blob/main/TODO.md)
- Runner comments: "soul sand is bariton's kryptonite" — [K0shachiya](https://www.youtube.com/watch?v=sJboJQJU-qI). Water travel needs "a whole new pathfinding system" — [MiranCZ speedrun README](https://github.com/MiranCZ/altoclef/blob/speedrun/README.md). burtcraft patched its Baritone fork "for not swimming across oceans" — [burtcraft README](https://github.com/yuruko/burtcraft)
- Time sinks visible in the 59:00 run's timestamps: about 13 min on Enderman hunting (28:25 → 41:30) and about 24 min of Overworld gearing before the Nether (0:00 → 24:09), including diamond armour — [YouTube l7LzfHnyiUM](https://www.youtube.com/watch?v=l7LzfHnyiUM)

### Inferences
- A rough reliability prior, for planning only: of the order of 1 completion per several attempts for current forks, with a wide time spread (31 min to 2.5 h for completions). It is not a rate; no denominator has been published. If rsg-agent wants AltoClef as a baseline, the first deliverable should be a measured success rate and time distribution over N random seeds on the 1.16.1 branch.
- The death causes MiranCZ lists (Enderman gaze, hitting pigmen, bastions, lava) are exactly the hazards the RSG 1.16.1 route deliberately enters (bastion bartering, Nether lava). AltoClef's default avoids that route (Enderman hunt, full diamond armour), which is why it is slow. Its survival logic is not evidence of safety on a human-style route.

### Gaps
- No public dataset of AltoClef runs (seeds, outcomes, death causes) exists that I could find.
- Discord logs, where most run reports likely live, were not accessible.

---

## 5. External control surface: chat commands, butler, APIs, and how an external program or LLM can drive AltoClef

### Takeaway
Upstream AltoClef (original and MiranCZ) has **no network interface**. You control it with `@`-prefixed commands typed into the local chat box (intercepted before sending), whispers from whitelisted players (the Butler), a JSON settings file, a Ctrl+K stop key, or the in-process Java API (`AltoClef.getCommandExecutor().execute(cmd, onFinish, onError)`, `runUserTask(Task, onFinish)`). Every LLM integration so far adds a bridge: ChatClef (HTTP client to the local Player2 app, JSON {reason, command, message}), autoclef (Py4J), burtcraft (localhost TCP newline-JSON server), PlayerEngine/ai-companion (server-side). All of them use `@commands` as the action space and a text status dump as the observation.

### Cited Findings
- Command list in the original: help, coords, equip, follow, food, **gamer** ("Beats the game epic style"), get (`@get [cobblestone 40, wooden_door, glass 4]`), list, give, deposit, stash, **goto** (`{x} {y} {z} {dimension}`), inventory, locate_structure (stronghold or desert temple), punk, reload_settings, gamma, status, stop (also Ctrl+K), test {name}. Commands chain with `;`, e.g. `@get iron_axe;get log 100;goto 0 0;give Player log 100` — [usage.md (original)](https://github.com/gaucho-matrero/altoclef/blob/main/usage.md); [AltoClefCommands.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/AltoClefCommands.java)
- The local chat hook: `ChatInputMixin` injects at `ClientPlayerEntity.sendChatMessage` HEAD and publishes a `SendChatEvent`. If `isClientCommand(line)` (prefix `@` by default), the message is cancelled, so it never reaches the server, and executed locally — [ChatInputMixin.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/mixins/ChatInputMixin.java); [AltoClef.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/AltoClef.java); [Settings.java (commandPrefix "@", idleCommand)](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/Settings.java)
- The Butler system parses incoming whispers ("<USER> whispers to you: <MESSAGE>"). It authorises against `altoclef_butler_whitelist.txt`/`blacklist.txt`, ignores messages starting with "` " (from other bots), and replies via `/msg`. MiranCZ removed the butler on the `speedrun` branch — [Butler.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/butler/Butler.java); [usage.md](https://github.com/gaucho-matrero/altoclef/blob/main/usage.md); [speedrun commits](https://github.com/MiranCZ/altoclef/commits/speedrun)
- No socket or HTTP server in upstream: a grep for `Socket|HttpServer|HttpClient|WebSocket` over the original and MiranCZ sources found nothing. burtcraft's author: "AltoClef has **no network interface of its own**. The only way in is a command string handed to `AltoClef.getCommandExecutor()`" — local grep; [burtcraft README](https://github.com/yuruko/burtcraft)
- Programmatic entry points: `AltoClef.getCommandExecutor()` (static), `runUserTask(Task)`, `runUserTask(Task, Runnable onFinish)`, `getUserTaskChain()` — [AltoClef.java (MiranCZ speedrun)](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/AltoClef.java). Custom commands can be added from a separate mod, per the official example repo — [gaucho-matrero/altoclef-example](https://github.com/gaucho-matrero/altoclef-example)
- **ChatClef (Player2).**
  - `Player2APIService` talks HTTP to `http://127.0.0.1:4315`: `/v1/chat/completions`, `/v1/selected_characters`, `/v1/tts/speak`, `/v1/stt/start|stop`, `/v1/health`.
  - The system prompt asks for JSON with `reason`, `command` ("You can only run one command at a time! To replace the current one just write the new one") and `message`.
  - Each user turn is wrapped with `worldStatus` (weather, dimension, spawn, nearby blocks, nearby hostiles, players, difficulty, time), `agentStatus` (health, food, saturation, inventory, taskStatus, oxygen, armour, gamemode) and recent `gameDebugMessages`.
  - The returned command is prefixed with `@` and executed. On finish the bridge queues "Command feedback: X finished running. What shall we do next?"; on error, "X FAILED. The error was ...".
  — [AICommandBridge.java](https://github.com/elefant-ai/chatclef/blob/main/src/main/java/adris/altoclef/player2api/AICommandBridge.java); [Player2APIService.java](https://github.com/elefant-ai/chatclef/blob/main/src/main/java/adris/altoclef/player2api/Player2APIService.java); [AgentStatus.java](https://github.com/elefant-ai/chatclef/blob/main/src/main/java/adris/altoclef/player2api/status/AgentStatus.java); [WorldStatus.java](https://github.com/elefant-ai/chatclef/blob/main/src/main/java/adris/altoclef/player2api/status/WorldStatus.java)
- Player2 describes ChatClef as "a client-side mod that can force the AI character to play Minecraft for you or with you if you can open a second client" ("internal dev testing video") — [Player2, "chatClef dev video"](https://www.youtube.com/watch?v=HmK-REux1Kg)
- **burtcraft wire protocol.**
  - Two localhost hops: VTuber ws server :7431 ↔ bridge ↔ in-game `ExternalControlServer` TCP :7440 (port via `-Daltoclef.control.port`).
  - The bridge sends `{"type":"command","id":..,"command":"get diamond 3"}` or a raw chat line.
  - The game replies `ack`, `finished`, `error` (aborted finishes arrive as errors), `state` (~every 2 s), `event` and `hello`.
  - "Completion is real. An action finishes when AltoClef's actual `onFinish`/`onError` fires."
  - The in-game server class is 3,480 lines.
  — [docs/PROTOCOL.md](https://github.com/yuruko/burtcraft/blob/main/docs/PROTOCOL.md); [ExternalControlServer.java](https://github.com/yuruko/burtcraft/blob/main/altoclef/src/main/java/adris/altoclef/external/ExternalControlServer.java)
- autoclef: Py4J two-way bridge ("you can send to Python-side position, etc. / you can send to Java-side AltoClef commands, chat msgs") — [3ndetz/autoclef](https://github.com/3ndetz/autoclef)

### Inferences
- An external Python/LLM process can drive stock AltoClef with **no code changes** by focusing the game window and typing `@goto x y z` or `@get blaze_rod 7` into chat with OS keyboard events. The mixin intercepts the line before it reaches the server. That is compatible with a keyboard-only actuator, but the bot then acts on privileged state, so the run is no longer (c).
- For anything programmatic (completion callbacks, status polling), the cleanest pattern is burtcraft-style: a small in-process TCP/JSON server that calls `getCommandExecutor().execute(cmd, onFinish, onError)` and streams state. ChatClef shows the LLM side (one command at a time, finish/fail feedback messages). Both are recent hobby code (burtcraft targets 26.1.2; ChatClef AGPL), so rsg-agent would port the idea rather than the code.

### Gaps
- I did not read burtcraft's `ExternalControlServer` in full (3,480 lines), e.g. how it serialises state or handles AltoClef thread safety.
- ChatClef's success at "beat the game solo" through the LLM layer is claimed, not demonstrated in any video I found (the one Player2 video is a 2:29 dev test).

---

## 6. Is AltoClef a sensible rsg-agent plug-in, and in what role?

### Takeaway
Yes, as an off-line tool: a privileged teacher/oracle, a scenario generator and a baseline. No, as a component inside a run that claims (b) or (c). A 1.16.1 build exists (MiranCZ `speedrun` branch). AltoClef's chain-priority reflex design and its `@command` vocabulary are good templates. But AltoClef finds things through walls, aims by writing rotation, hits without facing, reads mob internals and acts through game-internal calls. Any run in which it acts would satisfy only (a), which AltoClef forks already achieved in 2021, with 31:04 as the best self-reported time.

### Cited Findings
- The rsg-agent target (from the task brief): Minecraft Java 1.16.1 RSG from screen pixels with keyboard and mouse, safety-first, pause-stepped, with a frontier LLM strategist.
- AltoClef state access and actuation are internal: client world block scans, client entity list, `attackEntity`, `clickSlot`, `clickRecipe`, key-binding pokes, yaw/pitch writes — section 3 citations ([BlockScanner.java](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/trackers/BlockScanner.java), [KillAura.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/control/KillAura.java), [SlotHandler.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/control/SlotHandler.java), [InputControls.java](https://github.com/gaucho-matrero/altoclef/blob/main/src/main/java/adris/altoclef/control/InputControls.java))
- Speedrun rules ban programs that gain information about the world, macros that emulate human movement, and seed cracking — [rules v7 PDF](https://drive.google.com/file/d/1B-u0JLwNC352rSahJIglRKW8h90TRpNh/preview) (via the earlier note). The 1.16.1 branch bundles SeedCrackerX — [speedrun build.gradle](https://github.com/MiranCZ/altoclef/blob/speedrun/build.gradle)
- A 2026 fork shows the "fairer teacher" settings are reachable: legitMine, smoothLook, rotation cap of 18 deg/tick, line-of-sight-gated interaction — [altoclef-legit README](https://github.com/23william90/altoclef-legit)
- AltoClef sets Baritone `freeLook=false`, so the rendered first-person view follows the bot's rotations. That matters for recording frames aligned with actions — [AltoClef.java (speedrun)](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/AltoClef.java)

### Inferences
- **Roles that keep rsg-agent's (c) claim intact:**
  1. **Baseline.** Run the 1.16.1 branch's `@gamer` on N fresh random seeds to get the first real success-rate and time distribution for a privileged scripted bot on 1.16.1. That is the number rsg-agent must beat to say anything beyond "has been done".
  2. **Scenario generator.** Use `@goto`/`@get` chains in a separate setup phase to drive worlds into curriculum states (in the Nether with 7 rods, at a portal room, and so on), then hand off to the pixel agent. Mark these as non-run episodes.
  3. **Teacher / labeller.** With `freeLook=false`, record frames plus logged key states and rotation deltas. Prefer legit settings (legitMine, smooth rotation, MiranCZ aim-before-hit) so labels are groundable from pixels. Expect the unobservability problem the earlier note describes.
  4. **Evaluation oracle.** AltoClef's trackers can score an episode (nearest fortress distance, eyes held, frames filled) out-of-band.
  5. **Design template.** Copy the chain-priority ordering and the `ITaskCanForce` "don't interrupt mid-parkour" idea into rsg-agent's reflex layer, and copy ChatClef/burtcraft's "one command at a time, explicit finish/fail feedback" contract for the LLM strategist.
- **Roles that would collapse the claim to (a):** any in-run use of AltoClef or Baritone movement, trackers or `@commands`, even when triggered by OS keystrokes into chat. AltoClef-family bots already own (a), with dozens of completions and a 31:04 self-reported best, so an rsg-agent run that leaned on it would not be new.
- **Practical friction:**
  - The 1.16.1 branch is dormant, single-maintainer and untested by anyone public.
  - It defaults to the slow "safe casual" route (diamond armour, Enderman hunting, 10 beds); bastions are explicitly unsupported.
  - Its README says Baritone configs must be cleared, and "Altoclef is not intended to be used with other mods" ([MiranCZ README](https://github.com/MiranCZ/altoclef)). Co-existing with speedrun-legal mods (SpeedRunIGT, Atum, etc.) is unverified, although xercer ran it alongside the 1.17.1 legal mod set.

### Gaps
- No one has published a measurement of AltoClef on 1.16.1, or of AltoClef restricted to line-of-sight information. Both would be direct experiments for rsg-agent.
- I did not check whether the 1.16.1 branch works with Atum/SpeedRunIGT/SeedQueue in the same instance.
