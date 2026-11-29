"""Exe-name classification for the foreground app (no Windows needed)."""

from __future__ import annotations

import sys

import pytest

from src.platform import foreground_process as fp
from src.platform.foreground_process import (
    is_audio_host_exe,
    owning_exe_name,
    owns_juce_window,
    process_owns_juce_window,
)


@pytest.mark.parametrize(
    "name",
    [
        "Ableton Live 12 Suite.exe",
        "ableton live 11 standard.exe",
        "reaper.exe",
        "REAPER.EXE",
        "FL64.exe",
        "FL64 (scaled).exe",
        "FL.exe",
        "FL (scaled).exe",
        "ilbridge.exe",
        "Bitwig Studio.exe",
        "BitwigPluginHost-X64-SSE41.exe",
        "Cubase14.exe",
        "Nuendo13.exe",
        "Studio One.exe",
        "ProTools.exe",
    ],
)
def test_audio_hosts_are_recognised(name):
    assert is_audio_host_exe(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "ableton.exe",
        "grim reaper.exe",
        "reaper-notes.exe",
        "flux.exe",
        "fl-helper.exe",
        "chrome.exe",
        "notepad.exe",
        "studio.exe",
        "",
        None,
    ],
)
def test_near_misses_are_not_audio_hosts(name):
    assert is_audio_host_exe(name) is False


def test_no_window_has_no_exe():
    assert owning_exe_name(0) is None


class TestJuceWindowClass:
    def test_a_juce_class_owned_by_the_pid_is_found(self):
        assert owns_juce_window([(7, "Chrome_WidgetWin_1"), (7, "JUCE_1a2b3c4d5e")], 7) is True

    def test_the_same_class_owned_by_another_pid_is_not(self):
        assert owns_juce_window([(8, "JUCE_1a2b3c4d5e")], 7) is False

    @pytest.mark.parametrize("name", ["JUCEWindow", "juce_1a2b", "MyJUCE_1", "", "JUCE"])
    def test_near_misses_do_not_match(self, name):
        assert owns_juce_window([(7, name)], 7) is False

    def test_a_child_window_counts(self):
        # Top-level and child windows reach the helper the same way.
        assert owns_juce_window(iter([(7, "Host"), (7, "JUCE_ff00")]), 7) is True

    def test_pid_zero_is_never_a_match(self):
        assert process_owns_juce_window(0) is False
        assert owns_juce_window([(0, "JUCE_1")], 0) is False

    def test_off_windows_is_false(self, monkeypatch):
        monkeypatch.setattr(fp, "_is_windows", lambda: False)
        assert process_owns_juce_window(1234) is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows enumeration")
def test_the_real_enumeration_runs_against_this_process():
    import os

    assert isinstance(process_owns_juce_window(os.getpid()), bool)
    # A second call reuses the same objects.
    assert isinstance(process_owns_juce_window(os.getpid()), bool)


class _FakeUser32:
    """A window tree: ``{hwnd: (pid, class, [child hwnds])}``, top-level ones in ``tops``."""

    def __init__(self, tree, tops):
        self.tree, self.tops = tree, tops

    def GetWindowThreadProcessId(self, hwnd, pid_ref):  # noqa: N802
        pid_ref._obj.value = self.tree[hwnd][0]
        return 1

    def GetClassNameW(self, hwnd, buf, _size):  # noqa: N802
        buf.value = self.tree[hwnd][1]
        return len(buf.value) or 1

    def EnumWindows(self, cb, lparam):  # noqa: N802
        for hwnd in self.tops:
            if not cb(hwnd, lparam):
                break
        return 1

    def EnumChildWindows(self, parent, cb, lparam):  # noqa: N802
        stack = list(self.tree[parent][2])
        while stack:
            hwnd = stack.pop(0)
            if not cb(hwnd, lparam):
                break
            stack.extend(self.tree[hwnd][2])
        return 1


class TestScannerPidAwareness:
    A, B = 100, 200

    def _scanner(self, tree, tops):
        return fp._JuceScanner(_FakeUser32(tree, tops))

    def test_a_child_owned_by_another_process_does_not_count(self):
        tree = {1: (self.A, "Host", [2]), 2: (self.B, "JUCE_1a2b", [])}
        scanner = self._scanner(tree, [1])
        assert scanner.scan(self.A) is False

    def test_the_foreign_owner_with_no_top_level_window_is_false(self):
        # B owns no top-level window here, and the scan only descends from the target's own.
        tree = {1: (self.A, "Host", [2]), 2: (self.B, "JUCE_1a2b", [])}
        assert self._scanner(tree, [1]).scan(self.B) is False

    def test_the_foreign_owner_with_its_own_hidden_top_level_window_is_true(self):
        # Every JUCE module instance makes one, so a real bridged plugin process has it.
        tree = {
            1: (self.A, "Host", [2]),
            2: (self.B, "JUCE_1a2b", []),
            3: (self.B, "JUCE_ff00", []),
        }
        assert self._scanner(tree, [1, 3]).scan(self.B) is True

    def test_a_child_owned_by_the_target_counts(self):
        tree = {1: (self.A, "Host", [2]), 2: (self.A, "Pane", [3]), 3: (self.A, "JUCE_1a2b", [])}
        assert self._scanner(tree, [1]).scan(self.A) is True

    def test_a_top_level_juce_window_of_the_target_counts(self):
        assert self._scanner({1: (self.A, "JUCE_9", [])}, [1]).scan(self.A) is True

    def test_a_scan_is_repeatable(self):
        scanner = self._scanner({1: (self.A, "Host", [])}, [1])
        assert scanner.scan(self.A) is False
        assert scanner.scan(self.A) is False
