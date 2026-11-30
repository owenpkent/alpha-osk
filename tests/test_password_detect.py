"""Tests for platform-specific password field detection.

The Linux path depends on PyGObject / AT-SPI which isn't typically
available in the unit-test venv, so the tests here mock the gi module
to exercise both the happy path (PASSWORD_TEXT focus event flips the
flag) and the fallback path (no gi → null detector).
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import threading
import time
import types
from unittest.mock import MagicMock

import pytest

from src.platform import password_detect as pd


def _install_fake_gi(monkeypatch, *, init_rc: int = 0, raise_on_init: bool = False):
    """Inject a minimal fake ``gi.repository.Atspi`` into sys.modules.

    Returns the fake ``Atspi`` module so the test can trigger focus
    events on demand.
    """
    fake_gi = types.ModuleType("gi")
    fake_gi.require_version = lambda name, ver: None  # type: ignore[attr-defined]

    fake_repo = types.ModuleType("gi.repository")
    fake_atspi = types.ModuleType("gi.repository.Atspi")

    state_type = types.SimpleNamespace(PASSWORD_TEXT="PASSWORD_TEXT_SENTINEL")
    fake_atspi.StateType = state_type  # type: ignore[attr-defined]

    def _init() -> int:
        if raise_on_init:
            raise RuntimeError("bus missing")
        return init_rc

    fake_atspi.init = _init  # type: ignore[attr-defined]

    # Keep a slot we can call from the test to deliver a focus event.
    registered: list = []

    class _Listener:
        def __init__(self, callback):
            self.callback = callback

        def register(self, _name):
            pass

    class _EventListener:
        @staticmethod
        def new(callback):
            listener = _Listener(callback)
            registered.append(listener)
            return listener

    fake_atspi.EventListener = _EventListener  # type: ignore[attr-defined]
    fake_atspi.event_main = lambda: None  # type: ignore[attr-defined]
    fake_atspi.event_quit = lambda: None  # type: ignore[attr-defined]
    fake_atspi._listeners = registered  # type: ignore[attr-defined]

    fake_repo.Atspi = fake_atspi  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "gi", fake_gi)
    monkeypatch.setitem(sys.modules, "gi.repository", fake_repo)
    monkeypatch.setitem(sys.modules, "gi.repository.Atspi", fake_atspi)
    return fake_atspi


def _state_set(contains_password: bool):
    class _StateSet:
        def contains(self, token):
            return contains_password and token == "PASSWORD_TEXT_SENTINEL"

    return _StateSet()


class TestLinuxATSPI:
    """_LinuxATSPIDetector end-to-end via a fake gi module."""

    def test_no_gi_module_falls_back(self, monkeypatch):
        # Ensure `import gi` fails
        monkeypatch.setitem(sys.modules, "gi", None)
        det = pd._LinuxATSPIDetector()
        assert det.available is False
        assert det.check() is False

    def test_init_failure_falls_back(self, monkeypatch):
        _install_fake_gi(monkeypatch, raise_on_init=True)
        det = pd._LinuxATSPIDetector()
        assert det.available is False

    def test_init_nonzero_rc_falls_back(self, monkeypatch):
        _install_fake_gi(monkeypatch, init_rc=7)
        det = pd._LinuxATSPIDetector()
        assert det.available is False

    def test_happy_path_sets_available(self, monkeypatch):
        _install_fake_gi(monkeypatch, init_rc=0)
        det = pd._LinuxATSPIDetector()
        assert det.available is True
        assert det.check() is False  # nothing focused yet

    def test_focus_event_with_password_flips_flag(self, monkeypatch):
        _install_fake_gi(monkeypatch)
        det = pd._LinuxATSPIDetector()

        source = types.SimpleNamespace(get_state_set=lambda: _state_set(True))
        event = types.SimpleNamespace(
            type="object:state-changed:focused",
            detail1=1,
            source=source,
        )
        det._on_focus_event(event)
        assert det.check() is True

    def test_focus_event_on_normal_widget_flips_flag_off(self, monkeypatch):
        _install_fake_gi(monkeypatch)
        det = pd._LinuxATSPIDetector()
        # Pre-seed as if a password was focused.
        det._is_password = True

        source = types.SimpleNamespace(get_state_set=lambda: _state_set(False))
        event = types.SimpleNamespace(
            type="object:state-changed:focused",
            detail1=1,
            source=source,
        )
        det._on_focus_event(event)
        assert det.check() is False

    def test_defocus_event_is_ignored(self, monkeypatch):
        """detail1=0 means focus LEFT the source — not a statement about
        the new focus target, so we must not flip the flag."""
        _install_fake_gi(monkeypatch)
        det = pd._LinuxATSPIDetector()
        det._is_password = True

        source = types.SimpleNamespace(get_state_set=lambda: _state_set(False))
        event = types.SimpleNamespace(
            type="object:state-changed:focused",
            detail1=0,
            source=source,
        )
        det._on_focus_event(event)
        assert det.check() is True  # unchanged

    def test_event_without_source_is_safe(self, monkeypatch):
        _install_fake_gi(monkeypatch)
        det = pd._LinuxATSPIDetector()
        det._on_focus_event(
            types.SimpleNamespace(
                type="focus:",
                source=None,
            )
        )
        # Shouldn't raise; flag remains False
        assert det.check() is False

    def test_get_state_raising_doesnt_kill_listener(self, monkeypatch):
        _install_fake_gi(monkeypatch)
        det = pd._LinuxATSPIDetector()

        class _Bad:
            def get_state_set(self):
                raise RuntimeError("boom")

        det._on_focus_event(
            types.SimpleNamespace(
                type="focus:",
                detail1=1,
                source=_Bad(),
            )
        )
        assert det.check() is False  # no crash, no flip


class TestCreateDetector:
    """_create_detector picks the right backend per platform."""

    def test_linux_prefers_atspi_when_available(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        _install_fake_gi(monkeypatch)
        det = pd._create_detector()
        assert isinstance(det, pd._LinuxATSPIDetector)

    def test_linux_falls_back_to_null_without_gi(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setitem(sys.modules, "gi", None)
        det = pd._create_detector()
        assert isinstance(det, pd._NullDetector)

    def test_is_password_field_public_api_returns_bool(self, monkeypatch):
        # Force a fresh detector creation on the module.
        monkeypatch.setattr(pd, "_detector", None)
        assert isinstance(pd.is_password_field(), bool)


class TestDetectionAvailable:
    """detection_available() surfaces whether the active detector has a
    working backend, vs. the null fallback. Exposed to QML via
    KeyboardBridge.passwordDetectionAvailable so the UI can tell the
    user the manual Learning toggle is their only protection.
    """

    def test_false_when_detector_is_null(self, monkeypatch):
        monkeypatch.setattr(pd, "_detector", pd._NullDetector())
        assert pd.detection_available() is False

    def test_true_when_detector_is_not_null(self, monkeypatch):
        monkeypatch.setattr(pd, "_detector", MagicMock())
        assert pd.detection_available() is True

    def test_lazily_creates_detector_on_first_call(self, monkeypatch):
        monkeypatch.setattr(pd, "_detector", None)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setitem(sys.modules, "gi", None)  # force the null fallback
        assert pd.detection_available() is False
        assert isinstance(pd._detector, pd._NullDetector)


class TestUnavailableDetectionWarns:
    """Falling back to the null detector must log a warning, not routine
    info: it means auto-detection can never turn on this session, so the
    user needs to know the manual toggle is now load-bearing.
    """

    def test_linux_without_gi_logs_a_warning(self, monkeypatch, caplog):
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setitem(sys.modules, "gi", None)
        with caplog.at_level(logging.WARNING, logger="PasswordDetect"):
            pd._create_detector()
        assert any(r.levelno == logging.WARNING for r in caplog.records)

    def test_unsupported_platform_logs_a_warning(self, monkeypatch, caplog):
        monkeypatch.setattr(sys, "platform", "freebsd")
        with caplog.at_level(logging.WARNING, logger="PasswordDetect"):
            pd._create_detector()
        assert any(r.levelno == logging.WARNING for r in caplog.records)


# A hidden password edit control owned by a child process. "pump" answers
# messages; "hang" never pumps, which is what a hung Resolve or Premiere
# looks like from our side of SendMessage.
_EDIT_OWNER_SCRIPT = r"""
import ctypes, sys, time
from ctypes import wintypes
user32 = ctypes.WinDLL("user32")
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
ES_PASSWORD = 0x0020
hwnd = user32.CreateWindowExW(0, "EDIT", None, ES_PASSWORD, 0, 0, 0, 0, None, None, None, None)
print(hwnd or 0, flush=True)
if sys.argv[1] == "hang":
    time.sleep(60)
else:
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 window messages")
class TestTheWin32ProbeNeverHangsTheKeyboard:
    """A hung foreground app must not hang the keyboard's UI thread.

    The probe runs on the UI thread. With a plain ``SendMessageW`` a hung
    target never answered, and Windows closed the keyboard as hung
    (AppHangXProcB1, blocked on Resolve, Acrobat and Premiere Pro).
    """

    @staticmethod
    def _edit_owner(mode: str):
        proc = subprocess.Popen(
            [sys.executable, "-c", _EDIT_OWNER_SCRIPT, mode],
            stdout=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,  # type: ignore[attr-defined]
        )
        assert proc.stdout is not None
        hwnd = int(proc.stdout.readline().strip() or 0)
        if not hwnd:
            proc.kill()
            pytest.fail("child process could not create its edit control")
        return proc, hwnd

    @staticmethod
    def _detector_focused_on(hwnd: int):
        """The real detector, with the foreground lookups pointed at ``hwnd``."""
        real = ctypes.windll.user32  # type: ignore[attr-defined]

        def gui_thread_info(_tid, info_ref):
            info_ref._obj.hwndFocus = hwnd
            return 1

        class _FocusedOn:
            GetForegroundWindow = staticmethod(lambda: hwnd)
            GetWindowThreadProcessId = staticmethod(lambda _h, _p: 1)
            GetGUIThreadInfo = staticmethod(gui_thread_info)

            def __getattr__(self, name):
                return getattr(real, name)

        det = pd._WindowsWin32Detector()
        det._user32 = _FocusedOn()
        return det

    def test_a_hung_target_answers_not_a_password_field_promptly(self):
        proc, hwnd = self._edit_owner("hang")
        try:
            det = self._detector_focused_on(hwnd)
            started = time.monotonic()
            assert det.check() is False
            assert time.monotonic() - started < 2.0
        finally:
            proc.kill()
            proc.wait()

    def test_a_responsive_password_field_is_still_detected(self):
        proc, hwnd = self._edit_owner("pump")
        try:
            assert self._detector_focused_on(hwnd).check() is True
        finally:
            proc.kill()
            proc.wait()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UI Automation")
class TestUIAStartsUnderQt:
    """UIA detection must start on the thread Qt has already claimed.

    Qt's Windows platform plugin initialises the UI thread as a
    single-threaded apartment, so a multithreaded ``CoInitializeEx``
    answers RPC_E_CHANGED_MODE. Treating that as failure kept every real
    launch on the Win32 fallback, which cannot see browser password fields.
    """

    @staticmethod
    def _in_thread(fn, apartment: int | None):
        """Run ``fn`` on a fresh thread whose COM state is set up first.

        ``apartment`` 2 is COINIT_APARTMENTTHREADED, the state Qt's Windows
        platform plugin leaves the UI thread in; None leaves COM untouched.
        """
        result: dict = {}

        def body():
            ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
            if apartment is not None:
                ole32.CoInitializeEx(None, apartment)
            try:
                result["value"] = fn()
            except BaseException as exc:  # noqa: BLE001 - re-raised on the test thread
                result["error"] = exc
            finally:
                if apartment is not None:
                    ole32.CoUninitialize()

        t = threading.Thread(target=body)
        t.start()
        t.join(30)
        if "error" in result:
            raise result["error"]
        return result["value"]

    @staticmethod
    def _read_timeouts(det) -> tuple[int, int]:
        values = []
        for slot in (pd._VT_GET_CONNECTION_TIMEOUT, pd._VT_GET_TRANSACTION_TIMEOUT):
            get = pd._vtable_func(
                det._automation, slot, ctypes.c_long, ctypes.POINTER(ctypes.c_ulong)
            )
            out = ctypes.c_ulong()
            assert get(det._automation, ctypes.byref(out)) == 0
            values.append(out.value)
        return values[0], values[1]

    def test_it_starts_on_a_single_threaded_apartment(self):
        def build():
            det = pd._WindowsUIADetector()
            try:
                return det.available, det._owns_com
            finally:
                det.close()

        available, owns_com = self._in_thread(build, apartment=2)
        assert available is True
        # Qt owns that apartment; closing the detector must not tear it down.
        assert owns_com is False

    def test_closing_leaves_the_apartment_it_did_not_open(self):
        def build_and_close():
            pd._WindowsUIADetector().close()
            ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
            # S_FALSE (1): COM is still initialised as an STA on this thread.
            hr = ole32.CoInitializeEx(None, 2)
            ole32.CoUninitialize()
            return hr

        assert self._in_thread(build_and_close, apartment=2) == 1

    def test_it_still_starts_where_nothing_initialised_com(self):
        def build():
            det = pd._WindowsUIADetector()
            try:
                return det.available
            finally:
                det.close()

        assert self._in_thread(build, apartment=None) is True

    def test_every_call_is_bounded_well_below_the_hang_threshold(self):
        def build():
            det = pd._WindowsUIADetector()
            try:
                return self._read_timeouts(det)
            finally:
                det.close()

        connection, transaction = self._in_thread(build, apartment=2)
        assert (connection, transaction) == (
            pd._UIA_CONNECTION_TIMEOUT_MS,
            pd._UIA_TRANSACTION_TIMEOUT_MS,
        )
        # UIA's defaults are 2000 and 20000 ms; Windows calls a window hung at 5 s.
        assert connection <= 500 and transaction <= 500

    def test_the_real_qt_platform_gets_uia(self):
        """End to end: a QGuiApplication on the real Windows platform, no window."""
        script = (
            "import sys\n"
            "from PySide6.QtGui import QGuiApplication\n"
            "app = QGuiApplication(['probe', '-platform', 'windows'])\n"
            "from src.platform import password_detect as pd\n"
            "print(pd._create_detector().__class__.__name__)\n"
        )
        env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
        out = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            creationflags=subprocess.CREATE_NO_WINDOW,  # type: ignore[attr-defined]
        )
        assert out.stdout.strip().splitlines()[-1] == "_WindowsUIADetector", out.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UI Automation")
class TestUIASkipsWhatCannotAnswer:
    """A hung foreground app, or our own window, is never asked."""

    @staticmethod
    def _foreground(monkeypatch, *, hung: bool, pid: int):
        def thread_process_id(_hwnd, pid_ref):
            pid_ref._obj.value = pid
            return 1

        fake = types.SimpleNamespace(
            GetForegroundWindow=lambda: 0x1234,
            IsHungAppWindow=lambda _hwnd: 1 if hung else 0,
            GetWindowThreadProcessId=thread_process_id,
        )
        monkeypatch.setattr(ctypes.windll, "user32", fake)  # type: ignore[attr-defined]

    @staticmethod
    def _uia_calls(monkeypatch) -> list:
        calls: list = []

        def spy(*args, **kwargs):
            calls.append(args)
            raise AssertionError("UIA was queried")

        monkeypatch.setattr(pd, "_vtable_func", spy)
        return calls

    @staticmethod
    def _armed_detector():
        det = pd._WindowsUIADetector.__new__(pd._WindowsUIADetector)
        det.available = True
        det._automation = ctypes.c_void_p(1)
        det._owns_com = False
        return det

    def test_a_hung_app_is_not_queried(self, monkeypatch):
        self._foreground(monkeypatch, hung=True, pid=os.getpid() + 1)
        calls = self._uia_calls(monkeypatch)
        det = self._armed_detector()
        assert det.check() is False
        assert det.focus_token() is None
        assert calls == []

    def test_our_own_window_is_not_queried(self, monkeypatch):
        self._foreground(monkeypatch, hung=False, pid=os.getpid())
        calls = self._uia_calls(monkeypatch)
        det = self._armed_detector()
        assert det.check() is False
        assert det.focus_token() is None
        assert calls == []

    def test_a_responsive_app_is_queried(self, monkeypatch):
        self._foreground(monkeypatch, hung=False, pid=os.getpid() + 1)
        calls = self._uia_calls(monkeypatch)
        self._armed_detector().check()
        assert calls != []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UI Automation")
class TestUIAStaysOutOfAudioHosts:
    """With an audio plugin host in front the probe makes no UIA call at all."""

    @staticmethod
    def _setup(
        monkeypatch,
        *,
        exe: str,
        win32_says: bool = False,
        hwnd: int = 0x1234,
        juce: bool = False,
    ):
        state = types.SimpleNamespace(
            hwnd=hwnd,
            exe=exe,
            exe_lookups=0,
            focused_calls=0,
            juce=juce,
            scans=0,
            now=100.0,
            focus_hwnd=0,
            exes={},
            juce_pids=set(),
            on_scan=None,
        )
        TestUIASkipsWhatCannotAnswer._foreground(monkeypatch, hung=False, pid=os.getpid() + 1)
        monkeypatch.setattr(ctypes.windll.user32, "GetForegroundWindow", lambda: state.hwnd)

        def thread_process_id(h, pid_ref):
            pid_ref._obj.value = 4000 + h
            return 1

        monkeypatch.setattr(ctypes.windll.user32, "GetWindowThreadProcessId", thread_process_id)

        def gui_thread_info(_tid, info_ref):
            info_ref._obj.hwndFocus = state.focus_hwnd or state.hwnd
            return 1

        monkeypatch.setattr(
            ctypes.windll.user32, "GetGUIThreadInfo", gui_thread_info, raising=False
        )

        def lookup(h):
            state.exe_lookups += 1
            return state.exes.get(h, state.exe)

        monkeypatch.setattr(pd, "owning_exe_name", lookup)

        def owns_juce(pid):
            state.scans += 1
            if state.on_scan is not None:
                hook, state.on_scan = state.on_scan, None
                hook()
            return state.juce or pid in state.juce_pids

        monkeypatch.setattr(pd, "process_owns_juce_window", owns_juce)
        monkeypatch.setattr(pd, "_monotonic", lambda: state.now)

        def vtable_func(_obj, index, *_sig):
            if index == 8:  # GetFocusedElement

                def get_focused(_self, element_ref):
                    state.focused_calls += 1
                    element_ref._obj.value = 1
                    return 0

                return get_focused
            return lambda *_args: 1  # every other call fails; the token stays None

        monkeypatch.setattr(pd, "_vtable_func", vtable_func)
        det = TestUIASkipsWhatCannotAnswer._armed_detector()
        det._win32_detector = types.SimpleNamespace(check=lambda: win32_says)
        return det, state

    def test_an_audio_host_is_never_asked(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="reaper.exe")
        assert det.read_focus() == (None, False)
        assert det.focus_token() is None
        assert state.focused_calls == 0

    def test_the_password_answer_there_is_the_win32_one(self, monkeypatch):
        det, _ = self._setup(monkeypatch, exe="ableton live 12 suite.exe", win32_says=True)
        assert det.check() is True
        det, _ = self._setup(monkeypatch, exe="ableton live 12 suite.exe", win32_says=False)
        assert det.check() is False

    def test_an_ordinary_app_is_still_asked(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="notepad.exe", win32_says=True)
        det.read_focus()
        assert state.focused_calls == 1
        assert det.check() is False  # the Win32 answer is not used here

    def test_an_unlisted_exe_with_a_juce_window_is_never_asked(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe", juce=True, win32_says=True)
        assert det.read_focus() == (None, True)
        assert state.focused_calls == 0

    def test_an_unlisted_exe_without_one_is_asked(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe", juce=False)
        det.read_focus()
        assert state.focused_calls == 1

    def test_the_scan_is_not_repeated_within_the_rescan_interval(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe")
        det.read_focus()
        state.now += pd._JUCE_RESCAN_S - 0.1
        det.read_focus()
        assert state.scans == 1
        state.now += 0.2
        det.read_focus()
        assert state.scans == 2

    def test_a_plugin_loaded_later_is_noticed_at_the_next_rescan(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe")
        det.read_focus()
        assert state.focused_calls == 1
        state.juce = True
        state.now += pd._JUCE_RESCAN_S + 0.1
        det.read_focus()
        assert state.focused_calls == 1  # not asked again

    def test_a_plugin_that_goes_away_is_noticed_at_the_next_rescan(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe", juce=True)
        det.read_focus()
        assert state.focused_calls == 0
        state.juce = False
        state.now += pd._JUCE_RESCAN_S + 0.1
        det.read_focus()
        assert state.focused_calls == 1

    def test_a_listed_exe_never_triggers_the_scan(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="reaper.exe")
        for _ in range(3):
            state.now += 10
            det.read_focus()
        assert state.scans == 0

    def test_a_foreign_plugin_in_the_tree_does_not_stop_the_host_being_asked(self, monkeypatch):
        # Focus is the host's own window; the plugin process owns a JUCE window elsewhere.
        det, state = self._setup(monkeypatch, exe="obs64.exe")
        state.juce_pids = {4000 + 0x9999}
        det.read_focus()
        assert state.focused_calls == 1

    def test_focus_inside_a_foreign_plugin_is_not_asked(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe", win32_says=True)
        state.juce_pids = {4000 + 0x9999}
        state.focus_hwnd = 0x9999
        assert det.read_focus() == (None, True)
        assert state.focused_calls == 0

    def test_moving_focus_out_of_the_plugin_is_asked_at_once(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe")
        state.juce_pids = {4000 + 0x9999}
        state.focus_hwnd = 0x9999
        det.read_focus()
        assert state.focused_calls == 0
        state.focus_hwnd = 0  # no clock advance: a new key re-classifies immediately
        det.read_focus()
        assert state.focused_calls == 1

    def test_moving_focus_into_the_plugin_is_seen_at_once(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe")
        state.juce_pids = {4000 + 0x9999}
        det.read_focus()
        assert state.focused_calls == 1
        state.focus_hwnd = 0x9999
        det.read_focus()
        assert state.focused_calls == 1

    def test_a_moved_read_answers_with_the_win32_check_not_a_blind_false(self, monkeypatch):
        # Host password field, then focus moves into a plugin's masked edit mid-scan.
        det, state = self._setup(monkeypatch, exe="obs64.exe", win32_says=True)
        state.juce_pids = {4000 + 0x9999}

        def focus_moves_in():
            state.focus_hwnd = 0x9999

        state.on_scan = focus_moves_in
        assert det.read_focus() == (None, True)
        assert state.focused_calls == 0

    def test_focus_leaving_a_foreign_process_mid_scan_still_gets_the_host_asked(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe", win32_says=True)
        state.focus_hwnd = 0x9999  # a foreign process with no JUCE window

        def focus_moves_out():
            state.focus_hwnd = 0

        state.on_scan = focus_moves_out
        det.read_focus()
        assert state.focused_calls == 1

    def test_a_state_that_keeps_moving_ends_in_the_win32_answer(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe", win32_says=True)

        classified = []
        real = det._foreground_is_audio_host

        def counting():
            classified.append(1)
            verdict = real()
            # Focus moves again right after every classification.
            state.focus_hwnd = 0x9999 if state.focus_hwnd == 0 else 0
            return verdict

        monkeypatch.setattr(det, "_foreground_is_audio_host", counting)
        assert det.read_focus() == (None, True)
        assert state.focused_calls == 0
        assert len(classified) == 3  # the first, plus at most two re-classifications

    def test_the_steady_cases_ask_once_for_an_app_and_never_for_a_host(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe")
        det.read_focus()
        assert state.focused_calls == 1
        det, state = self._setup(monkeypatch, exe="reaper.exe")
        det.read_focus()
        assert state.focused_calls == 0

    def test_focus_moving_into_a_plugin_during_the_scan_skips_that_read(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe", win32_says=True)
        state.juce_pids = {4000 + 0x9999}

        def focus_moves_in():
            state.focus_hwnd = 0x9999

        state.on_scan = focus_moves_in
        assert det.read_focus() == (None, True)  # the Win32 answer, not a blind False
        assert state.focused_calls == 0
        assert det.read_focus() == (None, True)  # the next read takes the Win32 path
        assert state.focused_calls == 0

    def test_focus_that_does_not_move_is_asked_once_per_read(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe")
        state.on_scan = lambda: None
        det.read_focus()
        assert state.focused_calls == 1
        det.read_focus()
        assert state.focused_calls == 2

    def test_focus_moving_out_of_a_plugin_during_the_scan_skips_that_read(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe")
        state.juce_pids = {4000 + 0x9999}
        state.focus_hwnd = 0x9999

        def focus_moves_out():
            state.focus_hwnd = 0

        state.on_scan = focus_moves_out
        det.read_focus()
        assert state.focused_calls == 0
        det.read_focus()
        assert state.focused_calls == 1

    def test_a_focus_owner_that_is_a_listed_exe_counts(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="obs64.exe")
        state.exes = {0x9999: "reaper.exe"}
        state.focus_hwnd = 0x9999
        det.read_focus()
        assert state.focused_calls == 0

    def test_the_exe_is_looked_up_once_per_foreground_window(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="reaper.exe")
        for _ in range(5):
            det.read_focus()
        assert state.exe_lookups == 1
        state.hwnd = 0x5678
        det.read_focus()
        assert state.exe_lookups == 2

    @pytest.mark.parametrize("exe", ["ilbridge.exe", "fl (scaled).exe"])
    def test_fl_studios_bridge_and_scaled_launcher_are_never_asked(self, monkeypatch, exe):
        # A bridged plugin can own the foreground window through ilbridge.exe.
        det, state = self._setup(monkeypatch, exe=exe)
        assert det.read_focus() == (None, False)
        assert state.focused_calls == 0

    def test_a_host_that_comes_to_the_front_during_the_check_is_not_asked(self, monkeypatch):
        # The verdict is for the window that was in front; the query would
        # answer for the one in front when it runs.
        det, state = self._setup(monkeypatch, exe="notepad.exe")
        real_lookup = pd.owning_exe_name

        def lookup_while_the_host_activates(hwnd):
            name = real_lookup(hwnd)
            state.hwnd = 0x9999  # Ableton Live takes the foreground here
            state.exes[0x9999] = "ableton live 12 suite.exe"
            return name

        monkeypatch.setattr(pd, "owning_exe_name", lookup_while_the_host_activates)
        assert det.read_focus() == (None, False)
        assert state.focused_calls == 0
        # The next read classifies the new window in its own right.
        state.exe = "ableton live 12 suite.exe"
        assert det.read_focus() == (None, False)
        assert state.focused_calls == 0

    def test_an_ordinary_app_that_stays_in_front_is_asked_after_the_recheck(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="notepad.exe")
        det.read_focus()
        det.read_focus()
        assert state.focused_calls == 2

    # A window that takes the foreground during the scan is judged for
    # reachability in its own right.  Regression: only the first window was
    # checked, so the retry asked a hung app (or our own window) and held the
    # probe's one thread for the UIA timeout while the next keystroke waited.

    _TAKES_OVER = 0x2222

    def _foreground_changes_during_the_scan(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="notepad.exe")
        state.on_scan = lambda: setattr(state, "hwnd", self._TAKES_OVER)
        return det, state

    def test_a_hung_window_that_takes_the_foreground_mid_scan_is_not_asked(self, monkeypatch):
        det, state = self._foreground_changes_during_the_scan(monkeypatch)
        monkeypatch.setattr(
            ctypes.windll.user32, "IsHungAppWindow", lambda h: int(h == self._TAKES_OVER)
        )
        assert det.read_focus() == (None, False)
        assert state.focused_calls == 0

    def test_our_own_window_taking_the_foreground_mid_scan_is_not_asked(self, monkeypatch):
        det, state = self._foreground_changes_during_the_scan(monkeypatch)
        others = ctypes.windll.user32.GetWindowThreadProcessId

        def thread_process_id(hwnd, pid_ref):
            if hwnd == self._TAKES_OVER:
                pid_ref._obj.value = os.getpid()
                return 1
            return others(hwnd, pid_ref)

        monkeypatch.setattr(ctypes.windll.user32, "GetWindowThreadProcessId", thread_process_id)
        assert det.read_focus() == (None, False)
        assert state.focused_calls == 0

    def test_a_responsive_window_that_takes_the_foreground_mid_scan_is_asked(self, monkeypatch):
        det, state = self._foreground_changes_during_the_scan(monkeypatch)
        det.read_focus()
        assert state.focused_calls == 1

    def test_a_window_that_hangs_on_the_second_move_is_not_asked_either(self, monkeypatch):
        det, state = self._setup(monkeypatch, exe="notepad.exe")
        hung = 0x3333

        def second_move():
            state.hwnd = hung

        def first_move():
            state.hwnd = self._TAKES_OVER
            state.on_scan = second_move

        state.on_scan = first_move
        monkeypatch.setattr(ctypes.windll.user32, "IsHungAppWindow", lambda h: int(h == hung))
        assert det.read_focus() == (None, False)
        assert state.focused_calls == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UI Automation")
class TestUIAReadsOnlyTheBool:
    """IsPassword is a 16-bit VARIANT_BOOL; the rest of the union is junk."""

    @staticmethod
    def _answer(monkeypatch, raw: int) -> bool:
        TestUIASkipsWhatCannotAnswer._foreground(monkeypatch, hung=False, pid=os.getpid() + 1)

        def vtable_func(_obj, index, *_sig):
            if index == 8:  # GetFocusedElement

                def get_focused(_self, element_ref):
                    element_ref._obj.value = 1
                    return 0

                return get_focused
            if index == 10:  # GetCurrentPropertyValue

                def get_prop(_self, _prop_id, variant_ref):
                    variant_ref._obj.vt = pd._VT_BOOL
                    variant_ref._obj.val = raw
                    return 0

                return get_prop
            return lambda *_args: 0  # Release

        monkeypatch.setattr(pd, "_vtable_func", vtable_func)
        return TestUIASkipsWhatCannotAnswer._armed_detector().check()

    def test_false_with_junk_above_the_bool_is_not_a_password_field(self, monkeypatch):
        # The value Explorer's XAML input sites returned on a real desktop.
        assert self._answer(monkeypatch, 0x00007FFA37780000) is False

    def test_variant_true_is_a_password_field(self, monkeypatch):
        assert self._answer(monkeypatch, 0xFFFF) is True

    def test_variant_true_with_junk_above_it_is_still_a_password_field(self, monkeypatch):
        assert self._answer(monkeypatch, 0x00007FFA3778FFFF) is True
