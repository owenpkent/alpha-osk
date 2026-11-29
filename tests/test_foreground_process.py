"""Exe-name classification for the foreground app (no Windows needed)."""

from __future__ import annotations

import pytest

from src.platform.foreground_process import is_audio_host_exe, owning_exe_name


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
