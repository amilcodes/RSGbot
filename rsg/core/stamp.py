"""Time stamp carried by every reading, event and piece of evidence."""

from pydantic import BaseModel, ConfigDict, Field


class Stamp(BaseModel):
    """When something was observed or happened.

    tick
        The agent's in-game-time tick estimate (unpaused, non-loading ticks since world
        load; exact for SimBody/StateBody, estimated from wall time for PixelBody), or
        ``None`` when unknown.
    wall
        ``time.monotonic()`` seconds in the producing process.
    frame_id
        Id of the captured frame the value came from, when it came from a frame.
    """

    model_config = ConfigDict(frozen=True)

    tick: int | None = None
    wall: float = Field(default=0.0)
    frame_id: int | None = None
