"""The validation lab: high-level, logged, restorable operations over a driver.

Scenario procedures never send raw strings; they call :class:`Lab` methods, which

* build exact 1.16.1 commands (:mod:`rsg.validation.commands`),
* log every command, reply and body action to the run's evidence log,
* remember the original difficulty, game rules and the subject's ``generic.max_health`` base
  they change and restore them in :meth:`Lab.restore` (also removing every entity the harness
  summoned); :meth:`Lab.prepare_subject` without an override always resets the base to
  ``player.max_health`` from the fact base, so a raised value can never leak into a later
  scenario, set piece or drill,
* put out a burning subject before every sample (:meth:`Lab.heal`), so a burn tick is never
  read as the next hit, and
* turn replies into numbers with strict parsers, so an unexpected reply fails the sample
  instead of becoming a measurement.

Health and damage are read from the server (``data get entity <player> Health`` and the
``minecraft.custom:minecraft.damage_taken`` statistic): privileged ground truth, legal only in
the VALIDATION role.
"""

from __future__ import annotations

import math
import re
from typing import Any, Awaitable, Callable, Mapping

from rsg.core.body import KeyState, LookMode, PrimitiveResult
from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from . import commands as C
from .driver import BodyAction, PlayerProbe, ValidationDriver
from .errors import CommandFailed, ReplyParseError, ScenarioAborted
from .evidence import RunEvidence

_GAMERULE_VALUE = re.compile(r"(?:is currently set to|is now set to): (?P<v>\S+)\s*$")

Box = tuple[int, int, int, int, int, int]
"""An inclusive block box ``(x1, y1, z1, x2, y2, z2)``."""

DAMAGE_STAT = "minecraft.custom:minecraft.damage_taken"
"""Statistic criterion counting damage taken, in tenths of a health point."""


_DEFAULT_FACTS: FactBase | None = None


def _default_facts() -> FactBase:
    """The recorded fact base (core + data/facts, no overlays), for Labs built without one."""
    global _DEFAULT_FACTS
    if _DEFAULT_FACTS is None:
        from rsg.core.config import Settings
        from rsg.knowledge.facts import load_fact_base

        _DEFAULT_FACTS = load_fact_base(Settings(), include_overlays=False)
    return _DEFAULT_FACTS


class Lab:
    """Restorable, logged world operations for one scenario run."""

    def __init__(self, driver: ValidationDriver, evidence: RunEvidence | None = None, *, scenario: str = "", facts: FactBase | None = None) -> None:
        self.driver = driver
        self.evidence = evidence
        self.scenario = scenario
        self.facts = facts
        self._orig_rules: dict[str, str] = {}
        self._orig_difficulty: str | None = None
        self._orig_max_health: float | None = None
        self._max_health_changed = False
        self._objectives: set[str] = set()

    def base_max_health(self) -> float:
        """A normal player's maximum health: ``player.max_health`` from the run's fact base, else the default one."""
        if self.facts is not None and "player.max_health" in self.facts:
            return self.facts.num("player.max_health")
        return _default_facts().num("player.max_health")

    # -- raw ----------------------------------------------------------------------------------------------------
    def log(self, kind: str, **data: Any) -> None:
        if self.evidence is not None:
            self.evidence.log(kind, **data)

    async def cmd(self, command: str, *, check: bool = True) -> C.CommandReply:
        reply = await self.driver.command(command)
        self.log("command", command=command, reply=reply.text, ok=reply.ok)
        if check:
            reply.raise_for_error()
        return reply

    async def text(self, command: str) -> str:
        return (await self.cmd(command, check=False)).text

    @property
    def player(self) -> str:
        return self.driver.player

    # -- world settings (restored afterwards) ----------------------------------------------------------------------
    async def set_difficulty(self, name: str) -> None:
        if self._orig_difficulty is None:
            try:
                self._orig_difficulty = C.parse_difficulty(await self.text(C.difficulty()))
            except ReplyParseError:
                self._orig_difficulty = None
        reply = await self.cmd(C.difficulty(name), check=False)
        if not reply.ok and "already" not in reply.text:
            raise CommandFailed(reply.command, reply.text)

    async def set_gamerule(self, name: str, value: bool | int) -> None:
        if name not in self._orig_rules:
            m = _GAMERULE_VALUE.search(await self.text(C.gamerule(name)))
            if m:
                self._orig_rules[name] = m.group("v")
        await self.cmd(C.gamerule(name, value))

    async def set_time(self, daytime: int) -> None:
        await self.cmd(C.time_set(daytime))

    async def daytime(self) -> int:
        return C.parse_time(await self.text(C.time_query("daytime")))

    async def restore(self) -> None:
        """Undo rule and difficulty changes, remove harness entities. Never raises on a dead link."""
        try:
            await self.cmd(C.kill(C.selector("@e", tag=C.HARNESS_TAG)), check=False)
            for name, value in self._orig_rules.items():
                v: bool | int = value == "true" if value in ("true", "false") else int(value)
                await self.cmd(C.gamerule(name, v), check=False)
            if self._orig_difficulty:
                await self.cmd(C.difficulty(self._orig_difficulty), check=False)
            if self._max_health_changed:
                normal = self.base_max_health()
                # never restore a raised value (e.g. one leaked by an earlier crashed process)
                base = normal if self._orig_max_health is None else min(self._orig_max_health, normal)
                await self.cmd(C.attribute_base_set(self.player, "generic.max_health", base), check=False)
                self._max_health_changed = False
                await self.heal()
        except Exception as exc:  # restoring must not hide the scenario's own result
            self.log("restore_failed", error=repr(exc))

    # -- subject player ---------------------------------------------------------------------------------------------
    async def prepare_subject(self, *, max_health: float | None = None, clear_inventory: bool = True) -> None:
        """Survival mode, no effects, empty inventory, full health and food.

        ``max_health`` raises the ``generic.max_health`` base for damage measurements (restored by
        :meth:`restore`); without it the base is set to a normal player's ``player.max_health``.
        """
        p = self.player
        await self.cmd(C.gamemode("survival", p), check=False)
        await self.cmd(C.effect_clear(p), check=False)
        if clear_inventory:
            await self.cmd(C.clear(p), check=False)
        await self.set_max_health(max_health if max_health is not None else self.base_max_health())
        await self.heal()

    async def set_max_health(self, value: float) -> None:
        """Set the subject's ``generic.max_health`` base, remembering the first original for :meth:`restore`."""
        if not self._max_health_changed:
            self._orig_max_health = await self.max_health()
        await self.cmd(C.attribute_base_set(self.player, "generic.max_health", value))
        self._max_health_changed = True

    async def heal(self) -> None:
        """Full health and food; a burning subject is put out first (a burn tick is not a hit)."""
        p = self.player
        await self.extinguish()
        await self.cmd(C.effect_give(p, "instant_health", 1, 10), check=False)
        await self.cmd(C.effect_give(p, "saturation", 1, 10), check=False)
        await self.wait_ticks(2)
        await self.cmd(C.effect_clear(p), check=False)

    async def fire_ticks(self) -> int | None:
        """The subject's ``Fire`` timer (positive while burning); ``None`` when unreadable."""
        reply = await self.text(C.data_get_entity(self.player, "Fire"))
        try:
            return int(C.parse_entity_number(reply))
        except ReplyParseError:
            return None

    async def extinguish(self, *, timeout_ticks: int = 40) -> bool:
        """Put a burning subject out with a water cell at its feet; ``True`` once ``Fire`` <= 0."""
        fire = await self.fire_ticks()
        if fire is None or fire <= 0:
            return True
        x, y, z = (math.floor(v) for v in await self.position())
        await self.setblock(x, y, z, "water")
        try:
            waited = await self.wait_until(self._not_burning, timeout_ticks=timeout_ticks, poll_ticks=2)
        finally:
            await self.setblock(x, y, z, "air")
        return waited is not None

    async def _not_burning(self) -> bool:
        fire = await self.fire_ticks()
        return fire is not None and fire <= 0

    async def death_count_or_none(self) -> int | None:
        """Deaths so far, or ``None`` when the statistic cannot be read (never raises)."""
        try:
            return await self.deaths()
        except (CommandFailed, ReplyParseError):
            return None

    async def health(self) -> float:
        return C.parse_entity_number(await self.text(C.data_get_entity(self.player, "Health")))

    async def max_health(self) -> float | None:
        try:
            return C.parse_attribute_value(await self.text(C.attribute_get(self.player, "generic.max_health")))
        except ReplyParseError:
            return None

    async def probe(self) -> PlayerProbe:
        return await self.driver.probe_player()

    async def position(self) -> tuple[float, float, float]:
        return C.parse_entity_vec3(await self.text(C.data_get_entity(self.player, "Pos")))

    async def spawn_point(self) -> tuple[int, int, int] | None:
        out: list[int] = []
        for key in ("SpawnX", "SpawnY", "SpawnZ"):
            reply = await self.text(C.data_get_entity(self.player, key))
            if "Found no elements matching" in reply:
                return None
            out.append(int(C.parse_entity_number(reply)))
        return out[0], out[1], out[2]

    async def teleport(self, x: float, y: float, z: float, yaw: float | None = None, pitch: float | None = None, *, dimension: Dimension | str | None = None) -> None:
        await self.cmd(C.teleport(self.player, x, y, z, yaw, pitch, dimension=dimension))

    async def give(self, item: str, count: int = 1, nbt: Mapping[str, Any] | None = None) -> None:
        await self.cmd(C.give(self.player, item, count, nbt))

    async def give_kit(self, kit: Mapping[str, int]) -> None:
        for item, count in kit.items():
            await self.give(item, count)

    async def equip(self, slot: str, item: str, count: int = 1) -> None:
        """``slot`` as in 1.16.1 ``replaceitem``: ``weapon.mainhand``, ``weapon.offhand``, ``hotbar.0``, ``armor.feet``."""
        await self.cmd(C.replaceitem(self.player, slot, item, count))

    async def item_count(self, item: str) -> int:
        return C.parse_clear_count(await self.text(C.clear(self.player, item, 0)))

    async def kill_subject(self) -> None:
        await self.cmd(C.kill(self.player))

    # -- statistics -------------------------------------------------------------------------------------------------
    async def ensure_objective(self, name: str, criterion: str) -> None:
        if name in self._objectives:
            return
        reply = await self.cmd(C.scoreboard_add(name, criterion), check=False)
        if not reply.ok and "already exists" not in reply.text:
            raise CommandFailed(reply.command, reply.text)
        self._objectives.add(name)

    async def reset_damage_stat(self) -> None:
        await self.ensure_objective(C.DAMAGE_OBJECTIVE, DAMAGE_STAT)
        await self.cmd(C.scoreboard_set(self.player, C.DAMAGE_OBJECTIVE, 0))

    async def damage_stat(self) -> float | None:
        """Damage taken since the last reset, in health points (the statistic counts tenths)."""
        v = C.parse_score(await self.text(C.scoreboard_get(self.player, C.DAMAGE_OBJECTIVE)))
        return None if v is None else v / 10.0

    async def deaths(self) -> int:
        await self.ensure_objective(C.DEATH_OBJECTIVE, "deathCount")
        v = C.parse_score(await self.text(C.scoreboard_get(self.player, C.DEATH_OBJECTIVE)))
        return v or 0

    # -- world --------------------------------------------------------------------------------------------------------
    async def platform(self, cx: int, y: int, cz: int, radius: int, block: str = "stone", *, clear_height: int = 6, dimension: Dimension | str | None = None) -> None:
        """A square floor of ``block`` at ``y`` with air above it (an arena)."""
        await self.cmd(C.forceload_add(cx, cz, dimension=dimension), check=False)
        await self.cmd(C.fill(cx - radius, y, cz - radius, cx + radius, y, cz + radius, block, dimension=dimension))
        await self.cmd(C.fill(cx - radius, y + 1, cz - radius, cx + radius, y + clear_height, cz + radius, "air", dimension=dimension))

    async def setblock(self, x: int, y: int, z: int, block: str, *, dimension: Dimension | str | None = None) -> None:
        reply = await self.cmd(C.setblock(x, y, z, block, dimension=dimension), check=False)
        if not reply.ok and "Could not set the block" not in reply.text:  # unchanged block is fine
            raise CommandFailed(reply.command, reply.text)

    async def fill(self, x1: int, y1: int, z1: int, x2: int, y2: int, z2: int, block: str, *, dimension: Dimension | str | None = None) -> None:
        reply = await self.cmd(C.fill(x1, y1, z1, x2, y2, z2, block, dimension=dimension), check=False)
        if not reply.ok and "No blocks were filled" not in reply.text:
            raise CommandFailed(reply.command, reply.text)

    async def block_is(self, x: int, y: int, z: int, block: str, *, dimension: Dimension | str | None = None) -> bool:
        return C.parse_execute_test(await self.text(C.execute_if_block(x, y, z, block, dimension=dimension)))

    async def block_at(self, x: int, y: int, z: int, candidates: tuple[str, ...], *, dimension: Dimension | str | None = None) -> str | None:
        """First of ``candidates`` found at the position (``None`` when none matches)."""
        for b in candidates:
            if await self.block_is(x, y, z, b, dimension=dimension):
                return b
        return None

    async def count_blocks(self, box: Box, block: str, *, scratch_dy: int, dimension: Dimension | str | None = None) -> int:
        """How many blocks in ``box`` match ``block`` (one ``clone ... filtered`` into a scratch box).

        The scratch box is ``box`` shifted up by ``scratch_dy`` (same chunks, so it is loaded); it is
        cleared afterwards. The source region is never modified.
        """
        x1, y1, z1, x2, y2, z2 = box
        lo_x, lo_y, lo_z = min(x1, x2), min(y1, y2), min(z1, z2)
        hi_x, hi_y, hi_z = max(x1, x2), max(y1, y2), max(z1, z2)
        reply = await self.text(C.clone_filtered(lo_x, lo_y, lo_z, hi_x, hi_y, hi_z, lo_x, lo_y + scratch_dy, lo_z, block, dimension=dimension))
        n = C.parse_clone_count(reply)
        if n:
            await self.fill(lo_x, lo_y + scratch_dy, lo_z, hi_x, hi_y + scratch_dy, hi_z, "air", dimension=dimension)
        return n

    async def find_blocks(self, box: Box, block: str, *, scratch_dy: int, dimension: Dimension | str | None = None, limit: int = 4) -> list[tuple[int, int, int]]:
        """Positions of blocks matching ``block`` in ``box``, by bisection over :meth:`count_blocks`."""
        found: list[tuple[int, int, int]] = []

        async def search(b: Box) -> None:
            if len(found) >= limit or await self.count_blocks(b, block, scratch_dy=scratch_dy, dimension=dimension) == 0:
                return
            x1, y1, z1, x2, y2, z2 = b
            spans = [x2 - x1, y2 - y1, z2 - z1]
            axis = max(range(3), key=lambda i: spans[i])
            if spans[axis] == 0:
                found.append((x1, y1, z1))
                return
            lo = [x1, y1, z1]
            hi = [x2, y2, z2]
            mid = (lo[axis] + hi[axis]) // 2
            a_hi, b_lo = list(hi), list(lo)
            a_hi[axis], b_lo[axis] = mid, mid + 1
            await search((lo[0], lo[1], lo[2], a_hi[0], a_hi[1], a_hi[2]))
            await search((b_lo[0], b_lo[1], b_lo[2], hi[0], hi[1], hi[2]))

        x1, y1, z1, x2, y2, z2 = box
        await search((min(x1, x2), min(y1, y2), min(z1, z2), max(x1, x2), max(y1, y2), max(z1, z2)))
        return found

    async def summon(self, entity: str, x: float, y: float, z: float, nbt: Mapping[str, Any] | None = None, *, dimension: Dimension | str | None = None) -> None:
        await self.cmd(C.summon(entity, x, y, z, nbt, dimension=dimension))

    async def count(self, sel: str, *, dimension: Dimension | str | None = None) -> int:
        cmd = C.execute_if_entity(sel)
        if dimension is not None:
            cmd = cmd.replace("execute ", f"execute in {Dimension(dimension).value} ", 1)
        return C.parse_execute_count(await self.text(cmd))

    async def kill(self, sel: str) -> None:
        await self.cmd(C.kill(sel), check=False)

    async def locate(self, structure: str, *, at: tuple[float, float, float] | None = None, dimension: Dimension | str | None = None) -> C.LocateResult | None:
        return C.parse_locate(await self.text(C.locate(structure, at=at, dimension=dimension)))

    # -- time ---------------------------------------------------------------------------------------------------------
    async def wait_ticks(self, ticks: int) -> None:
        if ticks > 0:
            await self.driver.wait_ticks(ticks)

    async def game_time(self) -> int:
        return await self.driver.game_time()

    async def wait_until(self, cond: Callable[[], Awaitable[bool]], *, timeout_ticks: int, poll_ticks: int = 2) -> int | None:
        """Poll ``cond`` every ``poll_ticks``; ticks waited when it held, ``None`` on timeout."""
        waited = 0
        while waited <= timeout_ticks:
            if await cond():
                return waited
            await self.wait_ticks(poll_ticks)
            waited += poll_ticks
        return None

    async def wait_health_drop(self, before: float, *, timeout_ticks: int, poll_ticks: int = 1) -> tuple[float, int] | None:
        """First health drop below ``before``: ``(hp lost, ticks waited)`` or ``None`` on timeout."""
        waited = 0
        while waited <= timeout_ticks:
            hp = await self.health()
            if hp < before - 1e-6:
                return before - hp, waited
            await self.wait_ticks(poll_ticks)
            waited += poll_ticks
        return None

    # -- subject body ---------------------------------------------------------------------------------------------
    async def act(self, action: BodyAction) -> PrimitiveResult:
        res = await self.driver.act(action)
        self.log("action", action=action.model_dump(mode="json"), ok=res.ok, reason=res.reason)
        return res

    async def look(self, yaw: float, pitch: float) -> PrimitiveResult:
        return await self.act(BodyAction(kind="look", yaw=yaw, pitch=pitch))

    async def use(self, hold_ticks: int = 1) -> PrimitiveResult:
        return await self.act(BodyAction(kind="use", hold_ticks=hold_ticks))

    async def attack(self, hold_ticks: int = 1) -> PrimitiveResult:
        return await self.act(BodyAction(kind="attack", hold_ticks=hold_ticks))

    async def select_slot(self, slot: int) -> PrimitiveResult:
        return await self.act(BodyAction(kind="select_slot", slot=slot))

    def abort(self, reason: str) -> ScenarioAborted:
        self.log("abort", reason=reason)
        return ScenarioAborted(reason)


__all__ = ["DAMAGE_STAT", "Box", "KeyState", "Lab", "LookMode"]
