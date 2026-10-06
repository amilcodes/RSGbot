"""``rsg selftest``: the PixelBody self-test against the running client.

It builds the PixelBody exactly as a pause-tier ruleset run would (same settings, same input
policy, same window rules) but installs no process guards and plays nothing: it runs
``PixelSelfTest`` (window, font atlas, settings through the options screens on the title
screen, or the in-world checks: pause, capture rate, input latency, aim) and prints the
summary. ``--calibrate-aim`` measures the aim gain and stores it per machine. Without the
client, the jar or the OS permissions the body cannot be built and the command reports
NOT_CONFIGURED with what to set.
"""

from __future__ import annotations

from typing import Any

from rsg.core.availability import untested
from rsg.core.clock import GameClock, PauseController
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.events import EventBus
from rsg.core.ruleset import Ruleset, TimingTier

__all__ = ["run_selftest"]

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_NOT_CONFIGURED = 4


@untested("needs a running 1.16.1 client, the client jar and the macOS Screen Recording / Accessibility permissions")
async def run_selftest(settings: Settings, *, calibrate_aim: bool = False, phase: str = "auto", machine_id: str | None = None) -> tuple[int, str]:
    """Return (exit code, summary text).

    The exit code uses the same gate a ruleset start uses (``selftest_problems`` through the
    ruleset and the FactBase), so "pass" here means a run would start. The body is always
    stopped (keys released, kill-switch listener removed) once it was built.
    """
    from .wiring import _v20_validated

    ruleset = Ruleset.ruleset_run(TimingTier.PAUSE, run_id="selftest")
    bus = EventBus(run_id="selftest")
    clock = GameClock()
    body: Any = None
    try:
        from rsg.bodies.pixel import build_pixel_body
        from rsg.bodies.pixel.aim import AimGainStore
        from rsg.bodies.pixel.selftest import PixelSelfTest, selftest_problems, summarise
        from rsg.knowledge import load_fact_base

        facts = load_fact_base(settings)
        if machine_id is None:
            from rsg.perception.calibration.store import default_machine_id

            machine_id = default_machine_id()
        body = build_pixel_body(settings, ruleset, clock, bus, facts=facts, machine_id=machine_id)
        await body.start()
        clock.start()
        pause = PauseController(
            ruleset,
            clock,
            body,
            preferred_variant=settings.run.preferred_pause_variant,
            pause_frame_validated=_v20_validated(facts),
            publish=bus.publish,
        )
        kw: dict[str, Any] = {"pause": pause, "publish": bus.publish}
        if calibrate_aim:
            kw.update(calibrate_aim=True, aim_store=AimGainStore.from_settings(settings, machine_id))
        report = await PixelSelfTest(body, settings, ruleset, **kw).run(phase)  # type: ignore[arg-type]
        text = summarise([report], ruleset, facts)
        problems = selftest_problems([report], ruleset, facts)
        return (EXIT_PASS if not problems else EXIT_FAIL), text
    except NotConfigured as exc:
        return EXIT_NOT_CONFIGURED, f"NOT_CONFIGURED: {exc}"
    except RulesetViolation as exc:
        return EXIT_FAIL, f"refused: {exc}"
    except Exception as exc:  # noqa: BLE001 - a broken self-test is a failure, reported
        return EXIT_FAIL, f"self-test failed: {type(exc).__name__}: {exc}"
    finally:
        if body is not None:
            try:
                await body.stop()
            except Exception:  # noqa: BLE001 - stopping must not mask the verdict
                pass
