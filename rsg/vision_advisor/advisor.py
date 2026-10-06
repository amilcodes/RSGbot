"""VisionAdvisor: Claude looks at the actual frame(s) and selects targets; code does the rest.

Two calls, both made while the game is paused (the skill helpers in
:mod:`rsg.skills.overworld.vision` take a ``THINK_VISION`` pause around them):

* :meth:`VisionAdvisor.spot` - ``(goal, views, state) -> SpotResult``: up to N targets with frame
  pixel coordinates, class, confidence and a short reason, validated by :mod:`.parse` (inside
  the frame, outside the GUI masks, a requested class). Several views (e.g. four headings
  captured by turning the camera) go into ONE call; each target says which view it is on.
* :meth:`VisionAdvisor.assess` - ``(view, question[, point]) -> Assessment``: yes / no / unsure
  for a situational check ("is there a drop or lava on the straight path to the marked point?").

Fail closed, never fabricate: any provider error, timeout, refusal, truncation or unparseable
answer gives a result with no targets (or an UNSURE assessment) and a status saying why; the
skills then use their scripted finders. Rate and usage aware:

* results are cached by ``(frame ids, goal)`` (a re-ask about the same frames costs nothing);
* at most ``max_calls_per_decision`` model calls per decision key (the skill call id);
* a plan usage limit trips the attempt's shared :class:`~rsg.llm.limits.UsageLimitLatch` (or the
  advisor's own flag without one): no further call this attempt;
* ``failure_cooldown_after`` consecutive failures pause the advisor for ``failure_cooldown_s``.

Every call (made or skipped) is logged on ``rsg.vision`` and published as a
:class:`~rsg.llm.calllog.ModelCallRecord` (role ``vision``); tokens go to the usage meter.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import time
from typing import Any, Callable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.llm.base import LlmClient, LlmError, LlmResponse, LlmTimeout, RoundUsage, StopKind, no_tools

from .frames import FrameProvider, encode_views, mark_point
from .parse import ParseError, parse_assess, parse_spot
from .prompt import assess_request, spot_request
from .types import Answer, Assessment, SpotGoal, SpotResult, SpotStatus, VisionFrame

log = logging.getLogger("rsg.vision")
ROLE = "vision"


class VisionAdvisorConfig(BaseModel):
    """The spotter's knobs. ``from_settings`` takes the ``vision`` section of the settings
    (model, effort, frame size and format, timeout, per-decision budget); the rest are
    engineering defaults."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    model: str | None = None
    max_calls_per_decision: int = Field(2, ge=0, le=16)
    frame_width: int = Field(768, ge=128, le=2048)
    image_format: str = "jpeg"
    jpeg_quality: int = Field(80, ge=30, le=95)
    timeout_s: float = Field(30.0, gt=0.0)
    min_confidence: float = Field(0.35, ge=0.0, le=1.0)
    max_targets: int = Field(6, ge=1, le=16)
    zoom_crop: float | None = Field(None, ge=0.05, lt=1.0)  # e.g. 0.4: add a zoomed centre crop per view
    cache_size: int = Field(64, ge=0, le=4096)
    failure_cooldown_after: int = Field(3, ge=1, le=100)
    failure_cooldown_s: float = Field(120.0, ge=0.0)
    allow_realtime: bool = False  # the advisor is for the pause tier (the world is frozen while Claude looks)
    trust_negative: bool = True  # an answered "none in view" skips the scripted sweep (the views covered 360 degrees)
    log_size: int = Field(128, ge=1, le=10_000)

    @classmethod
    def from_settings(cls, settings: Any, **overrides: Any) -> "VisionAdvisorConfig":
        v = getattr(settings, "vision", None)
        base: dict[str, Any] = {}
        if v is not None:
            for k in ("enabled", "model", "max_calls_per_decision", "frame_width", "image_format", "jpeg_quality", "timeout_s", "allow_realtime"):
                if hasattr(v, k):
                    base[k] = getattr(v, k)
        base.update(overrides)
        return cls(**base)


class VisionAdvisor:
    """The Claude vision spotter. ``client`` None means unavailable (``unavailable_reason`` says why)."""

    role = ROLE

    def __init__(
        self,
        client: LlmClient | None,
        config: VisionAdvisorConfig | None = None,
        *,
        frames: FrameProvider | None = None,
        publish: Callable[[Any], Any] | None = None,
        latch: Any = None,  # rsg.llm.limits.UsageLimitLatch shared by the attempt's model roles
        usage_meter: Any = None,  # rsg.llm.usage.UsageMeter
        unavailable_reason: str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self.config = config or VisionAdvisorConfig()
        self.frames = frames
        self._publish = publish
        self.latch = latch
        self.usage_meter = usage_meter
        self._unavailable = unavailable_reason if client is None else None
        self._clock = clock
        self._cache: collections.OrderedDict[tuple[Any, ...], Any] = collections.OrderedDict()
        self._decision_key: str | None = None
        self._decision_calls = 0
        self._fail_streak = 0
        self._cooldown_until = 0.0
        self._limited = False
        self.calls = 0
        self.skipped = 0
        self.last: SpotResult | None = None
        self._last_at: float | None = None
        self.call_log: collections.deque[dict[str, Any]] = collections.deque(maxlen=self.config.log_size)

    # -- state ------------------------------------------------------------------------------------
    @property
    def provider(self) -> str | None:
        return getattr(self.client, "provider", None) if self.client is not None else None

    @property
    def model(self) -> str | None:
        return getattr(self.client, "model", None) if self.client is not None else None

    def unavailable(self) -> tuple[SpotStatus, str] | None:
        """Why no call can be made now (None: a call may be made)."""
        if self.client is None:
            return SpotStatus.UNAVAILABLE, self._unavailable or "no vision client"
        if not self.config.enabled:
            return SpotStatus.UNAVAILABLE, "vision.enabled is false"
        if self._limited or (self.latch is not None and getattr(self.latch, "tripped", False)):
            return SpotStatus.USAGE_LIMIT, "plan usage limit reached earlier this attempt"
        now = self._clock()
        if now < self._cooldown_until:
            return SpotStatus.UNAVAILABLE, f"cooling down after {self._fail_streak} failures ({self._cooldown_until - now:.0f} s left)"
        return None

    @property
    def available(self) -> bool:
        return self.unavailable() is None

    def calls_left(self, decision_key: str | None) -> int:
        if decision_key is None:
            return self.config.max_calls_per_decision
        if decision_key != self._decision_key:
            return self.config.max_calls_per_decision
        return max(0, self.config.max_calls_per_decision - self._decision_calls)

    def latest(self) -> SpotResult | None:
        """The last answered spot result (the skill picker shows it next to the frame)."""
        return self.last

    def latest_targets(self) -> list[dict[str, Any]]:
        """The last answered targets for the skill picker's SPOTTER block (rsg.arbiter.vision_input):
        ``label``, ``x`` / ``y`` as 0..1 fractions of their view (only for the last view, and only
        while that view is still the body's newest frame: once the camera turned, e.g. to aim at a
        target, the pixel no longer matches the picker's image and only the absolute look
        direction in the label is given), ``distance``, ``confidence``, ``note``, ``age_s``."""
        res = self.last
        if res is None or not res.answered:
            return []
        age = None if self._last_at is None else max(0.0, self._clock() - self._last_at)
        last_view = len(res.view_sizes) - 1
        cur_id: int | None = None
        latest_id = getattr(self.frames, "latest_frame_id", None)
        if callable(latest_id):
            try:
                cur_id = latest_id()
            except Exception:  # noqa: BLE001
                cur_id = None
        on_screen = cur_id is None or (0 <= last_view < len(res.frame_ids) and res.frame_ids[last_view] == cur_id)
        out: list[dict[str, Any]] = []
        for t in res.targets:
            label = t.cls.value + (f"/{t.subtype}" if t.subtype else "")
            if t.world is not None:
                label += f" (look yaw {t.world.yaw:.0f}, pitch {t.world.pitch:.0f})"
            d: dict[str, Any] = {"label": label, "distance": t.distance_blocks, "confidence": t.confidence, "note": t.rationale, "age_s": age}
            if t.world is not None:  # the absolute look direction (valid after the camera turned; the Commander's spot targets use it)
                d["world_yaw"], d["world_pitch"] = float(t.world.yaw), float(t.world.pitch)
            if on_screen and t.view == last_view and 0 <= t.view < len(res.view_sizes):
                w, h = res.view_sizes[t.view]
                d["x"], d["y"] = t.x / w, t.y / h
            out.append(d)
        return out

    def latest_summary(self, limit: int = 6) -> str:
        return self.last.summary(limit) if self.last is not None else "no spotter result yet"

    def frame_for(self, frame_id: int | None) -> VisionFrame | None:
        return self.frames.frame_for(frame_id) if self.frames is not None else None

    # -- calls ------------------------------------------------------------------------------------
    async def spot(
        self,
        goal: SpotGoal,
        views: VisionFrame | Sequence[VisionFrame],
        *,
        state: Mapping[str, Any] | str | None = None,
        decision_key: str | None = None,
        view_notes: Sequence[str] = (),
    ) -> SpotResult:
        vs = [views] if isinstance(views, VisionFrame) else list(views)
        ids = tuple(v.frame_id for v in vs)
        if not vs:
            return self._record_spot(SpotResult(SpotStatus.NO_FRAME, detail="no frame"), goal)
        key = ("spot", ids, goal.cache_key()) if all(i is not None for i in ids) else None
        hit = self._cache_get(key)
        if hit is not None:
            return SpotResult(hit.status, hit.targets, hit.scene, hit.rejected, hit.frame_ids, hit.detail, True, 0.0, hit.model, hit.view_sizes)
        try:
            images, maps = encode_views(vs, width=self.config.frame_width, fmt=self.config.image_format, quality=self.config.jpeg_quality, zoom_crop=self.config.zoom_crop, labels=[v.label for v in vs])
        except Exception as exc:  # noqa: BLE001 - a bad frame is "no frame", never a crash
            return self._record_spot(SpotResult(SpotStatus.NO_FRAME, frame_ids=ids, detail=f"encoding failed: {exc}"[:200]), goal)
        req = spot_request(goal, images, maps, view_notes=view_notes, state=state)
        resp, status, detail, latency = await self._call(req, decision_key=decision_key)
        if resp is None:
            return self._record_spot(SpotResult(status, frame_ids=ids, detail=detail, latency_ms=latency, model=self.model), goal)
        try:
            scene, targets, rejected = parse_spot(resp.text, goal, vs, maps, min_confidence=self.config.min_confidence)
        except ParseError as exc:
            self._failed()
            log.warning("vision spot answer rejected (%s): %r", exc, (resp.text or "")[:300])
            return self._record_spot(SpotResult(SpotStatus.INVALID, frame_ids=ids, detail=str(exc)[:200], latency_ms=latency, model=resp.model_served), goal, resp)
        self._fail_streak = 0
        res = SpotResult(SpotStatus.OK, tuple(targets), scene, rejected, ids, detail, False, latency, resp.model_served, tuple(v.size for v in vs))
        self.last = res
        self._last_at = self._clock()
        self._cache_put(key, res)
        return self._record_spot(res, goal, resp)

    async def assess(
        self,
        view: VisionFrame,
        question: str,
        *,
        point: tuple[float, float] | None = None,
        state: Mapping[str, Any] | str | None = None,
        decision_key: str | None = None,
    ) -> Assessment:
        key = ("assess", view.frame_id, question, point) if view.frame_id is not None else None
        hit = self._cache_get(key)
        if hit is not None:
            return Assessment(hit.answer, hit.confidence, hit.rationale, hit.status, hit.detail, True)
        shown = mark_point(view, *point) if point is not None else view
        try:
            images, maps = encode_views([shown], width=self.config.frame_width, fmt=self.config.image_format, quality=self.config.jpeg_quality, labels=[view.label])
        except Exception as exc:  # noqa: BLE001
            return self._record_assess(Assessment(Answer.UNSURE, status=SpotStatus.NO_FRAME, detail=f"encoding failed: {exc}"[:200]), question)
        req = assess_request(question, images, maps, state=state)
        resp, status, detail, latency = await self._call(req, decision_key=decision_key)
        if resp is None:
            return self._record_assess(Assessment(Answer.UNSURE, status=status, detail=detail), question, latency=latency)
        try:
            ans, conf, why = parse_assess(resp.text)
        except ParseError as exc:
            self._failed()
            return self._record_assess(Assessment(Answer.UNSURE, status=SpotStatus.INVALID, detail=str(exc)[:200]), question, resp, latency=latency)
        self._fail_streak = 0
        a = Assessment(ans, conf, why)
        self._cache_put(key, a)
        return self._record_assess(a, question, resp, latency=latency)

    # -- internals --------------------------------------------------------------------------------
    async def _call(self, request: Any, *, decision_key: str | None) -> tuple[LlmResponse | None, SpotStatus, str, float]:
        why = self.unavailable()
        if why is not None:
            self.skipped += 1
            if why[0] is SpotStatus.USAGE_LIMIT and self.latch is not None and hasattr(self.latch, "note_skip"):
                self.latch.note_skip(ROLE)
            return None, why[0], why[1], 0.0
        if decision_key is not None:
            if decision_key != self._decision_key:
                self._decision_key, self._decision_calls = decision_key, 0
            if self._decision_calls >= self.config.max_calls_per_decision:
                self.skipped += 1
                return None, SpotStatus.BUDGET, f"{self.config.max_calls_per_decision} vision calls already made for this decision", 0.0
            self._decision_calls += 1
        assert self.client is not None
        self.calls += 1
        t0 = time.perf_counter()
        rounds: list[RoundUsage] = []

        def on_round(r: RoundUsage) -> None:
            rounds.append(r)
            if self.usage_meter is not None:
                self.usage_meter.add_round(r.provider, r.model_served, r.usage)

        resp: LlmResponse | None = None
        status, detail = SpotStatus.OK, ""
        try:
            async with asyncio.timeout(self.config.timeout_s):
                resp = await self.client.complete(request, no_tools, on_round=on_round)
        except (TimeoutError, LlmTimeout) as exc:
            status, detail = SpotStatus.TIMEOUT, f"no answer within {self.config.timeout_s:g} s" if isinstance(exc, TimeoutError) else str(exc)
        except LlmError as exc:
            if self._usage_limit(exc):
                status, detail = SpotStatus.USAGE_LIMIT, str(exc)[:200]
            else:
                status, detail = SpotStatus.PROVIDER_ERROR, str(exc)[:200]
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the advisor fails closed, never breaks the skill
            log.exception("vision call failed")
            status, detail = SpotStatus.PROVIDER_ERROR, f"{type(exc).__name__}: {exc}"[:200]
        latency = (time.perf_counter() - t0) * 1000.0
        if self.usage_meter is not None and self.client is not None:
            served = resp.model_served if resp is not None else (rounds[-1].model_served if rounds else str(self.model))
            try:
                self.usage_meter.count_call(str(self.provider), served, complete=resp is not None)
            except Exception:  # noqa: BLE001
                pass
        if resp is None:
            if status in (SpotStatus.TIMEOUT, SpotStatus.PROVIDER_ERROR):
                self._failed()
            return None, status, detail, latency
        if resp.stop is StopKind.REFUSAL:
            self._failed()
            return None, SpotStatus.REFUSED, resp.stop_detail or "refused", latency
        if resp.stop is not StopKind.END:
            self._failed()
            return None, SpotStatus.INVALID, f"stop {resp.stop.value}: {resp.stop_detail or ''}"[:200], latency
        return resp, SpotStatus.OK, resp.stop_detail or "", latency

    def _usage_limit(self, exc: LlmError) -> bool:
        try:
            from rsg.llm.limits import is_usage_limit
        except ImportError:  # pragma: no cover - limits ships with rsg.llm
            hit = getattr(exc, "status_code", None) == 429
        else:
            hit = is_usage_limit(exc)
        if not hit:
            return False
        self._limited = True
        if self.latch is not None and hasattr(self.latch, "trip"):
            self.latch.trip(ROLE, str(exc), provider=self.provider, model=self.model)
        log.warning("vision: plan usage limit reached; the scripted finders run from now on (%s)", exc)
        return True

    def _failed(self) -> None:
        self._fail_streak += 1
        if self._fail_streak >= self.config.failure_cooldown_after and self.config.failure_cooldown_s > 0:
            self._cooldown_until = self._clock() + self.config.failure_cooldown_s
            log.warning("vision: %d failures in a row; cooling down for %.0f s", self._fail_streak, self.config.failure_cooldown_s)

    def _cache_get(self, key: tuple[Any, ...] | None) -> Any:
        if key is None or self.config.cache_size <= 0:
            return None
        hit = self._cache.get(key)
        if hit is not None:
            self._cache.move_to_end(key)
        return hit

    def _cache_put(self, key: tuple[Any, ...] | None, value: Any) -> None:
        if key is None or self.config.cache_size <= 0:
            return
        self._cache[key] = value
        while len(self._cache) > self.config.cache_size:
            self._cache.popitem(last=False)

    def _record_spot(self, res: SpotResult, goal: SpotGoal, resp: LlmResponse | None = None) -> SpotResult:
        entry = {
            "kind": "spot",
            "goal": goal.text[:120],
            "status": res.status.value,
            "targets": [t.label() for t in res.targets],
            "rejected": res.rejected,
            "frames": list(res.frame_ids),
            "latency_ms": round(res.latency_ms, 1),
            "detail": res.detail,
        }
        self.call_log.append(entry)
        log.info("vision spot %s: %s -> %s (rejected %d, %.0f ms)%s", res.status.value, goal.text[:80], res.summary(), res.rejected, res.latency_ms, f" [{res.detail}]" if res.detail else "")
        self._emit(trigger=f"spot: {goal.text[:120]}", outcome=res.status.value, decision=res.summary(), rationale=res.scene or None, latency=res.latency_ms, resp=resp, images=len(res.frame_ids), detail=res.detail, extra={"rejected": res.rejected, "targets": [t.label() for t in res.targets]})
        return res

    def _record_assess(self, a: Assessment, question: str, resp: LlmResponse | None = None, *, latency: float = 0.0) -> Assessment:
        lat = latency
        self.call_log.append({"kind": "assess", "question": question[:160], "status": a.status.value, "answer": a.answer.value, "confidence": a.confidence, "detail": a.detail})
        log.info("vision assess %s: %s -> %s (%.2f) %s", a.status.value, question[:100], a.answer.value, a.confidence, a.rationale or a.detail)
        self._emit(trigger=f"assess: {question[:120]}", outcome=a.status.value, decision=f"{a.answer.value} ({a.confidence:.2f})", rationale=a.rationale or None, latency=lat, resp=resp, images=1, detail=a.detail)
        return a

    def _emit(self, *, trigger: str, outcome: str, decision: str, rationale: str | None, latency: float, resp: LlmResponse | None, images: int, detail: str, extra: dict[str, Any] | None = None) -> None:
        if self._publish is None:
            return
        try:
            from rsg.llm.calllog import ModelCallRecord
        except ImportError:  # pragma: no cover
            return
        u = resp.usage if resp is not None else None
        try:
            self._publish(
                ModelCallRecord(
                    role=ROLE,
                    provider=self.provider,
                    model=(resp.model_served if resp is not None else self.model),
                    trigger=trigger,
                    outcome=outcome,
                    decision=decision[:300],
                    rationale=rationale,
                    latency_ms=round(latency, 1),
                    tokens_in=u.total_input if u is not None else None,
                    tokens_out=u.output_tokens if u is not None else None,
                    cache_read_tokens=u.cache_read_tokens if u is not None else None,
                    images=images,
                    detail=detail[:300],
                    extra=extra or {},
                )
            )
        except Exception:  # noqa: BLE001 - recording must never break the skill
            log.debug("ModelCallRecord publish failed", exc_info=True)


__all__ = ["ROLE", "VisionAdvisor", "VisionAdvisorConfig"]
