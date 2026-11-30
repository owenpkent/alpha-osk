"""The Qt platform theme default that keeps Wayland from aborting (issue #276).

On Ubuntu 26.04 GNOME, Qt's Wayland platform with the default theme dies at
start with ``GLib-GIO-ERROR`` (the xsettings schema lost its ``antialiasing``
key), before any window or log line.  ``generic`` starts; ``xcb`` and
``offscreen`` were never affected and keep GTK's native dialogs.
"""

from __future__ import annotations

import pytest

from src import keyboard_app
from src.platform import qt_platform_theme_default


@pytest.mark.parametrize(
    "environ",
    [
        {"QT_QPA_PLATFORM": "wayland"},
        {"QT_QPA_PLATFORM": "wayland-egl"},
        {"QT_QPA_PLATFORM": "wayland;xcb"},
        {"QT_QPA_PLATFORM": " Wayland "},
        {"QT_QPA_PLATFORM": "", "WAYLAND_DISPLAY": "wayland-0"},
        {"WAYLAND_DISPLAY": "wayland-0"},
        {"QT_QPA_PLATFORM": "wayland", "QT_QPA_PLATFORMTHEME": ""},
    ],
)
def test_wayland_with_no_theme_gets_generic(environ):
    assert qt_platform_theme_default(environ, "linux") == "generic"


@pytest.mark.parametrize(
    "environ",
    [
        {"QT_QPA_PLATFORM": "xcb", "WAYLAND_DISPLAY": "wayland-0"},
        {"QT_QPA_PLATFORM": "xcb;wayland"},
        {"QT_QPA_PLATFORM": "offscreen", "WAYLAND_DISPLAY": "wayland-0"},
        {"QT_QPA_PLATFORM": ""},
        {},
    ],
    ids=["xcb-on-a-wayland-desktop", "xcb-first", "offscreen", "empty-no-wayland", "nothing"],
)
def test_other_platforms_keep_the_default_theme(environ):
    # xcb starts with the GTK theme on 26.04 and keeps native file dialogs.
    assert qt_platform_theme_default(environ, "linux") is None


def test_a_theme_already_chosen_is_kept():
    environ = {"QT_QPA_PLATFORM": "wayland", "QT_QPA_PLATFORMTHEME": "kde"}
    assert qt_platform_theme_default(environ, "linux") is None


@pytest.mark.parametrize("platform", ["windows", "macos"])
def test_only_linux_is_touched(platform):
    environ = {"QT_QPA_PLATFORM": "wayland", "WAYLAND_DISPLAY": "wayland-0"}
    assert qt_platform_theme_default(environ, platform) is None


class TestTheAppAppliesItBeforeQtStarts:
    @pytest.fixture
    def linux(self, monkeypatch):
        monkeypatch.setattr(keyboard_app, "CURRENT_PLATFORM", "linux")
        monkeypatch.delenv("QT_QPA_PLATFORMTHEME", raising=False)
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        return monkeypatch

    def test_a_wayland_override_gets_generic(self, linux):
        linux.setenv("QT_QPA_PLATFORM", "wayland")
        keyboard_app._setup_platform_env()
        import os

        assert os.environ["QT_QPA_PLATFORMTHEME"] == "generic"

    def test_the_xcb_default_leaves_the_theme_alone(self, linux):
        linux.delenv("QT_QPA_PLATFORM", raising=False)
        keyboard_app._setup_platform_env()
        import os

        assert os.environ["QT_QPA_PLATFORM"] == "xcb"
        assert "QT_QPA_PLATFORMTHEME" not in os.environ
