"""The last few dictation runs, kept so a lost sentence can be recovered.

Each entry is the raw transcript, what was finally produced (cleaned text,
or a written draft), and, when it was captured, the audio as a 16 kHz mono
WAV.  The point is recovery: a dictated paragraph that landed in the wrong
window, or a cleanup that mangled something, is otherwise gone, and for
someone who types slowly that is minutes of work.

Layout, under ``<config>/dictation_history/``: one ``index.json`` and one
``<id>.wav`` per entry that has audio.

Three rules are load-bearing:

* **A file path is never read from the index.**  The WAV for an entry is
  always built from its id, and an id is only accepted if it matches
  ``^[0-9a-f]{16}$``.  The index is a file a user, an older build or a
  restored backup may have damaged, so a stored path would be a
  path-traversal primitive for the delete and play calls.
* **Nothing here raises on IO trouble.**  History is a convenience riding
  alongside typing; a full disk must not break dictation.  Failures are
  logged at WARNING without content and the call returns False or skips.
* **This is typed-content storage, so it is excluded from the Data Backup
  archive** (``data_export`` is an allow-list and never names it;
  ``tests/test_dictation_history.py`` pins that) and nothing here logs a
  transcript.  It lives in the config dir, so the Delete / Clear calls and
  the toggle are the user's way to remove it.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..atomic_write import (
    atomic_write_json,
    damaged_copies,
    forget_failed_load,
    load_failed,
    load_succeeded,
    owned_copies,
)
from .config import DEFAULT_HISTORY_LIMIT_MB

_logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1

#: A ceiling, not the working limit: the user's megabyte budget decides
#: how many runs are kept, and under "No limit" (0) this alone bounds the
#: store.  The oldest run goes when it is reached.
MAX_ENTRIES = 5000
#: Sized for `MAX_ENTRIES` ordinary runs (a few KB each once escaped and
#: indented).  Pruning still keeps the saved index under it, so a store of
#: huge non-ASCII runs sheds the oldest rather than saving an index the
#: loader would refuse.
MAX_INDEX_BYTES = 16 * 1024 * 1024
MAX_TEXT_CHARS = 20_000
MAX_SECONDS = 3600.0
#: A recording's recorded size is only bookkeeping for the budget; a value
#: past this is a damaged index, not audio.
_MAX_AUDIO_BYTES = 1 << 40

_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_WAV_RE = re.compile(r"^([0-9a-f]{16})\.wav$")
#: The name `_write_wav` gives a recording before renaming it: its prefix and
#: suffix around `tempfile`'s eight characters.  One still there was abandoned
#: by a crash: the write runs to completion on the UI thread, as do the scan
#: and the clear, so neither can ever see a write in progress.
_TMP_WAV_RE = re.compile(r"^\.wav-[a-z0-9_]{8}\.tmp$")
PURPOSES = ("dictate", "write")

# Match `audio.SAMPLE_RATE` / `CHANNELS`; spelled here so this module
# imports no Qt.
_SAMPLE_RATE = 16000
_CHANNELS = 1
_SAMPLE_WIDTH = 2


def _root() -> Path:
    from ..platform import get_config_dir

    return get_config_dir() / "dictation_history"


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and _ID_RE.match(value) is not None


def _cut_by_cap(raw: Any) -> bool:
    """Whether a stored entry holds more text than loading it keeps."""
    return isinstance(raw, dict) and any(
        isinstance(raw.get(k), str) and len(raw[k]) > MAX_TEXT_CHARS for k in ("raw", "result")
    )


def _clean_entry(raw: Any) -> dict[str, Any] | None:
    """Validate one stored entry, or ``None`` to drop it."""
    if not isinstance(raw, dict) or not _valid_id(raw.get("id")):
        return None
    purpose = raw.get("purpose")
    text_raw = raw.get("raw")
    result = raw.get("result")
    if purpose not in PURPOSES or not isinstance(text_raw, str) or not isinstance(result, str):
        return None
    created = raw.get("created")
    stored_seconds = raw.get("seconds")
    seconds = 0.0
    if isinstance(stored_seconds, (int, float)) and not isinstance(stored_seconds, bool):
        try:
            seconds = float(stored_seconds)
        except OverflowError:
            seconds = 0.0
        if not math.isfinite(seconds):
            seconds = 0.0
    entry = {
        "id": raw["id"],
        "created": created[:40] if isinstance(created, str) else "",
        "purpose": purpose,
        "raw": text_raw[:MAX_TEXT_CHARS],
        "result": result[:MAX_TEXT_CHARS],
        "cleaned": raw.get("cleaned") is True,
        "seconds": max(0.0, min(MAX_SECONDS, seconds)),
    }
    # Optional: an entry from an older build has none, and `_load` measures
    # it once.  Recorded so pruning never stats thousands of files.
    audio_bytes = raw.get("audio_bytes")
    if isinstance(audio_bytes, int) and not isinstance(audio_bytes, bool):
        entry["audio_bytes"] = max(0, min(_MAX_AUDIO_BYTES, audio_bytes))
    return entry


class DictationHistory:
    """The on-disk history.  Newest entry first in memory and on disk."""

    def __init__(
        self, directory: Path | None = None, limit_bytes: int = DEFAULT_HISTORY_LIMIT_MB << 20
    ) -> None:
        self._explicit_dir = directory
        #: Total bytes the WAVs plus the index may use; oldest runs go first.
        #: 0 means no byte limit.
        self.limit_bytes = limit_bytes
        self._entries: list[dict[str, Any]] | None = None
        #: Encoded length of each entry's JSON by id, so the index size is a
        #: sum rather than a re-encode of every run on each save.
        self._sizes: dict[str, int] = {}
        #: The index on disk was not read in full and has not been replaced.
        self._unread_index = False

    # --- paths ----------------------------------------------------------

    def _dir(self) -> Path:
        return self._explicit_dir if self._explicit_dir is not None else _root()

    def directory(self) -> Path:
        """The history folder, created if absent so it can be opened."""
        directory = self._dir()
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _index_path(self) -> Path:
        return self._dir() / "index.json"

    def _wav_path(self, entry_id: str) -> Path:
        # Only ever called with an id that passed `_valid_id`.
        return self._dir() / f"{entry_id}.wav"

    # --- loading --------------------------------------------------------

    def _load(self) -> list[dict[str, Any]]:
        if self._entries is not None:
            return self._entries
        entries: list[dict[str, Any]] = []
        rejected = False
        path = self._index_path()
        try:
            if path.exists():
                if path.stat().st_size > MAX_INDEX_BYTES:
                    _logger.warning("dictation history index exceeds the size cap, ignoring it")
                    load_failed(path)
                    rejected = True
                else:
                    with open(path, encoding="utf-8") as fh:
                        data = json.load(fh)
                    items = data.get("entries") if isinstance(data, dict) else None
                    if not isinstance(items, list):
                        raise ValueError("the index holds no list of entries")
                    seen: set[str] = set()
                    for item in items:
                        cleaned = _clean_entry(item)
                        if cleaned is not None and cleaned["id"] not in seen:
                            seen.add(cleaned["id"])
                            entries.append(cleaned)
                    # One entry lost is an incomplete read: its recording
                    # would look unowned, and the next save would drop it.
                    if (
                        len(entries) < len(items)
                        or len(entries) > MAX_ENTRIES
                        or any(_cut_by_cap(item) for item in items)
                    ):
                        _logger.warning("dictation history index was only partly usable")
                        load_failed(path)
                        rejected = True
                    else:
                        load_succeeded(path)
        except (OSError, ValueError, RecursionError) as exc:
            _logger.warning("dictation history index could not be read", exc_info=True)
            load_failed(path, exc)
            entries = []
            rejected = True
        self._unread_index = rejected
        self._entries = entries[:MAX_ENTRIES]
        for entry in self._entries:
            if "audio_bytes" not in entry:
                entry["audio_bytes"] = self._measure_audio(entry["id"])
        if not rejected and not damaged_copies(path):
            # An index that could not be read says nothing about which
            # recordings are owned, so sweeping "orphans" against an empty
            # list would delete every one of them.  That stays true on later
            # launches: the index that replaced it loads cleanly but lists
            # only newer runs, so the sweep waits until the damaged copy is
            # gone (clearing History deletes it).
            self._remove_orphans()
        return self._entries

    def _remove_orphans(self) -> None:
        """Delete WAVs no entry owns.  Only files named ``<valid-id>.wav``."""
        assert self._entries is not None
        known = {e["id"] for e in self._entries}
        try:
            directory = self._dir()
            if not directory.is_dir():
                return
            for child in directory.iterdir():
                match = _WAV_RE.match(child.name)
                if match and match.group(1) not in known and child.is_file():
                    self._unlink(child)
        except OSError:
            _logger.warning("dictation history could not be scanned", exc_info=True)

    def _recovery_files(self) -> list[tuple[Path, int]]:
        """Files kept that no listed entry accounts for, with their sizes.

        Damaged index copies, an index that was not read in full and is still
        in place, recordings no entry owns, and recordings and index writes
        abandoned part way.
        """
        known = {e["id"] for e in self._load()}
        index = self._index_path()
        paths = owned_copies(index)
        if self._unread_index and index.exists():
            paths.append(index)
        try:
            with os.scandir(self._dir()) as children:
                for child in children:
                    match = _WAV_RE.match(child.name)
                    unowned = match is not None and match.group(1) not in known
                    if (unowned or _TMP_WAV_RE.match(child.name)) and child.is_file():
                        paths.append(Path(child.path))
        except FileNotFoundError:
            pass
        except OSError:
            _logger.warning("dictation history could not be scanned", exc_info=True)
        found = []
        for path in paths:
            try:
                found.append((path, path.stat().st_size))
            except OSError:
                found.append((path, 0))
        return found

    def recovery(self) -> dict[str, int]:
        """What is retained beyond the entries: counts and bytes, never paths."""
        files = self._recovery_files()
        return {
            "files": len(files),
            "recordings": sum(
                1 for path, _ in files if path.suffix == ".wav" or _TMP_WAV_RE.match(path.name)
            ),
            "bytes": sum(size for _, size in files),
        }

    def _measure_audio(self, entry_id: str) -> int:
        try:
            return self._wav_path(entry_id).stat().st_size
        except OSError:
            return 0

    def _entry_size(self, entry: dict[str, Any]) -> int:
        size = self._sizes.get(entry["id"])
        if size is None:
            size = len(json.dumps(entry, ensure_ascii=True))
            self._sizes[entry["id"]] = size
        return size

    @staticmethod
    def _unlink(path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            _logger.warning("dictation history file could not be removed", exc_info=True)

    # --- saving ---------------------------------------------------------

    def _payload(self) -> dict[str, Any]:
        assert self._entries is not None
        return {"schema_version": SCHEMA_VERSION, "entries": self._entries}

    def _encoded_bytes(self) -> int:
        """The size the index will have on disk, in the writer's own encoding.

        ``atomic_write_json`` escapes non-ASCII, so a character of
        Japanese costs six bytes rather than three; the only honest
        measure is to encode the payload exactly as the writer will.  The
        writer is compact (no indent), so the total is the wrapper plus each
        entry's cached length plus the ", " between entries.
        """
        entries = self._load()
        wrapper = len(json.dumps({**self._payload(), "entries": []}, ensure_ascii=True))
        body = sum(self._entry_size(e) for e in entries) + 2 * max(0, len(entries) - 1)
        return wrapper + body

    def _save(self) -> bool:
        try:
            atomic_write_json(self._index_path(), self._payload())
        except OSError:
            _logger.warning("dictation history index could not be saved", exc_info=True)
            return False
        self._unread_index = False
        return True

    def _write_wav(self, entry_id: str, pcm: bytes) -> bool:
        directory = self._dir()
        tmp_name = ""
        try:
            directory.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=".wav-", suffix=".tmp")
            with os.fdopen(fd, "wb") as fh, wave.open(fh, "wb") as wav:
                wav.setnchannels(_CHANNELS)
                wav.setsampwidth(_SAMPLE_WIDTH)
                wav.setframerate(_SAMPLE_RATE)
                wav.writeframes(pcm[: len(pcm) - (len(pcm) % _SAMPLE_WIDTH)])
            os.replace(tmp_name, self._wav_path(entry_id))
            return True
        except (OSError, wave.Error):
            _logger.warning("dictation history audio could not be saved", exc_info=True)
            if tmp_name:
                self._unlink(Path(tmp_name))
            return False

    def _audio_bytes(self) -> int:
        return sum(e.get("audio_bytes", 0) for e in self._load())

    def usage_bytes(self) -> int:
        """Bytes the history occupies: recordings, index and recovery files."""
        self._load()
        return self._audio_bytes() + self._encoded_bytes() + self.recovery()["bytes"]

    def set_limit_bytes(self, limit_bytes: int) -> None:
        """Change the budget and prune to it now, so a lower limit frees space."""
        self.limit_bytes = limit_bytes
        dropped = self._prune()
        if self._save():
            self._release(dropped)
        else:
            self._restore(dropped)

    def _prune(self) -> list[dict[str, Any]]:
        """Pop entries over the budget, oldest first, and return them.

        Nothing is unlinked here: the caller saves the index and then calls
        :meth:`_release`, or :meth:`_restore` if the save failed, so the
        index stays the commit point and no audio goes before it.
        """
        entries = self._load()
        dropped: list[dict[str, Any]] = []
        while len(entries) > MAX_ENTRIES:
            dropped.append(entries.pop())
        # Oldest entries go first when the budget is exceeded.  The newest
        # is never evicted by its own size alone: a single long run over
        # the limit is still the one the user most needs back.  Sizes are
        # measured once and subtracted as entries go, because re-measuring
        # per drop is quadratic and this runs on the UI thread.
        if self.limit_bytes > 0 and len(entries) > 1:
            sizes = [e.get("audio_bytes", 0) for e in entries]
            each = [self._entry_size(e) + 2 for e in entries]
            total = sum(sizes) + self._encoded_bytes()
            while len(entries) > 1 and total > self.limit_bytes:
                dropped.append(entries.pop())
                total -= sizes.pop() + each.pop()
        # The index has a byte cap of its own, and `_load` refuses a file
        # over it unread.  Each entry's text is capped, but thousands of
        # entries of non-ASCII text at the cap encode past the index cap,
        # and a saved index the loader rejects reads back as nothing.
        while len(entries) > 1 and self._encoded_bytes() > MAX_INDEX_BYTES:
            for _ in range(max(1, len(entries) // 20)):
                if len(entries) > 1:
                    dropped.append(entries.pop())
        return dropped

    def _release(self, dropped: list[dict[str, Any]]) -> None:
        """Delete the audio of entries whose removal the index now records."""
        for entry in dropped:
            self._sizes.pop(entry["id"], None)
            self._unlink(self._wav_path(entry["id"]))

    def _restore(self, dropped: list[dict[str, Any]]) -> None:
        """Put pruned entries back at the old end, after a failed save."""
        assert self._entries is not None
        self._entries.extend(reversed(dropped))

    # --- public API -----------------------------------------------------

    def add(
        self,
        purpose: str,
        raw: str,
        result: str,
        cleaned: bool,
        seconds: float,
        pcm: bytes | None,
    ) -> str:
        """Record a run.  Returns its id, or ``""`` if it could not be kept."""
        if purpose not in PURPOSES:
            return ""
        entries = self._load()
        entry_id = secrets.token_hex(8)
        entry = _clean_entry(
            {
                "id": entry_id,
                "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "purpose": purpose,
                "raw": raw,
                "result": result,
                "cleaned": bool(cleaned),
                "seconds": seconds,
            }
        )
        if entry is None:  # pragma: no cover - the literal above is always valid
            return ""
        entry["audio_bytes"] = (
            self._measure_audio(entry_id) if pcm and self._write_wav(entry_id, pcm) else 0
        )
        entries.insert(0, entry)
        dropped = self._prune()
        if not self._save():
            # The index on disk still lists the old runs, so their audio
            # stays. The new run stays in memory with its audio for this
            # session (speech is never lost); it just is not on disk.
            self._restore(dropped)
            return ""
        self._release(dropped)
        return entry_id

    def count(self) -> int:
        return len(self._load())

    def entries(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Newest first, at most *limit*.  No filesystem paths, only ``hasAudio``.

        The page matters: ``hasAudio`` is a filesystem check per entry.
        """
        out: list[dict[str, Any]] = []
        for entry in self._load()[: None if limit is None else max(0, limit)]:
            item = dict(entry)
            item["hasAudio"] = self._wav_path(entry["id"]).is_file()
            out.append(item)
        return out

    def get(self, entry_id: str) -> dict[str, Any] | None:
        if not _valid_id(entry_id):
            return None
        for entry in self._load():
            if entry["id"] == entry_id:
                return dict(entry)
        return None

    def audio_path(self, entry_id: str) -> Path | None:
        if self.get(entry_id) is None:
            return None
        path = self._wav_path(entry_id)
        return path if path.is_file() else None

    def update_result(self, entry_id: str, result: str, cleaned: bool = True) -> bool:
        if not _valid_id(entry_id) or not isinstance(result, str):
            return False
        for entry in self._load():
            if entry["id"] == entry_id:
                entry["result"] = result[:MAX_TEXT_CHARS]
                entry["cleaned"] = bool(cleaned)
                self._sizes.pop(entry_id, None)
                return self._save()
        return False

    def delete(self, entry_id: str) -> bool:
        if not _valid_id(entry_id):
            return False
        entries = self._load()
        for i, entry in enumerate(entries):
            if entry["id"] == entry_id:
                removed = entries.pop(i)
                if not self._save():
                    entries.insert(i, removed)
                    return False
                self._release([removed])
                return True
        return False

    def clear(self) -> int:
        """Delete everything.  Returns how many files could not be deleted."""
        entries = self._load()
        removed = list(entries)
        entries.clear()
        forget_failed_load(self._index_path())
        if not self._save():
            entries.extend(removed)
            # The index and every recording it lists are still there.
            return 1 + len(removed) + len(self._recovery_files())
        self._release(removed)
        self._remove_orphans()
        for path, _ in self._recovery_files():
            if _TMP_WAV_RE.match(path.name):
                self._unlink(path)
        return len(self._recovery_files())
