"""Which program owns a window, by exe basename. Qt-free, importable everywhere."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Iterable, Optional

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


# JUCE names every window class it registers "JUCE_" plus hex digits (6.1 to 9.0 checked): the
# component windows and the hidden top-level message window each JUCE module instance creates.
# A plugin editor embedded in a host is a child window of the host's window with such a class.
JUCE_WINDOW_CLASS_PREFIX = "JUCE_"


def is_juce_class(class_name: str) -> bool:
    return class_name.startswith(JUCE_WINDOW_CLASS_PREFIX)


def owns_juce_window(windows: Iterable[tuple[int, str]], pid: int) -> bool:
    """True when any ``(owner pid, class name)`` pair is a JUCE window of ``pid``."""
    if not pid:
        return False
    return any(owner == pid and is_juce_class(name) for owner, name in windows)


def _is_windows() -> bool:
    return sys.platform == "win32"


class _JuceScanner:
    """Walks top-level windows, then the children of ``pid``'s, for a JUCE class.

    Pure user32: no handle to the target process is opened (anti-cheat software objects to
    that). The private ``WinDLL``, the callback type and both thunks are built once and kept
    (ctypes never frees them, and this runs on a polled path). One scan at a time: it is only
    called from the focus probe thread, and the scan state lives on the instance.

    A child counts only when it is owned by the target too: a host can embed a bridged
    plugin's window that belongs to another process, and JUCE is then loaded there, not here.
    Every window, top-level or child, goes through ``owns_juce_window``, the same predicate the
    tests use. ``user32`` is injectable so tests can drive the callbacks over a fake tree.
    """

    def __init__(self, user32: Any = None) -> None:
        import ctypes
        from ctypes import wintypes

        self._pid_out = wintypes.DWORD(0)
        self._pid_ref = ctypes.byref(self._pid_out)
        self._buf = ctypes.create_unicode_buffer(256)
        self._target = 0
        self._found = False
        if user32 is not None:
            self._user32 = user32
            self._top: Any = self._on_top
            self._child: Any = self._on_child
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined,unused-ignore]
        user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.EnumChildWindows.argtypes = [wintypes.HWND, enum_proc, wintypes.LPARAM]
        user32.EnumChildWindows.restype = wintypes.BOOL
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        self._user32 = user32
        self._top = enum_proc(self._on_top)
        self._child = enum_proc(self._on_child)

    def _owner(self, hwnd: int) -> int:
        self._user32.GetWindowThreadProcessId(hwnd, self._pid_ref)
        return int(self._pid_out.value)

    def _class_name(self, hwnd: int) -> str:
        if self._user32.GetClassNameW(hwnd, self._buf, 256) > 0:
            return str(self._buf.value)
        return ""

    def _on_child(self, hwnd: int, _lparam: int) -> bool:
        owner = self._owner(hwnd)
        if owner == self._target and owns_juce_window(
            [(owner, self._class_name(hwnd))], self._target
        ):
            self._found = True
            return False
        return True

    def _on_top(self, hwnd: int, _lparam: int) -> bool:
        owner = self._owner(hwnd)
        if owner != self._target:
            return True
        if owns_juce_window([(owner, self._class_name(hwnd))], self._target):
            self._found = True
        else:
            self._user32.EnumChildWindows(hwnd, self._child, 0)
        return not self._found

    def scan(self, pid: int) -> bool:
        self._target = pid
        self._found = False
        self._user32.EnumWindows(self._top, 0)
        return self._found


_scanner: Optional[_JuceScanner] = None


def process_owns_juce_window(pid: int) -> bool:
    """True when ``pid`` owns a JUCE window, top-level or a child of one of its own.

    False off Windows, for pid 0 and on any failure (fail towards today's behaviour).
    """
    global _scanner
    if not pid or not _is_windows():
        return False
    try:
        if _scanner is None:
            _scanner = _JuceScanner()
        return _scanner.scan(pid)
    except Exception:
        return False
