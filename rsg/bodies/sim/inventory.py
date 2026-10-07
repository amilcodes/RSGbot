"""Player inventory, containers, GUI windows, crafting and smelting.

Window slot numbering is the 1.16 protocol numbering (what ``Body.gui_click`` addresses
and what the SCREEN channel's ``ScreenState.slots`` keys use):

    inventory        0 craft output | 1-4 2x2 grid | 5 head 6 chest 7 legs 8 feet | 9-35 main | 36-44 hotbar | 45 offhand
    crafting_table   0 output | 1-9 3x3 grid | 10-36 main | 37-45 hotbar
    furnace          0 input | 1 fuel | 2 output | 3-29 main | 30-38 hotbar
    chest_small      0-26 chest | 27-53 main | 54-62 hotbar

Clicks follow vanilla semantics: left = pick up / place / merge / swap; right = pick up
half / place one; shift = quick-move between sections; slot ``-999`` drops the cursor.
The recipe book (``recipe_book_craft``) is the equivalent of clicking a recipe and
shift-clicking the result: it takes ingredients from the inventory and adds results.
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .registry import ItemRegistry

__all__ = [
    "ARMOR_ORDER",
    "Recipe",
    "RecipeBook",
    "SimStack",
    "PlayerInventory",
    "Window",
    "furnace_tick",
    "new_furnace_data",
]

ARMOR_ORDER = ("head", "chest", "legs", "feet")  # window slots 5..8


@dataclass(slots=True)
class SimStack:
    item: str
    count: int
    variant: str | None = None
    damage: int = 0
    extra: dict[str, Any] | None = None

    def copy(self, count: int | None = None) -> "SimStack":
        return SimStack(self.item, self.count if count is None else count, self.variant, self.damage, dict(self.extra) if self.extra else None)

    def stacks_with(self, o: "SimStack") -> bool:
        return self.item == o.item and self.variant == o.variant and self.damage == 0 and o.damage == 0 and not self.extra and not o.extra

    @property
    def key(self) -> tuple[str, str | None]:
        return (self.item, self.variant)


class PlayerInventory:
    def __init__(self, items: ItemRegistry) -> None:
        self.items = items
        self.main: list[SimStack | None] = [None] * 36  # 0-8 hotbar, 9-35 main
        self.armor: dict[str, SimStack | None] = {k: None for k in ARMOR_ORDER}
        self.offhand: SimStack | None = None
        self.craft: list[SimStack | None] = [None] * 4  # 2x2 grid
        self.cursor: SimStack | None = None
        self.selected = 0

    # -- queries ------------------------------------------------------------------------------------------------------
    @property
    def held(self) -> SimStack | None:
        return self.main[self.selected]

    def all_stacks(self) -> Iterable[SimStack]:
        for s in self.main:
            if s:
                yield s
        for s in self.armor.values():
            if s:
                yield s
        if self.offhand:
            yield self.offhand
        for s in self.craft:
            if s:
                yield s
        if self.cursor:
            yield self.cursor

    def count(self, item: str, variant: str | None = None, *, any_variant: bool = False) -> int:
        return sum(s.count for s in self.all_stacks() if s.item == item and (any_variant or s.variant == variant))

    def counts(self) -> dict[tuple[str, str | None], int]:
        out: dict[tuple[str, str | None], int] = {}
        for s in self.all_stacks():
            out[s.key] = out.get(s.key, 0) + s.count
        return out

    def armor_points(self) -> tuple[float, float]:
        pts = tough = 0.0
        for s in self.armor.values():
            if s:
                d = self.items.get(s.item)
                pts += d.armor
                tough += d.toughness
        return pts, tough

    def wears(self, items: Iterable[str]) -> bool:
        want = set(items)
        return any(s is not None and s.item in want for s in self.armor.values())

    def find(self, pred: Callable[[SimStack], bool]) -> int | None:
        """Index into ``main`` of the first stack matching ``pred`` (hotbar first)."""
        for i, s in enumerate(self.main):
            if s and pred(s):
                return i
        return None

    def is_empty(self) -> bool:
        return not any(True for _ in self.all_stacks())

    # -- mutation --------------------------------------------------------------------------------------------------------
    def add(self, stack: SimStack) -> int:
        """Insert ``stack`` (hotbar first, partial stacks first). Returns the count that did not fit."""
        left = stack.count
        maxs = self.items.stack_size(stack.item)
        if maxs > 1:
            for i, s in enumerate(self.main):
                if left <= 0:
                    break
                if s and s.stacks_with(stack) and s.count < maxs:
                    take = min(maxs - s.count, left)
                    s.count += take
                    left -= take
        for i in range(36):
            if left <= 0:
                break
            if self.main[i] is None:
                take = min(maxs, left)
                self.main[i] = stack.copy(take)
                left -= take
        return left

    def remove(self, item: str, n: int, variant: str | None = None, *, any_variant: bool = False) -> int:
        """Remove up to ``n`` items (main, then offhand). Returns how many were removed."""
        removed = 0
        slots: list[tuple[str, int]] = [("main", i) for i in range(36)] + [("off", 0)]
        for kind, i in slots:
            if removed >= n:
                break
            s = self.main[i] if kind == "main" else self.offhand
            if s is None or s.item != item or (not any_variant and s.variant != variant):
                continue
            take = min(n - removed, s.count)
            s.count -= take
            removed += take
            if s.count <= 0:
                if kind == "main":
                    self.main[i] = None
                else:
                    self.offhand = None
        return removed

    def clear(self) -> list[SimStack]:
        """Empty everything (death drop). Returns the removed stacks."""
        out = list(self.all_stacks())
        self.main[:] = [None] * 36  # in place: open Windows hold references to these lists
        self.armor = {k: None for k in ARMOR_ORDER}
        self.offhand = None
        self.craft[:] = [None] * 4
        self.cursor = None
        return out

    def damage_held(self, amount: int = 1) -> bool:
        """Use durability of the held tool. Returns True when it broke."""
        s = self.held
        if s is None:
            return False
        dur = self.items.get(s.item).durability
        if dur <= 0:
            return False
        s.damage += amount
        if s.damage >= dur:
            self.main[self.selected] = None
            return True
        return False

    def consume_held(self, n: int = 1) -> None:
        s = self.held
        if s is None:
            return
        s.count -= n
        if s.count <= 0:
            self.main[self.selected] = None


# --- recipes -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Recipe:
    result: str
    count: int
    shapeless: tuple[str, ...] = ()
    pattern: tuple[str, ...] = ()
    key: tuple[tuple[str, str], ...] = ()

    @property
    def width(self) -> int:
        return max((len(r) for r in self.pattern), default=0) if self.pattern else (1 if len(self.shapeless) <= 1 else 2)

    @property
    def rows(self) -> int:
        return len(self.pattern) if self.pattern else (1 if len(self.shapeless) <= 2 else 2)

    def grid_size(self) -> int:
        if self.pattern:
            return 2 if self.width <= 2 and self.rows <= 2 else 3
        return 2 if len(self.shapeless) <= 4 else 3

    def ingredients(self) -> list[str]:
        if self.shapeless:
            return list(self.shapeless)
        k = dict(self.key)
        return [k[ch] for row in self.pattern for ch in row if ch != " "]


class RecipeBook:
    def __init__(self, items: ItemRegistry, table: list[dict[str, Any]]) -> None:
        self.items = items
        self.recipes: list[Recipe] = []
        for r in table:
            self.recipes.append(
                Recipe(
                    result=r["result"],
                    count=int(r["count"]),
                    shapeless=tuple(r.get("shapeless", ())),
                    pattern=tuple(r.get("pattern", ())),
                    key=tuple(sorted((r.get("key") or {}).items())),
                )
            )

    def for_result(self, item: str) -> list[Recipe]:
        return [r for r in self.recipes if r.result == item]

    # -- grid matching ------------------------------------------------------------------------------------------------
    def match(self, grid: list[SimStack | None], width: int) -> Recipe | None:
        cells = [s.item if s else None for s in grid]
        present = [c for c in cells if c]
        if not present:
            return None
        for r in self.recipes:
            if r.shapeless:
                if self._match_shapeless(r, present):
                    return r
            elif self._match_shaped(r, cells, width):
                return r
        return None

    def _match_shapeless(self, r: Recipe, present: list[str]) -> bool:
        if len(present) != len(r.shapeless):
            return False
        remaining = list(present)
        for ing in r.shapeless:
            for i, it in enumerate(remaining):
                if self.items.matches(it, ing):
                    remaining.pop(i)
                    break
            else:
                return False
        return True

    def _match_shaped(self, r: Recipe, cells: list[str | None], width: int) -> bool:
        rows = [cells[i * width : (i + 1) * width] for i in range(len(cells) // width)]
        filled = [(y, x) for y, row in enumerate(rows) for x, c in enumerate(row) if c]
        y0, y1 = min(y for y, _ in filled), max(y for y, _ in filled)
        x0, x1 = min(x for _, x in filled), max(x for _, x in filled)
        sub = [row[x0 : x1 + 1] for row in rows[y0 : y1 + 1]]
        pat = [p.ljust(r.width) for p in r.pattern]
        if len(sub) != len(pat) or len(sub[0]) != r.width:
            return False
        key = dict(r.key)
        for mirror in (False, True):
            ok = True
            for y, prow in enumerate(pat):
                row = list(reversed(sub[y])) if mirror else sub[y]
                for x, ch in enumerate(prow):
                    c = row[x]
                    if ch == " ":
                        if c is not None:
                            ok = False
                            break
                    elif c is None or not self.items.matches(c, key[ch]):
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                return True
        return False

    # -- recipe book -------------------------------------------------------------------------------------------------
    def craft_from_inventory(self, inv: PlayerInventory, item: str, count: int, grid_size: int) -> int:
        """Craft until at least ``count`` result items are made (or ingredients run out).

        Returns the number of result items added (overflow beyond the inventory is dropped
        by the caller via the returned leftover stacks in ``inv.cursor``; here we stop
        before overflowing).
        """
        made = 0
        recipes = [r for r in self.for_result(item) if r.grid_size() <= grid_size]
        if not recipes:
            return 0
        while made < count:
            done = False
            for r in recipes:
                plan = self._plan(inv, r)
                if plan is None:
                    continue
                probe = PlayerInventory(self.items)
                probe.main = [s.copy() if s else None for s in inv.main]
                for idx, n in plan.items():
                    s = probe.main[idx]
                    assert s is not None
                    s.count -= n
                    if s.count <= 0:
                        probe.main[idx] = None
                if probe.add(SimStack(r.result, r.count)) > 0:
                    continue  # no room
                # in place: an open Window reads the player slots through references to this list
                # (a new list left a crafting table screen showing the inventory before the craft)
                inv.main[:] = probe.main
                made += r.count
                done = True
                break
            if not done:
                break
        return made

    def _plan(self, inv: PlayerInventory, r: Recipe) -> dict[int, int] | None:
        need = r.ingredients()
        avail = {i: s.count for i, s in enumerate(inv.main) if s}
        plan: dict[int, int] = {}
        for ing in need:
            for i in sorted(avail):
                s = inv.main[i]
                assert s is not None
                if avail[i] > 0 and self.items.matches(s.item, ing) and s.damage == 0:
                    avail[i] -= 1
                    plan[i] = plan.get(i, 0) + 1
                    break
            else:
                return None
        return plan


# --- windows -----------------------------------------------------------------------------------------------------------


class _Ref:
    """One window slot: a getter/setter pair plus its role."""

    __slots__ = ("get", "set", "role", "accepts")

    def __init__(self, get: Callable[[], SimStack | None], set_: Callable[[SimStack | None], None], role: str, accepts: Callable[[SimStack], bool] | None = None) -> None:
        self.get = get
        self.set = set_
        self.role = role  # "normal" | "output" | "armor" | "furnace_output"
        self.accepts = accepts or (lambda s: True)


def _list_ref(lst: list[SimStack | None], i: int, role: str = "normal", accepts: Callable[[SimStack], bool] | None = None) -> _Ref:
    def g() -> SimStack | None:
        return lst[i]

    def s(v: SimStack | None) -> None:
        lst[i] = v

    return _Ref(g, s, role, accepts)


class Window:
    """An open container screen over the player inventory and (optionally) a block entity."""

    def __init__(self, kind: str, inv: PlayerInventory, book: RecipeBook, *, container: list[SimStack | None] | None = None, furnace: dict[str, Any] | None = None, smelt: dict[str, str] | None = None, fuel: Callable[[str], float] | None = None) -> None:
        self.kind = kind
        self.inv = inv
        self.book = book
        self.items = inv.items
        self.grid: list[SimStack | None] = inv.craft if kind == "inventory" else ([None] * 9 if kind == "crafting_table" else [])
        self.grid_width = 2 if kind == "inventory" else 3
        self.container = container
        self.furnace = furnace
        self.smelt = smelt or {}
        self.fuel = fuel or (lambda item: 0.0)
        self.refs: dict[int, _Ref] = {}
        self.sections: dict[str, list[int]] = {}
        self._build()

    def _player_refs(self, start: int) -> None:
        main_ids = []
        for k in range(27):
            sid = start + k
            self.refs[sid] = _list_ref(self.inv.main, 9 + k)
            main_ids.append(sid)
        hot_ids = []
        for k in range(9):
            sid = start + 27 + k
            self.refs[sid] = _list_ref(self.inv.main, k)
            hot_ids.append(sid)
        self.sections["main"] = main_ids
        self.sections["hotbar"] = hot_ids

    def _build(self) -> None:
        inv = self.inv
        if self.kind == "inventory":
            self.refs[0] = _Ref(self._result_peek, lambda v: None, "output")
            for k in range(4):
                self.refs[1 + k] = _list_ref(self.grid, k)
            self.sections["grid"] = [1, 2, 3, 4]
            for k, slot in enumerate(ARMOR_ORDER):
                self.refs[5 + k] = self._armor_ref(slot)
            self.sections["armor"] = [5, 6, 7, 8]
            self._player_refs(9)

            def g() -> SimStack | None:
                return inv.offhand

            def s(v: SimStack | None) -> None:
                inv.offhand = v

            self.refs[45] = _Ref(g, s, "normal")
            self.sections["offhand"] = [45]
        elif self.kind == "crafting_table":
            self.refs[0] = _Ref(self._result_peek, lambda v: None, "output")
            for k in range(9):
                self.refs[1 + k] = _list_ref(self.grid, k)
            self.sections["grid"] = list(range(1, 10))
            self._player_refs(10)
        elif self.kind == "furnace":
            f = self.furnace
            assert f is not None
            self.refs[0] = self._dict_ref(f, "input", "normal")
            self.refs[1] = self._dict_ref(f, "fuel", "normal", accepts=lambda s: self.fuel(s.item) > 0)
            self.refs[2] = self._dict_ref(f, "output", "furnace_output")
            self.sections["furnace"] = [0, 1, 2]
            self._player_refs(3)
        elif self.kind == "chest_small":
            assert self.container is not None
            for k in range(27):
                self.refs[k] = _list_ref(self.container, k)
            self.sections["container"] = list(range(27))
            self._player_refs(27)
        else:
            raise ValueError(f"unknown window kind {self.kind}")

    def _armor_ref(self, slot: str) -> _Ref:
        inv = self.inv

        def g() -> SimStack | None:
            return inv.armor[slot]

        def s(v: SimStack | None) -> None:
            inv.armor[slot] = v

        return _Ref(g, s, "armor", accepts=lambda st: self.items.get(st.item).armor_slot == slot)

    @staticmethod
    def _dict_ref(d: dict[str, Any], key: str, role: str, accepts: Callable[[SimStack], bool] | None = None) -> _Ref:
        def g() -> SimStack | None:
            return d.get(key)

        def s(v: SimStack | None) -> None:
            d[key] = v

        return _Ref(g, s, role, accepts)

    # -- crafting output ------------------------------------------------------------------------------------------------
    def _result_peek(self) -> SimStack | None:
        r = self.book.match(self.grid, self.grid_width)
        return SimStack(r.result, r.count) if r else None

    def _consume_grid(self) -> None:
        for i, s in enumerate(self.grid):
            if s:
                s.count -= 1
                if s.count <= 0:
                    self.grid[i] = None

    # -- views ------------------------------------------------------------------------------------------------------------
    def slot_ids(self) -> list[int]:
        return sorted(self.refs)

    def peek(self, slot_id: int) -> SimStack | None:
        ref = self.refs.get(slot_id)
        return ref.get() if ref else None

    def section_of(self, slot_id: int) -> str:
        for name, ids in self.sections.items():
            if slot_id in ids:
                return name
        return "output" if self.refs[slot_id].role == "output" else "unknown"

    # -- clicks ---------------------------------------------------------------------------------------------------------
    def click(self, slot_id: int, right: bool, shift: bool) -> list[SimStack]:
        """Apply a click. Returns stacks to drop into the world (cursor dropped at -999)."""
        inv = self.inv
        if slot_id == -999:
            if inv.cursor is None:
                return []
            if right:
                out = inv.cursor.copy(1)
                inv.cursor.count -= 1
                if inv.cursor.count <= 0:
                    inv.cursor = None
                return [out]
            out = inv.cursor
            inv.cursor = None
            return [out]
        ref = self.refs.get(slot_id)
        if ref is None:
            raise KeyError(slot_id)
        if ref.role == "output":
            self._click_output(shift)
            return []
        if shift:
            self._quick_move(slot_id)
            return []
        cur = inv.cursor
        st = ref.get()
        maxs = lambda s: 1 if ref.role == "armor" else self.items.stack_size(s.item)  # noqa: E731
        if ref.role == "furnace_output":
            if st and (cur is None or (cur.stacks_with(st) and cur.count + st.count <= self.items.stack_size(st.item))):
                if cur is None:
                    inv.cursor = st
                else:
                    cur.count += st.count
                ref.set(None)
            return []
        if cur is None:
            if st is None:
                return []
            if right:
                take = (st.count + 1) // 2
                inv.cursor = st.copy(take)
                st.count -= take
                if st.count <= 0:
                    ref.set(None)
            else:
                inv.cursor = st
                ref.set(None)
            return []
        if not ref.accepts(cur):
            return []
        if st is None:
            n = 1 if right else min(cur.count, maxs(cur))
            ref.set(cur.copy(n))
            cur.count -= n
            if cur.count <= 0:
                inv.cursor = None
            return []
        if st.stacks_with(cur):
            room = maxs(st) - st.count
            n = min(room, 1 if right else cur.count)
            st.count += n
            cur.count -= n
            if cur.count <= 0:
                inv.cursor = None
            return []
        if cur.count <= maxs(cur):
            ref.set(cur)
            inv.cursor = st
        return []

    def _click_output(self, shift: bool) -> None:
        inv = self.inv
        if shift:
            for _ in range(64):
                r = self.book.match(self.grid, self.grid_width)
                if r is None:
                    break
                probe = [s.copy() if s else None for s in inv.main]
                left = inv.add(SimStack(r.result, r.count))
                if left:
                    inv.main[:] = probe
                    break
                self._consume_grid()
            return
        r = self.book.match(self.grid, self.grid_width)
        if r is None:
            return
        res = SimStack(r.result, r.count)
        if inv.cursor is None:
            inv.cursor = res
        elif inv.cursor.stacks_with(res) and inv.cursor.count + res.count <= self.items.stack_size(res.item):
            inv.cursor.count += res.count
        else:
            return
        self._consume_grid()

    def _move_into(self, st: SimStack, targets: list[int]) -> SimStack | None:
        maxs = self.items.stack_size(st.item)
        for sid in targets:
            ref = self.refs[sid]
            cur = ref.get()
            if cur and cur.stacks_with(st) and ref.accepts(st):
                n = min(maxs - cur.count, st.count)
                cur.count += n
                st.count -= n
                if st.count <= 0:
                    return None
        for sid in targets:
            ref = self.refs[sid]
            if ref.get() is None and ref.accepts(st):
                lim = 1 if ref.role == "armor" else maxs
                n = min(lim, st.count)
                ref.set(st.copy(n))
                st.count -= n
                if st.count <= 0:
                    return None
        return st

    def _quick_move(self, slot_id: int) -> None:
        ref = self.refs[slot_id]
        st = ref.get()
        if st is None:
            return
        sec = self.section_of(slot_id)
        player = self.sections["hotbar"] + self.sections["main"]
        targets: list[int]
        if self.kind == "inventory":
            if sec in ("hotbar", "main"):
                armor_slot = self.items.get(st.item).armor_slot
                if armor_slot is not None and self.inv.armor[armor_slot] is None:
                    targets = [5 + ARMOR_ORDER.index(armor_slot)]
                else:
                    targets = self.sections["main"] if sec == "hotbar" else self.sections["hotbar"]
            else:
                targets = self.sections["main"] + self.sections["hotbar"]
        elif self.kind == "furnace":
            if sec in ("hotbar", "main"):
                if st.item in self.smelt:
                    targets = [0]
                elif self.fuel(st.item) > 0:
                    targets = [1]
                else:
                    targets = self.sections["main"] if sec == "hotbar" else self.sections["hotbar"]
            else:
                targets = player
        elif self.kind == "chest_small":
            targets = self.sections["container"] if sec in ("hotbar", "main") else list(reversed(self.sections["hotbar"])) + list(reversed(self.sections["main"]))
        else:  # crafting table
            targets = (self.sections["main"] if sec == "hotbar" else self.sections["hotbar"]) if sec in ("hotbar", "main") else player
        ref.set(None)
        rest = self._move_into(st, targets)
        if rest is not None and rest.count > 0:
            ref.set(rest)

    def close(self) -> list[SimStack]:
        """Close the screen; returns the stacks the player throws.

        1.16.1 ``AbstractContainerMenu.removed``: the whole stack on the cursor is DROPPED as
        an item entity (putting it back into the inventory only arrived in 1.17), so closing
        a GUI with pearls on the cursor throws them. Crafting-grid items go back into the
        inventory (``clearContainer``), with any overflow thrown."""
        out: list[SimStack] = []
        if self.inv.cursor:
            out.append(self.inv.cursor.copy(self.inv.cursor.count))
            self.inv.cursor = None
        for i, s in enumerate(self.grid):
            if s:
                left = self.inv.add(s)
                if left:
                    out.append(s.copy(left))
                self.grid[i] = None
        return out


# --- furnace -----------------------------------------------------------------------------------------------------------


def new_furnace_data() -> dict[str, Any]:
    return {"input": None, "fuel": None, "output": None, "burn_left": 0, "burn_total": 0, "cook": 0}


def furnace_tick(data: dict[str, Any], smelt: dict[str, str], fuel_items: Callable[[str], float], smelt_ticks: int, max_stack: Callable[[str], int]) -> bool:
    """Advance one furnace tick. Returns True when an item finished smelting."""
    inp: SimStack | None = data["input"]
    out: SimStack | None = data["output"]
    result = smelt.get(inp.item) if inp else None
    can = result is not None and (out is None or (out.item == result and out.count < max_stack(result)))
    if data["burn_left"] > 0:
        data["burn_left"] -= 1
    if can and data["burn_left"] <= 0:
        fs: SimStack | None = data["fuel"]
        if fs is not None and fuel_items(fs.item) > 0:
            ticks = int(round(fuel_items(fs.item) * smelt_ticks))
            data["burn_left"] = ticks
            data["burn_total"] = ticks
            if fs.item == "minecraft:lava_bucket":
                data["fuel"] = SimStack("minecraft:bucket", 1)
            else:
                fs.count -= 1
                if fs.count <= 0:
                    data["fuel"] = None
    if can and data["burn_left"] > 0:
        data["cook"] += 1
        if data["cook"] >= smelt_ticks:
            data["cook"] = 0
            assert inp is not None and result is not None
            inp.count -= 1
            if inp.count <= 0:
                data["input"] = None
            if out is None:
                data["output"] = SimStack(result, 1)
            else:
                out.count += 1
            return True
    elif data["cook"] > 0:
        data["cook"] = max(0, data["cook"] - 2)
    return False
