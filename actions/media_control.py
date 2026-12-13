"""Media transport control action (play/pause, next, previous, stop, volume).

Uses zero-subprocess ``user32.dll`` virtual media keys on Windows and reports
structured ``core.outcome`` results.
"""
from __future__ import annotations

import ctypes
import platform

from core import outcome

_OS = platform.system()

_VK_MAP = {
    "play_pause": 0xB3,   # VK_MEDIA_PLAY_PAUSE
    "next": 0xB0,         # VK_MEDIA_NEXT_TRACK
    "previous": 0xB1,     # VK_MEDIA_PREV_TRACK
    "stop": 0xB2,         # VK_MEDIA_STOP
    "mute": 0xAD,         # VK_VOLUME_MUTE
    "volume_down": 0xAE,  # VK_VOLUME_DOWN
    "volume_up": 0xAF,    # VK_VOLUME_UP
}
_KEYEVENTF_KEYUP = 0x0002


def _send_vk(vk: int) -> None:
    u32 = ctypes.windll.user32
    u32.keybd_event(vk, 0, 0, 0)
    u32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)


def media_control(parameters: dict | None = None) -> str:
    """Execute a media transport or volume command."""
    params = parameters or {}
    action = str(params.get("action") or "play_pause").strip().lower()
    if action not in _VK_MAP:
        return outcome.failed("media_control", "unsupported_action", requested=action)
    if _OS != "Windows":
        return outcome.unverified("media_control", "unsupported_os", os=_OS, media_action=action)
    try:
        _send_vk(_VK_MAP[action])
        return outcome.done("media_control", media_action=action)
    except Exception as exc:
        return outcome.failed("media_control", str(exc), media_action=action)


TOOL = {
    "name": "media_control",
    "description": (
        "Use when the user asks to pause, play, skip, rewind, stop media, mute, or adjust volume "
        "(play_pause, next, previous, stop, mute, volume_up, volume_down)."
    ),
    "tier": "routine",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "One of: play_pause, next, previous, stop, mute, volume_up, volume_down",
            },
        },
        "required": ["action"],
    },
    "handler": media_control,
}
