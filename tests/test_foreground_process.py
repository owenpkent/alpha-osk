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
