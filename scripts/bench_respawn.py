"""Bench helper: if the practice instance sits on the death screen, respawn with the keyboard (Tab, Enter). TRAINING only."""
import asyncio
import sys
from types import SimpleNamespace

from rsg.practice.oracle_cli import make_client


async def main(instance: int) -> None:
    c = make_client(SimpleNamespace(mode="training", port=None, game_dir=None, instance=instance, input=True, op=""), None)
    await c.connect()
    try:
        await c.call("tick.unfreeze")
        st = await c.call("input.status", {})
        if st.get("screen") != "class_418":  # DeathScreen
            return
        lease = (await c.call("input.engage", {}))["lease"]
        await asyncio.sleep(1.2)  # the buttons wake after 20 ticks
        for code in (258, 257):  # Tab to Respawn, Enter
            await c.call("input.events", {"lease": lease, "events": [{"t": "key", "code": code, "action": "down"}, {"t": "key", "code": code, "action": "up"}]})
            await asyncio.sleep(0.5)
        await asyncio.sleep(2.0)
        print("respawned:", (await c.call("input.status", {})).get("screen") is None)
        await c.call("input.release_all", {})
    finally:
        await c.close()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 1))
