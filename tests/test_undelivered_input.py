"""What the bridge does when the synthesizer cannot deliver a keystroke.

Two cases, and they are handled differently.

A send that failed after it started, or whose result is unknown
(``take_undelivered``): the bridge drops its typing context, and nothing the
keystroke would have learned or counted is recorded.  Regression: ydotool
lost an ``h``, the bridge kept it in ``_current_word``, the ``i`` after it
arrived, and the ``history`` pill typed only ``story`` after the lone ``i``.
Later: a Space that failed still counted a sighting of the word before it.

A keystroke the synthesizer knows it will not send (``withholding_input``):
the bridge refuses it whole and keeps the context from before it.
Regression: ``o``, a withheld ``o``, ``o`` again left ``oo`` on screen and
``o`` in the bridge, and the ``oops`` pill made ``ooops``.

Every case types into ``tests/fake_os_keyboard.FakeOSKeyboard`` (a subclass
that can lose sends) and reads the editor's text from it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator, Tuple
from unittest.mock import patch

import pytest

from src.dictation.history import DictationHistory
from src.keyboard_bridge import KeyboardBridge
from src.prediction.token_predictor import TokenPredictor
from src.snippets import SnippetStore
from tests.fake_os_keyboard import FakeOSKeyboard


class DroppingKeyboard(FakeOSKeyboard):
    """A fake OS that fails sends the two ways the Linux synthesizer can.

    ``drop_next``: that many sends are lost after they were attempted, and
    the loss is reported once through ``take_undelivered``.

    ``withhold``: nothing is sent at all.  ``withholding_input`` says so
    ahead of time, and a send made anyway is lost and reported.

    ``attempts`` counts the sends the bridge asked for, delivered or not.
    """

    def __init__(self) -> None:
        super().__init__()
        self.drop_next = 0
        self.withhold = False
        # Sends lost with the target certainly untouched (a selection that
        # failed and was put back): the other kind of loss, ``drop_next``,
        # may have landed.
        self.drop_untouched = 0
        self.attempts = 0
        self._lost = False
        self._untouched = False

    def _drops(self) -> bool:
        self.attempts += 1
        if self.withhold:
            self._lost = True
            return True
        if self.drop_untouched > 0:
            self.drop_untouched -= 1
            self._lost = True
            self._untouched = True
            return True
        if self.drop_next > 0:
            self.drop_next -= 1
            self._lost = True
            self._untouched = False
            return True
        return False

    def withholding_input(self) -> bool:
        return self.withhold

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

    def take_nothing_delivered(self) -> bool:
        untouched, self._untouched = self._untouched, False
        return untouched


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


def _sightings(bridge: KeyboardBridge, word: str) -> int:
    """How often the model has counted *word* towards its three-sighting gate."""
    return bridge._predictor._ngram._candidate_counts.get(word, 0)


class TestAFailedBoundaryTeachesNothing:
    """A word is learned at the key that ends it, so that key has to arrive."""

    def test_a_delivered_space_counts_the_word_once(self, rig):
        bridge, fake = rig
        _type(bridge, "lesnark ")
        assert fake.text == "lesnark "
        assert _sightings(bridge, "lesnark") == 1

    def test_a_failed_space_then_backspace_leaves_no_sighting(self, rig):
        bridge, fake = rig
        _type(bridge, "lesnark")
        fake.drop_next = 1
        bridge.pressSpecialKey("space")
        bridge.pressSpecialKey("backspace")
        assert fake.text == "lesnar"
        assert _sightings(bridge, "lesnark") == 0

    def test_a_failed_space_alone_leaves_no_sighting(self, rig):
        bridge, fake = rig
        _type(bridge, "lesnark")
        fake.drop_next = 1
        bridge.pressSpecialKey("space")
        _settle_events()
        assert _sightings(bridge, "lesnark") == 0

    def test_three_failed_spaces_do_not_promote_the_word(self, rig):
        bridge, fake = rig
        for _ in range(3):
            _type(bridge, "lesnark")
            fake.drop_next = 1
            bridge.pressSpecialKey("space")
        assert fake.text == "lesnarklesnarklesnark"
        assert "lesnark" not in bridge._predictor._ngram.user_vocab
        assert _sightings(bridge, "lesnark") == 0

    def test_a_failed_return_leaves_no_sighting(self, rig):
        bridge, fake = rig
        _type(bridge, "lesnark")
        fake.drop_next = 1
        bridge.pressSpecialKey("return")
        assert _sightings(bridge, "lesnark") == 0

    def test_a_delivered_full_stop_counts_the_word_once(self, rig):
        bridge, fake = rig
        _type(bridge, "lesnark")
        bridge.pressKey(".")
        assert _sightings(bridge, "lesnark") == 1

    def test_a_failed_full_stop_leaves_no_sighting(self, rig):
        bridge, fake = rig
        _type(bridge, "lesnark")
        fake.drop_next = 1
        bridge.pressKey(".")
        assert fake.text == "lesnark"
        assert _sightings(bridge, "lesnark") == 0
        assert bridge._current_word == ""


class TestAFailedInsertCountsForNothing:
    """A pill, an edited pill and a glyph: sent first, recorded only if it arrived."""

    def test_a_delivered_pill_is_counted_and_learned(self, rig):
        bridge, fake = rig
        _type(bridge, "hel")
        with (
            patch.object(bridge._analytics, "record_prediction_selected") as counted,
            patch.object(bridge._predictor, "learn_from_selection") as learned,
        ):
            bridge.pressPrediction("hello")
        assert fake.text == "hello "
        assert counted.call_count == 1
        assert learned.call_count == 1

    def test_a_failed_pill_is_neither_counted_nor_learned(self, rig):
        bridge, fake = rig
        _type(bridge, "hel")
        fake.drop_next = 1
        with (
            patch.object(bridge._analytics, "record_prediction_selected") as counted,
            patch.object(bridge._predictor, "learn_from_selection") as learned,
        ):
            bridge.pressPrediction("hello")
        assert fake.text == "hel"
        assert counted.call_count == 0
        assert learned.call_count == 0
        assert bridge._context_buffer == ""

    def test_a_delivered_edited_pill_is_learned(self, rig):
        bridge, fake = rig
        _type(bridge, "hel")
        with (
            patch.object(bridge._predictor, "learn_from_selection") as learned,
            patch.object(bridge._predictor, "set_capitalization") as cased,
        ):
            bridge.editPrediction("hello", "Hello")
        assert fake.text == "Hello "
        assert learned.call_count == 1
        assert cased.call_count == 1

    def test_a_failed_edited_pill_is_not_learned(self, rig):
        bridge, fake = rig
        _type(bridge, "hel")
        fake.drop_next = 1
        with (
            patch.object(bridge._predictor, "learn_from_selection") as learned,
            patch.object(bridge._predictor, "set_capitalization") as cased,
        ):
            bridge.editPrediction("hello", "Hello")
        assert fake.text == "hel"
        assert learned.call_count == 0
        assert cased.call_count == 0

    def test_a_delivered_glyph_reports_success(self, rig):
        bridge, fake = rig
        assert bridge.insertGlyph("+") is True
        assert fake.text == "+"

    def test_a_failed_glyph_reports_failure(self, rig):
        bridge, fake = rig
        fake.drop_next = 1
        assert bridge.insertGlyph("+") is False
        assert fake.text == ""


class TestAWithheldKeystrokeIsRefusedWhole:
    """The synthesizer says in advance it will send nothing, so nothing is recorded."""

    def test_the_letters_that_arrived_stay_the_prefix(self, rig):
        bridge, fake = rig
        _type(bridge, "o")
        fake.withhold = True
        bridge.pressKey("o")
        _settle_events()
        fake.withhold = False
        bridge.pressKey("o")
        assert fake.text == "oo"
        assert bridge._current_word == "oo"
        bridge.pressPrediction("oops")
        assert fake.text == "oops "

    def test_the_synthesizer_is_not_asked_to_send(self, rig):
        bridge, fake = rig
        fake.withhold = True
        bridge.pressKey("o")
        bridge.pressSpecialKey("space")
        bridge.pressSpecialKey("backspace")
        bridge.pressSpecialKey("tab")
        bridge.pressPrediction("oops")
        bridge.editPrediction("oops", "Oops")
        assert fake.attempts == 0

    def test_a_withheld_space_completes_no_word(self, rig):
        bridge, fake = rig
        _type(bridge, "lesnark")
        fake.withhold = True
        bridge.pressSpecialKey("space")
        assert _sightings(bridge, "lesnark") == 0
        assert bridge._current_word == "lesnark"
        fake.withhold = False
        bridge.pressSpecialKey("space")
        assert fake.text == "lesnark "
        assert _sightings(bridge, "lesnark") == 1

    def test_a_withheld_backspace_leaves_the_word_alone(self, rig):
        bridge, fake = rig
        _type(bridge, "hel")
        fake.withhold = True
        bridge.pressSpecialKey("backspace")
        assert bridge._current_word == "hel"
        fake.withhold = False
        bridge.pressSpecialKey("backspace")
        assert fake.text == "he"
        assert bridge._current_word == "he"

    def test_a_withheld_pill_is_neither_typed_nor_learned(self, rig):
        bridge, fake = rig
        _type(bridge, "hel")
        fake.withhold = True
        with (
            patch.object(bridge._analytics, "record_prediction_selected") as counted,
            patch.object(bridge._predictor, "learn_from_selection") as learned,
        ):
            bridge.pressPrediction("hello")
        assert counted.call_count == 0
        assert learned.call_count == 0
        assert bridge._current_word == "hel"
        fake.withhold = False
        bridge.pressPrediction("hello")
        assert fake.text == "hello "

    def test_a_withheld_glyph_reports_failure(self, rig):
        bridge, fake = rig
        fake.withhold = True
        assert bridge.insertGlyph("+") is False
        assert fake.attempts == 0

    def test_a_function_key_is_left_to_the_synthesizer(self, rig):
        """It may carry a programmed chord that names, and so pays, the owed modifier."""
        bridge, fake = rig
        fake.withhold = True
        bridge.pressSpecialKey("f5")
        assert fake.attempts == 1

    def test_with_nothing_withheld_every_key_is_sent(self, rig):
        bridge, fake = rig
        bridge.pressKey("o")
        bridge.pressSpecialKey("space")
        assert fake.attempts == 2
        assert fake.text == "o "


class TestATokenPillAfterALostCharacter:
    def test_a_delivered_at_sign_offers_the_domain(self, rig):
        bridge, fake = rig
        _type(bridge, "owen")
        bridge.pressKeyLiteral("@")
        assert bridge.isTokenPill("gmail.com")

    def test_a_lost_at_sign_offers_no_domain(self, rig):
        bridge, fake = rig
        _type(bridge, "owen")
        fake.drop_next = 1
        bridge.pressKeyLiteral("@")
        assert not bridge.isTokenPill("gmail.com")
        assert bridge._predictions == []

    def test_a_tap_with_a_loss_still_unsettled_types_nothing(self, rig):
        """The loss is reported by a send nothing checks at once; the tap comes first."""
        bridge, fake = rig
        _type(bridge, "owen")
        bridge.pressKeyLiteral("@")
        assert bridge.isTokenPill("gmail.com")
        fake._lost = True
        bridge._note_delivery()
        bridge.pressPrediction("gmail.com")
        assert fake.text == "owen@"

    def test_a_failed_tap_is_neither_counted_nor_learned(self, rig):
        bridge, fake = rig
        _type(bridge, "owen")
        bridge.pressKeyLiteral("@")
        fake.drop_next = 1
        with (
            patch.object(bridge._analytics, "record_token_prediction_selected") as counted,
            patch.object(bridge._predictor, "learn_token") as learned,
        ):
            bridge.pressPrediction("gmail.com")
        assert fake.text == "owen@"
        assert counted.call_count == 0
        assert learned.call_count == 0

    def test_a_delivered_tap_is_counted(self, rig):
        bridge, fake = rig
        _type(bridge, "owen")
        bridge.pressKeyLiteral("@")
        with patch.object(bridge._analytics, "record_token_prediction_selected") as counted:
            bridge.pressPrediction("gmail.com")
        assert fake.text == "owen@gmail.com"
        assert counted.call_count == 1


class TestSpokenAndEditedTextReportDelivery:
    """The draft preview and the edit popup learn from the return value."""

    def test_a_delivered_draft_reports_success_and_is_mirrored(self, rig):
        bridge, fake = rig
        assert bridge.insertDictationDraft("hello there") == "ok"
        assert fake.text == "hello there"
        assert bridge._context_buffer.endswith("hello there")

    def test_a_lost_draft_reports_failure_and_is_not_mirrored(self, rig):
        bridge, fake = rig
        fake.drop_next = 1
        assert bridge.insertDictationDraft("hello there") == "unknown"
        assert fake.text == ""
        assert "hello there" not in bridge._context_buffer

    def test_a_dictated_phrase_that_cannot_be_typed_is_kept_and_reported(self, rig):
        bridge, fake = rig
        errors = []
        bridge.dictationError.connect(errors.append)
        fake.withhold = True
        with patch.object(bridge, "_copy_to_clipboard", return_value=True) as copied:
            bridge._insert_dictated_text("lost words")
        copied.assert_called_once_with("lost words")
        assert len(errors) == 1
        assert "copied" in errors[0]

    def test_a_delivered_phrase_raises_no_error(self, rig):
        bridge, fake = rig
        errors = []
        bridge.dictationError.connect(errors.append)
        bridge._insert_dictated_text("fine words")
        assert errors == []

    def test_a_saved_edit_reports_true(self, rig):
        bridge, fake = rig
        _type(bridge, "hel")
        assert bridge.editPrediction("hello", "Hello") == "ok"

    def test_a_lost_or_withheld_edit_reports_its_kind(self, rig):
        bridge, fake = rig
        _type(bridge, "hel")
        fake.drop_next = 1
        assert bridge.editPrediction("hello", "Hello") == "unknown"
        _type(bridge, "hel")
        fake.withhold = True
        assert bridge.editPrediction("hello", "Hello") == "withheld"

    def test_a_locked_ctrl_does_not_widen_the_edit_selection(self, rig):
        bridge, fake = rig
        _type(bridge, "one two hel")
        bridge.lockModifier("ctrl")
        assert bridge.editPrediction("hello", "Hello") == "ok"
        assert fake.text == "one two Hello "
        assert bridge._ctrl_locked is True


class TestAFailedEditSaveKnowsWhatItLeftBehind:
    def test_nothing_sent_keeps_the_span_so_a_second_save_works(self, rig):
        bridge, fake = rig
        _type(bridge, "helo")
        fake.drop_untouched = 1
        assert bridge.editPrediction("helo", "Hello") == "withheld"
        assert fake.text == "helo"
        assert bridge._current_word == "helo"
        assert bridge.editPrediction("helo", "Hello") == "ok"
        assert fake.text == "Hello "

    def test_an_unknown_outcome_drops_the_span_and_learns_nothing(self, rig):
        bridge, fake = rig
        _type(bridge, "helo")
        fake.drop_next = 1
        with patch.object(bridge._predictor, "learn_from_selection") as learned:
            assert bridge.editPrediction("helo", "Hello") == "unknown"
        assert learned.call_count == 0
        assert bridge._current_word == ""


class TestADictatedPhraseThatCouldNotBeTyped:
    def _errors(self, bridge):
        errors = []
        bridge.dictationError.connect(errors.append)
        return errors

    def test_auto_copy_off_means_no_clipboard_write(self, rig):
        bridge, fake = rig
        bridge._dictation_config.auto_copy = False
        errors = self._errors(bridge)
        fake.withhold = True
        with patch.object(bridge, "_copy_to_clipboard") as copied:
            bridge._insert_dictated_text("lost words")
        assert copied.call_count == 0
        assert len(errors) == 1
        assert errors == ["Could not type that phrase."]

    def test_privacy_mode_means_no_clipboard_write(self, rig):
        bridge, fake = rig
        bridge.setPrivacyMode(True)
        errors = self._errors(bridge)
        fake.withhold = True
        with patch.object(bridge, "_copy_to_clipboard") as copied:
            bridge._insert_dictated_text("lost words")
        assert copied.call_count == 0
        assert errors == ["Could not type that phrase."]

    def test_a_send_that_failed_says_it_may_have_been_typed(self, rig):
        bridge, fake = rig
        errors = self._errors(bridge)
        fake.drop_next = 1
        with patch.object(bridge, "_copy_to_clipboard", return_value=True):
            bridge._insert_dictated_text("lost words")
        assert errors[0].startswith("That phrase may not have been typed")

    def test_an_open_edit_popup_is_a_quiet_drop(self, rig):
        bridge, fake = rig
        errors = self._errors(bridge)
        bridge.beginEditSession("snippets")
        with patch.object(bridge, "_copy_to_clipboard") as copied:
            bridge._insert_dictated_text("words")
        assert copied.call_count == 0
        assert errors == []


class TestADraftWhoseSendFailed:
    @pytest.fixture
    def store(self, rig, tmp_path):
        """A real History for the bridge's controller, in the test's own dir."""
        bridge, _ = rig
        bridge._dictation_history = DictationHistory(tmp_path / "history")
        return bridge._dictation_history

    def _show_draft(self, bridge, store, draft="a draft", *, kept=True):
        """Finish a write run through the controller's own success path, so
        the draft reaches the preview exactly as Claude's answer would.
        Returns its History id ("" when History is off)."""
        ctl = bridge._dictation_controller()
        request = object()
        ctl._purpose = "write"
        ctl._record_history = kept
        ctl._request = request
        ctl._on_polished(request, "write it", draft)
        entries = store.entries()
        assert len(entries) == (1 if kept else 0)
        return entries[0]["id"] if kept else ""

    def _errors(self, bridge):
        errors = []
        bridge.dictationError.connect(errors.append)
        return errors

    def test_it_is_said_to_be_in_history_only_when_the_run_was_kept(self, rig, store):
        bridge, fake = rig
        self._show_draft(bridge, store)
        errors = self._errors(bridge)
        fake.drop_next = 1
        with patch.object(bridge, "_copy_to_clipboard") as copied:
            assert bridge.insertDictationDraft("a draft") == "unknown"
        assert "saved in History" in errors[0]
        assert copied.call_count == 0

    def test_it_is_copied_when_the_run_was_not_kept(self, rig, store):
        bridge, fake = rig
        self._show_draft(bridge, store, kept=False)
        errors = self._errors(bridge)
        fake.drop_next = 1
        with patch.object(bridge, "_copy_to_clipboard", return_value=True) as copied:
            assert bridge.insertDictationDraft("a draft") == "unknown"
        copied.assert_called_once_with("a draft")
        assert "copied" in errors[0]
        assert "History" not in errors[0]

    def test_an_entry_deleted_while_the_preview_is_open_is_not_claimed(self, rig, store):
        # The preview is non-modal: History can be opened and the entry
        # deleted between draftReady and Insert.
        bridge, fake = rig
        entry_id = self._show_draft(bridge, store)
        assert store.delete(entry_id)
        errors = self._errors(bridge)
        fake.drop_next = 1
        with patch.object(bridge, "_copy_to_clipboard", return_value=True) as copied:
            assert bridge.insertDictationDraft("a draft") == "unknown"
        copied.assert_called_once_with("a draft")
        assert "History" not in errors[0] and "copied" in errors[0]

    def test_a_deleted_entry_with_auto_copy_off_leaves_the_preview_holding_it(self, rig, store):
        bridge, fake = rig
        bridge._dictation_config.auto_copy = False
        entry_id = self._show_draft(bridge, store)
        assert store.delete(entry_id)
        errors = self._errors(bridge)
        fake.drop_next = 1
        with patch.object(bridge, "_copy_to_clipboard") as copied:
            assert bridge.insertDictationDraft("a draft") == "unsaved"
        assert copied.call_count == 0
        assert "History" not in errors[0] and "copied" not in errors[0]
        assert "stays open" in errors[0]

    def test_an_entry_holding_another_draft_is_not_claimed(self, rig, store):
        bridge, fake = rig
        bridge._dictation_config.auto_copy = False
        self._show_draft(bridge, store, draft="an older draft")
        errors = self._errors(bridge)
        fake.drop_next = 1
        assert bridge.insertDictationDraft("a draft") == "unsaved"
        assert "History" not in errors[0]

    def test_it_is_not_copied_when_auto_copy_is_off(self, rig, store):
        bridge, fake = rig
        bridge._dictation_config.auto_copy = False
        self._show_draft(bridge, store, kept=False)
        errors = self._errors(bridge)
        fake.drop_next = 1
        with patch.object(bridge, "_copy_to_clipboard") as copied:
            assert bridge.insertDictationDraft("a draft") == "unsaved"
        assert copied.call_count == 0
        assert "History" not in errors[0] and "copied" not in errors[0]

    def test_it_is_not_copied_in_privacy_mode(self, rig, store):
        bridge, fake = rig
        self._show_draft(bridge, store, kept=False)
        bridge.setPrivacyMode(True)
        errors = self._errors(bridge)
        fake.drop_next = 1
        with patch.object(bridge, "_copy_to_clipboard") as copied:
            assert bridge.insertDictationDraft("a draft") == "unsaved"
        assert copied.call_count == 0
        assert "copied" not in errors[0]

    def test_withheld_input_keeps_the_preview_and_says_nothing(self, rig):
        bridge, fake = rig
        errors = []
        bridge.dictationError.connect(errors.append)
        fake.withhold = True
        assert bridge.insertDictationDraft("a draft") == "withheld"
        assert errors == []


class TestARefusedKeyDoesNotLeaveAModifierArmed:
    @pytest.mark.parametrize("how", ["char", "special", "pill"])
    def test_sticky_ctrl_is_released(self, rig, how):
        bridge, fake = rig
        _type(bridge, "hel")
        bridge.toggleCtrl()
        assert bridge._ctrl_active is True
        fake.withhold = True
        if how == "char":
            bridge.pressKey("a")
        elif how == "special":
            bridge.pressSpecialKey("space")
        else:
            bridge.pressPrediction("hello")
        assert bridge._ctrl_active is False


class TestOnlyADeliveredKeystrokeIsCounted:
    def test_lost_and_refused_keys_are_not_counted(self, rig):
        bridge, fake = rig
        with patch.object(bridge._analytics, "record_keystroke") as counted:
            fake.drop_next = 1
            bridge.pressKey("h")
            fake.withhold = True
            bridge.pressKey("h")
            assert counted.call_count == 0
            fake.withhold = False
            bridge.pressKey("h")
            assert counted.call_count == 1


class _YdotoolEditor:
    """Fake ``_run`` that plays ydotool 1.x argv into a text field with a caret.

    It models only what typing a word and an edit save send: Shift (42),
    Left (105), Right (106) and Space (57) as raw events, and ``type``.
    With ``kill_after_shift_down`` the next ``key`` call stops right after
    its Shift-down and reports a timeout (``None``), the way a wedged
    daemon would.
    """

    SHIFT, LEFT, RIGHT, SPACE = "42", "105", "106", "57"

    def __init__(self, text: str = "", caret: int = 0) -> None:
        self.text = text
        self.caret = caret
        self.anchor: "int | None" = None
        self.shift = False
        self.kill_after_shift_down = False
        # Stop the next key call after this many Left presses, as a signal
        # would: Python reports a negative return code, not a timeout.
        self.signal_after_lefts: "int | None" = None
        self.keys: list = []

    def _arrow(self, step: int) -> None:
        if self.shift:
            if self.anchor is None:
                self.anchor = self.caret
            self.caret = max(0, min(len(self.text), self.caret + step))
        elif self.anchor is not None:
            ends = (self.anchor, self.caret)
            self.caret = max(ends) if step > 0 else min(ends)
            self.anchor = None
        else:
            self.caret = max(0, min(len(self.text), self.caret + step))

    def __call__(self, cmd, **kw):
        import subprocess

        if cmd[0] != "ydotool":
            return None
        if cmd[1] == "type":
            typed = cmd[-1]
            start, end = self.caret, self.caret
            if self.anchor is not None:
                start, end = sorted((self.anchor, self.caret))
                self.anchor = None
            self.text = self.text[:start] + typed + self.text[end:]
            self.caret = start + len(typed)
        elif cmd[1] == "key":
            self.keys.append(cmd[2:])
            for event in cmd[2:]:
                code, _, state = event.partition(":")
                if code == self.SHIFT:
                    self.shift = state == "1"
                    if self.shift and self.kill_after_shift_down:
                        self.kill_after_shift_down = False
                        return None
                elif state == "1" and code == self.SPACE:
                    self.__call__(["ydotool", "type", "--", " "])
                elif state == "1" and code in (self.LEFT, self.RIGHT):
                    self._arrow(-1 if code == self.LEFT else 1)
                    if code == self.LEFT and self.signal_after_lefts is not None:
                        self.signal_after_lefts -= 1
                        if self.signal_after_lefts == 0:
                            self.signal_after_lefts = None
                            return subprocess.CompletedProcess(cmd, -15, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


class TestATimedOutSelectionLeavesTheCaretAlone:
    """Regression: a Save whose selection timed out right after Shift-down.

    No Left had landed, so there was no selection for the cleanup Right to
    collapse: it moved the caret over the ``!`` of ``helo!`` and the save
    still reported "withheld", so the popup offered Save again, and that
    Save replaced ``elo!`` and left ``hHello``.
    """

    @pytest.fixture
    def linux_rig(self, tmp_path: Path, qapp, monkeypatch):
        from src.platform import linux as linux_mod

        editor = _YdotoolEditor(text="!", caret=0)
        monkeypatch.setattr(linux_mod, "_run", editor)
        monkeypatch.setattr(linux_mod, "_probe_keyboard_layout", lambda: "us")
        monkeypatch.setattr(
            linux_mod.LinuxKeySynthesizer, "_detect_tool", staticmethod(lambda: "ydotool")
        )
        synth = linux_mod.LinuxKeySynthesizer()
        synth._ydotool_flavour = "raw"
        with patch("src.keyboard_bridge.create_key_synthesizer", return_value=synth):
            bridge = KeyboardBridge()
        snippets_file = tmp_path / "snippets.json"
        snippets_file.write_text(json.dumps({"snippets": []}), encoding="utf-8")
        bridge._snippets = SnippetStore(snippets_file)
        bridge._snippets.load()
        bridge._predictor._ngram.tokens = TokenPredictor()
        try:
            yield bridge, editor
        finally:
            bridge.shutdown()

    def test_the_text_and_caret_survive_and_the_outcome_is_unknown(self, linux_rig):
        bridge, editor = linux_rig
        _type(bridge, "helo")
        assert (editor.text, editor.caret) == ("helo!", 4)
        editor.kill_after_shift_down = True
        # "unknown" closes the popup with "Check the text"; "withheld" would
        # offer a second Save over a caret that had moved.
        assert bridge.editPrediction("helo", "Hello") == "unknown"
        assert (editor.text, editor.caret, editor.anchor) == ("helo!", 4, None)
        assert not [k for k in editor.keys if f"{editor.RIGHT}:1" in k]
        assert editor.shift is False

    def test_a_signal_part_way_through_is_unknown_so_no_second_save(self, linux_rig):
        # The reviewer's case: SIGTERM after two of four Shift+Left taps left
        # "lo" selected and the popup offered Save again, which extended the
        # selection and turned "keep helo!" into "keeHello !".
        bridge, editor = linux_rig
        _type(bridge, "keep helo")
        assert (editor.text, editor.caret) == ("keep helo!", 9)
        editor.signal_after_lefts = 2
        assert bridge.editPrediction("helo", "Hello") == "unknown"
        assert editor.text == "keep helo!"
        assert editor.shift is False

    def test_a_save_that_selects_still_replaces_only_the_word(self, linux_rig):
        bridge, editor = linux_rig
        _type(bridge, "helo")
        assert bridge.editPrediction("helo", "Hello") == "ok"
        assert editor.text == "Hello !"
