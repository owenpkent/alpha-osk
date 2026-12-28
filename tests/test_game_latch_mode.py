"""Tests for per-key game latch mode (owenpkent/alpha-osk#43).

Covers:
- Latch and unlatch for character keys (WASD) and special keys (arrows, space).
- Opposing-key auto-release (W<->S, A<->D, Up<->Down, Left<->Right) and call order.
- Release-all panic affordance, Esc clearing all latches, and latch-mode toggle off.
- Safety invariants: unconditional release on window-focus change, leaving game
  mode, keyboard hide, edit-mode entry, and app shutdown.
- Non-game-mode isolation so normal typing and study capture are unaffected.
- Platform synthesizer hold_key / release_key on Windows, Linux, and macOS.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

pytest.importorskip("PySide6")

from src import keyboard_bridge as kb  # noqa: E402
from src.keyboard_bridge import KeyboardBridge  # noqa: E402
from src.platform.linux import LinuxKeySynthesizer  # noqa: E402
from src.platform.macos import MacOSKeySynthesizer  # noqa: E402
from src.prediction.token_predictor import TokenPredictor  # noqa: E402
from src.snippets import SnippetStore  # noqa: E402


@pytest.fixture
def bridge(tmp_path: Path) -> KeyboardBridge:
    """Create a KeyboardBridge with a mocked synthesizer."""
    with patch("src.keyboard_bridge.create_key_synthesizer") as mock_factory:
        mock_synth = MagicMock()
        mock_synth.busy = False
        mock_synth.is_available.return_value = True
        mock_synth.backend_name.return_value = "MockSynth"
        mock_synth.hold_key.return_value = True
        mock_synth.take_undelivered.return_value = False
        mock_synth.take_nothing_delivered.return_value = False
        mock_synth.withholding_input.return_value = False
        mock_factory.return_value = mock_synth
        b = KeyboardBridge()
        b._foreground_timer.stop()
        b._password_timer.stop()
        b._synth = mock_synth
        b._snippets = SnippetStore(tmp_path / "snippets.json")
        b._snippets.load()
        b._predictor._ngram.tokens = TokenPredictor()
        return b


def _enable_game_latch(bridge: KeyboardBridge) -> None:
    bridge._game_auto_active = True
    bridge.setGameLatchMode(True)
    bridge._synth.reset_mock()


class TestGameLatchBasics:
    """Click to hold, click again to release, and multi-key combos."""

    def test_char_key_latch_and_unlatch(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)
        seen: list[list[str]] = []
        bridge.latchedKeysChanged.connect(seen.append)

        bridge.pressKey("w")
        bridge._synth.hold_key.assert_called_once_with("w")
        bridge._synth.release_key.assert_not_called()
        bridge._synth.send_key.assert_not_called()
        bridge._synth.send_text.assert_not_called()
        assert bridge.isKeyLatched("w")
        assert bridge.isKeyLatched("W")
        assert bridge.latchedKeys == ["w"]
        assert bridge._current_word == ""

        bridge.pressKey("w")
        bridge._synth.release_key.assert_called_once_with("w")
        assert not bridge.isKeyLatched("w")
        assert bridge.latchedKeys == []
        assert seen == [["w"], []]

    def test_special_keys_latch_and_unlatch(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)

        bridge.pressSpecialKey("up")
        bridge._synth.hold_key.assert_called_once_with("Up")
        assert bridge.isKeyLatched("up")

        bridge.pressSpecialKey("space")
        bridge._synth.hold_key.assert_any_call("space")
        assert bridge.latchedKeys == ["space", "up"]

        bridge.pressSpecialKey("up")
        bridge._synth.release_key.assert_called_once_with("Up")
        assert bridge.latchedKeys == ["space"]

        bridge.pressSpecialKey("space")
        bridge._synth.release_key.assert_any_call("space")
        assert bridge.latchedKeys == []

    def test_non_opposing_keys_can_latch_together(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)

        bridge.pressKey("w")
        bridge.pressKey("a")
        bridge.pressSpecialKey("space")

        assert bridge.latchedKeys == ["a", "space", "w"]
        bridge._synth.release_key.assert_not_called()

    def test_latch_releases_sticky_modifiers(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)
        bridge.toggleShift()
        assert bridge._shift_active
        bridge._synth.reset_mock()

        bridge.pressKey("w")
        bridge._synth.hold_key.assert_called_once_with("w")
        bridge._synth.release_modifier.assert_called_once_with("shift")
        assert not bridge._shift_active


class TestOpposingKeyRelease:
    """Clicking an opposing latched key releases the opposite key first."""

    @pytest.mark.parametrize(
        ("first_key", "second_key", "is_special", "first_synth", "second_synth"),
        [
            ("w", "s", False, "w", "s"),
            ("s", "w", False, "s", "w"),
            ("a", "d", False, "a", "d"),
            ("d", "a", False, "d", "a"),
            ("up", "down", True, "Up", "Down"),
            ("down", "up", True, "Down", "Up"),
            ("left", "right", True, "Left", "Right"),
            ("right", "left", True, "Right", "Left"),
        ],
    )
    def test_opposing_pair_releases_before_holding(
        self,
        bridge: KeyboardBridge,
        first_key: str,
        second_key: str,
        is_special: bool,
        first_synth: str,
        second_synth: str,
    ) -> None:
        _enable_game_latch(bridge)
        press = bridge.pressSpecialKey if is_special else bridge.pressKey

        press(first_key)
        assert bridge.latchedKeys == [first_key]
        bridge._synth.reset_mock()

        press(second_key)
        assert bridge.latchedKeys == [second_key]
        assert not bridge.isKeyLatched(first_key)
        assert bridge.isKeyLatched(second_key)

        # Verify strict ordering: release opposite FIRST, then hold new key.
        key_calls = [c for c in bridge._synth.mock_calls if c[0] in ("hold_key", "release_key")]
        assert key_calls == [
            call.release_key(first_synth),
            call.hold_key(second_synth),
        ]


class TestPanicReleaseAndSafetyInvariants:
    """No latched key can ever stay stranded across panic, Esc, focus, hide, or exit."""

    def test_release_all_panic_clears_every_key(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)
        bridge.pressKey("w")
        bridge.pressKey("d")
        bridge.pressSpecialKey("up")
        bridge._synth.reset_mock()

        seen: list[list[str]] = []
        bridge.latchedKeysChanged.connect(seen.append)

        bridge.releaseAllLatchedKeys()
        released = {c.args[0] for c in bridge._synth.release_key.call_args_list}
        assert released == {"w", "d", "Up"}
        assert bridge.latchedKeys == []
        assert seen == [[]]

        # Calling again when empty is a no-op.
        bridge._synth.reset_mock()
        bridge.releaseAllLatchedKeys()
        bridge._synth.release_key.assert_not_called()

    def test_escape_clears_all_latches_and_sends_escape(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)
        bridge.pressKey("w")
        bridge.pressKey("a")
        bridge._synth.reset_mock()

        bridge.pressSpecialKey("escape")
        released = {c.args[0] for c in bridge._synth.release_key.call_args_list}
        assert released == {"w", "a"}
        assert bridge.latchedKeys == []
        bridge._synth.send_key.assert_called_once()
        assert bridge._synth.send_key.call_args.args[0] == "Escape"

    def test_turning_latch_mode_off_releases_all(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)
        bridge.pressKey("w")
        bridge._synth.reset_mock()

        bridge.toggleGameLatchMode()
        assert not bridge.gameLatchMode
        bridge._synth.release_key.assert_called_once_with("w")
        assert bridge.latchedKeys == []

    def test_window_focus_change_releases_all(
        self, bridge: KeyboardBridge, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _enable_game_latch(bridge)
        bridge._last_foreground_hwnd = 100
        bridge.pressKey("w")
        bridge.pressSpecialKey("up")
        bridge._synth.reset_mock()

        monkeypatch.setattr(bridge, "_get_foreground_window_id", lambda: 200)
        monkeypatch.setattr(bridge, "_focus_token_for", lambda hwnd: (None, 0.0))
        monkeypatch.setattr(bridge, "_check_caret_moved", lambda switched: None)
        monkeypatch.setattr(bridge, "_update_compat_auto", lambda hwnd: None)
        monkeypatch.setattr(bridge, "_update_game_auto", lambda hwnd: None)

        bridge._check_foreground_window()
        released = {c.args[0] for c in bridge._synth.release_key.call_args_list}
        assert released == {"w", "Up"}
        assert bridge.latchedKeys == []

    def test_leaving_game_mode_releases_all_and_emits_signal(
        self, bridge: KeyboardBridge, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _enable_game_latch(bridge)
        bridge.pressKey("w")
        bridge._synth.reset_mock()

        seen_mode: list[bool] = []
        bridge.gameModeActiveChanged.connect(seen_mode.append)
        monkeypatch.setattr(kb, "_window_is_game", lambda hwnd: False)

        bridge._update_game_auto(999)
        bridge._synth.release_key.assert_called_once_with("w")
        assert bridge.latchedKeys == []
        assert not bridge.gameModeActive
        assert seen_mode == [False]

    def test_keyboard_hide_releases_all(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)
        bridge.pressKey("w")
        bridge.pressKey("d")
        bridge._synth.reset_mock()

        bridge.onKeyboardHidden()
        released = {c.args[0] for c in bridge._synth.release_key.call_args_list}
        assert released == {"w", "d"}
        assert bridge.latchedKeys == []

    def test_edit_mode_entry_releases_all(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)
        bridge.pressKey("w")
        bridge._synth.reset_mock()

        bridge.beginEditSession("snippets")
        bridge._synth.release_key.assert_called_once_with("w")
        assert bridge.latchedKeys == []

    def test_shutdown_releases_all(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)
        bridge.pressKey("w")
        bridge.pressSpecialKey("space")
        bridge._synth.reset_mock()

        bridge.shutdown()
        released = {c.args[0] for c in bridge._synth.release_key.call_args_list}
        assert released == {"w", "space"}
        assert bridge.latchedKeys == []

    def test_release_all_continues_if_one_key_raises(
        self, bridge: KeyboardBridge, caplog: pytest.LogCaptureFixture
    ) -> None:
        _enable_game_latch(bridge)
        bridge.pressKey("w")
        bridge.pressKey("a")
        bridge._synth.reset_mock()

        def _flaky_release(key_name: str) -> None:
            if key_name == "w":
                raise RuntimeError("transient send error")

        bridge._synth.release_key.side_effect = _flaky_release

        with caplog.at_level("WARNING"):
            bridge.releaseAllLatchedKeys()
        # "a" was released cleanly; "w" stays tracked so a retry/shutdown can try again.
        assert bridge.latchedKeys == ["w"]
        # Privacy invariant: key names must never appear in WARNING+ logs.
        assert all("'w'" not in rec.getMessage() for rec in caplog.records)

    def test_noop_hold_key_does_not_track_latch(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)
        bridge._synth.hold_key.return_value = False
        seen: list[list[str]] = []
        bridge.latchedKeysChanged.connect(seen.append)

        bridge.pressKey("w")
        bridge._synth.hold_key.assert_called_once_with("w")
        assert bridge.latchedKeys == []
        assert not bridge.isKeyLatched("w")
        assert seen == []


class TestNonGameModeIsolation:
    """Normal typing and non-latch game mode remain completely unaffected."""

    def test_normal_typing_unaffected_even_if_latch_toggle_is_on(
        self, bridge: KeyboardBridge
    ) -> None:
        bridge._game_auto_active = False
        bridge.setGameLatchMode(True)
        bridge._synth.reset_mock()

        bridge.pressKey("w")
        bridge._synth.hold_key.assert_not_called()
        bridge._synth.send_text.assert_called_once_with("w")
        assert bridge.latchedKeys == []

        bridge.pressSpecialKey("up")
        bridge._synth.hold_key.assert_not_called()
        bridge._synth.send_key.assert_called_once()
        assert bridge.latchedKeys == []

    def test_game_mode_without_latch_uses_timed_hold(self, bridge: KeyboardBridge) -> None:
        bridge._game_auto_active = True
        bridge.setGameLatchMode(False)
        bridge._synth.reset_mock()

        bridge.pressKey("w")
        bridge._synth.hold_key.assert_not_called()
        bridge._synth.send_key.assert_called_once()
        _, kwargs = bridge._synth.send_key.call_args
        assert kwargs.get("hold_seconds", 0.0) > 0.0
        assert bridge.latchedKeys == []

    def test_study_mode_gates_game_latch_off(self, bridge: KeyboardBridge) -> None:
        _enable_game_latch(bridge)
        bridge._study_synth = MagicMock()
        assert not bridge._in_game_mode()

        bridge.pressKey("w")
        bridge._synth.hold_key.assert_not_called()
        assert bridge.latchedKeys == []


class TestPlatformHoldReleaseKey:
    """Verify hold_key and release_key across Windows, Linux, and macOS backends."""

    @pytest.mark.skipif(sys.platform != "win32", reason="WindowsKeySynthesizer is win32-only")
    def test_windows_hold_and_release_key_scancode(self, caplog: pytest.LogCaptureFixture) -> None:
        import ctypes

        from src.platform.windows import KEYEVENTF_KEYUP, WindowsKeySynthesizer

        synth = WindowsKeySynthesizer.__new__(WindowsKeySynthesizer)
        synth._user32 = ctypes.windll.user32
        sent_batches: list[list[object]] = []
        synth._inject = lambda units, **kw: sent_batches.extend(units)  # type: ignore[method-assign]

        assert synth.hold_key("w") is True
        synth.release_key("w")
        assert synth.hold_key("Up") is True
        synth.release_key("Up")
        # Win key must never be held.
        assert synth.hold_key("win") is False
        synth.release_key("win")
        with caplog.at_level("WARNING"):
            assert synth.hold_key("nonexistent_key_xyz") is False
        assert all("nonexistent_key_xyz" not in rec.getMessage() for rec in caplog.records)

        assert len(sent_batches) == 4
        # Each unit is _atomic([event]) -> [[event]]
        down_w = sent_batches[0][0][0]  # type: ignore[index]
        up_w = sent_batches[1][0][0]  # type: ignore[index]
        assert (down_w._input.ki.dwFlags & KEYEVENTF_KEYUP) == 0
        assert (up_w._input.ki.dwFlags & KEYEVENTF_KEYUP) != 0

    def test_linux_xdotool_hold_and_release_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[list[str]] = []

        def _fake_run(argv, **kw):
            calls.append(list(argv))
            return MagicMock(returncode=0)

        monkeypatch.setattr("src.platform.linux._run", _fake_run)

        synth = LinuxKeySynthesizer.__new__(LinuxKeySynthesizer)
        synth._tool = "xdotool"
        assert synth.hold_key("w") is True
        synth.release_key("w")
        assert synth.hold_key("Up") is True
        synth.release_key("Up")
        assert synth.hold_key("win") is False

        assert calls == [
            ["xdotool", "keydown", "w"],
            ["xdotool", "keyup", "w"],
            ["xdotool", "keydown", "Up"],
            ["xdotool", "keyup", "Up"],
        ]

    def test_linux_ydotool_raw_hold_and_release_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[list[str]] = []

        def _fake_run(argv, **kw):
            calls.append(list(argv))
            return MagicMock(returncode=0)

        monkeypatch.setattr("src.platform.linux._run", _fake_run)

        synth = LinuxKeySynthesizer.__new__(LinuxKeySynthesizer)
        synth._tool = "ydotool"
        synth._ydotool_mode = lambda: "raw"  # type: ignore[method-assign]
        assert synth.hold_key("w") is True
        synth.release_key("w")

        assert calls == [
            ["ydotool", "key", "17:1"],
            ["ydotool", "key", "17:0"],
        ]

        # ydotool 0.1.x (non-raw) cannot hold arbitrary keys and returns False.
        synth._ydotool_mode = lambda: "named"  # type: ignore[method-assign]
        assert synth.hold_key("w") is False

    def test_macos_hold_and_release_key(self, caplog: pytest.LogCaptureFixture) -> None:
        synth = MacOSKeySynthesizer.__new__(MacOSKeySynthesizer)
        synth._available = True
        posted: list[tuple[int, bool]] = []
        synth._post_modifier = lambda kc, key_down: posted.append((kc, key_down))  # type: ignore[method-assign]

        assert synth.hold_key("w") is True
        synth.release_key("w")
        assert synth.hold_key("Up") is True
        synth.release_key("Up")
        with caplog.at_level("WARNING"):
            assert synth.hold_key("nonexistent_key_xyz") is False
        assert all("nonexistent_key_xyz" not in rec.getMessage() for rec in caplog.records)

        assert len(posted) == 4
        assert posted[0][1] is True
        assert posted[1][1] is False
        assert posted[0][0] == posted[1][0]
        assert posted[2][1] is True
        assert posted[3][1] is False
        assert posted[2][0] == posted[3][0]
