# Verification 2: adversarial audit of the AltoClef/Baritone RSG notes (completion times, dates, settings, seed types, and any faster random-seed run)

Audit date: 2026-10-06. Scope: `bot_rsg_completion_claims.md` and `altoclef_deep_dive.md` (primary), with cross-checks against `baritone_deep_dive.md`, `integration_fit_for_rsg_agent.md`, `llm_on_baritone_altoclef.md` and the earlier `../Minecraft RSG AI agent design/scripted_bots_and_harness_tooling.md`. The existing notes were not edited.

Method:
- YouTube metadata (title, length, publish date, live-stream start and end, description) was re-read from each watch page's `ytInitialPlayerResponse`.
- Public comments were read through YouTube's web comment endpoint.
- Video thumbnails and YouTube storyboard frames (the scrub-bar preview images) were viewed for on-screen timers and AltoClef debug overlays.
- Old video titles came from Wayback Machine snapshots.
- Git facts came from GitHub `.patch` and `.atom` endpoints and raw files. The GitHub REST API was rate-limited during this audit, so it was not used.
- Manifold data came from its public API.
- A status-only HEAD request was made to the hosted 1.16.1 Baritone jar. Nothing was downloaded, built or run.

Claim classes used, as in the notes:
- **(a)** any means on a seed nobody chose;
- **(b)** speedrun.com / MCSR Random Seed Glitchless rules;
- **(c)** pixels in, keyboard and mouse out.

---

## 1. Do the recorded AltoClef/Baritone completion times, dates, settings and seed types match primary sources?

### Takeaway
The notes' headline numbers hold up, and two of their gaps can now be closed.
- **The 31:04 record is real and is in-game time (IGT).** SpeedRunIGT reads IGT 31:04.857 and RTA (real-time) 31:17.913 when the timer stops. The on-screen overlay shows MiranCZ's "Miran version" beat-the-game task.
- **The 2021 first completion took 3:08:03 by the bot's own timer, not "~3.5 h".** 3:35:02 is the length of the video, not the run.
- **One date needs a nuance.** MiranCZ's "backported to 1.16.1" commit was *authored* on 2024-07-18 but *committed* to the `speedrun` branch on 2025-02-16. The original repo's archive date (2024-06-28), which the notes marked as unconfirmed, is now confirmed.

Seed type is still undocumented for the 31:04 run.

### Cited Findings

**TacoTechnica, first completion (2021)**
- The video was originally titled **"Minecraft but Beaten by a Bot (Random Seed) [WR 3:08:03]"** (Wayback snapshots of 2021-09-04 and 2021-10-15) — [Wayback 2021-09-04](https://web.archive.org/web/20210904193828/https://www.youtube.com/watch?v=baAa6s8tahA&feature=youtu.be); [Wayback 2021-10-15](https://web.archive.org/web/20211015144809/https://www.youtube.com/watch?v=baAa6s8tahA&gl=US&hl=en). The current title is "Bot Beats Minecraft for the First Time (Baritone Random Seed Any%)".
- The description says "the title is the actual time, recorded by the bot itself" and "the time on the thumbnail doesn't match the time in the title. The thumbnail is from livesplit" — [YouTube baAa6s8tahA](https://www.youtube.com/watch?v=baAa6s8tahA).
- The thumbnail shows LiveSplit at **3:08:13.35** next to a "Free the End" advancement toast — [thumbnail](https://i.ytimg.com/vi/baAa6s8tahA/maxresdefault.jpg).
- A commenter (@lostfonothing, about 3 years ago) wrote "3:08:04.10 was the total time btw" — [YouTube baAa6s8tahA comments](https://www.youtube.com/watch?v=baAa6s8tahA).
- Other details confirmed: published 2021-05-31, video 12,902 s (3:35:02), "ninth attempt streamed live", "24 total hours of streaming", the Bot% rules text, and the spectator "gray area" note — [YouTube baAa6s8tahA](https://www.youtube.com/watch?v=baAa6s8tahA).
- The README line "Became the first bot to beat Minecraft fully autonomously on May 24, 2021" is confirmed — [gaucho-matrero/altoclef README](https://github.com/gaucho-matrero/altoclef).
- Build at commit `ea2ef94`: `minecraft_version=1.16.4`, `yarn_mappings=1.16.4+build.9`, `libs/baritone-1.6.2-dev.jar`, all confirmed. The commit is "Nitpicky readme changes for readablity" by CodeF53, dated 2021-05-23 19:50 -0600 (2021-05-24 01:50 UTC) — [gradle.properties @ ea2ef94](https://github.com/gaucho-matrero/altoclef/blob/ea2ef9423e0f6d3423550d04d6aa4258f4916f1c/gradle.properties); [commit ea2ef94](https://github.com/gaucho-matrero/altoclef/commit/ea2ef9423e0f6d3423550d04d6aa4258f4916f1c).
- The next commit, "BeatMinecraft: End Portal Fixes for major bugs", is dated 2021-05-25 05:02 -0400 — [commit e80a41d](https://github.com/gaucho-matrero/altoclef/commit/e80a41d85cd590b113753e0a70e2dc75ed707498).
- The run's difficulty and the Minecraft version shown on screen are still not stated in any primary text — [YouTube baAa6s8tahA](https://www.youtube.com/watch?v=baAa6s8tahA).

**xercer (cylvin), 31:04 (2024-07-29)**
- Title "…Unbelievable Minecraft Bot Speedrun in 31:04 [Bot% WR]", published 2024-07-29, 1,946 s long. The channel is now named "xercer (aka cylvin) **[Archive]**". The description is only: "I got a 44m run not long before this as well. It all depends on luck", a link to MiranCZ/altoclef, and "Other mods used: https://mods.tildejustin.dev/ (1.17.1)" — [YouTube AQcNnlkcB5Y](https://www.youtube.com/watch?v=AQcNnlkcB5Y).
- **Timing method, now resolved.**
  - The thumbnail shows a SpeedRunIGT-style timer at RTA 29:25.059 / IGT 29:13.559 during the dragon fight.
  - The AltoClef overlay reads "BeatMinecraftTask (Beating the game (Miran version)) Bed strats" and "KillEnderDragonWithBedsTask (Bedding the Ender Dragon)" — [thumbnail](https://i.ytimg.com/vi/AQcNnlkcB5Y/maxresdefault.jpg).
  - The last storyboard frames show "Dragon is dead" at about RTA 31:05. The timer then freezes at **RTA 31:17.913 / IGT 31:04.857** as the player is back in the Overworld after the credits.
  - A chat line reads roughly "User Task FINISHED. Took 31 minutes and 18… seconds". A chat line beginning "Seed:" appears afterwards, but its digits cannot be read at storyboard resolution — [YouTube AQcNnlkcB5Y](https://www.youtube.com/watch?v=AQcNnlkcB5Y) (storyboard frames 189-195).
  - So the "31:04" in the title is IGT. The RTA is 31:17.9.
- Seed type: the only comment asking "seed?" (@Bdawg-z14) is unanswered. Difficulty and keepInventory are not disclosed — [YouTube AQcNnlkcB5Y comments](https://www.youtube.com/watch?v=AQcNnlkcB5Y).
- Channel inventory: the "[Archive]" channel holds three Bot% uploads (1:09:14, the sub-1-hour run, 31:04) and one stream, "Bot Speedruns Minecraft Live" (2024-01-27, 4:16:46, "Just testing livestreaming with the bot running"). No newer or faster upload was found, and no successor "cylvin" channel turned up in search — [YouTube KiSpP208xPo](https://www.youtube.com/watch?v=KiSpP208xPo); [YouTube search results for "cylvin altoclef" (2026-10-06)](https://www.youtube.com/results?search_query=cylvin+altoclef).

**xercer, sub-1-hour run (2023-12-11)**
- Description confirmed verbatim: "on a random seed, without ANY human interaction or intervention", "only used the allowed mods for speedrunning, and the AltoClef/Baritone mods", "one of eight other runs… next fastest being a 1h 4m run", plus the chapter list — [YouTube l7LzfHnyiUM](https://www.youtube.com/watch?v=l7LzfHnyiUM).
- The thumbnail shows the dragon's death animation at **RTA 57:50.891 / IGT 57:43.717**. The finish was therefore about 57:44-57:55 IGT, not "59:00" (59:00 is the video length) — [thumbnail](https://i.ytimg.com/vi/l7LzfHnyiUM/maxresdefault.jpg).
- A commenter advised turning off "render distance manipulation" — [YouTube l7LzfHnyiUM comments](https://www.youtube.com/watch?v=l7LzfHnyiUM). That option (`renderDistanceManipulation = true`) exists in Marvion's and JustaSqu1d's `BeatMinecraftConfig`, but not in MiranCZ's or the original's — [Marvion config](https://github.com/MarvionKirito/altoclef/blob/main/src/main/java/adris/altoclef/tasks/speedrun/BeatMinecraftConfig.java); [JustaSqu1d config](https://github.com/JustaSqu1d/altoclef/blob/main/src/main/java/adris/altoclef/tasks/speedrun/BeatMinecraftConfig.java); [MiranCZ config](https://github.com/MiranCZ/altoclef/blob/main/src/main/java/adris/altoclef/tasks/speedrun/BeatMinecraftConfig.java).

**Other runs re-checked**
- 1:09:14 run: 1.19.2, Marvion fork, "1hr 3min run was done in this video" (dxbuIJAGlAg). That linked video still returns an error — [YouTube 7kAmOTcxDnk](https://www.youtube.com/watch?v=7kAmOTcxDnk).
- badpiggies007, both runs confirmed:
  - 2022-01-07: 2h 25m 56s, keepInventory on, Easy, random seed, x12 timelapse — [YouTube rxOMSFnfAEU](https://www.youtube.com/watch?v=rxOMSFnfAEU).
  - 2022-01-22: 2h 35m 48s, same settings — [YouTube D4pRiR248AM](https://www.youtube.com/watch?v=D4pRiR248AM).
- K0shachiya "Altoclef speedrun 1.19.2 (1:35:42)", 2022-11-27, 7,345 views, Marvion releases, no seed or settings — [YouTube xbKYsB8l73A](https://www.youtube.com/watch?v=xbKYsB8l73A).
- "Video Maker", 54:27 (2024-06-22): the description links only a JustaSqu1d gist. That gist is a version table which today recommends "MiranCZ/altoclef 0.18.4-beta" — [gist](https://gist.github.com/JustaSqu1d/171df3ff386859da31d37534122d3b10).
  - The thumbnail overlay reads "Beating the game (Miran version)" and "[Alto Clef] Dragon is dead." So the beat-game task was MiranCZ's, not a JustaSqu1d build, as the deep dive's table implies — [thumbnail](https://i.ytimg.com/vi/lHXIN3AWwJk/hqdefault.jpg).
  - No seed or settings are given.
- MarvionKirito "no deaths and human interaction" (2022-04-03, 1:53:08): the title is ambiguous and the seed is not stated — [YouTube -1q7fzfLZog](https://www.youtube.com/watch?v=-1q7fzfLZog).
- MCBYT: the video is 11:10 long (670 s), so "2:06:07" comes only from the aggregator transcript, as the notes say — [YouTube 70gs0E4yb8g](https://www.youtube.com/watch?v=70gs0E4yb8g).

**Repository facts**
- `gaucho-matrero/altoclef` banner: "This repository was archived by the owner on Jun 28, 2024". 730 stars. MiranCZ/altoclef has 98 stars — [gaucho-matrero/altoclef](https://github.com/gaucho-matrero/altoclef); [MiranCZ/altoclef](https://github.com/MiranCZ/altoclef).
- MiranCZ `speedrun` branch:
  - The `.patch` of `ded4d87` "backported to 1.16.1" gives author date **Thu, 18 Jul 2024 22:45 +0200**.
  - The branch's commit feed shows the same commit dated **2025-02-16T11:05:38Z**, i.e. the committer date. That points to a rebase or cherry-pick that put it on the branch in February 2025.
  - It is followed by README edits (2025-02-16), "removed butler" (2025-02-18) and "Implemented SeedCracker API" (2025-02-19 10:29 +0100).
  - The 2024-07-18 entries in the feed are "set core version to 1.16.5", "remove preprocessor" and "remove preprocessor statements".
  — [commit ded4d87](https://github.com/MiranCZ/altoclef/commit/ded4d876a8de168bf927766c93942488981376c2); [speedrun commits feed](https://github.com/MiranCZ/altoclef/commits/speedrun.atom)
- The branch's files confirm `minecraft_version=1.16.1`, `yarn_mappings=1.16.1+build.21`, `cabaletta:baritone-unoptimized-fabric:1.16.1` from `mirancz.github.io/maven` and `kaptainwutax:seedcrackerx:0.2.7`. `freeLook=false`, parkour off and `randomLooking=0.0` are set, and `legitMine` is not set. `SeedListener` stores `pushWorldSeed` in a static field — [gradle.properties](https://github.com/MiranCZ/altoclef/blob/speedrun/gradle.properties); [build.gradle](https://github.com/MiranCZ/altoclef/blob/speedrun/build.gradle); [AltoClef.java](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/AltoClef.java); [SeedListener.java](https://github.com/MiranCZ/altoclef/blob/speedrun/src/main/java/adris/altoclef/SeedListener.java)
- The hosted jar `baritone-unoptimized-fabric-1.16.1.jar` answered HTTP 200 with Content-Length 712,173 bytes, and its `.pom` answered 200 (status-only requests) — [MiranCZ maven path](https://mirancz.github.io/maven/cabaletta/baritone-unoptimized-fabric/1.16.1/baritone-unoptimized-fabric-1.16.1.jar).
- MiranCZ releases: beta-0.18.1 to 0.18.3 (2024-07-07 to 07-11), 0.18.4 (2024-12-03), 0.18.5 (2025-03-05), 0.19 (2025-05-03) — [releases feed](https://github.com/MiranCZ/altoclef/releases.atom).
- Marvion's `renderDistanceManipulation = true` and the 32/12/2 view-distance switching are confirmed in source — [MarvionBeatMinecraftTask.java](https://github.com/MarvionKirito/altoclef/blob/main/src/main/java/adris/altoclef/tasks/speedrun/MarvionBeatMinecraftTask.java).

**Manifold values cited in the notes, re-checked on 2026-10-06**
- AdamK "before 2027": 72.87%, unresolved — [Manifold](https://manifold.markets/AdamK/will-an-ai-minecraft-agent-defeat-t-609shENQnu).
- Bayesian "RSG under 10 min before 2027": 11.34% — [Manifold](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-qQucd9UICy).
- The Terminator2 comment (2026-09-18) on the Mine AI MCP seed and the 236-minute duration is confirmed. No newer comment reports a new completion — [Manifold comments](https://manifold.markets/AdamK/will-an-ai-minecraft-agent-defeat-t-609shENQnu).

### Inferences
- **Time ratios against the 6:39.8 human record:**
  - 31:04.857 IGT is 1,864.9 s / 399.8 s = **4.66x**, as the notes say.
  - The 2021 run's 3:08:03 is **28.2x**, not the roughly 32x implied by "~3.5 h".
- **Version of the 31:04 run.** The "Miran version" overlay and the 1.17.1 legal-mod link point to MiranCZ's multi-version build on 1.17.1. That build was released by 2024-07-11 (beta-0.18.x). It was not the 1.16.1 `speedrun` branch: that branch's backport was authored only 11 days before the run, and it reached the public branch in February 2025.
- **Fork of the sub-1-hour run.** The "render distance manipulation" comment narrows it to Marvion's or JustaSqu1d's fork, not MiranCZ's or the original. This rests on one commenter's advice, so it is not proof.
- **Reliability.** Each correction tightens the picture without changing the conclusion. The fastest scripted random-seed-style runs are about 31-58 min IGT on post-1.16.1 versions, with chunk-scan perception.

### Gaps
- The 31:04 run's seed, difficulty and keepInventory state are still undocumented. The storyboard does show a "Seed:" chat line after the run, but it is unreadable at 320x180. Reading it would require a full-resolution frame from the video near 32:20.
- The 2021 run's difficulty and the version shown on screen were not checked. The 1.16.4 version is an inference from the repo state at `ea2ef94`, not from the video.
- Whether the 1.16.1 `speedrun` branch was visible publicly before 2025-02-16 cannot be told from commit metadata.

---

## 2. Where do the notes overclaim or underclaim?

### Takeaway
`bot_rsg_completion_claims.md` is mostly accurate. Its three overclaims are:
- it counts jlillas's 2024 stream as a random-seed completion;
- it says xercer's and TacoTechnica's runs were "on default settings";
- it says there are "dozens of completions".

`altoclef_deep_dive.md` overclaims by marking (a) "yes" for runs whose seed type was never stated.

The sibling notes have several stale **underclaims**:
- they put the fastest bot at "1:03-1:09" and "about ten times slower than humans";
- they say MiranCZ's fork "starts at 1.16.5" and that "neither project ships a 1.16.1 build".

The second of these matters for planning. `integration_fit_for_rsg_agent.md` budgets 2-4 engineer-weeks to backport AltoClef and Baritone to 1.16.1, yet an unreleased but buildable 1.16.1 port of both already exists.

### Cited Findings

**Overclaims**
- **jlillas, A12 in `bot_rsg_completion_claims.md`, marked (a) = Y.**
  - The same channel used the identical title "AltoClef Beats Minecraft 1.18.2 (Baritone Random Seed Any%)" for an earlier 27:54 stream (2024-07-18, live 16:31-16:58 UTC). That stream's only comment says "it didnt beat shit" — [YouTube PhcIx1Vt1Lc](https://www.youtube.com/watch?v=PhcIx1Vt1Lc).
  - The 5:35:36 stream (2024-07-20, live 09:41-15:16 UTC) ends with the bot stuck in a 1x1 shaft ("Mining or Collecting: Waiting for calculations I think (wandering)", "Baritone: Failed"), then the title screen "Minecraft 1.18.2/Fabric (Modded)".
  - Its 100-frame overview storyboard (one frame about every 201 s) shows recurring menu dialogs, a few red Nether-looking frames, and no clearly identifiable End or credits frame — [YouTube 0I1oYiQXbf0](https://www.youtube.com/watch?v=0I1oYiQXbf0) (storyboards L0 and L3, final sheet).
  - The title is a reused template, so it is not evidence of completion. A12 should be "? (completion not evidenced)".
- **`altoclef_deep_dive.md` §1 classification table** marks (a) = "yes" for MarvionKirito 2022-04 (seed not stated, ambiguous wording), K0shachiya 1:35:42 (not stated), Video Maker 54:27 (not stated), jlillas (see above) and xXiloveemblemsXx (not stated). Primary descriptions give no seed type for any of them — [-1q7fzfLZog](https://www.youtube.com/watch?v=-1q7fzfLZog), [xbKYsB8l73A](https://www.youtube.com/watch?v=xbKYsB8l73A), [lHXIN3AWwJk](https://www.youtube.com/watch?v=lHXIN3AWwJk), [tEWcipIQuUM](https://www.youtube.com/watch?v=tEWcipIQuUM). `bot_rsg_completion_claims.md` correctly marks most of these "?". The deep dive should do the same.
- **"…xercer's two runs (1:09:14 and the December 2023 sub-1-hour) and TacoTechnica's 2021 run are also on default settings"** (`bot_rsg_completion_claims.md` §2 Takeaway). None of the three descriptions states difficulty or keepInventory. The badpiggies runs disclosed non-default settings; these three simply say nothing — [7kAmOTcxDnk](https://www.youtube.com/watch?v=7kAmOTcxDnk), [l7LzfHnyiUM](https://www.youtube.com/watch?v=l7LzfHnyiUM), [baAa6s8tahA](https://www.youtube.com/watch?v=baAa6s8tahA). The accurate wording is "no non-default settings disclosed".
- **"dozens of completions"** (`bot_rsg_completion_claims.md` §3; `altoclef_deep_dive.md` §6).
  - Completions with video evidence of reaching the end number about ten: TacoTechnica, badpiggies x2, MarvionKirito x1-2, K0shachiya x1-2, xercer x3, Video Maker.
  - Adding text-only claims (xercer's "eight other runs", the 44 min and 1 h 3 min runs) gives roughly 15-25.
  - "Dozens" overstates the documented record. "About ten on video, plus a similar number claimed in text" is supportable — sources as in §1.
- **2021 time.** "~3.5 h" (`baritone_deep_dive.md` §5 table; `bot_rsg_completion_claims.md` §2 table "A1 … (~3.5 h)"), "3:35" (bot_rsg §1 inference) and "roughly 3.5 hours" (`scripted_bots_and_harness_tooling.md` §2) all use the video length. The bot-recorded time was 3:08:03 — [Wayback title](https://web.archive.org/web/20210904193828/https://www.youtube.com/watch?v=baAa6s8tahA&feature=youtu.be).

**Underclaims (stale or contradicted across files)**
- **Fastest time.**
  - `baritone_deep_dive.md` §5: "forks have reached about 1:03-1:09" and table "~1:03-1:09 on 1.19.2".
  - `llm_on_baritone_altoclef.md` §1: "the scripted 1:03-1:09 fork runs".
  - `integration_fit_for_rsg_agent.md`: "about ten times slower than humans" (§1), "1.19.2 for the fastest" (§1 Takeaway), "AltoClef's fastest informal runs are about 1 h" (§8).
  - Primary sources show 31:04 IGT (2024-07-29, about 4.7x) and about 57:44 IGT (2023-12-11) — [AQcNnlkcB5Y](https://www.youtube.com/watch?v=AQcNnlkcB5Y), [l7LzfHnyiUM](https://www.youtube.com/watch?v=l7LzfHnyiUM).
- **1.16.1 availability.**
  - `integration_fit_for_rsg_agent.md` §4: "Neither project ships a 1.16.1 build… MiranCZ's AltoClef sets its support floor at 1.16.5", with Option B estimating 2-4 engineer-weeks to backport both.
  - `llm_on_baritone_altoclef.md` (Versions bullet and §3): "the MiranCZ AltoClef fork starts at 1.16.5 and Baritone has no 1.16.1 build".
  - `baritone_deep_dive.md` §4 is accurate only for *official* releases.
  - Contradicting evidence: MiranCZ's `speedrun` branch builds AltoClef against 1.16.1, and his Maven serves a 1.16.1 Baritone jar (HTTP 200, 712,173 bytes). The branch README says "Both AltoClef and Baritone on here have been backported to 1.16.1" — [speedrun README](https://github.com/MiranCZ/altoclef/blob/speedrun/README.md); [build.gradle](https://github.com/MiranCZ/altoclef/blob/speedrun/build.gradle).
  - No *released* AltoClef jar for 1.16.1 exists. The 0.19 table starts at 1.16.5 — [MiranCZ README](https://github.com/MiranCZ/altoclef).
- **Version of the first win.** `integration_fit_for_rsg_agent.md` writes "(1.16.4/1.16.5)". The pre-run commit builds 1.16.4 with Baritone 1.6.2; nothing points to 1.16.5 for the 2021 run — [gradle.properties @ ea2ef94](https://github.com/gaucho-matrero/altoclef/blob/ea2ef9423e0f6d3423550d04d6aa4258f4916f1c/gradle.properties).
- **Date of the 1.16.1 backport.** `altoclef_deep_dive.md` gives "backported to 1.16.1 (2024-07-18, commit ded4d87)". That is the author date; the branch shows the commit at 2025-02-16 — [commit](https://github.com/MiranCZ/altoclef/commit/ded4d876a8de168bf927766c93942488981376c2); [feed](https://github.com/MiranCZ/altoclef/commits/speedrun.atom).
- **The archive date** "2024-06-28 (not independently confirmed)" is now confirmed by the repo banner — [gaucho-matrero/altoclef](https://github.com/gaucho-matrero/altoclef).

**Additional reliability evidence the notes did not record**
- PackLack197 streamed 15 AltoClef sessions between 2025-01-04 and 2026-06-10: "Altoclef 2-4", "Altoclef Fork test (MiranCZ)", "MiranCZ Altoclef 2-10", plus a first test.
  - Durations range from 9:51 to 2:41:34. No title or description claims a completion.
  - One description reads "Previous attempt got far but failed during the Nether."
  - The fork test lists "Sodium / Lithium / MiranCZ Altoclef" with a "Fullbright" resource pack.
  — [YouTube BcDd6ZMe0tg](https://www.youtube.com/watch?v=BcDd6ZMe0tg); [Y7sFFdwrlrk](https://www.youtube.com/watch?v=Y7sFFdwrlrk); [HcZZdr5hpLc](https://www.youtube.com/watch?v=HcZZdr5hpLc)
- A commenter on the 2021 video: "I tried 5 times to make this bot beat minecraft, but the bot constantly had problems with the spawn point, inventory, and more" — [YouTube baAa6s8tahA comments](https://www.youtube.com/watch?v=baAa6s8tahA).
- MarvionKirito's "I Am Rerunning Alto Clef Because I Miss It." (2022-09-03, 1:44:48) has chapters ending "1:26:39 - Locating stronghold", "1:38:40 - Let's end this". That is a probable completion of about 1:40 that the notes omit. It is slower than the record — [YouTube hGRVtoZOfBI](https://www.youtube.com/watch?v=hGRVtoZOfBI).

### Inferences
- The (a)/(b)/(c) conclusions in every file survive:
  - (a) has been met since 2021;
  - (b) is unreachable for any bot under the human rules;
  - (c) has never been met.
- The planning-relevant error is the version question. rsg-agent's "Option B" should start by trying MiranCZ's `speedrun` branch, a build of a few minutes, rather than budgeting a from-scratch backport. Its dormancy ("I do not plan to work on this much") and the bundled SeedCrackerX still apply.
- The PackLack197 series and the 2021 commenter are anecdotes, not a rate. Both point the same way as the notes: a casual user running stock forks finishes rarely. The "1 per several attempts" prior in `altoclef_deep_dive.md` §4 may be optimistic outside expert hands.

### Gaps
- I did not inspect every storyboard sheet of the 5:35:36 jlillas stream. An End fight shorter than about 3 minutes could fall between the 201-second overview samples. "Not evidenced" is the defensible label, not "failed".
- The outcomes of the PackLack197 streams were not checked frame by frame.

---

## 3. Is there any automated random-seed completion faster than 31:04?

### Takeaway
I found none. Every faster-looking candidate falls into one of three groups:
- a mis-titled failed stream (jlillas 27:54);
- a human playing an AI-generated Minecraft clone, or an unexplained parody (Braden Boyko, "4z", TheApocalypseAttack 5:52.52);
- a human-played or set-seed TAS (DefaultBTW 7:23 random-seed TAS; HanabiYaki set-seed TASes).

The 31:04 IGT run (xercer, 2024-07-29) is still the fastest automated completion on record. Its random-seed status is implied by the "Bot%" label only. The fastest run *explicitly stated* to be on a random seed is xercer's 2023-12-11 run, at about 57:44 IGT when the dragon died. No LLM-driven or learned-agent random-seed completion exists that would compete.

### Cited Findings
- **jlillas, 27:54**, "AltoClef Beats Minecraft 1.18.2 (Baritone Random Seed Any%)" (2024-07-18). This is a 27-minute stream under a template title; its only comment is "it didnt beat shit". It is not a completion — [YouTube PhcIx1Vt1Lc](https://www.youtube.com/watch?v=PhcIx1Vt1Lc).
- **Braden Boyko**, "AI Minecraft Speedrun World Record" (2024-11-12, 2:06, 688k views). The description gives no method. Comments ("The keyboard is getting violated", "this looks like trying to control dream logic", "Drops in snow biome 'NO WE'RE IN CANADA'") indicate a human playing an AI-generated Minecraft-like world, not a bot beating Minecraft — [YouTube eFAswyUJGkw](https://www.youtube.com/watch?v=eFAswyUJGkw).
- **4z**, "speedrunning AI minecraft.. (nether + end)" (2024-11-04, 6:24): "I tried speedrunning the new AI minecraft". Same kind of video: a human in an AI-generated game — [YouTube 3UaVQ5_euw8](https://www.youtube.com/watch?v=3UaVQ5_euw8).
- **TheApocalypseAttack**, "Minecraft's FIRST AI speedrun | MC AI WR! 5:52.52" (2026-03-04, 364 s, 255 views). The description is only hashtags, including #ComedyGaming, #MinecraftMemes, #RandomSeed and #SetSeed. There is no method or evidence — [YouTube h0X6MZ6gh5E](https://www.youtube.com/watch?v=h0X6MZ6gh5E).
- **Search coverage, all on 2026-10-06:**
  - YouTube: "altoclef world record", "bot% speedrun minecraft", "altoclef speedrun 1.16.1", "AI beats minecraft random seed", "altoclef beats minecraft", "mineflayer bot beats minecraft speedrun", "fastest bot beat minecraft", "minecraft bot speedrun record 2026".
  - Bilibili: "altoclef", "altoclef 打败末影龙", "baritone 自动通关".
  - Web search: several queries.
  - Results:
    - YouTube surfaced nothing below 31:04 except the items above.
    - Bilibili AltoClef "通关" (beat-the-game) uploads date from 2021-2025. None claims a time under 31 minutes in its title. The one full-length VOD found, "AI通关minecraft", runs 183:33 (2025-07-18). "我就吃个饭……怎么自动通关了？" (2022-11-26) is a 5:34 edit with no stated run time — [Bilibili BV12LggzEEHX](https://www.bilibili.com/video/BV12LggzEEHX), [Bilibili BV1X44y1X7sL](https://www.bilibili.com/video/BV1X44y1X7sL).
    - GitHub speedrun-bot repos claim no timed completion: Project-MCSR (Mineflayer, 1.20.4), BotMinecraftSpeedrun (1.21.1), RL-beats-minecraft ("not a pretrained dragon-killing" system), MC_Local_AI_Bot ("feature-complete", no run shown), Speedrun-Bot ("Not full AltoClef — focused path + gather bot") — [Project-MCSR](https://github.com/NatsuDragneelX/Project-MCSR), [BotMinecraftSpeedrun](https://github.com/Winchezy/BotMinecraftSpeedrun), [RL-beats-minecraft](https://github.com/Danny42893798473289/RL-beats-minecraft), [MC_Local_AI_Bot](https://github.com/OmerF-CS/MC_Local_AI_Bot), [Speedrun-Bot](https://github.com/barnesjayren0-sudo/Speedrun-Bot).
- **2026 agent projects, checked for runs newer than the notes:**
  - rmalde/minecraft-agent: still a single commit (2026-09-20) — [commits feed](https://github.com/rmalde/minecraft-agent/commits.atom).
  - The Mine AI MCP dataset's last commit is 2026-09-16 ("Publish final world save…") — [HF dataset](https://huggingface.co/datasets/aibengineering/beat-the-game-minecraft).
  - mc-autopilot's README still says "Furthest so far: a blaze rod" and "No run has reached milestone 9" (last commit 2026-10-04) — [Plrlr/mc-autopilot](https://github.com/Plrlr/mc-autopilot).

### Inferences
- **Under (a):** the record is 31:04 IGT, with a seed caveat. The safest "explicitly random seed" record is about 57:44 IGT. **Under (b) and (c):** no completion at any time.
- None of the faster-titled items is an automated completion of real Minecraft. The "AI Minecraft speedrun" videos from late 2024 are humans playing a generative world model, so "AI" there names the game, not the player. That is an easy mistake for press and for search summaries, and the notes should label it explicitly.

### Gaps
- Twitch VODs, the AltoClef Discord and the MCSR Discord were not searchable. An unpublicised faster Bot% run there cannot be ruled out.
- Bilibili video descriptions could not be fetched (the API refused). Only titles and durations from search were checked.
