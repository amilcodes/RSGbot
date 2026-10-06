"""What a hostile mob sounds like, and what perception shows of it (subtitles and detections).

Every key below is a 1.16.1 language key, checked against the user's jar
(``assets/minecraft/lang/en_us.json``) by ``tests/skills_survival/test_hearing.py`` when
``RSG__PATHS__CLIENT_JAR_PATH`` is set. Keys are written as stems (``entity.zombie.ambient``):
the alarm table uses the ``subtitles.`` prefix, pixel perception emits the stem (or the sound
event, or ``None`` when the rendered text or stem is shared), the simulator emits the prefixed
key. :func:`normalise_key` folds all of them, and :func:`heard` falls back to the rendered text
(the client's language table in ``SkillContext.extras["lang"]``) for a ``None`` key.

Sound classes:

* ``presence``: ambient lines and footsteps (the mob is near; it may be behind a wall);
* ``attack``: the mob acts on the player (shoots, throws, growls angrily, attacks);
* ``hurt`` / ``death``: hit and kill evidence for the fight skills (never alarms).

``detections`` lists the detection classes that show the mob (a cave spider is a spider for
the threat response: the subtitle cannot tell them apart; a stray shoots with the skeleton's
"shoots" line).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from rsg.core.observation import Detection, Subtitle

SUBTITLE_PREFIX = "subtitles."
DISPLAY_S_FACT = "subtitles.display_s"


def normalise_key(key: str | None) -> str | None:
    """``subtitles.entity.zombie.ambient`` / ``entity.zombie.ambient`` -> ``entity.zombie.ambient``."""
    if key is None:
        return None
    return key[len(SUBTITLE_PREFIX) :] if key.startswith(SUBTITLE_PREFIX) else key


@dataclass(frozen=True)
class MobSounds:
    """One mob class: its detection classes and its subtitle stems by kind."""

    mob_class: str
    detections: tuple[str, ...]
    presence: tuple[str, ...] = ()
    attack: tuple[str, ...] = ()
    hurt: tuple[str, ...] = ()
    death: tuple[str, ...] = ()
    events: tuple[str, ...] = ()  # sound events (other than the stems) that show these subtitles

    def keys(self, *kinds: str) -> tuple[str, ...]:
        out: list[str] = []
        for k in kinds or ("presence", "attack"):
            out.extend(getattr(self, k))
        return tuple(out)


def _m(cls: str, det: Iterable[str], presence: Iterable[str] = (), attack: Iterable[str] = (), *, hurt: bool = True, death: bool = True, events: Iterable[str] = ()) -> MobSounds:
    return MobSounds(
        mob_class=cls,
        detections=tuple(f"entity.minecraft.{d}" for d in det),
        presence=tuple(presence),
        attack=tuple(attack),
        hurt=(f"entity.{cls}.hurt",) if hurt else (),
        death=(f"entity.{cls}.death",) if death else (),
        events=tuple(events),
    )


MOB_SOUNDS: Mapping[str, MobSounds] = {
    m.mob_class: m
    for m in (
        _m("zombie", ("zombie",), ("entity.zombie.ambient",)),
        _m("husk", ("husk",), ("entity.husk.ambient",)),
        _m("zombie_villager", ("zombie_villager",), ("entity.zombie_villager.ambient",)),
        _m("drowned", ("drowned",), ("entity.drowned.step",), ("entity.drowned.shoot",)),
        _m("skeleton", ("skeleton",), ("entity.skeleton.ambient",), ("entity.skeleton.shoot",)),
        _m("stray", ("stray",), ("entity.stray.ambient",), ("entity.skeleton.shoot",)),
        _m("spider", ("spider", "cave_spider"), ("entity.spider.ambient",)),
        _m("witch", ("witch",), ("entity.witch.ambient",), ("entity.witch.throw",)),
        _m("wither_skeleton", ("wither_skeleton",), ("entity.wither_skeleton.ambient",)),
        _m("magma_cube", ("magma_cube",), ("entity.magma_cube.squish",), events=("entity.magma_cube.jump", "entity.magma_cube.squish_small")),
        _m("slime", ("slime",), ("entity.slime.squish",), ("entity.slime.attack",), events=("entity.slime.jump", "entity.slime.jump_small", "entity.slime.squish_small")),
        _m("silverfish", ("silverfish",), ("entity.silverfish.ambient",)),
        _m("hoglin", ("hoglin",), ("entity.hoglin.ambient", "entity.hoglin.step"), ("entity.hoglin.angry", "entity.hoglin.attack")),
        _m("zoglin", ("zoglin",), ("entity.zoglin.ambient", "entity.zoglin.step"), ("entity.zoglin.angry", "entity.zoglin.attack")),
        _m("piglin", ("piglin",), (), ("entity.piglin.angry",)),
        _m("zombified_piglin", ("zombified_piglin",), (), ("entity.zombified_piglin.angry",)),
        _m("creeper", ("creeper",), (), ("entity.creeper.primed",)),
        _m("enderman", ("enderman",), (), ("entity.enderman.stare",)),
        _m("blaze", ("blaze",), ("entity.blaze.ambient",), ("entity.blaze.shoot",)),
        _m("ghast", ("ghast",), ("entity.ghast.ambient",), ("entity.ghast.shoot",), events=("entity.ghast.warn",)),
    )
}
"""Mob class -> its sounds (stems verified against the 1.16.1 jar) and detection classes."""

EXPLOSION = "entity.generic.explode"
SHIELD_BLOCK = "item.shield.block"  # "Shield blocks": the raised shield took a blow

NEUTRAL_UNLESS_ANGRY: frozenset[str] = frozenset({"piglin", "zombified_piglin", "enderman"})
"""Classes the player must never hit unprovoked (``gate.piglin.never_hit``, group anger, stares)."""


def sounds_for(mob_class: str | None) -> MobSounds | None:
    return None if mob_class is None else MOB_SOUNDS.get(mob_class)


def class_of_detection(cls: str) -> str | None:
    """``entity.minecraft.cave_spider`` -> ``spider`` (the mob class whose detections include it)."""
    best: tuple[int, str] | None = None
    for m in MOB_SOUNDS.values():
        for d in m.detections:
            if cls == d or cls.startswith(d + "."):
                if best is None or len(d) > best[0]:
                    best = (len(d), m.mob_class)
    return None if best is None else best[1]


def is_class(d: Detection, mob_class: str) -> bool:
    m = MOB_SOUNDS.get(mob_class)
    if m is None:
        return False
    return class_of_detection(d.cls) == mob_class


def detections_of(dets: Iterable[Detection] | None, classes: Iterable[str]) -> list[Detection]:
    """Detections of any of ``classes`` (exact mob classes: a zombified piglin is not a zombie)."""
    want = set(classes)
    return [d for d in dets or () if class_of_detection(d.cls) in want]


def class_of_key(key: str | None) -> tuple[str, str] | None:
    """(mob class, kind) of a subtitle key or sound event, or None."""
    k = normalise_key(key)
    if k is None:
        return None
    for m in MOB_SOUNDS.values():
        for kind in ("attack", "presence", "hurt", "death"):
            if k in getattr(m, kind):
                return m.mob_class, kind
        if k in m.events:
            return m.mob_class, "presence"
    return None


def _text_index(lang: Mapping[str, str] | None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k, v in (lang or {}).items():
        if k.startswith(SUBTITLE_PREFIX):
            out.setdefault(v, []).append(normalise_key(k) or k)
    return out


def subtitle_stems(sub: Subtitle, lang: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The stems a subtitle line may stand for: its own key, or (key ``None``) every subtitle key
    whose rendered text in the client's language table equals the line's text."""
    k = normalise_key(sub.key)
    if k is not None:
        return (k,)
    return tuple(_text_index(lang).get(sub.text, ()))


def heard(
    subs: Iterable[Subtitle] | None,
    mob_class: str,
    *,
    kinds: tuple[str, ...] = ("presence", "attack"),
    max_age_s: float | None = None,
    lang: Mapping[str, str] | None = None,
) -> list[Subtitle]:
    """The subtitle lines of ``mob_class`` (of the given kinds), freshest first."""
    m = MOB_SOUNDS.get(mob_class)
    if m is None or subs is None:
        return []
    want = set(m.keys(*kinds))
    if "presence" in kinds or "attack" in kinds:
        want |= set(m.events)
    out = []
    for s in subs:
        if max_age_s is not None and s.age_s is not None and s.age_s > max_age_s:
            continue
        if want & set(subtitle_stems(s, lang)):
            out.append(s)
    out.sort(key=lambda s: s.age_s if s.age_s is not None else 0.0)
    return out


def blocked_line(subs: Iterable[Subtitle] | None, lang: Mapping[str, str] | None = None) -> Subtitle | None:
    """The "Shield blocks" line (a blow the raised shield took), freshest; None when not shown."""
    best: Subtitle | None = None
    for s in subs or ():
        if SHIELD_BLOCK in subtitle_stems(s, lang) and (best is None or (s.age_s or 0.0) < (best.age_s or 0.0)):
            best = s
    return best


def heard_any(subs: Iterable[Subtitle] | None, classes: Iterable[str], **kw: object) -> list[Subtitle]:
    out: list[Subtitle] = []
    for c in classes:
        out.extend(heard(subs, c, **kw))  # type: ignore[arg-type]
    out.sort(key=lambda s: s.age_s if s.age_s is not None else 0.0)
    return out


def jar_keys() -> set[str]:
    """Every ``subtitles.*`` key this module names (the jar test checks each one)."""
    out: set[str] = {SUBTITLE_PREFIX + EXPLOSION, SUBTITLE_PREFIX + SHIELD_BLOCK}
    for m in MOB_SOUNDS.values():
        for k in (*m.presence, *m.attack, *m.hurt, *m.death):
            out.add(SUBTITLE_PREFIX + k)
    return out


__all__ = [
    "EXPLOSION",
    "SHIELD_BLOCK",
    "blocked_line",
    "MOB_SOUNDS",
    "MobSounds",
    "NEUTRAL_UNLESS_ANGRY",
    "class_of_detection",
    "class_of_key",
    "detections_of",
    "heard",
    "heard_any",
    "is_class",
    "jar_keys",
    "normalise_key",
    "sounds_for",
    "subtitle_stems",
]
