"""A file that could not be loaded is never lost to the next save.

Every store falls back to an empty or default state when its file is
unusable, and used to write that fallback over the user's data at the next
save. The model did it at every normal quit: one failed read at launch cost
everything the keyboard had learned.
"""

from __future__ import annotations

import builtins
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from src import atomic_write
from src.analytics import TypingAnalytics
from src.atomic_write import atomic_write_text, atomic_write_via, damaged_copies
from src.dictation.config import DictationConfig
from src.dictation.history import DictationHistory
from src.key_actions import KeyActionStore
from src.prediction.ngram_predictor import NgramPredictor
from src.snippets import SnippetStore

DAMAGED = '{"half a fi'


@pytest.fixture
def locked(monkeypatch: pytest.MonkeyPatch) -> Callable[[Path], Callable[[], None]]:
    """Make one file unopenable, as another program holding it does."""

    def _lock(path: Path) -> Callable[[], None]:
        real_open, real_bytes, real_text = builtins.open, Path.read_bytes, Path.read_text
        held = [True]

        def _refuse(target: Any) -> None:
            if held[0] and str(target) == str(path):
                raise PermissionError(13, "in use by another process", str(path))

        def _open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if "r" in mode:
                _refuse(file)
            return real_open(file, mode, *args, **kwargs)

        def _bytes(self: Path) -> bytes:
            _refuse(self)
            return real_bytes(self)

        def _text(self: Path, *args: Any, **kwargs: Any) -> str:
            _refuse(self)
            return real_text(self, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", _open)
        monkeypatch.setattr(Path, "read_bytes", _bytes)
        monkeypatch.setattr(Path, "read_text", _text)
        monkeypatch.setattr(NgramPredictor, "_READ_RETRY_S", 0.0)
        return lambda: held.__setitem__(0, False)

    return _lock


class _AnalyticsAt(TypingAnalytics):
    def __init__(self, path: Path) -> None:
        self._path = path
        super().__init__()

    def _get_stats_path(self) -> Path:
        return self._path


def _model(path: Path) -> None:
    predictor = NgramPredictor()
    predictor.load(path)
    predictor.learn("somethingnew")
    try:
        predictor.save(path)
    except OSError:
        pass  # what KeyboardBridge.savePredictionModel logs


def _snippets(path: Path) -> None:
    store = SnippetStore(path)
    store.load()
    store.add("New", "value")


def _key_actions(path: Path) -> None:
    store = KeyActionStore(path)
    store.load()
    size = path.stat().st_size if path.exists() else 0  # an unchanged key is not saved
    store.set("F13", {"type": "text", "text": f"new {size}"})


def _analytics(path: Path) -> None:
    stats = _AnalyticsAt(path)
    stats.record_keystroke("a")
    stats.save()


def _history(path: Path) -> None:
    DictationHistory(path.parent).add("dictate", "new", "new", False, 1.0, None)


# Each opens the store at a path and then does what makes it save.
STORES = pytest.mark.parametrize(
    "use",
    [_model, _snippets, _key_actions, _analytics, _history],
    ids=["model", "snippets", "key_actions", "analytics", "history"],
)


@STORES
class TestEveryStore:
    def test_a_file_that_cannot_be_opened_is_left_alone(
        self, tmp_path: Path, use: Callable[[Path], None], locked: Any
    ) -> None:
        path = tmp_path / "index.json"
        path.write_text('{"the": "good file"}', encoding="utf-8")
        release = locked(path)
        use(path)
        release()
        assert path.read_text(encoding="utf-8") == '{"the": "good file"}'
        assert [p.name for p in tmp_path.iterdir()] == ["index.json"]

    def test_a_damaged_file_is_kept_beside_the_new_one(
        self, tmp_path: Path, use: Callable[[Path], None]
    ) -> None:
        path = tmp_path / "index.json"
        path.write_text(DAMAGED, encoding="utf-8")
        use(path)
        (kept,) = damaged_copies(path)
        assert kept.read_text(encoding="utf-8") == DAMAGED
        json.loads(path.read_text(encoding="utf-8"))  # and saving works again

    def test_a_file_that_loads_is_saved_over_without_a_copy(
        self, tmp_path: Path, use: Callable[[Path], None]
    ) -> None:
        path = tmp_path / "index.json"
        use(path)
        path.write_bytes(path.read_bytes() + b"   ")  # still loads, unlike any save
        use(path)
        assert not path.read_bytes().endswith(b"   ")
        assert damaged_copies(path) == []


class TestTheModel:
    def test_a_lock_that_clears_quickly_costs_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "ngram_model.json"
        saved = NgramPredictor()
        for _ in range(3):
            saved.learn("zorblax")
        saved.save(path)
        real, calls = Path.read_bytes, []

        def _busy_twice(self: Path) -> bytes:
            calls.append(self)
            if len(calls) <= 2:
                raise PermissionError(13, "in use")
            return real(self)

        monkeypatch.setattr(NgramPredictor, "_READ_RETRY_S", 0.0)
        monkeypatch.setattr(Path, "read_bytes", _busy_twice)
        assert "zorblax" in NgramPredictor(path).user_vocab

    def test_a_model_over_a_size_cap_is_kept(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "ngram_model.json"
        NgramPredictor().save(path)
        good = path.read_bytes()
        monkeypatch.setattr(NgramPredictor, "_MAX_MODEL_FILE_BYTES", 10)
        _model(path)
        assert damaged_copies(path)[0].read_bytes() == good

    def test_a_good_reload_lets_saves_through_again(self, tmp_path: Path, locked: Any) -> None:
        path = tmp_path / "ngram_model.json"
        NgramPredictor().save(path)
        release = locked(path)
        predictor = NgramPredictor(path)
        with pytest.raises(OSError):
            predictor.save(path)
        release()
        predictor.load(path)
        predictor.save(path)

    def test_an_unchanged_model_is_not_written_again(self, tmp_path: Path) -> None:
        path = tmp_path / "ngram_model.json"
        predictor = NgramPredictor()
        predictor.learn("hello")
        assert predictor.save(path, only_if_changed=True) is True
        assert predictor.save(path, only_if_changed=True) is False
        predictor.learn("hello")
        assert predictor.save(path, only_if_changed=True) is True


class TestClearingDeletesTheKeptCopies:
    """A copy kept for recovery is still what the user asked to delete."""

    def test_the_model(self, tmp_path: Path) -> None:
        from src.prediction.hybrid_predictor import HybridPredictor

        path = tmp_path / "ngram_model.json"
        path.write_text(DAMAGED, encoding="utf-8")
        predictor = HybridPredictor(model_dir=tmp_path, enable_llm=False)
        predictor.save()
        assert damaged_copies(path)
        predictor.clear_user_data()
        assert damaged_copies(path) == []

    def test_a_locked_model_can_still_be_cleared(self, tmp_path: Path, locked: Any) -> None:
        from src.prediction.hybrid_predictor import HybridPredictor

        path = tmp_path / "ngram_model.json"
        path.write_text('{"user_vocab": {"zorblax": 9}}', encoding="utf-8")
        release = locked(path)
        predictor = HybridPredictor(model_dir=tmp_path, enable_llm=False)
        release()
        predictor.clear_user_data()
        predictor.save()
        assert json.loads(path.read_text(encoding="utf-8"))["user_vocab"] == {}

    def test_the_history(self, tmp_path: Path) -> None:
        index = tmp_path / "index.json"
        index.write_text(DAMAGED, encoding="utf-8")
        recording = tmp_path / f"{'a' * 16}.wav"
        recording.write_bytes(b"x")
        store = DictationHistory(tmp_path)
        store.add("dictate", "new", "new", False, 1.0, None)
        store.clear()
        assert damaged_copies(index) == []
        assert not recording.exists()


def test_old_recordings_survive_the_launch_after_a_damaged_index(tmp_path: Path) -> None:
    """The index that replaces it loads cleanly but knows only newer runs, so
    the next launch used to delete every older recording as an orphan."""
    (tmp_path / "index.json").write_text(DAMAGED, encoding="utf-8")
    recording = tmp_path / f"{'a' * 16}.wav"
    recording.write_bytes(b"x")
    DictationHistory(tmp_path).add("dictate", "new", "new", False, 1.0, None)
    assert len(DictationHistory(tmp_path).entries()) == 1
    assert recording.exists()


class TestDictationSettings:
    def test_a_locked_file_keeps_its_keys(self, tmp_path: Path, locked: Any) -> None:
        path = tmp_path / "dictation.json"
        path.write_text('{"api_key": "k"}', encoding="utf-8")
        release = locked(path)
        assert DictationConfig.load(path).save(path) is False
        release()
        assert DictationConfig.load(path).api_key == "k"

    def test_a_damaged_file_is_not_copied(self, tmp_path: Path) -> None:
        """It may hold API keys, and everything in it can be entered again."""
        path = tmp_path / "dictation.json"
        path.write_text(DAMAGED, encoding="utf-8")
        assert DictationConfig.load(path).save(path) is True
        assert [p.name for p in tmp_path.iterdir()] == ["dictation.json"]


class TestTheWriters:
    def test_a_failed_save_leaves_a_damaged_file_where_it_was(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "store.json"
        path.write_text(DAMAGED, encoding="utf-8")
        atomic_write.load_failed(path)

        def _boom(*_args: object) -> None:
            raise OSError("disk full")

        with monkeypatch.context() as patch:
            patch.setattr(atomic_write.os, "fsync", _boom)
            with pytest.raises(OSError):
                atomic_write_text(path, "new")
        assert path.read_text(encoding="utf-8") == DAMAGED
        atomic_write_text(path, "new")
        assert len(damaged_copies(path)) == 1

    def test_the_library_writer_follows_the_same_rule(self, tmp_path: Path) -> None:
        path = tmp_path / "store.zip"
        path.write_bytes(b"old")
        atomic_write.load_failed(path, PermissionError("in use"))
        with pytest.raises(OSError), atomic_write_via(path) as tmp:
            tmp.write_bytes(b"new")
        assert path.read_bytes() == b"old"
        assert [p.name for p in tmp_path.iterdir()] == ["store.zip"]
