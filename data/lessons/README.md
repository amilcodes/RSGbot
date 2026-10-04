# Lessons

`LessonStore` (`rsg.core.knowledge`) keeps one JSON file per lesson in this directory
(`paths.lessons_dir`). The JSON files are run data and are git-ignored.

* The run loop writes **candidates** only (`LESSON_CANDIDATE_WRITE`). They expire at run end and
  are never retrieved mid-run.
* The offline reviewer (`python -m rsg.knowledge.promote`, REVIEWER role, `LESSON_PROMOTE`)
  confirms them with new evidence, promotes them into a gate, risk field or test after two
  confirming episodes or a scripted test, and expires single-loss lessons that were not renewed.
* `rsg.knowledge.retrieval` hands at most three confirmed or promoted lessons in scope to the
  strategist.
