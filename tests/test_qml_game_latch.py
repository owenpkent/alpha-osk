"""Headless QML integration tests for game latch mode (owenpkent/alpha-osk#43).

Verifies that:
- The Latch toggle and Release All panic button are hidden outside game mode.
- Entering game mode surfaces the Latch toggle without QML warnings.
- Latching a key highlights that KeyButton with active + locked visual state
  and surfaces the Release All panic button.
- Sticky Shift + clicking a char key in latch mode latches and highlights the
  physical base key (not its shifted symbol) and right-click shifted is ignored.
- NavigationPanel, NumberRow, and NumpadPanel show held state and disable
  auto-repeat while latch mode is active.
- Hiding or minimizing the OSK window releases all latched keys.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QCoreApplication, QObject, QSettings, QUrl  # noqa: E402
    from PySide6.QtGui import QGuiApplication, QWindow  # noqa: E402
    from PySide6.QtQml import QQmlApplicationEngine  # noqa: E402
    from PySide6.QtQuick import QQuickItem  # noqa: E402,F401
except ImportError as exc:  # pragma: no cover - environment-dependent
    pytest.skip(
        f"Qt GUI libraries unavailable ({exc}); install libegl1/libgl1 to run "
        "the headless QML tests",
        allow_module_level=True,
    )

from src.keyboard_bridge import KeyboardBridge  # noqa: E402
from src.prediction.token_predictor import TokenPredictor  # noqa: E402
from src.snippets import SnippetStore  # noqa: E402
from tests.qml_context import install_context_properties  # noqa: E402
from tests.qt_settings_scope import TEST_APP, TEST_ORG  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
QML_MAIN = REPO_ROOT / "qml" / "Main.qml"

IGNORED_WARNING_FRAGMENTS = ("does not support customization",)


def _real_warnings(warnings: list[str]) -> list[str]:
    return [w for w in warnings if not any(frag in w for frag in IGNORED_WARNING_FRAGMENTS)]


def _walk_items(item: QObject):
    yield item
    content = getattr(item, "contentItem", None)
    if callable(content):
        content = content()
    if content is not None and content is not item:
        yield from _walk_items(content)
    child_items = getattr(item, "childItems", None)
    if callable(child_items):
        for child in child_items():
            yield from _walk_items(child)


def _find_by_object_name(root: QObject, name: str) -> QObject | None:
    for obj in _walk_items(root):
        if obj.objectName() == name:
            return obj
    return None


def _find_key_button(root: QObject, key_text: str) -> QObject | None:
    for obj in _walk_items(root):
        if obj.property("keyText") == key_text and obj.property("isLocked") is not None:
            return obj
    return None


@pytest.fixture
def loaded_qml(tmp_path: Path):
    app = QGuiApplication.instance()
    if app is None:
        QCoreApplication.setOrganizationName(TEST_ORG)
        QCoreApplication.setApplicationName(TEST_APP)
        app = QGuiApplication([])

    settings = QSettings(TEST_ORG, TEST_APP)
    settings.clear()
    settings.setValue("ui/savedAutoCheckUpdates", False)
    settings.sync()

    warnings: list[str] = []
    engine = QQmlApplicationEngine()
    engine.warnings.connect(lambda ws: warnings.extend(w.toString() for w in ws))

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
        bridge = KeyboardBridge()
        bridge._foreground_timer.stop()
        bridge._password_timer.stop()
        bridge._synth = mock_synth
        bridge._snippets = SnippetStore(tmp_path / "snippets.json")
        bridge._snippets.load()
        bridge._predictor._ngram.tokens = TokenPredictor()

    install_context_properties(engine, bridge)
    engine.load(QUrl.fromLocalFile(str(QML_MAIN)))
    QCoreApplication.processEvents()

    roots = engine.rootObjects()
    assert roots, f"Main.qml failed to load: {warnings}"
    root = roots[0]
    root.show()
    QCoreApplication.processEvents()

    try:
        yield root, bridge, warnings
    finally:
        del engine
        bridge.shutdown()
        QCoreApplication.processEvents()


def test_game_latch_ui_visibility_and_key_highlight(loaded_qml) -> None:
    root, bridge, warnings = loaded_qml

    latch_toggle = _find_by_object_name(root, "gameLatchToggle")
    release_all_btn = _find_by_object_name(root, "gameReleaseAllButton")
    assert latch_toggle is not None
    assert release_all_btn is not None

    # Hidden in normal typing mode.
    assert latch_toggle.property("visible") is False
    assert release_all_btn.property("visible") is False

    # Enter game mode -> Latch toggle appears; Release All still hidden.
    bridge._game_auto_active = True
    bridge.gameModeActiveChanged.emit(True)
    QCoreApplication.processEvents()
    assert latch_toggle.property("visible") is True
    assert release_all_btn.property("visible") is False

    # Enable latch mode and press "w" -> "w" key lights up as active + locked
    # and Release All appears.
    bridge.setGameLatchMode(True)
    bridge.pressKey("w")
    QCoreApplication.processEvents()

    assert release_all_btn.property("visible") is True
    w_btn = _find_key_button(root, "w")
    a_btn = _find_key_button(root, "a")
    assert w_btn is not None
    assert a_btn is not None
    assert w_btn.property("isActive") is True
    assert w_btn.property("isLocked") is True
    assert w_btn.property("enableRepeat") is False
    assert a_btn.property("isActive") is False
    assert a_btn.property("isLocked") is False

    # Hiding the QML window triggers onKeyboardHidden -> releases all latches.
    root.setVisibility(QWindow.Visibility.Hidden)
    QCoreApplication.processEvents()
    assert bridge.latchedKeys == []
    assert w_btn.property("isActive") is False
    assert w_btn.property("isLocked") is False
    assert release_all_btn.property("visible") is False

    assert _real_warnings(warnings) == []


def test_shifted_click_and_right_click_in_latch_mode(loaded_qml) -> None:
    root, bridge, warnings = loaded_qml
    bridge._game_auto_active = True
    bridge.gameModeActiveChanged.emit(True)
    bridge.setGameLatchMode(True)
    bridge.toggleShift()
    bridge._synth.reset_mock()
    QCoreApplication.processEvents()

    one_btn = _find_key_button(root, "1")
    assert one_btn is not None
    # Simulate clicking the "1" key on the grid while sticky Shift is active.
    one_btn.keyPressed.emit()
    QCoreApplication.processEvents()

    # Must latch "1" (physical cap), NOT "!".
    assert bridge.latchedKeys == ["1"]
    assert one_btn.property("isActive") is True
    assert one_btn.property("isLocked") is True

    # Right-clicking "1" in latch mode must be ignored (no pressKeyLiteral("!")).
    bridge._synth.reset_mock()
    one_btn.keyRightPressed.emit()
    QCoreApplication.processEvents()
    bridge._synth.send_text.assert_not_called()
    assert bridge.latchedKeys == ["1"]

    # Clicking "1" again (now unshifted) releases "1".
    one_btn.keyPressed.emit()
    QCoreApplication.processEvents()
    assert bridge.latchedKeys == []
    assert one_btn.property("isActive") is False

    assert _real_warnings(warnings) == []


def test_nav_number_and_numpad_panels_latch_visuals(loaded_qml) -> None:
    root, bridge, warnings = loaded_qml
    bridge._game_auto_active = True
    bridge.gameModeActiveChanged.emit(True)
    bridge.setGameLatchMode(True)
    QCoreApplication.processEvents()

    nav_panel = _find_by_object_name(root, "navigationPanel")
    num_row = _find_by_object_name(root, "numberRowPanel")
    numpad_panel = _find_by_object_name(root, "numpadPanel")
    assert nav_panel is not None
    assert num_row is not None
    assert numpad_panel is not None

    # NavigationPanel: home, pageup, end, pagedown, up highlight and suppress repeat.
    bridge.pressSpecialKey("home")
    bridge.pressSpecialKey("pageup")
    QCoreApplication.processEvents()
    home_btn = _find_key_button(nav_panel, "home")
    pgup_btn = _find_key_button(nav_panel, "pageup")
    assert home_btn is not None and pgup_btn is not None
    assert home_btn.property("isActive") is True
    assert home_btn.property("isLocked") is True
    assert pgup_btn.property("isActive") is True
    assert pgup_btn.property("isLocked") is True
    assert pgup_btn.property("enableRepeat") is False

    # NumberRow: "2" highlights, disables repeat, and shifted click sends "2".
    bridge.toggleShift()
    QCoreApplication.processEvents()
    num_two_btn = _find_key_button(num_row, "2")
    assert num_two_btn is not None
    assert num_two_btn.property("enableRepeat") is False
    num_two_btn.keyPressed.emit()
    QCoreApplication.processEvents()
    assert "2" in bridge.latchedKeys
    assert num_two_btn.property("isActive") is True
    assert num_two_btn.property("isLocked") is True

    # NumpadPanel: "8" highlights when NumLock is on, "up" when NumLock is off.
    bridge.pressKey("8")
    QCoreApplication.processEvents()
    pad_eight_btn = _find_key_button(numpad_panel, "8")
    assert pad_eight_btn is not None
    assert pad_eight_btn.property("isActive") is True
    assert pad_eight_btn.property("isLocked") is True
    assert pad_eight_btn.property("enableRepeat") is False

    root.setProperty("numLockOn", False)
    bridge.pressSpecialKey("up")
    QCoreApplication.processEvents()
    pad_up_btn = _find_key_button(numpad_panel, "Up")
    assert pad_up_btn is not None
    assert pad_up_btn.property("isActive") is True
    assert pad_up_btn.property("isLocked") is True
    assert pad_up_btn.property("enableRepeat") is False

    assert _real_warnings(warnings) == []
