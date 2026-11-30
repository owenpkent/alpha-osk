"""The Qt platform theme default that keeps Wayland from aborting (issue #276).

On Ubuntu 26.04 GNOME, Qt's Wayland platform with the default theme dies at
start with ``GLib-GIO-ERROR`` (the xsettings schema lost its ``antialiasing``
key), before any window or log line.  ``generic`` starts; ``xcb`` and
``offscreen`` were never affected and keep GTK's native dialogs.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from src import keyboard_app
from src.platform import qt_platform_theme_default

_QT_KEYS = ("QT_QPA_PLATFORM", "QT_QPA_PLATFORMTHEME")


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
        # Qt falls through a list when an entry cannot start: xcb with no
        # XWayland lands on Wayland.
        {"QT_QPA_PLATFORM": "xcb;wayland"},
        {"QT_QPA_PLATFORM": "offscreen;wayland-egl"},
        # No platform named: Qt prefers Wayland in a Wayland session even
        # without WAYLAND_DISPLAY, and libwayland tries wayland-0.
        {"XDG_SESSION_TYPE": "wayland"},
        {"QT_QPA_PLATFORM": "", "XDG_SESSION_TYPE": "Wayland"},
    ],
)
def test_anything_that_may_end_on_wayland_gets_generic(environ):
    assert qt_platform_theme_default(environ, "linux") == "generic"


@pytest.mark.parametrize(
    "environ",
    [
        {"QT_QPA_PLATFORM": "xcb", "WAYLAND_DISPLAY": "wayland-0"},
        {"QT_QPA_PLATFORM": "xcb", "XDG_SESSION_TYPE": "wayland"},
        {"QT_QPA_PLATFORM": "offscreen", "WAYLAND_DISPLAY": "wayland-0"},
        {"QT_QPA_PLATFORM": "xcb;offscreen"},
        {"QT_QPA_PLATFORM": ""},
        {"XDG_SESSION_TYPE": "x11"},
        {},
    ],
    ids=[
        "xcb-on-wayland",
        "xcb-in-session",
        "offscreen",
        "no-wayland-list",
        "empty",
        "x11",
        "nothing",
    ],
)
def test_other_platforms_keep_the_default_theme(environ):
    # xcb starts with the GTK theme on 26.04 and keeps native file dialogs.
    assert qt_platform_theme_default(environ, "linux") is None


class TestTheCommandLineWins:
    """Qt's ``-platform`` argument beats ``QT_QPA_PLATFORM`` (qtbase 6.11.1)."""

    @pytest.mark.parametrize(
        "argv",
        [
            ["alpha-osk", "-platform", "wayland"],
            ["alpha-osk", "--platform", "wayland"],
            ["alpha-osk", "-platform", "xcb", "-platform", "wayland"],
        ],
    )
    def test_a_wayland_argument_over_the_xcb_default(self, argv):
        environ = {"QT_QPA_PLATFORM": "xcb"}
        assert qt_platform_theme_default(environ, "linux", argv) == "generic"

    def test_an_xcb_argument_over_a_wayland_environment(self):
        environ = {"QT_QPA_PLATFORM": "wayland", "WAYLAND_DISPLAY": "wayland-0"}
        argv = ["alpha-osk", "-platform", "xcb"]
        assert qt_platform_theme_default(environ, "linux", argv) is None

    def test_a_dangling_flag_is_not_an_answer(self):
        assert (
            qt_platform_theme_default({"QT_QPA_PLATFORM": "xcb"}, "linux", ["x", "-platform"])
            is None
        )


def test_a_theme_already_chosen_is_kept():
    environ = {"QT_QPA_PLATFORM": "wayland", "QT_QPA_PLATFORMTHEME": "kde"}
    assert qt_platform_theme_default(environ, "linux", ["x", "-platform", "wayland"]) is None


@pytest.mark.parametrize("platform", ["windows", "macos"])
def test_only_linux_is_touched(platform):
    environ = {"QT_QPA_PLATFORM": "wayland", "WAYLAND_DISPLAY": "wayland-0"}
    assert qt_platform_theme_default(environ, platform) is None


class TestTheAppAppliesItBeforeQtStarts:
    """Runs the real ``_setup_platform_env``, which writes ``os.environ``.

    ``monkeypatch.delenv`` of an absent key records nothing, so it cannot
    undo those writes; a leaked ``xcb`` stopped the next test's
    ``QGuiApplication`` on Windows.  Every test runs inside
    ``patch.dict(os.environ)``, and teardown checks the keys are back.
    """

    @pytest.fixture
    def linux(self, monkeypatch):
        before = {k: os.environ.get(k) for k in _QT_KEYS}
        monkeypatch.setattr(keyboard_app, "CURRENT_PLATFORM", "linux")
        with patch.dict(os.environ):
            for key in (*_QT_KEYS, "XDG_SESSION_TYPE"):
                os.environ.pop(key, None)
            os.environ["WAYLAND_DISPLAY"] = "wayland-0"
            yield
        assert {k: os.environ.get(k) for k in _QT_KEYS} == before

    def test_a_wayland_override_gets_generic(self, linux):
        os.environ["QT_QPA_PLATFORM"] = "wayland"
        keyboard_app._setup_platform_env()
        assert os.environ["QT_QPA_PLATFORMTHEME"] == "generic"

    def test_the_xcb_default_leaves_the_theme_alone(self, linux):
        keyboard_app._setup_platform_env()
        assert os.environ["QT_QPA_PLATFORM"] == "xcb"
        assert "QT_QPA_PLATFORMTHEME" not in os.environ

    def test_a_platform_argument_is_honoured(self, linux):
        keyboard_app._setup_platform_env(["alpha-osk", "-platform", "wayland"])
        assert os.environ["QT_QPA_PLATFORM"] == "xcb"  # the argument still wins in Qt
        assert os.environ["QT_QPA_PLATFORMTHEME"] == "generic"
