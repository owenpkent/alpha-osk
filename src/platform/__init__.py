"""
Alpha-OSK Platform Abstraction Layer
=====================================

Provides cross-platform key synthesis and window management for Alpha-OSK.

The platform layer detects the current operating system at import time and
exposes a factory function ``create_key_synthesizer()`` that returns the
correct backend:

- **Linux**: Uses ``xdotool`` (X11) or ``ydotool`` (Wayland) via subprocess.
- **Windows**: Uses the Win32 ``SendInput`` API via ctypes for low-level
  keyboard injection, with optional UIAccess elevation for secure-desktop
  support (requires an EV-signed binary with a UIAccess manifest).
- **macOS**: Uses Quartz Event Services
  (``CGEventCreateKeyboardEvent`` / ``CGEventPost``) via pyobjc.  The
  process must hold the *Accessibility* TCC grant (System Settings →
  Privacy & Security → Accessibility) or posts silently fail — the
  first attempt prompts the user and the synthesizer no-ops until the
  grant arrives.

Usage::

    from src.platform import create_key_synthesizer, get_platform_info

    synth = create_key_synthesizer()
    if synth.is_available():
        synth.send_key("a")
        synth.send_text("hello world")
        synth.send_combination(["ctrl", "c"])

Architecture
------------
::

    src/platform/
    ├── __init__.py          # This file — factory + detection
    ├── base.py              # Abstract base class (KeySynthesizerBase)
    ├── linux.py             # Linux backend (xdotool / ydotool)
    ├── windows.py           # Windows backend (SendInput via ctypes)
    └── macos.py             # macOS backend (Quartz CGEvent via pyobjc)

See also: ``docs/architecture/PLATFORM_ARCHITECTURE.md`` for detailed design rationale.
"""

from __future__ import annotations

import logging
import ntpath
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Mapping, Optional, Sequence

if TYPE_CHECKING:
    from .base import KeySynthesizerBase

_logger = logging.getLogger("Platform")

# Current platform identifier: "windows", "linux", "macos", or "unsupported"
CURRENT_PLATFORM: str

if sys.platform == "win32":
    CURRENT_PLATFORM = "windows"
elif sys.platform.startswith("linux"):
    CURRENT_PLATFORM = "linux"
elif sys.platform == "darwin":
    CURRENT_PLATFORM = "macos"
else:
    CURRENT_PLATFORM = "unsupported"


def create_key_synthesizer() -> "KeySynthesizerBase":
    """
    Factory: create the appropriate key synthesizer for the current OS.

    Returns:
        A concrete ``KeySynthesizerBase`` subclass instance.

    Raises:
        RuntimeError: If the current platform is not supported.

    Examples::

        synth = create_key_synthesizer()
        synth.send_key("Return")
        synth.send_text("Hello!")
    """
    if CURRENT_PLATFORM == "linux":
        from .linux import LinuxKeySynthesizer

        _logger.info("Creating Linux key synthesizer")
        return LinuxKeySynthesizer()
    elif CURRENT_PLATFORM == "windows":
        from .windows import WindowsKeySynthesizer

        _logger.info("Creating Windows key synthesizer")
        return WindowsKeySynthesizer()
    elif CURRENT_PLATFORM == "macos":
        from .macos import MacOSKeySynthesizer

        _logger.info("Creating macOS key synthesizer")
        return MacOSKeySynthesizer()
    else:
        raise RuntimeError(
            f"Unsupported platform: {sys.platform}. Alpha-OSK supports Linux, Windows, and macOS."
        )


def _qt_platform_argument(argv: "Sequence[str]") -> Optional[str]:
    """The platform a Qt command line asks for, or None.

    Qt reads ``-platform <name>`` (one dash or two) from the arguments
    handed to the application and lets it win over ``QT_QPA_PLATFORM``;
    the last one counts (qtbase 6.11.1 ``qguiapplication.cpp``).
    """
    found: Optional[str] = None
    for i, arg in enumerate(argv[:-1]):
        if arg in ("-platform", "--platform"):
            found = argv[i + 1]
    return found


def qt_platform_theme_default(
    environ: "Mapping[str, str]", platform: str, argv: "Sequence[str]" = ()
) -> Optional[str]:
    """The ``QT_QPA_PLATFORMTHEME`` to set before Qt starts, or None to leave it.

    On Ubuntu 26.04 GNOME, Qt's Wayland platform with the default theme
    aborts the process at start (``GLib-GIO-ERROR``: the
    ``org.gnome.settings-daemon.plugins.xsettings`` schema has no
    ``antialiasing`` key any more), before a window exists, so nothing can
    report it (issue #276).  ``generic`` starts cleanly.  Only the Wayland
    platform is affected: ``xcb`` (the app's default) and ``offscreen``
    start with the default theme and keep GTK's native file dialogs.

    A theme the user or their desktop chose (KDE sets ``kde``) is kept.
    Protected whenever Qt may END UP on Wayland: a ``-platform`` argument
    in *argv* wins over ``QT_QPA_PLATFORM``; a ``;`` list counts if
    Wayland is anywhere in it, because Qt falls through to the next entry
    when one cannot start (``xcb;wayland`` with no XWayland); and with no
    platform named, Qt prefers Wayland when ``WAYLAND_DISPLAY`` is set or
    ``XDG_SESSION_TYPE`` is ``wayland`` (libwayland then tries the default
    ``wayland-0`` socket).  Pure, so it can be tested on any OS.
    """
    if platform != "linux" or environ.get("QT_QPA_PLATFORMTHEME", "").strip():
        return None
    requested = _qt_platform_argument(argv)
    if requested is None:
        requested = environ.get("QT_QPA_PLATFORM", "")
    names = [n.strip().lower() for n in requested.split(";") if n.strip()]
    if names:
        wayland = any(n.startswith("wayland") for n in names)
    else:
        session = environ.get("XDG_SESSION_TYPE", "").strip().lower()
        wayland = bool(environ.get("WAYLAND_DISPLAY")) or session == "wayland"
    return "generic" if wayland else None


def get_platform_info() -> dict:
    """
    Return a dictionary of platform diagnostic information.

    Useful for logging, debugging, and the settings panel.

    Returns:
        Dict with keys: ``platform``, ``python``, ``synthesizer``,
        ``display_server`` (Linux only), ``ui_access`` (Windows only).
    """
    info: dict = {
        "platform": CURRENT_PLATFORM,
        "python": sys.version,
        "sys_platform": sys.platform,
    }

    if CURRENT_PLATFORM == "linux":
        import os

        info["display_server"] = "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11"
        import shutil

        info["xdotool"] = shutil.which("xdotool") is not None
        info["ydotool"] = shutil.which("ydotool") is not None
    elif CURRENT_PLATFORM == "windows":
        info["ui_access"] = _check_ui_access()
        info["windows_version"] = sys.getwindowsversion().major  # type: ignore[attr-defined]
    elif CURRENT_PLATFORM == "macos":
        info["accessibility_trusted"] = _check_macos_accessibility()
        info["display_server"] = "quartz"

    return info


def get_config_dir() -> Path:
    """
    Return the platform-appropriate configuration directory for Alpha-OSK.

    - **Windows**: ``%APPDATA%/alpha-osk``
    - **Linux**:   ``~/.config/alpha-osk``
    - **macOS**:   ``~/Library/Application Support/alpha-osk``

    The directory is created if it does not exist.

    Returns:
        pathlib.Path to the config directory.
    """
    from pathlib import Path

    if CURRENT_PLATFORM == "windows":
        import os

        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        config_dir = base / "alpha-osk"
    elif CURRENT_PLATFORM == "macos":
        config_dir = Path.home() / "Library" / "Application Support" / "alpha-osk"
    else:
        config_dir = Path.home() / ".config" / "alpha-osk"

    config_dir.mkdir(parents=True, exist_ok=True)
    # Restrict permissions on POSIX (model files contain typed word history).
    # Windows uses ACLs on the user profile already; macOS Application Support
    # is per-user but tightening to 0700 is still defence in depth.
    if CURRENT_PLATFORM != "windows":
        config_dir.chmod(0o700)
    return config_dir


def get_model_dir() -> Path:
    """
    Return the platform-appropriate model storage directory.

    - **Windows**: ``%APPDATA%/alpha-osk/models``
    - **Linux**:   ``~/.config/alpha-osk/models``
    - **macOS**:   ``~/Library/Application Support/alpha-osk/models``

    Returns:
        pathlib.Path to the models directory (created if needed).
    """
    model_dir = get_config_dir() / "models"
    model_dir.mkdir(parents=True, exist_ok=True)
    if CURRENT_PLATFORM != "windows":
        model_dir.chmod(0o700)
    return model_dir


#: Filename of the diagnostic log inside the config dir.  Shared rather
#: than spelled out at each site: the handler that writes it, the
#: one-time pre-fix purge that globs for it, and the Settings panel that
#: tells the user where it is all have to name the same file, and a
#: panel pointing at a path nothing writes is worse than no panel.
LOG_FILENAME = "alpha-osk.log"


def get_log_path() -> Path:
    """
    Return the path of the diagnostic log.

    - **Windows**: ``%APPDATA%/alpha-osk/alpha-osk.log``
    - **Linux**:   ``~/.config/alpha-osk/alpha-osk.log``
    - **macOS**:   ``~/Library/Application Support/alpha-osk/alpha-osk.log``

    The file itself may not exist yet (the handler creates it on the
    first record); the directory always does.

    Returns:
        pathlib.Path to ``alpha-osk.log``.
    """
    return get_config_dir() / LOG_FILENAME


def powershell_path() -> str:
    """Return an absolute path to Windows PowerShell.

    Never invoke ``powershell`` by bare name.  ``CreateProcess`` with no
    explicit application name searches the launching process's own
    directory and then **the current working directory** before it
    reaches System32, so a ``powershell.exe`` dropped into whichever
    folder we happen to be running from wins over the real one.  That
    matters most on the auto-update path, where the PowerShell call is
    the whole Authenticode trust gate: a planted binary that prints a
    convincing ``Valid|<thumbprint>|<CN>|<version>`` line defeats
    signature verification outright.

    ``shutil.which`` is deliberately not used as a fallback -- on Windows
    it prepends the current directory to the search path, which is the
    exact hole this closes.  If the resolved path does not exist the
    caller's ``subprocess`` raises ``FileNotFoundError`` and every caller
    here already treats that as failure, so the trust gate fails closed
    rather than falling back to a name lookup.
    """
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    # ``ntpath``, not ``os.path``: this builds a Windows path whatever the
    # host is, so the result is well formed (and recognisably absolute)
    # when the tests exercise it on Linux.  On Windows the two are the
    # same module.
    return ntpath.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def powershell_env() -> dict[str, str]:
    """The environment to start Windows PowerShell with: ours, minus ``PSModulePath``.

    PowerShell 7 puts its own module folders in ``PSModulePath`` and every
    process started under it inherits them.  Windows PowerShell handed
    that value finds PowerShell 7's ``Microsoft.PowerShell.Security``
    first and cannot load it, so ``Get-AuthenticodeSignature`` fails with
    ``CouldNotAutoloadMatchingModule``: a keyboard started from a
    PowerShell 7 window refused every update, and so did the test that
    runs the real check on the Windows CI runner.  With the variable
    absent Windows PowerShell builds its own default.
    """
    return {name: value for name, value in os.environ.items() if name.upper() != "PSMODULEPATH"}


def _check_ui_access() -> bool:
    """
    Check whether the current process has UIAccess privileges on Windows.

    UIAccess allows an on-screen keyboard to send input to elevated windows
    and appear above the secure desktop (UAC prompts, lock screen). This
    requires the binary to be EV code-signed and have a UIAccess manifest.

    Returns:
        True if running with UIAccess privileges.
    """
    if CURRENT_PLATFORM != "windows":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        TOKEN_QUERY = 0x0008
        TokenUIAccess = 26  # TOKEN_INFORMATION_CLASS value

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)
        ):
            return False

        ui_access = wintypes.DWORD(0)
        ret_len = wintypes.DWORD(0)
        result = advapi32.GetTokenInformation(
            token,
            TokenUIAccess,
            ctypes.byref(ui_access),
            ctypes.sizeof(ui_access),
            ctypes.byref(ret_len),
        )
        kernel32.CloseHandle(token)
        return bool(result and ui_access.value)
    except Exception:
        return False


def _check_macos_accessibility() -> bool:
    """Return True if this process is trusted for Accessibility on macOS.

    Posting synthetic keyboard events (``CGEventPost``) silently fails
    unless the process holds the Accessibility TCC grant in System
    Settings → Privacy & Security → Accessibility.  This helper does a
    *non-prompting* check using ``AXIsProcessTrusted`` — useful for
    surfacing the state in logs / the platform-info dialog without
    triggering the prompt repeatedly at import time.

    The synthesizer itself triggers the prompt the first time it tries
    to post an event; surfacing it here is purely informational.

    Returns False on any error (no pyobjc, framework call raised, etc.).
    """
    if CURRENT_PLATFORM != "macos":
        return False
    try:
        from ApplicationServices import AXIsProcessTrusted  # type: ignore[import-not-found]
    except ImportError:
        # pyobjc not installed — the synthesizer will warn at first use.
        return False
    try:
        return bool(AXIsProcessTrusted())
    except Exception:
        return False


__all__ = [
    "CURRENT_PLATFORM",
    "LOG_FILENAME",
    "create_key_synthesizer",
    "get_platform_info",
    "get_config_dir",
    "get_log_path",
    "powershell_path",
    "get_model_dir",
]
