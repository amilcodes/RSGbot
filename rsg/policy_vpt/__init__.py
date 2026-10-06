"""Experimental learned movement controller: OpenAI VPT and STEVE-1 (Track B experiment).

Research only. Weights live under ``models/`` (git-ignored; fetched by
``python -m rsg.policy_vpt.fetch``) and are listed with sha256 in ``models/MANIFEST.json``.
The MIT model code is vendored, patched, under ``third_party/vpt`` and
``third_party/mineclip`` and put on ``sys.path`` lazily by :mod:`rsg.policy_vpt.vendor`.
STEVE-1 (no licence) is not vendored: its conditioning layer and prior are our own
re-implementation in :mod:`rsg.policy_vpt.loader`. torch is imported lazily everywhere.

* :mod:`.preprocess`   frame -> 128x128 RGB (title bar cut, INTER_LINEAR, squash or 16:9 crop)
* :mod:`.decode`       VPT factored action -> ``PolicyAction`` (buttons, mu-law camera bins)
* :mod:`.chunking`     one decision held for k ticks
* :mod:`.model`        ``ModelSpec`` (which checkpoint), ``TorchVptModel`` (one recurrent step)
* :mod:`.conditioning` STEVE-1 goals: visual prompts; text via MineCLIP + prior (tokenizer gated)
* :mod:`.policy`       ``NativeVptPolicy`` (the ``VisuomotorPolicy`` behind ``VptPolicy``)
* :mod:`.safety`       ``TaskActionFilter`` and ``AbortWatch`` (the safety wrapper)
* :mod:`.skills`       ``policy.chop_tree``, ``policy.mine_stone``, ``policy.mine_ore``, ``policy.explore``
* :mod:`.evaluate`     offline runs over saved frames (latency, action statistics, veto rates)
* :mod:`.bench`, :mod:`.fetch`   load/latency benchmark; the official-source downloader
"""
