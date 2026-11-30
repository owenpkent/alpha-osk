"""The bridge drops its typing context when the synthesizer says input was lost.

Regression: ydotool withheld an ``h`` behind a stuck modifier, the bridge
kept ``h`` in ``_current_word`` as though it had arrived, the ``i`` after it
did arrive, and the ``history`` pill then typed only ``story`` after the lone
``i``.  The send methods return nothing, so the synthesizer reports a lost
send through ``take_undelivered`` and the bridge settles the context before
the next keystroke (and on a zero timer if none comes).

Every case types into ``tests/fake_os_keyboard.FakeOSKeyboard`` (a subclass
that can lose sends) and reads the editor's text from it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator, Tuple
from unittest.mock import patch

import pytest

from src.keyboard_bridge import KeyboardBridge
from src.prediction.token_predictor import TokenPredictor
from src.snippets import SnippetStore
from tests.fake_os_keyboard import FakeOSKeyboard


class DroppingKeyboard(FakeOSKeyboard):
    """A fake OS that loses the next ``drop_next`` sends and reports it once."""

    def __init__(self) -> None:
        super().__init__()
        self.drop_next = 0
        self._lost = False

    def _drops(self) -> bool:
        if self.drop_next > 0:
            self.drop_next -= 1
            self._lost = True
            return True
        return False

    def send_key(self, key_name, modifiers=None, hold_seconds=0.0):
        if not self._drops():
            super().send_key(key_name, modifiers, hold_seconds)

    def send_text(self, text):
        if not self._drops():
            super().send_text(text)

    def replace_text(self, backspace_count, text):
        if not self._drops():
            super().replace_text(backspace_count, text)

    def take_undelivered(self) -> bool:
        lost, self._lost = self._lost, False
        return lost


@pytest.fixture
def qapp():
    """A ``QGuiApplication`` under the test settings scope, for the zero timer."""
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtGui import QGuiApplication

    from tests.qt_settings_scope import TEST_APP, TEST_ORG

    app = QGuiApplication.instance()
    if app is None:
        QCoreApplication.setOrganizationName(TEST_ORG)
        QCoreApplication.setApplicationName(TEST_APP)
        app = QGuiApplication([])
    assert QCoreApplication.organizationName() == TEST_ORG
    return app


@pytest.fixture
def rig(tmp_path: Path, qapp) -> Iterator[Tuple[KeyboardBridge, DroppingKeyboard]]:
    """A real bridge typing into the dropping fake, isolated from the developer's data.

    The snippet store is swapped before anything can write to it (the default
    one is the developer's own) and the token store is emptied so one saved
    address cannot outrank the words under test.
    """
    fake = DroppingKeyboard()
    with patch("src.keyboard_bridge.create_key_synthesizer", return_value=fake):
        bridge = KeyboardBridge()
    snippets_file = tmp_path / "snippets.json"
    snippets_file.write_text(json.dumps({"snippets": []}), encoding="utf-8")
    bridge._snippets = SnippetStore(snippets_file)
    bridge._snippets.load()
    bridge._predictor._ngram.tokens = TokenPredictor()
    fake.clear_log()
    try:
        yield bridge, fake
    finally:
        bridge.shutdown()


def _settle_events() -> None:
    from PySide6.QtCore import QCoreApplication

    for _ in range(5):
        QCoreApplication.processEvents()


def _type(bridge: KeyboardBridge, text: str) -> None:
    for ch in text:
        if ch == " ":
            bridge.pressSpecialKey("space")
        else:
            bridge.pressKey(ch)


class TestALostKeystrokeDoesNotStayInTheTypedWord:
    def test_the_prefix_after_a_lost_letter_is_what_is_on_screen(self, rig):
        bridge, fake = rig
        fake.drop_next = 1
        bridge.pressKey("h")
        bridge.pressKey("i")
        assert fake.text == "i"
        assert bridge._current_word == "i"

    def test_a_pill_after_a_lost_letter_completes_the_word_on_screen(self, rig):
        bridge, fake = rig
        fake.drop_next = 1
        bridge.pressKey("h")
        bridge.pressKey("i")
        bridge.pressPrediction("is")
        assert fake.text == "is "

    def test_a_pill_tapped_right_after_the_loss_types_the_whole_word(self, rig):
        bridge, fake = rig
        fake.drop_next = 1
        bridge.pressKey("h")
        bridge.pressPrediction("history")
        assert fake.text == "history "

    def test_with_nothing_lost_the_prefix_is_kept(self, rig):
        bridge, fake = rig
        bridge.pressKey("h")
        bridge.pressKey("i")
        assert fake.text == "hi"
        assert bridge._current_word == "hi"

    def test_the_context_is_dropped_by_the_timer_without_another_keystroke(self, rig):
        bridge, fake = rig
        fake.drop_next = 1
        bridge.pressKey("h")
        _settle_events()
        assert bridge._current_word == ""

    def test_with_nothing_lost_the_timer_leaves_the_word_alone(self, rig):
        bridge, fake = rig
        bridge.pressKey("h")
        _settle_events()
        assert bridge._current_word == "h"

    def test_a_lost_backspace_drops_the_context_and_leaves_the_text(self, rig):
        bridge, fake = rig
        _type(bridge, "hel")
        fake.drop_next = 1
        bridge.pressSpecialKey("backspace")
        _settle_events()
        assert bridge._current_word == ""
        assert fake.text == "hel"

    def test_a_lost_replacement_is_not_trusted_either(self, rig):
        bridge, fake = rig
        _type(bridge, "hel")
        fake.drop_next = 1
        bridge.pressPrediction("hello")
        _settle_events()
        assert bridge._current_word == ""


class TestAWordWhoseLetterWasLostIsNotLearned:
    """Typed three times, because a new word only promotes on its third sighting."""

    SIGHTINGS = 3

    def test_the_tail_after_a_lost_letter_is_not_learned(self, rig):
        bridge, fake = rig
        for _ in range(self.SIGHTINGS):
            _type(bridge, "qui")
            fake.drop_next = 1
            bridge.pressKey("b")
            _type(bridge, "lesnark ")
        ngram = bridge._predictor._ngram
        assert "lesnark" not in ngram.user_vocab
        assert "quilesnark" not in ngram.user_vocab

    def test_the_same_tail_typed_whole_is_learned(self, rig):
        bridge, fake = rig
        for _ in range(self.SIGHTINGS):
            _type(bridge, "lesnark ")
        assert "lesnark" in bridge._predictor._ngram.user_vocab


class TestATokenPillAfterALostCharacter:
    def test_the_tap_types_nothing(self, rig):
        bridge, fake = rig
        _type(bridge, "owen")
        fake.drop_next = 1
        bridge.pressKeyLiteral("@")
        assert "gmail.com" in bridge._predictions
        assert "gmail.com" in bridge._token_pill_words
        bridge.pressPrediction("gmail.com")
        assert fake.text == "owen"
