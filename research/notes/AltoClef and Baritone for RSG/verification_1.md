# Adversarial verification: has any automated system beaten Minecraft RSG? (checked 2026-10-06)

Scope: I looked for evidence against the claim "no automated system has beaten Minecraft RSG". I searched for bots, TASes, macros, scripted clients and AIs that finished a random seed, especially any that were faster than the times in `bot_rsg_completion_claims.md` and `altoclef_deep_dive.md` or that were missing from them. Sources covered English, Chinese (Bilibili, Zhihu, Tencent/163 news), Russian (YouTube RU, 4PDA/iXBT), Japanese (AUTOMATON, ASCII, Denfaminicogamer), Korean (YouTube KR) and Portuguese (Savestate, Mixvale) material, plus GitHub, Hugging Face, Manifold, the speedrun.com API and the MCSR Ranked public API. Reddit and Discord could not be read directly. Where Discord content is mirrored, it was checked through YouTube descriptions and comments and through the MCSR Ranked API.

Classes, as in the existing notes:
- **(a)** A random seed, beaten by any means, with no human help after the start.
- **(b)** Legal under the speedrun.com / MCSR Random Seed Glitchless rules.
- **(c)** Played from pixels with keyboard and mouse.

## 1. Does any automated completion meet (b) RSG Glitchless rules or (c) pixels + keyboard/mouse?

### Takeaway
No. After the extra multilingual and 2025-2026 searching, I found no automated completion under (b) or (c). Speedrun.com still has no bot, AI or TAS category anywhere in the Minecraft game family. The only pixel-and-keyboard full-game attempt I found is still Vals AI's GPT-6 Astra, which did not finish. Every other new "AI beat Minecraft" item I found is one of four things: a set-seed state-API run, a human-assisted run, a replay-driven pacer, or clickbait. Each is described below.

### Cited Findings
- I listed all 108 speedrun.com games whose name contains "Minecraft" (API, 2026-10-06). None has "bot", "AI" or "TAS" in its name. I also checked the categories of "Minecraft: Datapack & Modded CE" (`mc_dmce`), "Filtered Seed Glitchless" (`fsg`) and "Java Edition (Unobtained)" (`mcu`). They contain only Icarus / HHH / Infinipearl / Noverworld glitchless categories, FSG 1.16, and discontinued-item categories. None is a bot or AI category — [speedrun.com games API](https://www.speedrun.com/api/v1/games?name=minecraft&max=200), [mc_dmce categories](https://www.speedrun.com/api/v1/games/m1mxk2k6/categories). This adds to the earlier check of `mc`, `mcce` and `mc_juice` in `bot_rsg_completion_claims.md` §2.
- Japanese and Chinese press on GPT-6 Astra (Vals) describe it as playing "like a normal computer user", seeing the screen and using keyboard and mouse. Its best reported progress is 6 blaze rods and 3 pearls, a creeper "trauma", and potato farming. There is no completion — [AUTOMATON (JP)](https://automaton-media.com/articles/newsjp/20260917-468379/), [luminous-core (JP)](https://luminous-core.net/2026/09/gpt-6-astra-minecraft-141-hours/), [Tencent News (CN)](https://news.qq.com/rain/a/20260919A014P000?id=20260919A014P000&path=a&app=news&suid=&redirect_pc=1).
- Japanese coverage of Jev + Astra ([ASCII](https://ascii.jp/elem/000/004/436/4436545/), [Yahoo! JP](https://news.yahoo.co.jp/articles/2f05b38af12eb7cab0d8571ad21afb52622fb0d8)) and Russian and Portuguese result pages repeat the same two 2026 events, the Mine AI MCP run and Jev + Astra. They add no new run — [HF dataset](https://huggingface.co/datasets/aibengineering/beat-the-game-minecraft), [MakeUseOf](https://www.makeuseof.com/astra-and-jev-kill-ender-dragon-in-minecraft/).
- **New: an independent reproduction of Jev + Astra finished in 7:45, faster than the 8:43.3 in the notes, but it fails (a).** It ran "Fresh Survival/Peaceful world on his seed", seed `8398967436125155523`, with the original harness unmodified. Results: 6 bed blasts, 0 deaths, $0.96. A second reproduction took 12:37 — [teknium1/hermes-and-jev-play-minecraft REPRODUCTION-REPORT](https://github.com/teknium1/hermes-and-jev-play-minecraft/blob/main/docs/REPRODUCTION-REPORT.md), [repo README](https://github.com/teknium1/hermes-and-jev-play-minecraft).
- MCSR rules ban macros and non-whitelisted mods, and speedrun.com bans information gained "in any way other than exploration". So any bot run fails (b) by construction — [MCSR rules](https://www.minecraftspeedrunning.com/public-resources/rules), [speedrun.com mc categories API](https://www.speedrun.com/api/v1/games/mc?embed=categories) (both as already cited in `bot_rsg_completion_claims.md`).
- There were no new comments after 2026-09-21 on the Manifold "AI beats Minecraft (RSG) under 10 minutes before 2028" market. The latest ones say of Jev + Astra "very much not a random seed lol". The 2027 and 2028 RSG markets are unresolved at 11.3% and 71.8%. The AdamK "defeat the Ender Dragon before 2027" market is unresolved at 72.9% — [Manifold 2028 RSG](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL), [Manifold 2027 RSG](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-qQucd9UICy), [Manifold AdamK 2027](https://manifold.markets/AdamK/will-an-ai-minecraft-agent-defeat-t-609shENQnu) (Manifold API, 2026-10-06).

### Inferences
- The claim "no automated system has beaten Minecraft RSG" survives this search if "RSG" means (b), and it also survives for (c). A Manifold resolver or press piece would surely have flagged any (b)-style or (c) completion. None did.
- The 7:45 reproduction should be added to the notes as the fastest LLM-driven dragon kill, labelled set-seed and Peaceful. It is not a random-seed record.

### Gaps
- The MCSR and speedrun.com Discords, where a moderator might have ruled on bot runs, are not publicly readable. I found no public moderator statement on bot or AI runs.

## 2. Is there an automated random-seed completion faster than 31:04, or one the notes missed (non-English, 2025-2026)?

### Takeaway
I found no faster automated random-seed completion. The 31:04 MiranCZ-fork AltoClef run (xercer, 2024-07-29) is still the fastest self-reported one, and xercer's channel has posted no bot run since. Non-English searches turned up 2021-2023 Chinese AltoClef videos with no stated times, and a 2024 Russian Mindcraft video that had human help. 2026 AltoClef forks, including one built for 1.16.1 "classic RSG", report no completion.

### Cited Findings
**Faster-run check**
- xercer's channel ("[Archive]") lists, in order: the 31:04 "Bot% WR", "abandoned_but_not_empty.mp4", the sub-1-hour run, the 1:09:14 "Old WR", and older non-bot uploads. There is no bot upload after 2024-07-29 — [YouTube channel UChDbLL-6AYBSJO81c0i6Mcg](https://www.youtube.com/channel/UChDbLL-6AYBSJO81c0i6Mcg/videos).
- The 31:04 video's comments include "seed?" (no reply) and "could you get this to do ssg?". Nothing reports a faster run, and nothing gives settings — [YouTube AQcNnlkcB5Y](https://www.youtube.com/watch?v=AQcNnlkcB5Y).
- I searched YouTube for "altoclef speedrun", "bot% minecraft", "minecraft bot speedrun random seed", "AI beats minecraft random seed" and "baritone beats minecraft", by relevance and by upload date. Only uploads already in the notes came back, plus the low-information streams below. None claims a time under 31:04:
  - fandaskal, "speedrun bot altoclef" streams of 2:01:49 to 4:10:12, about 1 year old.
  - Zach Ellison, "Minecraft Speedrun WIth Altoclef AI", 2025-02-20, 15:37, no description.
  - r4yan2wavy, "Minecraft Part 1 Speedrun (altoclef)", 27:03, labelled "Part 1".
  - Sources: [YouTube search: altoclef speedrun](https://www.youtube.com/results?search_query=altoclef+speedrun), [Zach Ellison video](https://www.youtube.com/watch?v=Khcupy_Amow).

**Non-English sources**
- Chinese (Bilibili). The AltoClef videos are:
  - "【XGJS】Minecraft Alto Clef模组AI速通(上)", 2021-09-05.
  - "[altoclef]我的世界，但是用ai通关", 2021-09-11.
  - "当你让AI去「速通我的世界」！？？", 2023-06-09. Its description links the AltoClef releases and says the raw recording was deleted.

  None states a completion time, a seed or the settings — [BV17M4y1G7aj](https://www.bilibili.com/video/BV17M4y1G7aj/), [BV143411q7sk](https://www.bilibili.com/video/BV143411q7sk/), [BV13c41137dM](https://www.bilibili.com/video/BV13c41137dM/).
- Chinese (YouTube): 偏頭 Fauzh, "Minecraft【AI速通】… 自帶透視和自動攻擊外挂" (2023-03-29, 104,934 views). The title says the AI "comes with X-ray and kill-aura cheats". No time or seed is given — [YouTube zgHEbV0hnGQ](https://www.youtube.com/watch?v=zgHEbV0hnGQ).
- Russian: Nerkin, "Сможет Ли ИИ-Бот Пройти Майнкрафт?" (2024-11-29, about 993k views). It links Emergent Garden's Mindcraft tutorial, so it is Mindcraft on Mineflayer with Baritone-style scanning. Top comments say the bot "dumped all the routine on Nerkin" and that "AI barely can beat Minecraft with Nerkin's help". Others note that it "sees ores through blocks". So it had human help and fails (a) — [YouTube fNyF1MKa70c](https://www.youtube.com/watch?v=fNyF1MKa70c), [Mindcraft tutorial gRotoL8P8D8](https://www.youtube.com/watch?v=gRotoL8P8D8).
- Russian: Lightt, "Я сделал БОТА, который САМ проходит МАЙНКРАФТ" (2025-07-29, 8:10). It is a ChatGPT-generated-command bot. The chapters stop at "final bot test", and no completion is claimed — [YouTube ZsXOb4rO11M](https://www.youtube.com/watch?v=ZsXOb4rO11M).
- Korean: 론이, "AI로 마인크래프트 클리어" (2026-04-01, 5:41, 273 views). It has no description, and the method cannot be checked — [YouTube H3xAk_ILQow](https://www.youtube.com/watch?v=H3xAk_ILQow).
- Portuguese, Japanese and Chinese 2026 "Minecraft beat itself" articles are about RedLogic's Monte Carlo simulation (about 1.975 billion simulated years). That is not a bot run — [Mixvale (PT)](https://www.mixvale.com.br/2026/09/24/simulacao-faz-minecraft-vencer-a-si-mesmo-sem-acao-humana/), [Denfaminicogamer (JP)](https://news.denfaminicogamer.jp/news/2609242f), [17173 (CN)](https://news.17173.com/content/09232026/145933115.shtml).

**2026 AltoClef/Baritone forks and LLM projects (no completions)**
- **TenorClef** (vexrypt-rgb) is an AltoClef fork with a 1.16.1 build described as "classic RSG ... No piglin brutes. Better pearl trades than 1.16.5". It has a `@testrun2` `ModernSpeedrunTask` (BOOTSTRAP → LOOT → IRON → PORTAL → NETHER → EYES → STRONGHOLD → END) and a 1-20x "sim time warp".
  - Its own baseline audit (2026-09-24) aggregated 8 logged sessions on 1.16.1 with 22 `TESRUN2 start`. It found "phase heartbeats reaching BOOTSTRAP/IRON/PORTAL/NETHER (no EYES/STRONGHOLD/END seen)".
  - Its worlds are created on "Survival + Easy".
  - Sources: [docs/baseline/BASELINE.md](https://github.com/vexrypt-rgb/TenorClef/blob/main/docs/baseline/BASELINE.md), [docs/RSG_VERSION.md](https://github.com/vexrypt-rgb/TenorClef/blob/main/docs/RSG_VERSION.md), [OVERNIGHT_NOTES.md](https://github.com/vexrypt-rgb/TenorClef/blob/main/OVERNIGHT_NOTES.md), [PR #20 time warp](https://github.com/vexrypt-rgb/TenorClef/pull/20).
- A GitHub search for repos pushed since 2026-09-01 that mention "altoclef" returned 7. These are kiaclef, baritone-26.3, TenorClef, altoclef-advancements, altoclef-legit, altoclefbot and altoclef-neoforge. None claims a completion — [GitHub search API](https://api.github.com/search/repositories?q=altoclef+pushed:%3E2026-09-01&sort=updated).
- Other 2026 projects:
  - rudrasingh500/jev_minecraft says it "does not promise a reliable completion on arbitrary seeds" — [README](https://github.com/rudrasingh500/jev_minecraft).
  - RL-beats-minecraft says "Stages 12–19 (obsidian → dragon) have the skills wired but need substantial training time" — [README](https://github.com/Danny42893798473289/RL-beats-minecraft).
  - Fly-Beat-Minecraft has the dragon as its "end goal" — [README](https://github.com/FlakeOrg/Fly-Beat-MInecraft).
  - mc_aiplayer has no dragon claim — [README](https://github.com/zoyluoblue/mc_aiplayer).
  - MC Autopilot's last commits (2026-10-04) prepare "the 5-day run" and report no new milestone — [commits](https://github.com/Plrlr/mc-autopilot/commits).
  - The Mine AI MCP dataset was last modified 2026-09-16 and holds one run — [HF API](https://huggingface.co/api/datasets/aibengineering/beat-the-game-minecraft).
  - rmalde/minecraft-agent still has a single commit (2026-09-20) — [commits](https://api.github.com/repos/rmalde/minecraft-agent/commits).
- Live and in progress: Specter AI Studio, "3 AI bots play Minecraft (Sai, Lily & Zane vs the Ender Dragon)". Day 1 and Day 2 streams went up 2026-10-05, and there is no completion yet — [Day 2 stream](https://www.youtube.com/watch?v=q4bP9vF5NQk).
- Unverifiable clickbait: "Minecraft AI Player Manhunt Ender Dragon Kill 2:00 Minutes 44 Second" (2026-09-06, a 3-minute Short, 27 views). Its description is generic hype ("pixel-perfect movement"), with no method, seed or footage of a full run — [YouTube DhwaoTp3bXA](https://www.youtube.com/watch?v=DhwaoTp3bXA). "I Made Ai Beat Minecraft For Me" (Acey, 2026-09-18, 5:11 Short) has no description, and a comment asks "how did u even die" — [YouTube oN6Ti_Z2oeM](https://www.youtube.com/watch?v=oN6Ti_Z2oeM).
- TAS: the only random-seed TAS is still DefaultBTW's 7:23 (2023), a human TAS with tickrate and RNG manipulation. Newer TAS uploads (HanabiYaki 1:29.9, M33_Galaxy "Skycrab's 6:17 choke seed beaten in 58 seconds", DefaultBTW "[TAS] The world record seed DESTROYED by a fish", about 1 month old) are all set-seed — [YouTube search: random seed TAS minecraft](https://www.youtube.com/results?search_query=random+seed+TAS+minecraft), [DefaultBTW 0MDHZ_KujZM](https://www.youtube.com/watch?v=0MDHZ_KujZM).

### Inferences
- The record list in `bot_rsg_completion_claims.md` §3 still holds:
  - 31:04 is the fastest self-reported automated random-seed completion. Its seed provenance is implied only by the "Bot%" label.
  - 59:00 is the fastest run explicitly described as "on a random seed".
- Non-English communities seem to treat AltoClef and Mindcraft as entertainment ("AI tries to beat Minecraft"), not as a record category. I found no Chinese, Russian, Japanese, Korean or Portuguese bot-record tradition.
- TenorClef matters for rsg-agent. It is the only fork I found that targets 1.16.1 for RSG, and its own logs show it has not passed the Nether phase. That supports the view that AltoClef-family competence does not carry over easily to the 1.16.1 speedrun route.

### Gaps
- Bilibili's API returned HTTP 412 to scripted requests, so durations and descriptions of Chinese AltoClef videos came only from WebFetch page summaries. Bilibili search coverage is therefore partial.
- VK video search returned no relevant results through the search tool, and VK was not fetched directly.
- Reddit (r/MinecraftSpeedrun, r/feedthebeast) could not be read. Any Reddit-only claim is unchecked.

## 3. False positives that look like counterexamples (traps for the report writer)

### Takeaway
The most convincing-looking false positive is MCSR Ranked's built-in **"[Ranked Bot]"**. It "finishes" filtered seeds in about 8-15 minutes and beats human players. API data show it replays a recorded human run from an earlier match on the same seed; it does not play the game. A separate MCSR Ranked account literally named **"Ranked_Bot"** (best time 9:09.771) is a human player. Neither is an automated completion.

### Cited Findings
- The MCSR Ranked wiki: "The 'Ranked Bot in Casual' setting is turned on by default and lets you play against the ranked bot if you don't get a queue after 3:20 minutes of waiting". There are "4 difficulties: Easy, Normal, Hard and Random" — [MCSR Ranked wiki: Match-Making](https://wiki.mcsrranked.com/gameplay/matchmaking).
- **How it works (my own analysis of the public API, 2026-10-06):**
  - In the 100 most recent casual matches, 45 were against `[Ranked Bot]`.
  - Every one of those has a `botSource` field holding the ID of an earlier match.
  - For bot match 13953113, the source match 13394902 is a ranked match on the same seed (`mtf2nbe8fym7ag8c`). The bot's 17 milestones (form_obsidian, enter_the_nether, find_bastion ... blind_travel) are the same set that the human `yunotone` recorded in that source match. The bot's times run 0.92-1.01x of the human's.
  - In two other bot matches, the bot's times run 1.01-1.83x and 1.02-1.15x of a source player's.
  - So the bot is a pacer driven by a recorded human run on the same seed, possibly time-scaled. It is not an agent.
  - The `[Ranked Bot]` account was created 2025-06-26 and has no recorded completions or played matches of its own.
  - Sources: [MCSR Ranked API casual matches](https://api.mcsrranked.com/matches?type=1&count=100), [bot match 13953113](https://api.mcsrranked.com/matches/13953113), [source match 13394902](https://api.mcsrranked.com/matches/13394902), [[Ranked Bot] user](https://api.mcsrranked.com/users/606e2ff0ed7748429d6ce1d3321c7838).
- The Korean video "모든 시드 10분 안에 깨는 미친 봇 이겨보기" ("Trying to beat a crazy bot that clears every seed in under 10 minutes", piissii, 2026-05-20, 10:24) is tagged "MCSR Ranked". Its description is just "실패!" ("Failed!"). A commenter wrote that they expected a latest-version speedrun "but it was a bot lol". This fits a casual match against the replay-driven `[Ranked Bot]` — [YouTube ssdJgnCWLyE](https://www.youtube.com/watch?v=ssdJgnCWLyE).
- The account named **"Ranked_Bot"**:
  - Country "cn", first online 2023-02-12, last ranked match 2026-01-28.
  - 955 ranked matches, 268 completions, 485 wins / 408 losses / 118 forfeits, best time 549,771 ms (9:09.771), mean completion time about 14:43.
  - Its matches have `botSource: null` and ordinary ±19-20 Elo changes against humans, and it plays 3-5-player private rooms with friends.
  - That is a human with a joke name, not an automated player.
  - Sources: [MCSR Ranked API user Ranked_Bot](https://api.mcsrranked.com/users/Ranked_Bot), [match 4463313](https://api.mcsrranked.com/matches/4463313).
- Other traps already handled in the notes: TheApocalypseAttack "FIRST AI speedrun 5:52.52" (parody hashtags); Braden Boyko "AI Minecraft Speedrun World Record" (no method); RedLogic's 2-billion-year simulation; Finny's "Using AI to speedrun/beat Minecraft" (a human following an AI coach) — [Finny R3ho5csKlik](https://www.youtube.com/watch?v=R3ho5csKlik), [Finny lzNjIW0tNUM](https://www.youtube.com/watch?v=lzNjIW0tNUM).

### Inferences
- The MCSR Ranked bot is the most likely source of future confusion. A phrase like "a bot finished an RSG-style seed in 9 minutes and beat human players on the official speedrun platform" would be literally true of a replay pacer. The report should say plainly that it replays human runs on filtered seeds. It is neither (a), (b) nor (c).
- The `botSource` replay design is relevant to rsg-agent in its own right. MCSR Ranked already stores per-match human timelines and replays on known seeds. That is a possible source of reference splits, though I did not verify whether full replays are downloadable at scale.

### Gaps
- I found no official MCSR Ranked documentation that describes the Ranked Bot's internals, such as how the source run is chosen per difficulty or whether time-scaling is applied. The replay inference rests on the API's `botSource` field and on matching timelines.
- I could not confirm from first-party text that piissii's opponent was the `[Ranked Bot]`. His public casual-match list for season 9 shows only one casual match, against a human, and season 10 shows none. The bot match may not be listed, or it may have been a private room.

## 4. Verdict and corrections for the report writer

### Takeaway
- **(a) random seed, any means:** the claim "no automated system has beaten Minecraft on a random seed" is **false**. AltoClef did it on 2021-05-24, and forks have repeated it many times since, as the notes already say. I found no new counterexample faster than 31:04.
- **(b) RSG Glitchless rules:** **no counterexample found**. The claim holds, and as the rules are written no bot can satisfy them.
- **(c) pixels + keyboard/mouse:** **no counterexample found**. The claim holds.

### Cited Findings
- The fastest automated completion that is plausibly on a random seed is still 31:04 (xercer, MiranCZ AltoClef fork, 1.17.1 legal-mods set, 2024-07-29, self-published video, seed not stated) — [YouTube AQcNnlkcB5Y](https://www.youtube.com/watch?v=AQcNnlkcB5Y). The fastest run explicitly described as on a random seed is still the sub-1-hour run (video 59:00, 2023-12-11) — [YouTube l7LzfHnyiUM](https://www.youtube.com/watch?v=l7LzfHnyiUM).
- The first autonomous random-seed completion is still 2021-05-24 (TacoTechnica, AltoClef) — [gaucho-matrero/altoclef](https://github.com/gaucho-matrero/altoclef), [YouTube baAa6s8tahA](https://www.youtube.com/watch?v=baAa6s8tahA).
- The fastest LLM-driven dragon kill now on record is 7:45 (a Hermes reproduction of Jev + Astra). It used a set seed on Peaceful, so it is not random-seed — [REPRODUCTION-REPORT](https://github.com/teknium1/hermes-and-jev-play-minecraft/blob/main/docs/REPRODUCTION-REPORT.md).

### Inferences
- Wording for the user: "Yes, bots have beaten Minecraft on random seeds, since 2021, with a best of about 31 minutes. No bot has done it under speedrun.com / MCSR RSG rules. No AI has done it from screen pixels with keyboard and mouse."
- The report should add three items that the existing notes lack: the MCSR Ranked bot trap, the 7:45 set-seed reproduction, and TenorClef's 1.16.1 "classic RSG" fork, which stalls in the Nether.

### Gaps
- None of the AltoClef records has independent verification (no logs, no seed numbers). "Fastest" is a self-report, and a faster unpublished run in the AltoClef Discord cannot be ruled out.
