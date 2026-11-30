"""
Password Field Detection
=========================

Detects whether the currently focused UI element is a password field,
so the on-screen keyboard can suppress prediction and learning to
protect sensitive input.

Windows
-------
Uses the UI Automation COM interface (``IUIAutomation``) via ctypes to
query ``UIA_IsPasswordPropertyId`` on the focused element.  This works
for native Win32 controls **and** web browsers (Chrome, Edge, Firefox
all expose password state through UIA).  Falls back to the Win32
``EM_GETPASSWORDCHAR`` message if UIA fails to initialise.

Linux
-----
Uses AT-SPI 2 via PyGObject (``gi.repository.Atspi``).  An event
listener running on a dedicated GLib thread fires whenever focus
moves; we read each focused accessible's state set and cache whether
``STATE_PASSWORD_TEXT`` is set.  Works for GTK (GtkEntry with
``visibility=false``), Qt (QLineEdit in Password echo mode), and
browsers that expose accessibility metadata (Firefox, Chromium).

Requires ``gir1.2-atspi-2.0`` + ``python3-gi`` on the host *and* the
at-spi-2 bus running (both are default on Ubuntu GNOME).  If
PyGObject or the bus is absent, falls back silently to the null
detector and users can still toggle privacy mode manually.

macOS
-----
Uses AXUIElement via pyobjc's ``ApplicationServices`` bindings.  The
focused-element walk goes through the *frontmost application* rather
than the system-wide AX element — ``kAXFocusedUIElementAttribute`` on
``AXUIElementCreateSystemWide()`` returns ``kAXErrorCannotComplete``
in practice on modern macOS, so we use ``NSWorkspace
.frontmostApplication()`` → ``AXUIElementCreateApplication(pid)`` →
``kAXFocusedUIElementAttribute`` instead.  Password fields surface as
``kAXSubroleAttribute == "AXSecureTextField"`` (canonical) or
``kAXRoleAttribute == "AXSecureTextField"`` (fallback some apps use).
Works for Cocoa ``NSSecureTextField``, WebKit / Chromium
``<input type="password">``, and most Electron apps that expose
accessibility metadata.

Requires the Accessibility TCC grant — the same one the key
synthesizer needs.  Without it ``AXIsProcessTrusted()`` returns False
and the detector falls back to the null detector; users can still
toggle privacy mode manually.

Dependencies: ``ctypes`` (Windows), optional ``gi.repository.Atspi``
(Linux), optional ``pyobjc-framework-ApplicationServices`` (macOS).
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from typing import Any, Callable, Optional, Protocol

from .focus_probe import FocusProbe, FocusReading
from .foreground_process import is_audio_host_exe, owning_exe_name, process_owns_juce_window

_logger = logging.getLogger("PasswordDetect")

# A JUCE plugin can be loaded into a running host later, and can go away, so the window scan
# for an unchanged foreground window is repeated this often.
_JUCE_RESCAN_S = 2.0

# Re-classifications a single read may make when the foreground or focus moves under it.
_MAX_RECLASSIFY = 2


def _monotonic() -> float:
    return time.monotonic()


class _Detector(Protocol):
    """Platform-specific detector contract.

    A single method ``check()`` returns ``True`` iff the currently
    focused UI element is a password field.  Implementations are
    expected to be cheap (called from the keystroke hot path), to
    return ``False`` on any internal failure rather than raise, and
    to optionally expose a ``close()`` for resource cleanup at
    shutdown.
    """

    def check(self) -> bool:
        """Return ``True`` iff focus is currently on a password field."""
        ...


# ====================================================================== #
#  Public API
# ====================================================================== #

_detector: Optional[_Detector] = None  # lazy-initialised


def is_password_field() -> bool:
    """Return True if the currently focused UI element is a password field."""
    global _detector
    if _detector is None:
        _detector = _create_detector()
    try:
        return _detector.check()
    except Exception:
        return False


def detection_available() -> bool:
    """Return True if auto-detection has a working platform backend.

    False exactly when the active detector is the null fallback: UIA
    failed to initialise on Windows (rare -- the Win32 fallback still
    counts as available), AT-SPI / python3-gi is missing on Linux, or
    the Accessibility TCC grant hasn't been made on macOS. This does
    not mean detection is off -- it means it can never turn on, so the
    manual Learning toggle is the user's only protection. Lazily
    creates the detector on first call, same as ``is_password_field``.
    """
    global _detector
    if _detector is None:
        _detector = _create_detector()
    return not isinstance(_detector, _NullDetector)


def focused_element_token() -> Optional[str]:
    """Return a stable identity string for the focused UI element, or None.

    Distinguishes *which control* has focus, finer-grained than
    ``GetForegroundWindow``: two text boxes inside the same top-level
    window (e.g. two ``<input>`` fields on one web page) are different
    elements with different tokens, but the caret moving within one box
    keeps the same token.

    Returns ``None`` on any platform/detector without element-level focus
    tracking (currently Windows UIA only), when no element is focused, or
    on any internal failure.  Callers treat ``None`` as "don't know" and
    leave state untouched, so a transient failure never wipes context.
    """
    global _detector
    if _detector is None:
        _detector = _create_detector()
    token = getattr(_detector, "focus_token", None)
    if not callable(token):
        return None
    try:
        result = token()
    except Exception:
        return None
    # getattr erases the type; narrow it back so a misbehaving detector
    # can't hand us a non-string.
    return result if isinstance(result, str) else None


# The GUITHREADINFO layout, built on first use and kept.  It cannot be
# declared at module scope: importing ``ctypes.wintypes`` raises on
# Linux, where the tests run.  Declared inside ``caret_position_token``,
# as it was, the metaclass re-processed ``_fields_`` on every call --
# and the click poll now reads the caret 20 times a second, on the same
# thread that synthesizes keystrokes and runs prediction queries.
_gui_thread_info_type: Any = None


def _gui_thread_info_struct() -> Any:
    """The GUITHREADINFO ctypes Structure, defined once per process."""
    global _gui_thread_info_type
    if sys.platform != "win32":
        return None
    if _gui_thread_info_type is None:
        import ctypes.wintypes as wintypes

        class _GTI(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND),
                ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND),
                ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND),
                ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT),
            ]

        _gui_thread_info_type = _GTI
    return _gui_thread_info_type


def caret_position_token() -> Optional[str]:
    """Return a token identifying where the caret currently sits, or None.

    Complements :func:`focused_element_token`, which answers "is this a
    different control".  It cannot answer "is this a different *place* in
    the same control", and that is a real gap: clicking from one
    paragraph to another inside a single text box leaves the prediction
    context describing text that is no longer next to the caret.  It also
    covers the case where UI Automation reports one element for a whole
    web document, so two fields on a page share a RuntimeId.

    Windows only (``GetGUIThreadInfo`` on the foreground thread).
    Returns None everywhere else, and on any app that does not publish a
    caret -- which is most of the browser and Electron world.  That makes
    the whole thing fail closed: no caret means no token means callers
    leave the context alone, exactly as they do for a UIA hiccup.

    **It is a position on screen, not a position in the text**, and the
    difference decides what a caller may conclude from it.  ``rcCaret``
    is client-relative, so scrolling the view changes the token while
    the caret has not moved a character: a scroll is indistinguishable
    from a click into another paragraph.  Both callers know this --
    ``_check_caret_moved`` guards it by only acting between words, and
    ``_check_external_click`` accepts a scroll as a reset it would
    rather not do.  Do not read a changed token as "the caret moved in
    the text".
    """
    if sys.platform != "win32":
        return None
    try:
        gti_type = _gui_thread_info_struct()
        if gti_type is None:
            return None

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        tid = user32.GetWindowThreadProcessId(hwnd, None)
        if not tid:
            return None
        info = gti_type()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
            return None
        if not info.hwndCaret:
            # No caret published by this app; say "don't know".
            return None
        # The owning control plus the caret's top-left.  Deliberately not
        # the width/height: some controls resize the caret for a wide
        # glyph, which would read as a move.
        return f"{int(info.hwndCaret)},{int(info.rcCaret.left)},{int(info.rcCaret.top)}"
    except Exception:
        return None


def shutdown() -> None:
    """Release any resources held by the active detector.

    Safe to call multiple times.  The Windows UIA detector holds a COM
    interface pointer and a CoInitializeEx token that should be paired
    with a Release/CoUninitialize on graceful exit.  No-op for other
    detectors.
    """
    global _detector
    det = _detector
    _detector = None
    if det is None:
        return
    close = getattr(det, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:
            _logger.debug("Password detector close failed: %s", exc)


def start_focus_probe(
    on_reading: Optional[Callable[[FocusReading], None]] = None,
) -> Optional[FocusProbe]:
    """Windows only: start the thread that owns UI Automation from now on.

    The probe builds its own detector on its own thread (its own COM
    apartment and UIA connection), reads the focused element about five
    times a second and on request, and hands every reading to
    ``on_reading`` on that thread.  With a probe running the keyboard
    thread must not call ``is_password_field`` or
    ``focused_element_token``: those go through the lazily created
    module detector, which would be a second connection on the UI
    thread, the thing the probe exists to avoid.  Returns ``None`` where
    there is no probe to run (every other platform, or a thread that
    failed to start), and the caller keeps the direct path.
    """
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32

    def foreground() -> int:
        return int(user32.GetForegroundWindow() or 0)

    probe = FocusProbe(_create_detector, foreground=foreground, on_reading=on_reading)
    if not probe.start():
        probe.stop()
        return None
    return probe


def _create_detector() -> _Detector:
    if sys.platform == "win32":
        det = _WindowsUIADetector()
        if det.available:
            _logger.info("Password detection: Windows UIA")
            return det
        _logger.info("Password detection: Windows Win32 fallback")
        return _WindowsWin32Detector()
    if sys.platform.startswith("linux"):
        det_linux = _LinuxATSPIDetector()
        if det_linux.available:
            _logger.info("Password detection: Linux AT-SPI")
            return det_linux
        # Auto-detection is genuinely off here (not just quiet): the null
        # detector always returns False, so the manual Learning toggle is
        # the user's only protection until this is fixed. Warn once at
        # startup rather than logging it as routine info.
        _logger.warning(
            "Password detection: AT-SPI unavailable, "
            "install python3-gi + gir1.2-atspi-2.0, or use the "
            "manual privacy toggle."
        )
        return _NullDetector()
    if sys.platform == "darwin":
        det_mac = _MacOSAXDetector()
        if det_mac.available:
            _logger.info("Password detection: macOS AXUIElement")
            return det_mac
        # Same reasoning as the Linux branch above: this is a fail-open
        # condition worth a warning, not routine info.
        _logger.warning(
            "Password detection: macOS AX unavailable, "
            "grant Accessibility in System Settings and restart, or "
            "use the manual privacy toggle in the title bar."
        )
        return _NullDetector()
    _logger.warning("Password detection: not available on this platform")
    return _NullDetector()


# ====================================================================== #
#  Null detector (unsupported platforms)
# ====================================================================== #


class _NullDetector:
    def check(self) -> bool:
        return False


# ====================================================================== #
#  Linux — AT-SPI 2 via PyGObject
# ====================================================================== #


class _LinuxATSPIDetector:
    """Detect password fields via AT-SPI 2 focus events.

    AT-SPI delivers focus events through a GLib main loop.  Running
    that loop on the Qt thread would clash (two main loops, one set of
    dbus sockets), so we spawn a daemon thread that owns the loop and
    updates ``_is_password`` on each focus-change event.  The Qt side
    only ever reads the flag — no locking needed for a single bool on
    CPython.

    Event source of truth: ``object:state-changed:focused`` fires with
    the newly-focused accessible as ``event.source``.  We read its
    state set and look for ``Atspi.StateType.PASSWORD_TEXT``.  When
    focus leaves a password field we flip back to False on the next
    focus event (including refocus onto a non-password widget).
    """

    def __init__(self) -> None:
        self.available = False
        self._is_password = False
        # Declared as Any because the gi.repository module is resolved
        # at runtime only — mypy sees the None fallback and would flag
        # every attribute access as an error otherwise.
        self._Atspi: Any = None

        try:
            import gi

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi  # type: ignore[import-not-found]
        except Exception as exc:
            _logger.debug("AT-SPI import failed: %s", exc)
            return

        # Atspi.init() returns 0 on success, non-zero if the bus isn't
        # reachable (no at-spi-2-core running, or dbus session missing).
        try:
            init_rc = Atspi.init()
        except Exception as exc:
            _logger.debug("Atspi.init raised: %s", exc)
            return
        if init_rc not in (0, 1):  # 0 = first init, 1 = already inited
            _logger.debug("Atspi.init returned %s", init_rc)
            return

        self._Atspi = Atspi
        if not self._start_listener_thread():
            return
        self.available = True

    def _start_listener_thread(self) -> bool:
        """Spin up the GLib main loop owning the AT-SPI event listener."""
        import threading

        def run() -> None:
            Atspi = self._Atspi
            try:
                listener = Atspi.EventListener.new(self._on_focus_event)
                listener.register("object:state-changed:focused")
                # focus: is the legacy event name — some toolkits still emit it.
                listener.register("focus:")
                Atspi.event_main()  # blocks until Atspi.event_quit()
            except Exception as exc:
                _logger.debug("AT-SPI listener thread died: %s", exc)

        try:
            t = threading.Thread(target=run, name="atspi-focus", daemon=True)
            t.start()
            return True
        except Exception as exc:
            _logger.debug("Failed to start AT-SPI thread: %s", exc)
            return False

    def _on_focus_event(self, event: Any) -> None:
        """Focus-change callback. Runs on the GLib thread.

        For ``state-changed:focused`` events AT-SPI sets
        ``event.detail1 == 1`` when focus arrived on the source, and 0
        when focus left it.  Legacy ``focus:`` events only fire on
        arrival.  We only update state on arrival — a defocus event
        says nothing about the new focus target.
        """
        try:
            # Ignore defocus events; the next arrival event will tell us
            # what to do.
            name = getattr(event, "type", "") or ""
            if name.startswith("object:state-changed:focused"):
                if getattr(event, "detail1", 0) == 0:
                    return

            source = getattr(event, "source", None)
            if source is None:
                return
            state_set = source.get_state_set()
            self._is_password = bool(state_set.contains(self._Atspi.StateType.PASSWORD_TEXT))
        except Exception:
            # Any per-event failure shouldn't kill the listener.
            pass

    def check(self) -> bool:
        return self._is_password


# ====================================================================== #
#  macOS — AXUIElement focus walk via pyobjc
# ====================================================================== #


class _MacOSAXDetector:
    """Detect password fields by walking the focused app's AX tree.

    The canonical macOS signal for a password field is
    ``kAXSubroleAttribute == "AXSecureTextField"`` on the focused
    element.  Cocoa's ``NSSecureTextField`` surfaces it directly;
    WebKit (Safari, Mail compose) and Chromium (Chrome, Edge, Brave)
    map ``<input type="password">`` to the same subrole.

    Why we go through the focused *application* rather than the
    system-wide AX element: ``kAXFocusedUIElementAttribute`` on
    ``AXUIElementCreateSystemWide()`` returns
    ``kAXErrorCannotComplete (-25204)`` in practice — confirmed in dev
    on macOS 14/15.  The supported path is ``NSWorkspace
    .frontmostApplication()`` → ``AXUIElementCreateApplication(pid)``
    → ``kAXFocusedUIElementAttribute``, which gives us the focused
    element in *that* app's accessibility tree.  See the API probe
    in commit history if you want to verify.

    Required runtime grant: Accessibility (TCC).  The same grant the
    key synthesizer needs.  If ``AXIsProcessTrusted()`` is False we
    set ``available = False`` and ``_create_detector`` falls back to
    the null detector — the manual privacy toggle in the title bar
    still works.

    Caching: each ``check()`` builds an ``AXUIElementCreateApplication``
    handle for the current frontmost pid.  Cheap (microseconds), but
    not free, so we cache by pid and invalidate when frontmost
    changes.

    Threading: called from the Qt main thread (the bridge polls every
    200 ms + per-keystroke).  The AX APIs are thread-safe but the
    pyobjc bridge isn't tested across threads — keep all calls on the
    main thread.
    """

    def __init__(self) -> None:
        self.available = False
        self._AX: Any = None
        self._NSWorkspace: Any = None
        # Cache: (pid, AXUIElement-for-that-app).  Invalidated when
        # frontmost pid changes.
        self._cached_app_pid: Optional[int] = None
        self._cached_app_elem: Any = None

        try:
            import ApplicationServices  # type: ignore[import-not-found]
        except ImportError as exc:
            _logger.debug("ApplicationServices import failed: %s", exc)
            return
        try:
            from AppKit import NSWorkspace  # type: ignore[import-not-found]
        except ImportError as exc:
            _logger.debug("AppKit import failed: %s", exc)
            return

        # AX queries silently return -25211 (kAXErrorAPIDisabled) for
        # untrusted processes.  Probe once at init so we can log the
        # actionable hint instead of letting every check() fail.
        if not ApplicationServices.AXIsProcessTrusted():
            _logger.debug(
                "AXIsProcessTrusted=False — macOS password auto-detect "
                "needs the Accessibility TCC grant (same one the key "
                "synthesizer needs)"
            )
            return

        self._AX = ApplicationServices
        self._NSWorkspace = NSWorkspace
        self.available = True

    def _get_focused_app_elem(self) -> Any:
        """Return an ``AXUIElement`` for the currently-frontmost app.

        Caches by pid: if the frontmost app hasn't changed since the
        last call, returns the cached element.  Otherwise creates a
        fresh one via ``AXUIElementCreateApplication(pid)``.  Returns
        None if no app is frontmost.
        """
        app = self._NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        pid = int(app.processIdentifier())
        if pid != self._cached_app_pid:
            self._cached_app_elem = self._AX.AXUIElementCreateApplication(pid)
            self._cached_app_pid = pid
        return self._cached_app_elem

    def check(self) -> bool:
        if not self.available:
            return False
        try:
            app_elem = self._get_focused_app_elem()
            if app_elem is None:
                return False
            AX = self._AX
            err, focused = AX.AXUIElementCopyAttributeValue(
                app_elem,
                AX.kAXFocusedUIElementAttribute,
                None,
            )
            if err != 0 or focused is None:
                return False
            # The canonical password signal is the subrole.  We check
            # the role too as a belt-and-braces fallback: some apps
            # report ``AXSecureTextField`` as the role directly with no
            # subrole.  Either match means "treat as password field".
            err_s, subrole = AX.AXUIElementCopyAttributeValue(
                focused,
                AX.kAXSubroleAttribute,
                None,
            )
            if err_s == 0 and subrole == "AXSecureTextField":
                return True
            err_r, role = AX.AXUIElementCopyAttributeValue(
                focused,
                AX.kAXRoleAttribute,
                None,
            )
            if err_r == 0 and role == "AXSecureTextField":
                return True
            return False
        except Exception as exc:
            # AX queries can throw for windows that are mid-teardown
            # (e.g. the user just closed the focused window).  Treat
            # as "not a password field" so privacy mode releases
            # rather than getting stuck on.
            _logger.debug("AX check failed: %s", exc)
            return False


# ====================================================================== #
#  Windows — UI Automation via COM (ctypes)
# ====================================================================== #

if sys.platform == "win32":
    import ctypes.wintypes as wintypes

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_ulong),
            ("Data2", ctypes.c_ushort),
            ("Data3", ctypes.c_ushort),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    # CUIAutomation8 {e22ad333-b25f-460c-83d0-0581107395c9}: the plain
    # CUIAutomation class refuses IUIAutomation2, which carries the timeouts.
    _CLSID_CUIAutomation8 = _GUID(
        0xE22AD333,
        0xB25F,
        0x460C,
        (ctypes.c_ubyte * 8)(0x83, 0xD0, 0x05, 0x81, 0x10, 0x73, 0x95, 0xC9),
    )
    # IUIAutomation2 {34723aff-0c9d-49d0-9896-7ab52df8cd8a}
    _IID_IUIAutomation2 = _GUID(
        0x34723AFF,
        0x0C9D,
        0x49D0,
        (ctypes.c_ubyte * 8)(0x98, 0x96, 0x7A, 0xB5, 0x2D, 0xF8, 0xCD, 0x8A),
    )
    # IUIAutomation2 vtable slots, after IUIAutomation's 58.
    _VT_GET_CONNECTION_TIMEOUT = 60
    _VT_PUT_CONNECTION_TIMEOUT = 61
    _VT_GET_TRANSACTION_TIMEOUT = 62
    _VT_PUT_TRANSACTION_TIMEOUT = 63
    # Every UIA call here runs on the UI thread. The defaults (2 s to
    # connect, 20 s per call) would freeze the keyboard behind a hung app;
    # a responsive provider answers the focused-element queries in a few ms.
    _UIA_CONNECTION_TIMEOUT_MS = 250
    _UIA_TRANSACTION_TIMEOUT_MS = 250

    _RPC_E_CHANGED_MODE = 0x80010106

    _UIA_IsPasswordPropertyId = 30019
    _VT_BOOL = 11

    class _VARIANT(ctypes.Structure):
        """Minimal COM VARIANT (24 bytes on 64-bit)."""

        _fields_ = [
            ("vt", ctypes.c_ushort),
            ("wReserved1", ctypes.c_ushort),
            ("wReserved2", ctypes.c_ushort),
            ("wReserved3", ctypes.c_ushort),
            ("val", ctypes.c_longlong),
            ("_pad", ctypes.c_longlong),
        ]

    def _vtable_func(obj: ctypes.c_void_p, index: int, restype: type, *argtypes: type) -> Any:
        """Get a function pointer from a COM object's vtable."""
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0]
        fptr = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[index]
        proto = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        return proto(fptr)

    def _com_release(obj: ctypes.c_void_p) -> None:
        """Call IUnknown::Release (vtable index 2)."""
        if obj:
            try:
                _vtable_func(obj, 2, ctypes.c_ulong)(obj)
            except Exception:
                # Best-effort teardown: a failing Release during shutdown
                # (e.g. process exit, COM apartment torn down underneath
                # us) must never raise into the caller.
                pass

    # SAFEARRAY helpers (oleaut32) — used to read the int array a UIA
    # RuntimeId comes back as.  argtypes are pinned so ctypes marshals the
    # pointers correctly on 64-bit.
    _oleaut32 = ctypes.windll.oleaut32
    _oleaut32.SafeArrayGetLBound.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_long),
    ]
    _oleaut32.SafeArrayGetLBound.restype = ctypes.c_long
    _oleaut32.SafeArrayGetUBound.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_long),
    ]
    _oleaut32.SafeArrayGetUBound.restype = ctypes.c_long
    _oleaut32.SafeArrayGetElement.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_long),
        ctypes.POINTER(ctypes.c_long),
    ]
    _oleaut32.SafeArrayGetElement.restype = ctypes.c_long
    _oleaut32.SafeArrayDestroy.argtypes = [ctypes.c_void_p]
    _oleaut32.SafeArrayDestroy.restype = ctypes.c_long

    def _safearray_i4_to_str(psa: ctypes.c_void_p) -> Optional[str]:
        """Read a one-dimensional SAFEARRAY of VT_I4 into a 'a,b,c' string.

        Returns None on any SafeArray error.  Does not free ``psa`` — the
        caller owns it and must SafeArrayDestroy.
        """
        lb = ctypes.c_long()
        ub = ctypes.c_long()
        if _oleaut32.SafeArrayGetLBound(psa, 1, ctypes.byref(lb)) != 0:
            return None
        if _oleaut32.SafeArrayGetUBound(psa, 1, ctypes.byref(ub)) != 0:
            return None
        parts = []
        idx = ctypes.c_long()
        val = ctypes.c_long()
        for i in range(lb.value, ub.value + 1):
            idx.value = i
            if _oleaut32.SafeArrayGetElement(psa, ctypes.byref(idx), ctypes.byref(val)) != 0:
                return None
            parts.append(str(val.value))
        return ",".join(parts) if parts else None

    class _WindowsUIADetector:
        """Detect password fields via IUIAutomation COM interface."""

        def __init__(self) -> None:
            self.available = False
            self._automation = ctypes.c_void_p()
            # Did *we* initialise COM?  Only call CoUninitialize if so —
            # never tear down a context another caller set up.  S_FALSE
            # (1) means COM was already initialised on this thread, so
            # we did not take ownership and must not uninit.
            self._owns_com = False

            try:
                ole32 = ctypes.windll.ole32
                hr = ole32.CoInitializeEx(None, 0) & 0xFFFFFFFF
                if hr == 0:  # S_OK — we initialised it
                    self._owns_com = True
                elif hr not in (1, _RPC_E_CHANGED_MODE):
                    # S_FALSE: already initialised in this mode.
                    # RPC_E_CHANGED_MODE: already initialised as an STA,
                    # which Qt's Windows platform plugin always does to the
                    # UI thread before we get here. UIA works from an STA;
                    # refusing it here kept the real app on the Win32
                    # fallback from the first release.
                    _logger.info("UIA unavailable: CoInitializeEx 0x%08x", hr)
                    return

                hr = (
                    ole32.CoCreateInstance(
                        ctypes.byref(_CLSID_CUIAutomation8),
                        None,
                        1,  # CLSCTX_INPROC_SERVER
                        ctypes.byref(_IID_IUIAutomation2),
                        ctypes.byref(self._automation),
                    )
                    & 0xFFFFFFFF
                )
                if hr != 0 or not self._automation or not self._bound_timeouts():
                    # Unbounded UIA on the UI thread is worse than the
                    # Win32 fallback, so no timeouts means no UIA.
                    _logger.info("UIA unavailable: no bounded IUIAutomation2 (0x%08x)", hr)
                    _com_release(self._automation)
                    self._automation = ctypes.c_void_p()
                    if self._owns_com:
                        ole32.CoUninitialize()
                        self._owns_com = False
                    return

                self.available = True
            except Exception as exc:
                _logger.debug("UIA init failed: %s", exc)
                if self._owns_com:
                    try:
                        ctypes.windll.ole32.CoUninitialize()
                    except Exception:
                        # Init already failed; CoUninitialize is best-effort
                        # cleanup and must not mask the original error.
                        pass
                    self._owns_com = False

        def close(self) -> None:
            """Release the IUIAutomation interface and uninitialise COM."""
            if self._automation:
                _com_release(self._automation)
                self._automation = ctypes.c_void_p()
            self.available = False
            if self._owns_com:
                try:
                    ctypes.windll.ole32.CoUninitialize()
                except Exception:
                    # Shutdown path: swallow so a teardown failure can't
                    # crash the host process during exit.
                    pass
                self._owns_com = False

        def _bound_timeouts(self) -> bool:
            """Cap how long any UIA call may block, or report False."""
            for put_slot, value in (
                (_VT_PUT_CONNECTION_TIMEOUT, _UIA_CONNECTION_TIMEOUT_MS),
                (_VT_PUT_TRANSACTION_TIMEOUT, _UIA_TRANSACTION_TIMEOUT_MS),
            ):
                put = _vtable_func(self._automation, put_slot, ctypes.c_long, ctypes.c_ulong)
                if put(self._automation, value) != 0:
                    return False
            return True

        @staticmethod
        def _window_unreachable(hwnd: int) -> bool:
            """True when asking UIA about focus in *hwnd* would only cost time.

            A hung app cannot answer within the timeout anyway, and a UIA
            client asking its own UI thread about its own windows is the
            documented way to deadlock; our own fields are edit sessions,
            not OS text boxes.
            """
            if not hwnd:
                return False
            user32 = ctypes.windll.user32
            if user32.IsHungAppWindow(hwnd):
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return pid.value == os.getpid()

        # Class-level defaults: tests build detectors with ``__new__``.
        _audio_verdict_key: Optional[tuple[int, int, int]] = None
        _audio_verdict = False
        _win32_detector: Optional[_WindowsWin32Detector] = None
        _classified_hwnd = 0
        _classified_focus_pid = 0
        _audio_name_hit = False
        _juce_scan_at = 0.0

        @staticmethod
        def _focus_owner(user32: Any, tid: int, fg_hwnd: int, fg_pid: int) -> tuple[int, int]:
            """``(hwnd, pid)`` of the window holding keyboard focus in the foreground thread.

            ``GetFocusedElement`` answers for that window, and a host can embed another
            process's plugin window. Falls back to the foreground window on any failure.
            """
            try:
                info = _gui_thread_info_struct()()
                info.cbSize = ctypes.sizeof(info)
                if tid and user32.GetGUIThreadInfo(tid, ctypes.byref(info)) and info.hwndFocus:
                    focus = int(info.hwndFocus)
                    pid = wintypes.DWORD(0)
                    user32.GetWindowThreadProcessId(focus, ctypes.byref(pid))
                    if pid.value:
                        return focus, int(pid.value)
            except Exception:
                pass
            return fg_hwnd, fg_pid

        def _foreground_is_audio_host(self) -> bool:
            """True when a JUCE plugin may be loaded in the process UIA would query.

            That is the foreground app and, when keyboard focus sits in another process's
            window (an embedded bridged plugin), that process too. A process counts when it is
            a known audio host by exe name or owns a JUCE window (``process_owns_juce_window``).
            The exe lookups run once per ``(hwnd, pid, focus pid)`` key, so a steady foreground
            costs two cheap user32 calls per read; a name hit stays cached, any other verdict is
            re-scanned every ``_JUCE_RESCAN_S``. A new key (focus moving into or out of a
            plugin) re-classifies at once. Fails towards asking UIA, as before.  The window it
            judged and the focus owner's pid are left in ``_classified_hwnd`` and
            ``_classified_focus_pid`` for ``read_focus`` to check again.
            """
            try:
                user32 = ctypes.windll.user32
                hwnd = user32.GetForegroundWindow()
                self._classified_hwnd = int(hwnd or 0)
                if not hwnd:
                    return False
                pid = wintypes.DWORD(0)
                tid = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                focus_hwnd, focus_pid = self._focus_owner(user32, tid, int(hwnd), int(pid.value))
                self._classified_focus_pid = focus_pid
                key = (int(hwnd), int(pid.value), focus_pid)
                now = _monotonic()
                if key != self._audio_verdict_key:
                    hit = is_audio_host_exe(owning_exe_name(hwnd))
                    if not hit and focus_pid != key[1]:
                        hit = is_audio_host_exe(owning_exe_name(focus_hwnd))
                    self._audio_name_hit = hit
                    self._audio_verdict_key = key
                    rescan = not hit
                elif self._audio_name_hit:
                    return True
                else:
                    rescan = now - self._juce_scan_at >= _JUCE_RESCAN_S
                verdict = True if self._audio_name_hit else self._audio_verdict
                if rescan:
                    verdict = process_owns_juce_window(key[1]) or (
                        focus_pid != key[1] and process_owns_juce_window(focus_pid)
                    )
                    self._juce_scan_at = now
                if verdict != self._audio_verdict:
                    _logger.debug("UIA audio-host verdict is now %s", verdict)
                    self._audio_verdict = verdict
                return self._audio_verdict
            except Exception:
                return False

        def _foreground_or_focus_moved(self) -> bool:
            """True when the foreground window or its focus owner is not what was classified."""
            user32 = ctypes.windll.user32
            hwnd = int(user32.GetForegroundWindow() or 0)
            if hwnd != self._classified_hwnd:
                return True
            pid = wintypes.DWORD(0)
            tid = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return self._focus_owner(user32, tid, hwnd, int(pid.value))[1] != (
                self._classified_focus_pid
            )

        def _win32_answer(self) -> tuple[Optional[str], bool]:
            """No UIA call: a JUCE plugin may be in this process, or the state keeps moving.

            A reconnecting UIA client deadlocks a host whose plugin disconnects providers
            (docs/research/UIA_DISCONNECT_DEADLOCK.md). ``EM_GETPASSWORDCHAR`` has no UIA
            channel and answers for whichever window holds focus now: it sees a classic
            masked edit, not a control that reports its password state only through UIA.
            No token means no focus reset here.
            """
            if self._win32_detector is None:
                self._win32_detector = _WindowsWin32Detector()
            return None, self._win32_detector.check()

        def check(self) -> bool:
            return self.read_focus()[1]

        def focus_token(self) -> Optional[str]:
            """Stable identity string for the focused element, or None.

            Uses the element's UIA RuntimeId — an int array UIA keeps
            stable for the element's lifetime and unique on the desktop.
            It's the right signal for "did focus move to a different
            control": unlike the element's screen rectangle it survives
            scrolling and window moves, and unlike the window handle it
            differs between two text boxes in the same browser window.
            """
            return self.read_focus()[0]

        def read_focus(self) -> tuple[Optional[str], bool]:
            """The focused element's token and password state, from one query.

            One ``GetFocusedElement`` answers both questions; asking twice
            doubled the cross-process traffic for every target, and the
            focus probe takes both on every tick.  The token is ``None``
            and the state ``False`` on any failure, each its own fail-open
            answer (``focused_element_token`` and ``is_password_field``
            document them).
            """
            if not self.available or not self._automation:
                return None, False
            reachable = int(ctypes.windll.user32.GetForegroundWindow() or 0)
            if self._window_unreachable(reachable):
                return None, False
            # The verdict is for the window and focus owner that were current when it
            # was taken, but GetFocusedElement answers for whatever has focus when it
            # runs.  If either moved in between (an app being activated, or focus
            # entering an embedded plugin of another process while the host stays in
            # front; the scan takes milliseconds), classify again for the new state,
            # at most _MAX_RECLASSIFY times.  A skipped read must never say "not a
            # password" on no evidence, so a state still moving after that gets the
            # Win32 answer, like an audio host does.  Best effort: a move in the few
            # instructions left before the call still gets through.
            for _ in range(_MAX_RECLASSIFY + 1):
                if self._foreground_is_audio_host():
                    return self._win32_answer()
                # The window just classified may not be the one found reachable
                # above: a hung app, or our own window, can take the foreground
                # during the scan, and asking it would hold the probe's one
                # thread for the whole UIA timeout while the next window's
                # keystroke waits on it.  Same answer as when it was in front
                # from the start.
                if self._classified_hwnd != reachable:
                    if self._window_unreachable(self._classified_hwnd):
                        return None, False
                    reachable = self._classified_hwnd
                if not self._foreground_or_focus_moved():
                    break
            else:
                return self._win32_answer()

            element = ctypes.c_void_p()
            try:
                # IUIAutomation::GetFocusedElement — vtable index 8
                get_focused = _vtable_func(
                    self._automation,
                    8,
                    ctypes.c_long,
                    ctypes.POINTER(ctypes.c_void_p),
                )
                hr = get_focused(self._automation, ctypes.byref(element))
                if hr != 0 or not element:
                    return None, False
                return self._runtime_id_of(element), self._is_password(element)
            except Exception:
                return None, False
            finally:
                _com_release(element)

        @staticmethod
        def _is_password(element: ctypes.c_void_p) -> bool:
            try:
                # IUIAutomationElement::GetCurrentPropertyValue — vtable index 10
                variant = _VARIANT()
                get_prop = _vtable_func(
                    element,
                    10,
                    ctypes.c_long,
                    ctypes.c_int,
                    ctypes.POINTER(_VARIANT),
                )
                hr = get_prop(element, _UIA_IsPasswordPropertyId, ctypes.byref(variant))
                if hr != 0:
                    return False

                # A VARIANT_BOOL is the low 16 bits only. UIA leaves the
                # rest of the union as it found it (Explorer's XAML input
                # sites hand back 0x00007ffa37780000 for "false"), so
                # reading all 64 bits turned privacy mode on there.
                return bool(variant.vt == _VT_BOOL and variant.val & 0xFFFF)
            except Exception:
                return False

        @staticmethod
        def _runtime_id_of(element: ctypes.c_void_p) -> Optional[str]:
            try:
                # IUIAutomationElement::GetRuntimeId — vtable index 4.
                # Hands back a freshly-allocated SAFEARRAY we must destroy.
                psa = ctypes.c_void_p()
                get_rid = _vtable_func(
                    element,
                    4,
                    ctypes.c_long,
                    ctypes.POINTER(ctypes.c_void_p),
                )
                hr = get_rid(element, ctypes.byref(psa))
                if hr != 0 or not psa:
                    return None
                try:
                    return _safearray_i4_to_str(psa)
                finally:
                    _oleaut32.SafeArrayDestroy(psa)
            except Exception:
                return None

    # ------------------------------------------------------------------
    #  Win32 fallback (EM_GETPASSWORDCHAR)
    # ------------------------------------------------------------------

    _EM_GETPASSWORDCHAR = 0x00D2
    _SMTO_BLOCK = 0x0001
    _SMTO_ABORTIFHUNG = 0x0002
    # The probe runs on the UI thread every 200 ms and on every keystroke.
    # A plain SendMessageW to a hung window never returns, and Windows then
    # closes the keyboard as hung (AppHangXProcB1, seen with Resolve,
    # Acrobat and Premiere Pro). A responsive edit control answers in
    # microseconds, so this only ever bounds the hung case.
    _EM_GETPASSWORDCHAR_TIMEOUT_MS = 100

    class _GUITHREADINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("hwndActive", wintypes.HWND),
            ("hwndFocus", wintypes.HWND),
            ("hwndCapture", wintypes.HWND),
            ("hwndMenuOwner", wintypes.HWND),
            ("hwndMoveSize", wintypes.HWND),
            ("hwndCaret", wintypes.HWND),
            ("rcCaret", wintypes.RECT),
        ]

    class _WindowsWin32Detector:
        """Fallback: detect password edit controls via EM_GETPASSWORDCHAR."""

        def __init__(self) -> None:
            self._user32 = ctypes.windll.user32

        def check(self) -> bool:
            try:
                hwnd = self._user32.GetForegroundWindow()
                if not hwnd:
                    return False

                tid = self._user32.GetWindowThreadProcessId(hwnd, None)
                if not tid:
                    return False

                info = _GUITHREADINFO()
                info.cbSize = ctypes.sizeof(info)
                if not self._user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
                    return False

                focused = info.hwndFocus
                if not focused:
                    return False

                # EM_GETPASSWORDCHAR returns the mask char (e.g. '*') or 0.
                # A hung or timed-out target reads as "not a password field",
                # the same fail-open answer as every other probe failure.
                mask = ctypes.c_size_t(0)
                sent: int = self._user32.SendMessageTimeoutW(
                    focused,
                    _EM_GETPASSWORDCHAR,
                    0,
                    0,
                    _SMTO_ABORTIFHUNG | _SMTO_BLOCK,
                    _EM_GETPASSWORDCHAR_TIMEOUT_MS,
                    ctypes.byref(mask),
                )
                return bool(sent) and mask.value != 0

            except Exception:
                return False
