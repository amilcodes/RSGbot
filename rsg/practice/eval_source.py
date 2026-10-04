"""The eval module's ``OracleSource`` over the practice client.

``rsg.eval.sources.PracticeOracleSource`` already converts the mod's JSON into the eval
truth records and needs only an object with ``async call(op, **args)``; the client is one.
:class:`PracticeClientOracleSource` adds what only a live session can provide:

* a record cache fed by the ``scenario`` push channel, so :meth:`scenario_record` returns a
  finished record by ``run_id`` even after the next scenario started (``scenario.status``
  only reports the active or the last run), which keeps ``rsg.eval.scenarios.ScenarioCollector``
  correct when scenarios run back to back;
* availability from the client's real session state.

Construction needs ``MINEFLAYER_STATE_FULL`` (plus ``SEED`` to see the seed), exactly like
the base class, so a ruleset process can never build one. A ``SEED`` token given here is also
granted to the client, which otherwise redacts every world seed before the source sees it.
"""

from __future__ import annotations

from typing import Any, Mapping

from rsg.core.availability import Availability, HealthReport, untested
from rsg.core.ruleset import CapabilityToken, Channel
from rsg.eval.sources import PracticeOracleSource, ScenarioRecordTruth, practice_scenario_from_json

from .client import PracticeOracleClient
from .protocol import PushChannel
from .scenarios import SCENARIO_OUTCOMES, check_record


@untested("exercised against rsg.practice.testing.FakePracticeServer only; never against real scenario.start / scenario_finished records")
class PracticeClientOracleSource(PracticeOracleSource):
    """Ground truth for scoring from a connected :class:`PracticeOracleClient`."""

    def __init__(
        self,
        client: PracticeOracleClient,
        *tokens: CapabilityToken,
        source_id: str = "rsg-practice",
        locate: bool = False,
    ) -> None:
        super().__init__(client, *tokens, source_id=source_id, locate=locate)
        self.client = client
        # the client redacts world seeds unless it holds SEED itself: hand it the (verified) token
        seed_tokens = [t for t in tokens if isinstance(t, CapabilityToken) and t.channel is Channel.SEED]
        if seed_tokens:
            client.grant(*seed_tokens)
        self._records: dict[str, dict[str, Any]] = {}
        self._remove = client.add_listener(PushChannel.SCENARIO.value, self._on_push)

    async def start(self) -> None:
        """Connect and subscribe to scenario pushes (call before scenarios start)."""
        await self.client.connect()
        await self.client.subscribe([PushChannel.SCENARIO.value], queue=False)

    def close(self) -> None:
        self._remove()

    def _on_push(self, msg: dict[str, Any]) -> None:
        rec = msg.get("record")
        if msg.get("kind") not in ("scenario_started", "scenario_finished") or not isinstance(rec, Mapping):
            return
        try:
            doc = check_record(rec)
        except Exception:  # noqa: BLE001 - a malformed record is ignored, never guessed at
            return
        prev = self._records.get(doc["run_id"])
        if prev is not None and prev.get("outcome") in SCENARIO_OUTCOMES and doc.get("outcome") is None:
            return
        self._records[doc["run_id"]] = doc

    def availability(self) -> HealthReport:
        r = self.client.availability()
        if r.availability in (Availability.AVAILABLE, Availability.DEGRADED):
            return HealthReport(component="eval.oracle.practice_mod", availability=r.availability, detail=f"{self.source_id}: {r.detail}")
        return HealthReport(component="eval.oracle.practice_mod", availability=r.availability, detail=r.detail, enable_hint=r.enable_hint or "docs/PRACTICE_MOD.md")

    async def scenario_record(self, run_id: str | None = None) -> ScenarioRecordTruth | None:
        if run_id is not None:
            cached = self._records.get(run_id)
            if cached is not None and cached.get("outcome") in SCENARIO_OUTCOMES:
                return practice_scenario_from_json(cached)
        rec = await super().scenario_record(run_id)
        if rec is not None:
            return rec
        if run_id is not None and run_id in self._records:
            return practice_scenario_from_json(self._records[run_id])
        return None


def practice_oracle_source(client: PracticeOracleClient, *tokens: CapabilityToken, locate: bool = False, source_id: str = "rsg-practice") -> PracticeClientOracleSource:
    """An ``OracleSource`` over ``client`` (tokens: ``MINEFLAYER_STATE_FULL`` [, ``SEED``])."""
    return PracticeClientOracleSource(client, *tokens, source_id=source_id, locate=locate)
