"""Which program owns a window, by exe basename. Qt-free, importable everywhere."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

# Audio plugin hosts. Matched by exe basename like ``_COMPAT_PROCESS_NAMES`` and
# ``_GAME_PROCESS_NAMES`` in ``keyboard_bridge``, never by window class or title.
# They are listed because they load JUCE plugins, and JUCE before 9.0.1 can call
# ``UiaDisconnectAllProviders`` from a plugin, which deadlocks the host if a UI
# Automation client reconnects at that moment (docs/research/UIA_DISCONNECT_DEADLOCK.md).
# A best-effort list, extended as reports come in.
AUDIO_HOST_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "reaper.exe",
        "fl.exe",
        # The 32-bit DPI-scaled launcher; "fl64" below covers its 64-bit twin.
        "fl (scaled).exe",
        # FL Studio's bridge: one process per bridged plugin, and a bridged
        # plugin can open in a window of its own that this process owns.
        "ilbridge.exe",
        "studio one.exe",
        "protools.exe",
        "reason.exe",
        "cakewalk.exe",
        "renoise.exe",
        "audacity.exe",
    }
)

# Hosts whose exe name carries an edition or version ("Ableton Live 12 Suite.exe",
# "FL64 (scaled).exe", Bitwig's separate plugin-host processes).
AUDIO_HOST_PROCESS_PREFIXES: tuple[str, ...] = (
    "ableton live",
    "bitwig",
    "cubase",
    "nuendo",
    "fl64",
)


def is_audio_host_exe(name: Optional[str]) -> bool:
    """True when ``name`` (an exe basename, any case) is a known audio plugin host."""
    if not name:
        return False
    lowered = name.lower()
    return lowered in AUDIO_HOST_PROCESS_NAMES or lowered.startswith(AUDIO_HOST_PROCESS_PREFIXES)


def owning_exe_name(hwnd: int) -> Optional[str]:
    """Lowercased basename of ``hwnd``'s owning-process exe, or None.

    None on non-Windows or any failure (fail-safe). Same Win32 path
    ``_window_needs_compat_mode`` uses for its exe lookup.
    """
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION,
            False,
            pid.value,
        )
        if not handle:
            return None
        try:
            exe_buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)
            if kernel32.QueryFullProcessImageNameW(
                handle,
                0,
                exe_buf,
                ctypes.byref(size),
            ):
                return Path(exe_buf.value).name.lower()
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, AttributeError):
        pass
    return None
