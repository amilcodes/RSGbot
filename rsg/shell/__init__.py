"""rsg.shell: layer 0, the client shell around the real 1.16.1 game window (M07 body_pixel).

    window      exactly one game window (pyobjc Quartz), content geometry, Retina scale
    capture     mss region grab -> BGR Frames with ids and timing (Layer.SHELL_CAPTURE)
    keys        physical keys, logical bindings from ClientSettingsProfile, chord plans, denylist
    input       Quartz CGEvent / pynput backends and the InputController safety layer
                (focus check per batch, max key hold, release on any exception, kill)
    killswitch  operator hotkey -> OperatorKill + OPERATOR lease + release everything
    pause       Esc / F3+Esc pause keys and the frozen-frame confirmer
    audio       optional AUDIO source (placeholder until audio.enabled + audio.device)
    macos       lazy framework access and permission probes
    fakes       test doubles (no OS access)

Factories other modules load by name:

    rsg.shell.capture:frame_source_from_settings(settings) -> FrameSource
    rsg.shell.audio:audio_source_from_settings(settings) -> ObservationSource

Nothing here imports a platform framework at module load; everything that needs macOS, the
Screen Recording or the Accessibility permission is marked ``@untested`` and fails closed
with ``NotConfigured`` elsewhere.
"""

from .errors import AmbiguousWindow, FocusLost, GeometryChanged, InputKilled, WindowNotFound, WindowRefused

__all__ = ["AmbiguousWindow", "FocusLost", "GeometryChanged", "InputKilled", "WindowNotFound", "WindowRefused"]
