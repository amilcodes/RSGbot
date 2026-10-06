"""Experimental pointing-instructed controller: ROCKET-3-1.5x + SAM 2.1-tiny (Track B experiment).

Claude's vision spotter picks a pixel -> SAM 2 turns it into a mask (once per instruction) ->
ROCKET-3 acts on that object with an interaction type (hunt / mine / use / approach ...).

Research only. Weights live under ``models/rocket3`` and ``models/sam2`` (git-ignored; fetched
by ``python -m rsg.policy_rocket.fetch``) with sha256 in ``models/MANIFEST.json``.

* :mod:`.model` -- our re-implementation of the ROCKET-3 policy (the code repo has no licence
  file; the checkpoint is MIT), built on the vendored MIT VPT code, with the goal-token cache.
  Matches the upstream code on the real checkpoint to ~1e-5 (see ``docs/LICENSING.md``).
* :mod:`.loader` -- strict ``weights_only`` loading of both checkpoints.
* :mod:`.controller` -- the torch pieces: SAM 2 point/box -> mask (:class:`PointToMask`), goal
  cache, one ROCKET-3 step -> VPT factored action (previous action fed back as executed).
* :mod:`.preprocess` -- PixelBody frame -> 224x224 RGB (title bar cut, MineStudio squash) and the
  goal view: SAM's whole-frame mask cropped and resized exactly like the image.
* :mod:`.policy` -- :class:`RocketPolicy`: ``set_target`` (mask once, goal tokens cached),
  ``reset``, ``decide`` (decoded with ``rsg.policy_vpt.decode``), ``note_executed``; one worker
  thread for all inference; torch models or fakes behind two small protocols.
* :mod:`.safety` -- :class:`RocketActionFilter` wrapping ``rsg.policy_vpt.safety.TaskActionFilter``
  with the hunt (detector-verified target only) and use rules; protected-mob handling.
* :mod:`.skills` -- ``policy_rocket.interact`` / ``policy_rocket.interact_protected``: goal view,
  mask check, ``rsg.policy_vpt.skills.LearnedTaskSkill`` reused for FOV 70, timing modes,
  chunking, abort watch and preemption, plus re-pointing through the spotter and the goal
  checks per interaction (mine / approach / hunt / use).
* :mod:`.reasons` -- ``policy_rocket.*`` reason codes; :mod:`.testing` -- fakes (no torch).
* :mod:`.bench` -- offline latency bench (no game input, no capture).

Wiring: ``rsg.motor.register(registry, policy=RocketPolicy(...))`` registers both skills (the
policy says ``task_skills_only``); nothing in the runner builds a RocketPolicy yet.

MineStudio is **not** installed (its 1.1.6 release pins a withdrawn OpenCV build). Runtime
wheels: timm==1.0.20, torchvision==0.29.1, and SAM 2 from github.com/facebookresearch/sam2
(with hydra-core, iopath). torch is imported lazily everywhere.
"""
