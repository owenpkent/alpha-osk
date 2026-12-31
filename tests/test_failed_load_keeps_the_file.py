"""A file that could not be loaded is never lost to the next save.

Every store falls back to an empty or default state when its file is
unusable, and used to write that fallback over the user's data at the next
save. The model did it at every normal quit: one failed read at launch cost
everything the keyboard had learned.
"""

from __future__ import annotations

import builtins
import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from src import atomic_write
from src.analytics import TypingAnalytics
from src.atomic_write import (
    abandoned_temps,
    atomic_write_text,
    atomic_write_via,
    damaged_copies,
    forget_failed_load,
)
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

    def test_two_copies_in_one_second_are_both_kept(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(atomic_write.time, "strftime", lambda _format: "20260101-000000")
        path = tmp_path / "store.json"
        for text in ("first", "second", "third"):
            path.write_text(text, encoding="utf-8")
            atomic_write.load_failed(path)
            atomic_write_text(path, "new")
        kept = sorted(copy.read_text(encoding="utf-8") for copy in damaged_copies(path))
        assert kept == ["first", "second", "third"]

    def test_the_library_writer_follows_the_same_rule(self, tmp_path: Path) -> None:
        path = tmp_path / "store.zip"
        path.write_bytes(b"old")
        atomic_write.load_failed(path, PermissionError("in use"))
        with pytest.raises(OSError), atomic_write_via(path) as tmp:
            tmp.write_bytes(b"new")
        assert path.read_bytes() == b"old"
        assert [p.name for p in tmp_path.iterdir()] == ["store.zip"]


def _wav(directory: Path, char: str, size: int = 20_000) -> Path:
    path = directory / f"{char * 16}.wav"
    path.write_bytes(b"x" * size)
    return path


@pytest.mark.parametrize(
    "spoil",
    [
        lambda entries: entries[0].update(result=None),
        lambda entries: entries[0].update(id="../escape"),
        lambda entries: entries.append(dict(entries[0])),
    ],
    ids=["bad_field", "bad_id", "duplicate"],
)
def test_one_rejected_entry_costs_no_audio(tmp_path: Path, spoil: Callable) -> None:
    store = DictationHistory(tmp_path)
    first = store.add("dictate", "one", "one", False, 1.0, b"\0\0" * 16000)
    second = store.add("dictate", "two", "two", False, 1.0, b"\0\0" * 16000)
    index = tmp_path / "index.json"
    data = json.loads(index.read_text(encoding="utf-8"))
    spoil(data["entries"])
    index.write_text(json.dumps(data), encoding="utf-8")
    original = index.read_bytes()

    reopened = DictationHistory(tmp_path)
    assert reopened.count() >= 1  # the usable entries are kept
    reopened.add("dictate", "three", "three", False, 1.0, None)
    DictationHistory(tmp_path).count()  # and the launch after that

    assert (tmp_path / f"{first}.wav").exists() and (tmp_path / f"{second}.wav").exists()
    assert damaged_copies(index)[0].read_bytes() == original


class TestRetainedRecordings:
    def test_they_are_counted_after_a_restart_with_no_entries(self, tmp_path: Path) -> None:
        (tmp_path / "index.json").write_text(DAMAGED, encoding="utf-8")
        _wav(tmp_path, "a")
        store = DictationHistory(tmp_path)
        store.delete(store.add("dictate", "new", "new", False, 1.0, None))

        store = DictationHistory(tmp_path)
        assert store.count() == 0
        size = 20_000 + len(DAMAGED)
        assert store.recovery() == {"files": 2, "recordings": 1, "bytes": size}
        assert store.usage_bytes() > size
        assert store.clear() == 0
        assert store.recovery() == {"files": 0, "recordings": 0, "bytes": 0}
        assert [p.name for p in tmp_path.iterdir()] == ["index.json"]

    def test_a_damaged_index_still_in_place_counts(self, tmp_path: Path) -> None:
        (tmp_path / "index.json").write_text(DAMAGED, encoding="utf-8")
        assert DictationHistory(tmp_path).recovery()["files"] == 1

    def test_a_healthy_history_has_none(self, tmp_path: Path) -> None:
        DictationHistory(tmp_path).add("dictate", "a", "a", False, 1.0, b"\0\0" * 100)
        assert DictationHistory(tmp_path).recovery()["files"] == 0

    def test_clearing_reports_what_it_could_not_delete(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "index.json").write_text(DAMAGED, encoding="utf-8")
        stuck = _wav(tmp_path, "a")
        real = Path.unlink

        def _unlink(self: Path, *args: Any, **kwargs: Any) -> None:
            if self.name == stuck.name:
                raise PermissionError(13, "in use")
            real(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", _unlink)
        store = DictationHistory(tmp_path)
        assert store.clear() == 1
        assert store.recovery()["recordings"] == 1


class TestTheCharacterModel:
    """It learns from typing too, so it gets the same protection."""

    @staticmethod
    def _predictor(directory: Path) -> Any:
        from src.prediction.hybrid_predictor import HybridPredictor

        return HybridPredictor(model_dir=directory, enable_llm=False)

    def test_a_locked_file_survives_the_save_on_quit(self, tmp_path: Path, locked: Any) -> None:
        first = self._predictor(tmp_path)
        first.learn("zorblax")
        first.save()
        path = tmp_path / "ppm_model.json"
        good = path.read_bytes()
        release = locked(path)
        second = self._predictor(tmp_path)
        release()
        with pytest.raises(OSError):
            second.save()
        assert path.read_bytes() == good

    def test_a_damaged_file_is_kept_until_cleared(self, tmp_path: Path) -> None:
        path = tmp_path / "ppm_model.json"
        path.write_text(DAMAGED, encoding="utf-8")
        predictor = self._predictor(tmp_path)
        predictor.save()
        assert damaged_copies(path)[0].read_text(encoding="utf-8") == DAMAGED
        predictor.clear_user_data()
        assert damaged_copies(path) == []


def test_an_idle_session_leaves_the_model_file_alone(tmp_path: Path) -> None:
    from src.prediction.hybrid_predictor import HybridPredictor

    first = HybridPredictor(model_dir=tmp_path, enable_llm=False)
    first.learn("zorblax")
    first.save()
    path = tmp_path / "ngram_model.json"
    then = 10**18
    os.utime(path, ns=(then, then))
    good = path.read_bytes()

    second = HybridPredictor(model_dir=tmp_path, enable_llm=False)
    assert second.save_learned() is False
    assert (path.stat().st_mtime_ns, path.read_bytes()) == (then, good)
    second.learn("zorblax")
    assert second.save_learned() is True


@pytest.mark.parametrize("kind", ["snippets", "key_actions"])
def test_a_refused_change_is_reported_and_not_adopted(
    tmp_path: Path, locked: Any, kind: str
) -> None:
    path = tmp_path / "store.json"
    action = {"type": "text", "text": "q"}
    if kind == "snippets":
        SnippetStore(path).load()
    else:
        KeyActionStore(path).set("F14", action)
    good = path.read_bytes()
    release = locked(path)
    if kind == "snippets":
        store = SnippetStore(path)
        store.load()
        release()
        before = store.get_all()
        attempts = [
            lambda: store.set(0, "L", "V"),
            lambda: store.set_color(0, "red"),
            lambda: store.add("L", "V"),
            lambda: store.delete(0),
            lambda: store.move(0, 1),
        ]
    else:
        store = KeyActionStore(path)
        store.load()
        release()
        before = store.get_all()
        attempts = [lambda: store.set("F13", action), lambda: store.clear("F14")]
    for attempt in attempts + attempts:  # a second Save is no more true
        assert attempt() is False
        assert store.save_problem == "unreadable"
    assert store.get_all() == before
    assert path.read_bytes() == good


def _open_snippets(path: Path) -> tuple:
    store = SnippetStore(path)
    store.load()
    values = [s["value"] for s in store.get_all()]
    return values, lambda n: store.set(0, f"new {n}", "v")


def _open_key_actions(path: Path) -> tuple:
    store = KeyActionStore(path)
    store.load()
    values = [a.get("text") for a in store.get_all().values()]
    return values, lambda n: store.set("f15", {"type": "text", "text": f"new {n}"})


def _open_analytics(path: Path) -> tuple:
    stats = _AnalyticsAt(path)

    def _save(n: int) -> None:
        stats.record_keystroke("a")
        stats.save()

    return list(stats._alltime_word_freq), _save


def _open_model(path: Path) -> tuple:
    predictor = NgramPredictor()
    predictor.load(path)

    def _save(n: int) -> None:
        predictor.learn("hello")
        predictor.save(path)

    return list(predictor.user_vocab), _save


_OPENERS = {
    "snippets": _open_snippets,
    "key_actions": _open_key_actions,
    "analytics": _open_analytics,
    "model": _open_model,
}


def _text(value: str) -> dict:
    return {"type": "text", "text": value}


@pytest.mark.parametrize(
    "kind,content",
    [
        ("snippets", {"snippets": [{"label": "a", "value": "keepme"}, "lost"]}),
        ("key_actions", {"actions": {"f13": _text("keepme"), "f14": {"type": "newer"}}}),
        ("analytics", {"word_freq": {"keepme": 3, "lost": "x"}}),
        ("model", {"user_vocab": {"keepme": 3, "lost": "x"}}),
    ],
    ids=list(_OPENERS),
)
def test_a_partly_readable_file_is_copied_once(tmp_path: Path, kind: str, content: dict) -> None:
    path = tmp_path / "store.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    original = path.read_bytes()
    values, save = _OPENERS[kind](path)
    assert "keepme" in values
    save(1)
    save(2)
    (copy,) = damaged_copies(path)
    assert copy.read_bytes() == original


_LONG = "x" * 30_000


@pytest.mark.parametrize(
    "kind,content",
    [
        ("snippets", {"snippets": [{"label": "a", "value": 7}]}),
        ("snippets", {"snippets": [{"label": "a" * 41, "value": "v"}]}),
        ("snippets", {"snippets": [{"label": "a", "value": _LONG}]}),
        ("snippets", {"snippets": [{"label": "a", "value": "v", "color": "newer"}]}),
        ("snippets", {"snippets": [{"label": "a", "value": "v"}] * 51}),
        ("snippets", {"snippets": [{"text": "wrong shape"}]}),
        ("key_actions", {"actions": {"f99": _text("v")}}),
        ("key_actions", {"actions": {"f13": _text(_LONG)}}),
        ("key_actions", {"actions": {"f13": {**_text("v"), "label": "a" * 13}}}),
        ("key_actions", {"actions": {"f13": {**_text("v"), "label": 4}}}),
        (
            "key_actions",
            {"actions": {"f13": {"type": "hotkey", "key": "s", "modifiers": ["hyper"]}}},
        ),
        ("analytics", {"keystrokes": -4}),
        ("analytics", {"minutes": -1.5}),
        ("analytics", {"key_freq": []}),
        ("analytics", {"word_freq": {"a": float("inf")}}),
        ("analytics", {"word_freq": {"a": float("nan"), "b": 1}}),
        ("analytics", {"word_freq": {f"w{i}": 1 for i in range(5001)}}),
        ("model", {"unigrams": []}),
        ("model", {"preferred": {"a": -1}}),
        ("model", {"user_bigrams": {"a": "x"}}),
        ("model", {"user_trigrams": {"a b": {"c": float("inf")}}}),
        ("model", {"capitalization": {"a": 1}}),
        ("model", {"taught_capitalization": "nasa"}),
        ("model", {"blacklist": ["ok", 1]}),
        ("model", {"total_words": "many"}),
        ("model", {"candidate_counts": {"a": 1}, "candidate_last_seen": {"a": float("inf")}}),
        ("model", {"candidate_last_seen": {"a": "yesterday"}}),
        ("model", {"tokens": {"555-123-4567": "x"}}),
        ("model", {"tokens": []}),
        ("model", {"pointer": {"1,1": [1, 0]}}),
        ("model", {"pointer": {"1,1": [1, float("nan"), 0]}}),
    ],
)
def test_every_discard_keeps_the_original(tmp_path: Path, kind: str, content: dict) -> None:
    path = tmp_path / "store.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    original = path.read_bytes()
    _OPENERS[kind](path)[1](1)
    assert [c.read_bytes() for c in damaged_copies(path)] == [original]


def _a_slur() -> str:
    lines = NgramPredictor().profile.slurs.read_text(encoding="utf-8").splitlines()
    return next(x.strip() for x in lines if x.strip() and not x.startswith("#"))


@pytest.mark.parametrize(
    "kind,content",
    [
        (
            "snippets",
            {
                "extra": 1,
                "snippets": [
                    {"label": " a\nb ", "value": "x\rz", "color": "RED"},
                    {"label": "", "value": ""},
                ],
            },
        ),
        (
            "key_actions",
            {
                "extra": 1,
                "actions": {
                    "f13": {
                        "type": "hotkey",
                        "key": "S",
                        "modifiers": ["Ctrl", "ctrl"],
                        "label": " a  b ",
                    }
                },
            },
        ),
        ("analytics", {"extra": 1, "keystrokes": 3.0, "word_freq": {"a": 1, "b": 0}}),
        (
            "model",
            {
                "extra": 1,
                "unigrams": {"the": 5, "q": 3, "SLUR": 2},
                "bigrams": {"hello": {"world": 2, "there": 0.0}},
                "user_vocab": {"zz": 1},
                "candidate_last_seen": {"orphan": 1.0},
                "tokens": {"plainword": 2},
            },
        ),
    ],
    ids=list(_OPENERS),
)
def test_intentional_clean_up_makes_no_copy(tmp_path: Path, kind: str, content: dict) -> None:
    path = tmp_path / "store.json"
    path.write_text(json.dumps(content).replace("SLUR", _a_slur()), encoding="utf-8")
    _, save = _OPENERS[kind](path)
    save(1)
    save(2)
    assert damaged_copies(path) == []


@pytest.mark.parametrize("kind", list(_OPENERS))
def test_what_a_store_writes_it_reads_in_full(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "store.json"
    if kind == "model":
        predictor = NgramPredictor()
        for _ in range(4):
            predictor.learn("hello there NASA friend. zorblax again")
        predictor.learn_capitalization("NASA")
        predictor.tokens.learn("555-123-4567")
        predictor.pointer.observe("1,1", 1.0, -1.0)
        predictor.save(path)
    else:
        _OPENERS[kind](path)[1](1)
    for n in (2, 3):
        _OPENERS[kind](path)[1](n)
    assert damaged_copies(path) == []


def test_history_text_cut_by_the_cap_is_copied(tmp_path: Path) -> None:
    store = DictationHistory(tmp_path)
    store.add("dictate", "a", "a", False, 1.0, None)
    index = tmp_path / "index.json"
    data = json.loads(index.read_text(encoding="utf-8"))
    data["entries"][0]["raw"] = _LONG
    index.write_text(json.dumps(data), encoding="utf-8")
    original = index.read_bytes()
    DictationHistory(tmp_path).add("dictate", "b", "b", False, 1.0, None)
    assert damaged_copies(index)[0].read_bytes() == original


class _Crash(BaseException):
    """The process dying: nothing in the writer may catch it."""


class TestAnAbandonedRecording:
    @staticmethod
    def _abandon(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        def _die(*_args: object) -> None:
            raise _Crash

        with monkeypatch.context() as patch:
            patch.setattr("src.dictation.history.os.replace", _die)
            with pytest.raises(_Crash):
                DictationHistory(folder).add("dictate", "a", "a", False, 1.0, b"\0\0" * 16000)
        (left,) = folder.glob(".wav-*.tmp")
        return left

    def test_it_is_counted_after_a_restart_and_cleared(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        left = self._abandon(tmp_path, monkeypatch)
        others = [tmp_path / n for n in (".wav-notes.txt", "other.tmp", ".wav-toolongname.tmp")]
        for other in others:
            other.write_bytes(b"x")
        store = DictationHistory(tmp_path)
        assert store.count() == 0
        assert store.recovery() == {"files": 1, "recordings": 1, "bytes": 32_044}
        assert left.exists()  # only an explicit clear removes it
        assert store.clear() == 0
        assert not left.exists()
        assert all(other.exists() for other in others)

    def test_a_locked_one_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        left = self._abandon(tmp_path, monkeypatch)
        real = Path.unlink

        def _unlink(self: Path, *args: Any, **kwargs: Any) -> None:
            if self.name == left.name:
                raise PermissionError(13, "in use")
            real(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", _unlink)
        store = DictationHistory(tmp_path)
        assert store.clear() == 1
        assert store.recovery()["recordings"] == 1


def test_an_infinite_timestamp_does_not_stop_the_engine(tmp_path: Path) -> None:
    from src.prediction.hybrid_predictor import HybridPredictor

    path = tmp_path / "ngram_model.json"
    path.write_text(
        '{"candidate_counts":{"zorblax":1},"candidate_last_seen":{"zorblax":1e309}}',
        encoding="utf-8",
    )
    original = path.read_bytes()
    predictor = HybridPredictor(model_dir=tmp_path, enable_llm=False)
    predictor.learn("hello")
    predictor.save()
    assert damaged_copies(path)[0].read_bytes() == original


def test_a_baseline_that_fails_does_not_stop_the_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.prediction.hybrid_predictor import HybridPredictor

    NgramPredictor().save(tmp_path / "ngram_model.json")

    def _boom(self: NgramPredictor) -> None:
        raise ValueError("no")

    monkeypatch.setattr(NgramPredictor, "mark_saved", _boom)
    assert HybridPredictor(model_dir=tmp_path, enable_llm=False).save_learned() is True


def _stopped_writer(path: Path, content: str) -> Path:
    """What a writer killed before its rename leaves behind."""
    fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    os.write(fd, content.encode("utf-8"))
    os.close(fd)
    return Path(name)


def _refuse_unlink(monkeypatch: pytest.MonkeyPatch, stuck: Path) -> None:
    real = Path.unlink

    def _unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name == stuck.name:
            raise PermissionError(13, "in use")
        real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _unlink)


class TestAClearRemovesEveryCopy:
    def test_the_history_index(self, tmp_path: Path) -> None:
        DictationHistory(tmp_path).add("dictate", "a", "a", False, 1.0, None)
        temp = _stopped_writer(tmp_path / "index.json", "a secret transcript")
        store = DictationHistory(tmp_path)
        assert store.recovery() == {"files": 1, "recordings": 0, "bytes": 19}
        assert store.clear() == 0
        assert not temp.exists()
        assert store.recovery()["files"] == 0

    def test_the_model(self, tmp_path: Path) -> None:
        from src.prediction.hybrid_predictor import HybridPredictor

        predictor = HybridPredictor(model_dir=tmp_path, enable_llm=False)
        temps = [
            _stopped_writer(tmp_path / name, "zorblax")
            for name in ("ngram_model.json", "ppm_model.json")
        ]
        assert predictor.clear_user_data() == []
        assert not any(temp.exists() for temp in temps)

    def test_a_lookalike_neighbour_survives(self, tmp_path: Path) -> None:
        path = tmp_path / "index.json"
        neighbours = [
            tmp_path / name
            for name in (
                "other.json.abcdefgh.tmp",
                "index.json.notes.tmp",
                "index.json.abcdefgh.tmp.bak",
                "index.json.ABCDEFGH.tmp",
            )
        ]
        for neighbour in neighbours:
            neighbour.write_text("x", encoding="utf-8")
        assert forget_failed_load(path) == []
        assert all(neighbour.exists() for neighbour in neighbours)

    def test_a_write_in_progress_is_not_listed(self, tmp_path: Path) -> None:
        path = tmp_path / "store.json"
        with atomic_write_via(path) as tmp:
            tmp.write_text("new", encoding="utf-8")
            assert abandoned_temps(path) == []
            assert forget_failed_load(path) == []
        assert path.read_text(encoding="utf-8") == "new"

    @pytest.mark.parametrize("target", ["ngram_model.json", "index.json"])
    def test_a_locked_copy_is_reported_and_goes_on_retry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
    ) -> None:
        temp = _stopped_writer(tmp_path / target, "zorblax")
        with monkeypatch.context() as patch:
            _refuse_unlink(patch, temp)
            assert forget_failed_load(tmp_path / target) == [temp]
        assert forget_failed_load(tmp_path / target) == []
        assert not temp.exists()

    def test_the_history_retry(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        temp = _stopped_writer(tmp_path / "index.json", "zorblax")
        store = DictationHistory(tmp_path)
        with monkeypatch.context() as patch:
            _refuse_unlink(patch, temp)
            assert store.clear() == 1
        assert store.clear() == 0
        assert not temp.exists()

    def test_clearing_an_api_key(self, tmp_path: Path) -> None:
        from src.dictation.config import DictationConfig

        target = tmp_path / "dictation.json"
        temp = _stopped_writer(target, "key")
        assert DictationConfig().delete_leftovers(target) is True
        assert not temp.exists()


class TestASaveSweepsItsOwnLeftovers:
    def test_a_stopped_save_is_gone_after_the_next_one(self, tmp_path: Path) -> None:
        path = tmp_path / "store.json"
        temp = _stopped_writer(path, "a deleted item")
        neighbour = _stopped_writer(tmp_path / "other.json", "not ours")
        atomic_write_text(path, "new")
        assert not temp.exists()
        assert neighbour.exists()
        assert path.read_text(encoding="utf-8") == "new"

    def test_the_library_writer_sweeps_too(self, tmp_path: Path) -> None:
        path = tmp_path / "store.zip"
        temp = _stopped_writer(path, "old")
        with atomic_write_via(path) as tmp:
            tmp.write_bytes(b"new")
        assert not temp.exists()

    def test_a_failed_save_sweeps_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "store.json"
        temp = _stopped_writer(path, "the only newer copy")

        def _boom(*_args: object) -> None:
            raise OSError("disk full")

        with monkeypatch.context() as patch:
            patch.setattr(atomic_write.os, "fsync", _boom)
            with pytest.raises(OSError):
                atomic_write_text(path, "new")
        assert temp.exists()

    def test_a_leftover_that_cannot_be_deleted_does_not_fail_the_save(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "store.json"
        temp = _stopped_writer(path, "locked")
        with monkeypatch.context() as patch:
            _refuse_unlink(patch, temp)
            atomic_write_text(path, "new")
        assert path.read_text(encoding="utf-8") == "new"
        assert forget_failed_load(path) == []

    def test_deleting_one_history_entry_leaves_it_in_no_leftover(self, tmp_path: Path) -> None:
        store = DictationHistory(tmp_path)
        entry_id = store.add("dictate", "a secret", "a secret", False, 1.0, None)
        temp = _stopped_writer(tmp_path / "index.json", "a secret")
        assert store.delete(entry_id)
        assert not temp.exists()


class TestAStoppedImportIsOwnedToo:
    def test_a_clear_removes_its_staging_file(self, tmp_path: Path) -> None:
        path = tmp_path / "ngram_model.json"
        staged = atomic_write.staging_path(path, "importing")
        staged.write_text("zorblax", encoding="utf-8")
        assert atomic_write.owned_copies(path) == [staged]
        assert forget_failed_load(path) == []
        assert not staged.exists()

    def test_a_save_leaves_a_staging_file_alone(self, tmp_path: Path) -> None:
        # An import may be between its write and its rename.
        path = tmp_path / "snippets.json"
        staged = atomic_write.staging_path(path, "flattening")
        staged.write_text("[]", encoding="utf-8")
        atomic_write_text(path, "new")
        assert staged.exists()

    def test_the_names_are_the_ones_the_import_always_used(self, tmp_path: Path) -> None:
        path = tmp_path / "ngram_model.json"
        assert atomic_write.staging_path(path, "importing").name == "ngram_model.json.importing"
        with pytest.raises(ValueError):
            atomic_write.staging_path(path, "tmp")


class TestAMalformedContextTableKeepsTheWords:
    @pytest.mark.parametrize("key", ["user_bigrams", "user_trigrams", "bigrams", "trigrams"])
    @pytest.mark.parametrize("bad", [None, ["x"], 5])
    def test_the_words_load_and_the_original_is_kept(
        self, tmp_path: Path, key: str, bad: object
    ) -> None:
        from src.prediction.ngram_predictor import NgramPredictor

        path = tmp_path / "ngram_model.json"
        original = json.dumps({"user_vocab": {"zorblax": 7}, key: bad})
        path.write_text(original, encoding="utf-8")
        model = NgramPredictor(model_path=path)
        assert model.user_vocab["zorblax"] == 7
        model.save(path)
        assert [c.read_text(encoding="utf-8") for c in damaged_copies(path)] == [original]
        assert NgramPredictor(model_path=path).user_vocab["zorblax"] == 7

    def test_a_healthy_file_makes_no_copy(self, tmp_path: Path) -> None:
        from src.prediction.ngram_predictor import NgramPredictor

        path = tmp_path / "ngram_model.json"
        path.write_text('{"user_vocab": {"zorblax": 7}, "user_bigrams": {}}', encoding="utf-8")
        NgramPredictor(model_path=path).save(path)
        assert damaged_copies(path) == []
