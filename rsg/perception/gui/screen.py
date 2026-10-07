"""Frame -> :class:`ScreenParse` (classification, slots, recipe book, widgets) -> :class:`~rsg.core.observation.ScreenState`.

``ScreenState`` conventions (consumers: the world model, the pixel body, skills):

* ``slots``: 1.16.1 menu slot ids -> :class:`~rsg.core.items.SlotReading` for container
  screens; UNKNOWN for occluded or unreadable slots (never empty by default).
* ``cursor``: the stack on the mouse cursor, or None when it was not read (the body did
  not report the mouse position in ``Frame.meta["cursor_px"]``).
* ``recipe_book_open``: True / False on screens with a recipe book, None elsewhere or
  when undecidable.
* ``widgets``: namespaced id -> rectangle in *frame pixels* for every clickable element
  identified: active menu buttons, ``inventory.recipe_book_toggle``,
  ``recipe_book.recipe.<item>`` and the other recipe-book controls, ``slot.<id>`` for
  every container slot and ``screen.neutral`` (a blank panel spot to park the cursor
  before a clean read). Inactive buttons are not published.
* ``title``: the screen title as :class:`~rsg.core.observation.GameText` (data, never
  instructions); ``source`` is ``"lang:<key>"`` when recognised by language key.
* ``values``: option widget id -> the value part of its "Name: value" label as displayed
  (``options.fov`` -> ``"110"`` or the max / min label text): what a slider click is verified
  against (:mod:`rsg.motor.fov`).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from rsg.core.items import SlotReading
from rsg.core.observation import Frame, GameText, ScreenRect, ScreenState, ScreenType

from ..hud.context import FrameGeometry, HudGuiContext
from .classifier import Classification, FrameButton, ScreenClassifier
from .containers import ContainerRead, recipe_toggle_rect, slot_rects
from .recipe_book import RecipeBookRead, RecipeBookReader
from .widgets import IdentifiedButton

CURSOR_META_KEY = "cursor_px"
"""``Frame.meta`` key with the mouse position (x, y) in frame pixels, recorded by the pixel body."""

CONTAINER_SCREENS = frozenset({ScreenType.INVENTORY, ScreenType.CRAFTING_TABLE, ScreenType.FURNACE, ScreenType.CHEST_SMALL, ScreenType.CHEST_LARGE})
RECIPE_BOOK_SCREENS = frozenset({ScreenType.INVENTORY, ScreenType.CRAFTING_TABLE, ScreenType.FURNACE})


@dataclass(frozen=True)
class ScreenParse:
    geometry: FrameGeometry
    classification: Classification
    container: ContainerRead | None = None
    recipe_book: RecipeBookRead | None = None
    widgets: dict[str, ScreenRect] = field(default_factory=dict)
    identified: tuple[IdentifiedButton, ...] = ()

    @property
    def screen(self) -> ScreenType:
        return self.classification.screen

    @property
    def menu(self) -> str | None:
        return self.classification.menu

    @property
    def buttons(self) -> tuple[FrameButton, ...]:
        """Every button found (label, active / hovered, widget id when identified, rectangle in
        frame pixels), including inactive and unidentified ones that ``widgets`` leaves out."""
        return self.classification.frame_buttons

    def to_state(self) -> ScreenState:
        c = self.classification
        slots: dict[int, SlotReading] = {}
        cursor = None
        if self.container is not None:
            slots = {k: a.reading for k, a in self.container.slots.items()}
            cursor = self.container.cursor.reading if self.container.cursor is not None else None
        rb_open: bool | None = None
        if c.screen in RECIPE_BOOK_SCREENS and self.container is not None:
            if self.container.fit.origin_kind == "recipe_book":
                # the shifted panel says "open"; the book itself must confirm it
                rb_open = True if (self.recipe_book is not None and self.recipe_book.open) else None
            else:
                rb_open = False
        title = None
        text = c.title or (self.container.title if self.container is not None else None)
        key = c.title_key or (self.container.title_key if self.container is not None else None)
        if text:
            title = GameText(text=text, source=f"lang:{key}" if key else "screen_title")
        values = {b.widget: b.value for b in self.identified if b.value is not None}
        return ScreenState(screen=c.screen, slots=slots, cursor=cursor, recipe_book_open=rb_open, widgets=dict(self.widgets), title=title, values=values)

    def confidence(self) -> float:
        conf = self.classification.confidence
        if self.container is not None:
            known = [a.reading.confidence for a in self.container.slots.values() if a.reading.state.value != "unknown"]
            if known:
                conf = min(conf, float(np.median(known)))
        return float(max(0.0, min(1.0, conf)))


class ScreenReader:
    def __init__(self, ctx: HudGuiContext) -> None:
        self.ctx = ctx
        self.classifier = ScreenClassifier(ctx)
        self.recipe_book = RecipeBookReader(ctx)

    def read(self, frame: Frame | np.ndarray) -> ScreenParse:
        # the same entry point the live tools use: shared geometry decision, then a throttled probe
        # of the other GUI scales when nothing is recognised (ScreenClassifier.classify_frame)
        c, g = self.classifier.classify_frame(frame)
        widgets: dict[str, ScreenRect] = {}
        for b in c.identified:
            if b.button.active:
                widgets[b.widget] = g.rect(b.button.x, b.button.y, b.button.w, b.button.h)
        container = None
        book = None
        if c.screen in CONTAINER_SCREENS and c.fit is not None:
            cursor = frame.meta.get(CURSOR_META_KEY) if isinstance(frame, Frame) else None
            cursor_px = (float(cursor[0]), float(cursor[1])) if cursor is not None else None
            container = self.classifier.containers.read(g, c.fit, cursor_px)
            widgets.update(slot_rects(g, c.fit))
            toggle = recipe_toggle_rect(g, c.fit)
            if toggle is not None:
                widgets["inventory.recipe_book_toggle"] = toggle
            if c.screen in RECIPE_BOOK_SCREENS and c.fit.origin_kind == "recipe_book":
                book = self.recipe_book.read(g, c.screen)
                if book.widgets:
                    widgets.update(book.widgets)
        return ScreenParse(g, c, container, book, widgets, c.identified)
