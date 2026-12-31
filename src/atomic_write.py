"""Tempfile-then-rename writes, shared by every persistent store.

Every loader in this codebase already rejects a corrupt file (a size cap,
a type check, a schema fallback), which only matters if a corrupt file can
happen in the first place. A plain ``open(path, "w")`` followed by a write
is exactly how one does: a crash, a killed process, or a power loss between
the open and the close leaves a truncated or half-written file in the
place the previous good one used to be, and for ``ngram_model.json`` that
is data the user cannot recreate. Writing to a temp file in the same
directory and renaming it into place means the swap is atomic at the
filesystem level: a reader (or a re-launch) sees either the old file or
the new one, never a partial one.

It also keeps a failed *load* from destroying the file. Every loader falls
back to an empty or default state when its file cannot be used, and the next
save would then replace the user's data with that fallback. So a loader
reports how it went, and the writers here act on it:

* The file could not be opened (another program held it): it is probably
  fine, so nothing replaces it until a load succeeds.  Saves raise
  ``OSError``, which every store already handles.
* The file was read but its content is damaged: it is moved aside, next to
  the original, before the first save takes its place.

The writers therefore leave files of their own beside a store: those damaged
copies, and the temporary file of a write that was stopped part way.  An
explicit clear has to remove them too, so this module is also the one place
that knows their names (:func:`owned_copies`).
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_logger = logging.getLogger("AtomicWrite")

# Stores whose last load failed, by absolute path.
_unopened: set[str] = set()
_damaged: set[str] = set()

# What ``tempfile.mkstemp`` puts between the prefix and the suffix.
_TEMP_RANDOM = r"[a-z0-9_]{8}"
# Temp files of writes in progress in this process, which no clear may touch.
# The lock spans creating one and listing it, so a scan never sees it unlisted.
_live_temps: set[str] = set()
_temps_lock = threading.Lock()
# Fixed-name files another writer stages beside its target (the Data Backup
# import).  Named here so that writer and the inventory cannot disagree.
_STAGING_KINDS = ("importing", "flattening")


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def load_succeeded(path: Path) -> None:
    """Record that *path* was loaded, so saves may replace it."""
    _unopened.discard(_key(path))
    _damaged.discard(_key(path))


def load_failed(path: Path, error: BaseException | None = None) -> None:
    """Record that *path* exists but could not be loaded.

    An ``OSError`` means the content was never seen. Anything else, or no
    error at all (a size cap), is a verdict on the content.
    """
    load_succeeded(path)
    (_unopened if isinstance(error, OSError) else _damaged).add(_key(path))


def is_unopened(path: Path) -> bool:
    """Whether saves to *path* are refused because it could not be opened."""
    return _key(path) in _unopened and path.exists()


def damaged_copies(path: Path) -> list[Path]:
    """The damaged versions of *path* that were moved aside."""
    try:
        return sorted(
            p for p in path.parent.iterdir() if p.name.startswith(f"{path.name}.damaged-")
        )
    except OSError:
        return []


def abandoned_temps(path: Path) -> list[Path]:
    """Temporary files a stopped write of *path* left behind."""
    name = re.compile(re.escape(f"{path.name}.") + _TEMP_RANDOM + re.escape(".tmp"))
    with _temps_lock:
        try:
            return sorted(
                p
                for p in path.parent.iterdir()
                if name.fullmatch(p.name) and _key(p) not in _live_temps
            )
        except OSError:
            return []


def staging_path(path: Path, kind: str) -> Path:
    """Where a writer that stages *path* under a fixed name keeps its temp file."""
    if kind not in _STAGING_KINDS:
        raise ValueError(f"unknown staging kind: {kind}")
    return path.with_name(f"{path.name}.{kind}")


def staged_leftovers(path: Path) -> list[Path]:
    """Staging files of *path* that a stopped import left behind."""
    return [p for p in (staging_path(path, kind) for kind in _STAGING_KINDS) if p.exists()]


def owned_copies(path: Path) -> list[Path]:
    """Every other file the writers made that holds data from *path*."""
    return damaged_copies(path) + abandoned_temps(path) + staged_leftovers(path)


def _sweep_abandoned(path: Path) -> None:
    """After a save of *path*: drop what earlier, stopped saves of it left.

    The new file supersedes them, and a save is how every deletion of a
    single item is made permanent, so without this the deleted item would
    live on in a leftover nothing reads.  Best effort: one that cannot be
    deleted is retried by the next save, and reported by an explicit clear.
    """
    for temp in abandoned_temps(path):
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def delete_copies(path: Path) -> list[Path]:
    """Delete :func:`owned_copies` of *path*; return the ones still there."""
    left = []
    for copy in owned_copies(path):
        try:
            copy.unlink(missing_ok=True)
        except OSError:
            _logger.warning("Could not delete %s", copy.name, exc_info=True)
            left.append(copy)
    return left


def forget_failed_load(path: Path) -> list[Path]:
    """Let *path* be replaced and delete every copy of it.

    For when the user asks for the data to be cleared: a copy kept for
    recovery is still their data.  Returns the files that could not be
    deleted, so the caller can say so; empty means none are left.
    """
    load_succeeded(path)
    return delete_copies(path)


def _protect_unloaded(path: Path) -> None:
    """Keep the file at *path* if it was never loaded; raise if it must stay."""
    key = _key(path)
    if key not in _unopened and key not in _damaged:
        return
    if path.exists():
        if key in _unopened:
            raise OSError(f"{path.name} could not be opened when it was loaded, so it is kept")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        aside = path.with_name(f"{path.name}.damaged-{stamp}")
        extra = 1
        # The name is good to the second, and a copy already kept is the
        # user's data too: never replace it with a later one.
        while aside.exists():
            extra += 1
            aside = path.with_name(f"{path.name}.damaged-{stamp}-{extra}")
        os.replace(path, aside)
        _logger.warning("%s was damaged; kept as %s", path.name, aside.name)
    load_succeeded(path)


def _create_temp(path: Path) -> tuple[int, Path]:
    with _temps_lock:
        fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        _live_temps.add(_key(Path(name)))
    return fd, Path(name)


def _release_temp(tmp_path: Path) -> None:
    with _temps_lock:
        _live_temps.discard(_key(tmp_path))


def atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    mode: int | None = None,
) -> None:
    """Write *text* to *path* atomically.

    Creates the parent directory if needed, writes to a temp file in that
    same directory (so the final rename stays on one filesystem and is
    atomic), flushes and fsyncs before closing (a rename can otherwise
    land before the bytes do, on some filesystems), then ``os.replace``s
    it into place. If *mode* is given, the temp file's permissions are
    narrowed before the rename (a no-op, swallowed, on Windows). On any
    exception the temp file is removed and the exception re-raised; the
    caller's own exception handling and logging are untouched by this
    helper on purpose.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = _create_temp(path)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        _protect_unloaded(path)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    finally:
        _release_temp(tmp_path)
    _sweep_abandoned(path)


@contextmanager
def atomic_write_via(path: Path) -> Iterator[Path]:
    """Yield a temp path beside *path*; move it onto *path* if the block ends cleanly.

    For a file a library must write itself (a zip, a WAV) rather than a
    string.  The temp file is a sibling, so the final ``os.replace`` stays
    on one filesystem.  It is fsynced after the block closes it.  On any
    exception, ``BaseException`` included, the temp file is removed and
    *path* is left exactly as it was.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = _create_temp(path)
    try:
        os.close(fd)
        yield tmp_path
        with open(tmp_path, "rb+") as fh:
            os.fsync(fh.fileno())
        _protect_unloaded(path)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    finally:
        _release_temp(tmp_path)
    _sweep_abandoned(path)


def atomic_write_json(
    path: Path,
    data: Any,
    *,
    indent: int | None = None,
    ensure_ascii: bool = True,
    mode: int | None = None,
) -> None:
    """Serialise *data* to JSON and write it atomically via :func:`atomic_write_text`.

    Serialisation happens before any file is touched, so a value that
    ``json.dumps`` refuses (a non-serialisable object, a circular
    reference) never creates a temp file at all.

    ``allow_nan=False`` is deliberate and load-bearing.  ``json.load``
    accepts bare ``NaN`` / ``Infinity`` (they are not legal JSON, but
    Python emits and reads them by default), and every store here is
    replace-on-import from an archive the user picked.  With the default
    ``allow_nan=True`` a NaN count smuggled in through one import is
    read into memory, survives scoring as a value that compares False
    against everything, and is then **written straight back out** on the
    next save -- so a single hostile or corrupt archive corrupts the
    user's real model permanently, across restarts.  Refusing at the
    write boundary turns that into a loud, recoverable failure instead.
    """
    text = json.dumps(data, indent=indent, ensure_ascii=ensure_ascii, allow_nan=False)
    atomic_write_text(path, text, mode=mode)
