"""The practice arena: segment setup and oracle scoring (the only holder of the oracle client).

:class:`PracticeArena` wraps a :class:`rsg.practice.PracticeOracleClient` (``MINEFLAYER_STATE_FULL``
+ ``COMMANDS`` tokens of the VALIDATION / VALIDATOR process ruleset) and
:class:`rsg.practice.scenarios.PracticeScenarios`. It is used by the director only:

* :meth:`setup` runs the spec's pre-commands, ``scenario.start`` (waiting for setup) and the
  post-commands, and returns the setup record (privileged evidence for the attempt folder);
* :meth:`sample` reads ground truth (IGT ticks, pause state, the player, the scenario record);
* :func:`score_gate` evaluates an :class:`~rsg.live.spec.ExitGate` on a sample.

Nothing here is ever passed to the agent stack. The client is built without a bus, so none of
its readings or events can reach the agent's EventBus either.
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from rsg.core.ruleset import Channel, Ruleset

from .spec import ExitGate, GatePredicate, ScenarioSetup, expand_items

PRACTICE_GAME_DIR = Path.home() / "Library" / "Application Support" / "minecraft-rsg-practice"


@dataclass
class OracleSample:
    """One ground-truth sample (privileged; scoring and evidence only)."""

    wall: float
    igt_ticks: int | None
    paused: bool | None
    player: dict[str, Any] | None
    scenario: dict[str, Any] | None = None
    blocks: dict[tuple[int, int, int], str] = field(default_factory=dict)
    error: str | None = None
    dragon: dict[str, Any] | None = None  # state.dragon (only when the gate asks for it)
    dragon_seen_alive: bool = False  # the arena has seen the dragon alive earlier in this attempt

    @property
    def alive(self) -> bool | None:
        if self.player is None:
            return None
        hp = self.player.get("health")
        return None if hp is None else float(hp) > 0.0

    def inventory_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        p = self.player or {}
        stacks: list[Mapping[str, Any]] = [s for s in (p.get("inventory") or []) if s]
        stacks += [s for s in (p.get("armor_slots") or {}).values() if s]
        if p.get("offhand"):
            stacks.append(p["offhand"])
        if p.get("cursor"):
            stacks.append(p["cursor"])
        for s in stacks:
            item = s.get("item")
            if item:
                out[item] = out.get(item, 0) + int(s.get("count", 1))
        return out

    def brief(self) -> dict[str, Any]:
        p = self.player or {}
        rec = self.scenario or {}
        return {
            "wall": round(self.wall, 3),
            "igt_ticks": self.igt_ticks,
            "paused": self.paused,
            "dimension": p.get("dimension"),
            "pos": p.get("pos"),
            "yaw": p.get("yaw"),
            "pitch": p.get("pitch"),
            "health": p.get("health"),
            "food": p.get("food"),
            # evidence only (the oracle never reaches the agent): was the crouch key really held (live 2026-10-14)
            "sneaking": p.get("sneaking"),
            "on_ground": p.get("on_ground"),
            # evidence only: was the shield really raised, and is the player burning (live 2026-10-17 rods runs: a
            # shield that never took a point of durability while "use ticks=40" was held under fire)
            "blocking": p.get("blocking"),
            "on_fire": p.get("on_fire"),
            "offhand_damage": (p.get("offhand") or {}).get("damage") if isinstance(p.get("offhand"), dict) else None,
            "screen": p.get("screen"),
            "inventory": self.inventory_counts(),
            "scenario_outcome": rec.get("outcome"),
            "scenario_deaths": (rec.get("stats") or {}).get("deaths"),
            "error": self.error,
            # pos and head_pos: operator data for the research loop (the landing detector's live P against the head's
            # distance, docs/END_RESEARCH.md); the oracle record never reaches the pilot
            **({"dragon": {k: self.dragon.get(k) for k in ("dragon_alive", "health", "phase", "crystals_alive", "pos", "head_pos")}} if self.dragon else {}),
        }


@dataclass
class PredicateVerdict:
    predicate: str
    ok: bool
    observed: Any = None


@dataclass
class GateVerdict:
    passed: bool
    predicates: list[PredicateVerdict]
    alive: bool | None
    igt_ticks: int | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "alive": self.alive,
            "igt_ticks": self.igt_ticks,
            "predicates": [{"predicate": v.predicate, "ok": v.ok, "observed": v.observed} for v in self.predicates],
        }


def _check(p: GatePredicate, s: OracleSample) -> PredicateVerdict:
    player = s.player or {}
    if p.kind == "inventory_min":
        inv = s.inventory_counts()
        want = expand_items(p.items)
        have = sum(n for item, n in inv.items() if item in want)
        return PredicateVerdict(p.describe(), s.player is not None and have >= p.count, {k: v for k, v in inv.items() if k in want} or have)
    if p.kind == "dimension":
        dim = player.get("dimension")
        return PredicateVerdict(p.describe(), dim == p.dimension, dim)
    if p.kind == "alive":
        return PredicateVerdict(p.describe(), bool(s.alive), player.get("health"))
    if p.kind == "health_min":
        hp = player.get("health")
        return PredicateVerdict(p.describe(), hp is not None and float(hp) >= p.hp, hp)
    if p.kind == "near":
        pos = player.get("pos")
        if not pos or p.pos is None:
            return PredicateVerdict(p.describe(), False, pos)
        d = ((pos[0] - p.pos[0]) ** 2 + (pos[2] - p.pos[2]) ** 2) ** 0.5
        return PredicateVerdict(p.describe(), d <= p.radius, round(d, 2))
    if p.kind == "block_is":
        got = s.blocks.get(tuple(p.block)) if p.block is not None else None  # type: ignore[arg-type]
        want = set(p.block_ids) or {"minecraft:air"}
        return PredicateVerdict(p.describe(), got in want, got)
    if p.kind == "scenario_outcome":
        out = (s.scenario or {}).get("outcome")
        return PredicateVerdict(p.describe(), out == p.outcome, out)
    if p.kind == "near_anchor":
        anchor = ((s.scenario or {}).get("anchors") or {}).get(p.anchor or "") or {}
        apos, pos = anchor.get("pos"), player.get("pos")
        if not apos or not pos:
            return PredicateVerdict(p.describe(), False, {"anchor": apos, "pos": pos})
        if anchor.get("dimension") and player.get("dimension") and anchor["dimension"] != player["dimension"]:
            return PredicateVerdict(p.describe(), False, {"anchor_dimension": anchor["dimension"], "dimension": player["dimension"]})
        d2 = (pos[0] - apos[0]) ** 2 + (pos[2] - apos[2]) ** 2 + (0.0 if p.horizontal else (pos[1] - apos[1]) ** 2)
        return PredicateVerdict(p.describe(), d2**0.5 <= p.radius, round(d2**0.5, 1))
    if p.kind == "dragon_dead":
        dr = s.dragon or {}
        killed = bool((dr.get("fight") or {}).get("dragon_killed")) or (dr.get("end_loaded") is True and dr.get("dragon_alive") is False)
        return PredicateVerdict(p.describe(), killed and s.dragon_seen_alive, {"alive": dr.get("dragon_alive"), "health": dr.get("health"), "phase": dr.get("phase"), "crystals": dr.get("crystals_alive"), "seen_alive": s.dragon_seen_alive})
    raise ValueError(p.kind)


def score_gate(gate: ExitGate, s: OracleSample) -> GateVerdict:
    """Evaluate ``gate`` on one sample. A sample without a player never passes."""
    verdicts = [_check(p, s) for p in gate.all_of]
    alts = [_check(p, s) for p in gate.any_of]
    alive = s.alive
    passed = s.player is not None and all(v.ok for v in verdicts) and (not alts or any(v.ok for v in alts)) and alive is not False
    verdicts += alts
    return GateVerdict(passed, verdicts, alive, s.igt_ticks)


def residue_commands(setup: ScenarioSetup, record: dict[str, Any] | None) -> list[str]:
    """``/fill ... air replace <id>`` lines that clear what earlier attempts left at a reused site
    (``ScenarioSetup.residue_*``). No anchor in the record (or none declared): no commands."""
    if setup.residue_anchor is None or not setup.residue_blocks:
        return []
    anchor = ((record or {}).get("anchors") or {}).get(setup.residue_anchor) or {}
    pos = anchor.get("pos")
    if not isinstance(pos, (list, tuple)) or len(pos) != 3:
        return []
    x, y, z = (int(math.floor(float(v))) for v in pos)
    r, (dy0, dy1) = setup.residue_radius, setup.residue_dy
    box = f"{x - r} {y + dy0} {z - r} {x + r} {y + dy1} {z + r}"
    return [f"/fill {box} minecraft:air replace {b}" for b in setup.residue_blocks]


CONTINUE_SCENARIO = "continue"
"""``ScenarioSetup.scenario`` that sets nothing up: the attempt continues in the world as it is."""


class PracticeArena:
    """Setup and scoring over the practice oracle (director only)."""

    def __init__(self, client: Any, *, scenarios: Any | None = None, game_dir: Path | None = None, anchor_root: Path | None = None) -> None:
        from rsg.practice.scenarios import PracticeScenarios

        self.client = client
        self.scenarios = scenarios or PracticeScenarios(client)
        self.game_dir = Path(game_dir) if game_dir is not None else PRACTICE_GAME_DIR
        self.anchor_root = anchor_root  # where anchor goldens live (default: <live>/anchors)
        self.run_id: str | None = None
        self.hello: Any = None
        self.commands: list[dict[str, Any]] = []
        self.dragon_seen_alive = False  # dragon_dead passes only after the dragon was seen alive (no trivial pass with no dragon)

    @classmethod
    def from_ruleset(cls, ruleset: Ruleset, *, game_dir: Path | None = None, config: Any = None) -> "PracticeArena":
        """A client holding the arena's two tokens (the ruleset must grant them: VALIDATION)."""
        from rsg.practice import PracticeClientConfig, PracticeOracleClient

        cfg = config or PracticeClientConfig.from_settings(None, game_dir=game_dir or PRACTICE_GAME_DIR)
        tokens = [ruleset.require(Channel.MINEFLAYER_STATE_FULL), ruleset.require(Channel.COMMANDS)]
        client = PracticeOracleClient(*tokens, config=cfg)
        if ruleset.allows(Channel.SYNC_STEPPING):
            from rsg.practice.training import grant_tick_control

            grant_tick_control(ruleset, client)  # TRAINING: tick freeze for think / operator pauses (TrainingMode mints the token)
        # the instance's own game directory (instance N keeps its anchor goldens under i<N>): the explicit one,
        # else the client config's (``PracticeInstance.client_config()`` carries it), else instance 1
        return cls(client, game_dir=game_dir or getattr(cfg, "game_dir", None) or PRACTICE_GAME_DIR)

    async def connect(self) -> dict[str, Any]:
        self.hello = await self.client.connect()
        h = self.hello
        return h.model_dump(mode="json") if hasattr(h, "model_dump") else {"hello": str(h)}

    async def close(self) -> None:
        try:
            self.scenarios.close()
        finally:
            await self.client.close()

    # -- setup -----------------------------------------------------------------------------------------------
    async def command(self, line: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        r = await (self.client.world_command(line, timeout_s=timeout_s) if timeout_s is not None else self.client.world_command(line))
        out = {"command": line, "result": r.result, "feedback": list(r.feedback)[:4]}
        self.commands.append(out)
        return out

    async def setup(self, setup: ScenarioSetup) -> dict[str, Any]:
        """Pre-commands, ``scenario.start`` (waits for the deferred setup), the spawn anchor (when the
        setup names an anchor set), post-commands."""
        anchor = None
        variant = setup.variant
        if setup.anchor_set is not None:
            from .anchors import get_set

            aset = get_set(setup.anchor_set)
            anchor = aset.anchor(setup.variant)  # KeyError before anything changes in the game
            variant = aset.staging_variant
        pre = [await self.command(c) for c in setup.pre_commands]
        if setup.scenario == CONTINUE_SCENARIO:
            # continue in the world as the last attempt left it (the user 2026-10-10): no scenario.start, no teleport, no
            # kit; the sentinel run id keeps the director from sampling or stopping an earlier attempt's scenario record
            self.run_id = CONTINUE_SCENARIO
            post = [await self.command(c) for c in setup.post_commands]
            return {"pre_commands": pre, "record": {"run_id": None, "scenario": CONTINUE_SCENARIO}, "post_commands": post}
        rec = await self.scenarios.start(setup.scenario, variant=variant, kit=setup.kit, params=setup.params or None, wait_setup=True)
        self.run_id = rec.get("run_id")
        residue = [await self.command(c) for c in residue_commands(setup, rec)]
        placed = await self._place_anchor(setup, anchor) if anchor is not None else None
        biome = None
        if setup.biome_start is not None:
            from .open_floor import move_to_biome

            await asyncio.sleep(2.0)
            try:
                biome = await move_to_biome(self.client, self.command, setup.biome_start)
            except Exception as exc:  # noqa: BLE001 - the scenario's own spot stands
                biome = {"error": f"{type(exc).__name__}: {exc}"}
            if setup.biome_start.required and not biome.get("spot"):
                # Wastes-1/2/4 (2026-10-17): a failed start played on in the scenario's warped forest, the wrong biome
                raise RuntimeError(f"biome start failed ({setup.biome_start.biome}): {biome.get('error') or biome.get('note')}")
        moved = None
        if setup.open_floor is not None:
            from .open_floor import move_to_open_floor

            await asyncio.sleep(3.0)  # the chunks around the placement load
            try:
                moved = await move_to_open_floor(self.client, self.command, setup.open_floor)
            except Exception as exc:  # noqa: BLE001 - the scenario's own spot stands
                moved = {"error": f"{type(exc).__name__}: {exc}"}
        post = [await self.command(c) for c in setup.post_commands]
        out: dict[str, Any] = {"pre_commands": pre, "record": rec, "post_commands": post}
        if moved is not None:
            out["open_floor"] = moved
        if biome is not None:
            out["biome_start"] = biome
        if setup.residue_anchor is not None:
            out["residue_commands"] = residue
        if placed is not None:
            out["anchor"] = placed
        return out

    def _golden(self, set_id: str, anchor_id: str) -> Path | None:
        """This instance's golden snapshot path for the anchor (None without a live workspace)."""
        from rsg.practice.instances import number_of

        from .anchors import golden_path

        root = self.anchor_root
        if root is None:
            try:
                from .paths import live_root

                root = live_root() / "anchors"
            except Exception:  # noqa: BLE001 - no live workspace: no site restore (the audit still runs)
                return None
        return golden_path(root, number_of(self.game_dir), set_id, anchor_id)

    async def _place_anchor(self, setup: ScenarioSetup, anchor: Any) -> dict[str, Any]:
        from .anchors import place_at_anchor

        golden = self._golden(setup.anchor_set or "", anchor.id) if setup.anchor_restore else None
        return await place_at_anchor(self.client, self.command, anchor, setup.anchor_set or "", golden=golden, restore=setup.anchor_restore)

    async def stop_scenario(self, reason: str) -> dict[str, Any] | None:
        try:
            cur = await self.scenarios.status()
        except Exception as exc:  # noqa: BLE001
            return {"error": f"{type(exc).__name__}: {exc}"}
        if cur is None or cur.get("outcome") is not None or (self.run_id is not None and cur.get("run_id") != self.run_id):
            return cur
        return await self.scenarios.stop(reason)

    # -- sampling ------------------------------------------------------------------------------------------------
    async def sample(self, *, gate: ExitGate | None = None, with_scenario: bool = True) -> OracleSample:
        t = time.monotonic()
        try:
            world = await self.client.state_world()
            player = await self.client.state_player(inventory=True)
            rec = None
            if with_scenario:
                cur = await self.scenarios.status()
                rec = cur if cur is not None and (self.run_id is None or cur.get("run_id") == self.run_id) else None
            s = OracleSample(t, _int(world.get("igt_ticks")), world.get("paused"), player, rec)
            if gate is not None and any(p.kind == "dragon_dead" for p in gate.predicates()):
                try:
                    s.dragon = await self.client.dragon()
                except Exception as exc:  # noqa: BLE001 - recorded, the predicate stays false
                    s.dragon = {"error": f"{type(exc).__name__}: {exc}"}
                if s.dragon.get("dragon_alive") is True:
                    self.dragon_seen_alive = True
                s.dragon_seen_alive = self.dragon_seen_alive
            if gate is not None:
                for p in gate.predicates():
                    if p.kind == "block_is" and p.block is not None:
                        x, y, z = p.block
                        r = await self.client.state_blocks(min=[x, y, z], max=[x, y, z], limit=4)
                        bl = r.get("blocks") or []
                        s.blocks[(x, y, z)] = bl[0]["id"] if bl else "minecraft:air"
            return s
        except Exception as exc:  # noqa: BLE001 - a failed sample is evidence, never a verdict
            return OracleSample(t, None, None, None, None, error=f"{type(exc).__name__}: {exc}")


def _int(v: Any) -> int | None:
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None


__all__ = ["GateVerdict", "OracleSample", "PRACTICE_GAME_DIR", "PracticeArena", "PredicateVerdict", "score_gate"]
