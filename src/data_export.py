"""
User data export / import.

Bundles a user's prediction model, lifetime analytics, and imported
vocabulary packs into a single ``.zip`` archive that can be moved
between machines. Telemetry state (``telemetry.json`` — contains the
anon_id) is intentionally excluded. Copying it across machines would
link the user's contributions, which the telemetry consent docs
explicitly promise not to do (see ``docs/architecture/TELEMETRY.md``).

Archive layout
--------------
A normal ``.zip``::

    manifest.json
    models/ngram_model.json
    models/ppm_model.json
    analytics.json
    snippets.json
    packs/<pack_id>/dictionary.txt
    packs/<pack_id>/bigrams.txt          (optional)
    packs/<pack_id>/trigrams.txt         (optional)
    packs/<pack_id>/pack.json            (optional)

``manifest.json`` carries the schema version, app version that wrote
the file, an ISO-8601 UTC timestamp, the list of file paths included,
and the list of pack ids. Future schema bumps refuse incompatible
files at inspect time so the user sees a clear error rather than a
half-restored state.

Security
--------
Import validates every entry:

- name does not contain ``..`` components or absolute paths (zip-slip);
- per-file uncompressed size is capped (``_MAX_FILE_BYTES``);
- total uncompressed size is capped (``_MAX_TOTAL_UNCOMPRESSED``);
- only members matching the expected layout are extracted; anything
  else is silently ignored;
- every member the import is about to write is read in full, against
  the same caps, before any live file is replaced, so a corrupt or
  oversize member fails the import while the destination is still
  intact (see ``_prevalidate_extractable_members``).

Replace semantics
-----------------
Import is *replace*, not *merge*. Imported files overwrite the
corresponding files in the config directory; packs not present in the
archive are removed (the imported state is "the user's full snapshot
at export time"). Before applying, the current state is written to a
timestamped rescue archive in ``<config_dir>/exports/`` so the user
can roll back by importing that file.
"""

from __future__ import annotations

import json
import logging
import lzma
import shutil
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, List, Optional, Set

from .atomic_write import atomic_write_via
from .prediction.pack_ids import PACK_ID_RE, is_valid_pack_id

_logger = logging.getLogger("DataExport")

SCHEMA_VERSION = 1

# Files we include (relative to config_dir) mapped to their target
# name inside the archive. The two are kept symmetric for now but
# split so a future rename in config_dir doesn't break old archives.
_MODEL_FILES = {
    "models/ngram_model.json": "models/ngram_model.json",
    "models/ppm_model.json": "models/ppm_model.json",
    "analytics.json": "analytics.json",
    # User-defined quick-insert snippets (name / email / phone / address
    # / canned phrases).  Included so the user's snippets move between
    # machines with the rest of their data.  Like the model files this
    # is replace-on-import; the bridge calls SnippetStore.reload_from_disk
    # afterwards so the running session picks it up without a restart.
    "snippets.json": "snippets.json",
}

# Hard caps. A legitimate export grown through normal use sits well
# under these; anything bigger suggests a corrupt / crafted file and
# is refused rather than risking OOM or filesystem-fill on import.
_MAX_ARCHIVE_BYTES = 200 * 1024 * 1024  # zip-on-disk cap
_MAX_FILE_BYTES = 75 * 1024 * 1024  # per-entry uncompressed
_MAX_TOTAL_UNCOMPRESSED = 500 * 1024 * 1024  # sum of uncompressed

# Pack ids are already sanitised by PackManager.import_pack but we
# re-check on export AND on import: defence against a hand-edited
# archive substituting `../escape` for a pack id. The pattern, the
# reserved-device-name check and the combined predicate all live in
# src/prediction/pack_ids.py, imported above, so this rule and
# PackManager's copy of it cannot drift the way they once did.

_REQUIRED_PACK_FILE = "dictionary.txt"
_PACK_FILES = frozenset({"dictionary.txt", "bigrams.txt", "trigrams.txt", "pack.json"})

# Chunk size for the bounded copy used during extraction (see
# _bounded_copy). Arbitrary but reasonable: big enough to be efficient,
# small enough that overshoot past a cap is bounded to one chunk.
_COPY_CHUNK_BYTES = 1024 * 1024


class DataExportError(Exception):
    """Raised when an export or import fails."""


@dataclass
class ExportSummary:
    """Lightweight description of an export archive's contents."""

    path: Path
    schema_version: int
    app_version: str
    exported_at: str
    files: List[str] = field(default_factory=list)
    pack_ids: List[str] = field(default_factory=list)
    bytes: int = 0


def _read_app_version() -> str:
    try:
        from . import __version__ as v_mod

        return str(getattr(v_mod, "__version__", "unknown"))
    except Exception:
        return "unknown"


def suggested_export_name(now: Optional[datetime] = None) -> str:
    """Default filename for a fresh export, e.g. ``Alpha-OSK-Export-2026-05-19-143022.zip``."""
    now = now or datetime.now()
    return f"Alpha-OSK-Export-{now.strftime('%Y-%m-%d-%H%M%S')}.zip"


def export_user_data(config_dir: Path, dest: Path) -> ExportSummary:
    """Write the current user data in *config_dir* to a zip at *dest*.

    Returns an :class:`ExportSummary` describing what was written.
    Raises :class:`DataExportError` if *config_dir* is missing or
    *dest* is not writable.
    """
    config_dir = Path(config_dir)
    dest = Path(dest)
    if not config_dir.is_dir():
        raise DataExportError(f"Config directory not found: {config_dir}")

    dest.parent.mkdir(parents=True, exist_ok=True)

    files_included: List[str] = []
    pack_ids: List[str] = []
    file_payloads: List[tuple[str, Path]] = []

    for relpath, archive_name in _MODEL_FILES.items():
        src = config_dir / relpath
        if src.is_file():
            file_payloads.append((archive_name, src))
            files_included.append(archive_name)

    packs_dir = config_dir / "packs"
    if packs_dir.is_dir():
        for pack_entry in sorted(packs_dir.iterdir()):
            if not pack_entry.is_dir():
                continue
            # A reserved-name pack can only exist on a platform that never
            # enforced the restriction (e.g. it was created on Linux); skip
            # it here too so export never produces an archive that would
            # abort partway through re-import on Windows.
            if not is_valid_pack_id(pack_entry.name):
                _logger.warning(
                    "Skipping pack with non-sanitised id during export: %s",
                    pack_entry.name,
                )
                continue
            # Skip symlinks that point outside packs_dir.
            try:
                resolved = pack_entry.resolve()
            except OSError:
                continue
            if not str(resolved).startswith(str(packs_dir.resolve())):
                _logger.warning(
                    "Skipping pack that resolves outside packs_dir: %s",
                    pack_entry.name,
                )
                continue
            if not (pack_entry / _REQUIRED_PACK_FILE).is_file():
                continue
            pack_ids.append(pack_entry.name)
            for f in pack_entry.iterdir():
                if not f.is_file():
                    continue
                if f.name not in _PACK_FILES:
                    continue
                archive_name = f"packs/{pack_entry.name}/{f.name}"
                file_payloads.append((archive_name, f))
                files_included.append(archive_name)

    timestamp = datetime.now(timezone.utc).isoformat()
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "app_version": _read_app_version(),
        "exported_at": timestamp,
        "files": files_included,
        "pack_ids": pack_ids,
    }

    try:
        # Written beside dest and swapped in, so a failure part-way never
        # truncates a good backup that is already there.
        with atomic_write_via(dest) as tmp:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.json", json.dumps(manifest, indent=2))
                for archive_name, src in file_payloads:
                    zf.write(src, archive_name)
    except OSError as exc:
        raise DataExportError(f"Failed to write export to {dest}: {exc}") from exc

    _logger.info(
        "Exported %d files (%d packs) to %s",
        len(files_included),
        len(pack_ids),
        dest,
    )
    return ExportSummary(
        path=dest,
        schema_version=SCHEMA_VERSION,
        app_version=str(manifest["app_version"]),
        exported_at=timestamp,
        files=files_included,
        pack_ids=pack_ids,
        bytes=dest.stat().st_size,
    )


def _validate_archive_entry(entry: zipfile.ZipInfo) -> None:
    name = entry.filename
    if not name or name.endswith("/"):
        # Directory entries are harmless but contribute nothing; treat
        # as allowed but the extractor filters them out by allow-list.
        return
    if name.startswith("/") or name.startswith("\\"):
        raise DataExportError(f"Refusing archive entry with absolute path: {name!r}")
    # Windows drive prefix (C:, D:, ...) — bare drive specifier in an
    # archive name should never occur from a clean zip.
    if len(name) >= 2 and name[1] == ":":
        raise DataExportError(f"Refusing archive entry with drive prefix: {name!r}")
    if "\\" in name:
        raise DataExportError(f"Refusing archive entry with backslash: {name!r}")
    if ".." in Path(name).parts:
        raise DataExportError(f"Refusing archive entry with .. component: {name!r}")
    if entry.file_size > _MAX_FILE_BYTES:
        raise DataExportError(
            f"Archive entry {name!r} exceeds per-file cap ({entry.file_size} > {_MAX_FILE_BYTES})"
        )


def _bounded_copy(
    src_f: IO[bytes], dst_f: Optional[IO[bytes]], name: str, total_before: int
) -> int:
    """Copy *src_f* to *dst_f*, capping on bytes actually read, not on the
    zip's declared (and forgeable) ``file_size``.

    ``entry.file_size`` comes from the archive's own central directory and
    need not match what decompression actually produces.
    ``_validate_archive_entry`` only checks that declared metadata, so it
    is a cheap early reject, not a guarantee; this is the backstop that
    enforces ``_MAX_FILE_BYTES`` and ``_MAX_TOTAL_UNCOMPRESSED`` against
    the real byte stream, chunk by chunk, so a forged size cannot smuggle
    more data past either cap than one chunk's worth.

    A member whose declared size undershoots what is really there is also
    exactly the shape zipfile's own CRC check rejects (the checksum was
    computed over the real, larger data, so reading only the declared
    prefix never matches). That surfaces as ``zipfile.BadZipFile``, not
    our own error type, so it is translated to ``DataExportError`` here
    too: every failure importing a member should look the same to the
    caller, whether the entry lies about its size or is simply corrupt.

    A corrupt *compressed* stream is a different failure from a bad CRC,
    and each of the four compression methods ``zipfile`` supports fails
    in its own way: ``zlib.error`` for deflate, ``EOFError`` when the
    compressed data ends before ``compress_left`` says it should (any
    method), ``lzma.LZMAError`` for the LZMA wrapper, and a bare
    ``OSError`` (message ``"Invalid data stream"``) from the C ``bz2``
    module, which has no dedicated exception type of its own. All four
    are translated here for the same reason ``BadZipFile`` already is:
    without this, a corrupt second member aborted ``import_user_data``
    with a raw ``zlib.error`` after the first member had already
    replaced a good file on disk, which is exactly the half-applied
    state this whole function exists to prevent. Catching bare
    ``OSError`` here is safe specifically because the ``try`` below
    wraps only the *read* off ``src_f``: a write failure on ``dst_f``
    (disk full, permission denied) happens on a separate line outside
    this ``try`` and is never caught here, so it still propagates as an
    ordinary ``OSError`` rather than being reported as a corrupt
    archive.

    *dst_f* is ``None`` for the pre-validation pass
    (``_prevalidate_extractable_members``): every byte is still read,
    decompressed and counted against both caps, it is just never
    written anywhere, since that pass exists only to prove the member
    is well-formed before anything is extracted for real.

    Returns the new running total across the whole import so the caller
    can thread it into the next entry.
    """
    written_this_entry = 0
    total = total_before
    while True:
        try:
            chunk = src_f.read(_COPY_CHUNK_BYTES)
        except (zipfile.BadZipFile, zlib.error, EOFError, lzma.LZMAError, OSError) as exc:
            raise DataExportError(
                f"Archive entry {name!r} failed an integrity check: {exc}"
            ) from exc
        if not chunk:
            return total
        written_this_entry += len(chunk)
        total += len(chunk)
        if written_this_entry > _MAX_FILE_BYTES:
            raise DataExportError(
                f"Archive entry {name!r} exceeds per-file cap while extracting "
                f"({written_this_entry} > {_MAX_FILE_BYTES})"
            )
        if total > _MAX_TOTAL_UNCOMPRESSED:
            raise DataExportError(
                f"Archive uncompressed size exceeds cap while extracting "
                f"({total} > {_MAX_TOTAL_UNCOMPRESSED})"
            )
        if dst_f is not None:
            dst_f.write(chunk)


def _allowed_archive_member(name: str) -> bool:
    """Allow-list for which archive members get extracted on import.

    Anything else (stray files, manifest, junk a hand-edited archive
    snuck in) is silently ignored at extraction time. The manifest is
    consumed separately by :func:`inspect_export`.
    """
    if name == "manifest.json":
        return False  # consumed separately, not extracted
    if name in _MODEL_FILES.values():
        return True
    parts = name.split("/")
    if len(parts) == 3 and parts[0] == "packs":
        pack_id, filename = parts[1], parts[2]
        return is_valid_pack_id(pack_id) and filename in _PACK_FILES
    return False


def inspect_export(src: Path) -> ExportSummary:
    """Validate an export archive and return its manifest.

    Performs the full validation that :func:`import_user_data` would,
    so a file that fails inspection cannot smuggle anything past
    import. Use this to show the user a preview before applying.
    """
    src = Path(src)
    if not src.is_file():
        raise DataExportError(f"Export file not found: {src}")
    if src.stat().st_size > _MAX_ARCHIVE_BYTES:
        raise DataExportError(
            f"Export file too large ({src.stat().st_size} > {_MAX_ARCHIVE_BYTES})"
        )
    try:
        zf = zipfile.ZipFile(src, "r")
    except zipfile.BadZipFile as exc:
        raise DataExportError(f"Not a valid .zip file: {src}") from exc
    with zf:
        total_uncompressed = 0
        for entry in zf.infolist():
            _validate_archive_entry(entry)
            total_uncompressed += entry.file_size
            if total_uncompressed > _MAX_TOTAL_UNCOMPRESSED:
                raise DataExportError(
                    f"Archive uncompressed size exceeds cap "
                    f"({total_uncompressed} > {_MAX_TOTAL_UNCOMPRESSED})"
                )
        names = {e.filename for e in zf.infolist()}
        if "manifest.json" not in names:
            raise DataExportError("Archive missing manifest.json")
        with zf.open("manifest.json") as f:
            try:
                manifest = json.load(f)
            except json.JSONDecodeError as exc:
                raise DataExportError(f"manifest.json is not valid JSON: {exc}") from exc
        if not isinstance(manifest, dict):
            raise DataExportError("manifest.json is not a JSON object")
        schema = manifest.get("schema_version")
        if not isinstance(schema, int):
            raise DataExportError("manifest.json missing integer schema_version")
        if schema > SCHEMA_VERSION:
            raise DataExportError(
                f"Export was written with a newer schema (got {schema}, "
                f"max supported {SCHEMA_VERSION}). Upgrade Alpha-OSK first."
            )
    return ExportSummary(
        path=src,
        schema_version=schema,
        app_version=str(manifest.get("app_version", "unknown")),
        exported_at=str(manifest.get("exported_at", "")),
        files=[str(p) for p in manifest.get("files", []) if isinstance(p, str)],
        pack_ids=[str(p) for p in manifest.get("pack_ids", []) if isinstance(p, str)],
        bytes=src.stat().st_size,
    )


def _flatten_imported_snippet_newlines(snippets_path: Path) -> None:
    """Replace carriage return / newline / tab with a space in every value
    of an imported ``snippets.json``.

    Called only right after the file has been extracted and replaced as
    part of an import (see the caller). Best-effort and non-fatal by
    design: this runs after an otherwise-successful import has already
    written every other file, so a snippets.json that turns out to be
    malformed or unreadable at this stage must not undo that or raise out
    of :func:`import_user_data`. ``SnippetStore``'s own loader falls back
    to seeded defaults for anything it cannot parse, so the worst case of
    skipping this step is the user's snippets resetting to defaults on
    next load, not a security regression.

    A tab is flattened for the same reason ``\\r`` / ``\\n`` are: it is a
    real keystroke on both synthesizers too (Windows resolves it to
    ``VK_TAB``, ``xdotool type`` types it), and Tab moves focus to
    whatever control is next in the app the snippet is typed into rather
    than inserting a character. ``SnippetStore._clean_value`` deliberately
    *keeps* tabs (and newlines) in a locally authored snippet, because the
    user typed and reviewed that value themselves before it reached disk;
    only an imported value, which this repo's own import preview never
    shows the contents of, has to be treated as something that might be
    trying to act as a keypress rather than hold text.
    """
    try:
        data = json.loads(snippets_path.read_text(encoding="utf-8"))
        snippets = data.get("snippets") if isinstance(data, dict) else None
        if not isinstance(snippets, list):
            return
        changed = False
        for item in snippets:
            if not isinstance(item, dict):
                continue
            value = item.get("value")
            if isinstance(value, str) and ("\r" in value or "\n" in value or "\t" in value):
                item["value"] = value.replace("\r", " ").replace("\n", " ").replace("\t", " ")
                changed = True
        if not changed:
            return
        tmp = snippets_path.with_suffix(snippets_path.suffix + ".flattening")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(snippets_path)
        finally:
            # A failed write must not leave a stray .flattening file in the
            # config dir: the two extraction loops in import_user_data clean
            # up their own .importing temp files the same way, and this is
            # the last thing an otherwise-successful import touches, so a
            # leftover here is what the user would be looking at.
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    except (OSError, ValueError) as exc:
        # ValueError covers json.JSONDecodeError (a subclass) as well as
        # any other malformed-content surprise from the dict/list walk.
        _logger.warning(
            "Could not flatten newlines in imported snippets.json (%s); "
            "leaving the file as extracted",
            exc,
        )


def _prevalidate_extractable_members(src: Path) -> None:
    """Read every member :func:`import_user_data` is about to write, in
    full, before it writes any of them.

    ``inspect_export`` (which every import already calls first) only
    checks each entry's *declared* metadata: names, and the forgeable
    ``file_size`` field from the central directory. It never decompresses
    anything, so a member that is well-formed on paper but has a corrupt
    compressed stream (a flipped bit in a deflate block, a truncated
    bzip2 or LZMA stream) sails through it. Without this pass that
    corruption was only discovered by ``_bounded_copy`` mid-extraction,
    which for a *second* model file meant the first one had already
    replaced a good file in ``config_dir`` with no way back except the
    rescue archive: exactly the half-applied import this function exists
    to prevent.

    Streams each allow-listed member (the model files that are actually
    present, plus every pack file ``_allowed_archive_member`` would let
    through: this is deliberately the same predicate the real extraction
    loops in :func:`import_user_data` use, so what gets dry-run here is
    exactly what would get written for real) through :func:`_bounded_copy`
    with ``dst_f=None``, so the same per-file and cross-entry caps and the
    same corruption checks run against real decompressed bytes with
    nothing written to disk and nothing kept in memory.

    This means the archive is opened and read twice per import: once
    here, once more in the real extraction loops below. That is an
    accepted cost. An export is capped at ``_MAX_ARCHIVE_BYTES`` (200 MB
    on disk), this runs once per user-initiated import rather than on any
    hot path, and the alternative (validating and extracting in the same
    pass) is exactly the design that let a corrupt second member leave
    the first one already replaced.
    """
    with zipfile.ZipFile(src, "r") as zf:
        total = 0
        for entry in zf.infolist():
            if not _allowed_archive_member(entry.filename):
                continue
            _validate_archive_entry(entry)
            with zf.open(entry) as src_f:
                total = _bounded_copy(src_f, None, entry.filename, total)


def import_user_data(src: Path, config_dir: Path) -> ExportSummary:
    """Replace the user data in *config_dir* with the contents of *src*.

    Before overwriting anything, the current state is written to a
    rescue archive in ``<config_dir>/exports/`` so the user can revert.
    Rescue export failures are logged but do not abort the import.

    Every member the import would write is then proven readable, in
    full and within the caps, before any of them are touched (see
    :func:`_prevalidate_extractable_members`) -- so a corrupt or
    oversize member fails the import while every pre-existing file in
    *config_dir* is still exactly as it was.

    Model files are replaced via tempfile-then-rename so a partial
    write does not corrupt the existing file. Packs are full-replace:
    every pack directory under ``packs_dir`` is removed and re-extracted
    from the archive.
    """
    config_dir = Path(config_dir)
    src = Path(src)
    summary = inspect_export(src)

    config_dir.mkdir(parents=True, exist_ok=True)

    exports_dir = config_dir / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    rescue_path = exports_dir / f"rescue-{datetime.now().strftime('%Y-%m-%d-%H%M%S')}.zip"
    try:
        export_user_data(config_dir, rescue_path)
    except DataExportError as exc:
        _logger.warning("Rescue export failed (continuing import anyway): %s", exc)

    # Dry-run every member below before any of them is written for real.
    # Must run after the rescue export (so a rescue exists to roll back
    # to even though nothing below will need it) and before the first
    # live file is touched (see the function's own docstring for why).
    _prevalidate_extractable_members(src)

    with zipfile.ZipFile(src, "r") as zf:
        archive_names = {e.filename for e in zf.infolist()}
        # Running total across every member extracted in this import,
        # measured in real bytes written rather than declared file_size.
        # Threaded through both extraction loops below so the cap applies
        # to the archive as a whole, not per-loop.
        total_uncompressed_read = 0

        # Model files: copy out via tempfile then atomic rename.
        for relpath, archive_name in _MODEL_FILES.items():
            if archive_name not in archive_names:
                continue
            entry = zf.getinfo(archive_name)
            _validate_archive_entry(entry)
            dest = config_dir / relpath
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + ".importing")
            try:
                with zf.open(entry) as src_f, open(tmp, "wb") as dst_f:
                    total_uncompressed_read = _bounded_copy(
                        src_f, dst_f, entry.filename, total_uncompressed_read
                    )
                tmp.replace(dest)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass

        # snippets.json travels through the archive as an opaque blob like
        # any other model file above, but its *values* are typed verbatim
        # into whatever app currently has OS focus (see
        # KeyboardBridge.insertSnippet). A value the user typed themselves
        # through the snippet editor is allowed to carry a real newline (a
        # multi-line mailing address is a documented feature) because the
        # user constructed and reviewed it before it ever reached disk. A
        # value arriving from an imported archive was never reviewed here
        # (the import preview does not show snippet contents), so it is
        # untrusted: flatten every carriage return, newline AND tab in
        # every imported value to a single space, so an imported snippet
        # can never carry a payload that behaves like a Return keypress
        # (Enter on Linux via `xdotool type`, line-terminating input on a
        # Windows console) or a Tab keypress (VK_TAB on Windows, typed as
        # Tab by `xdotool type` on Linux; either way it moves focus to
        # whatever control is next in the app, rather than inserting a
        # character) the first time the user taps it. This only touches
        # the file the loop above just wrote; a pre-existing snippets.json
        # that this archive did not include is left alone.
        if "snippets.json" in archive_names:
            _flatten_imported_snippet_newlines(config_dir / "snippets.json")

        # Packs: full replace. Remove all existing packs (matching the
        # id pattern, defensively) before extraction. Pattern-only on
        # purpose, not the combined is_valid_pack_id: a reserved-name
        # pack directory can only exist here if it was created on a
        # platform that never enforced the restriction (e.g. Linux),
        # and full-replace semantics mean it should still be cleared
        # out like any other leftover pack.
        packs_dir = config_dir / "packs"
        packs_dir.mkdir(parents=True, exist_ok=True)
        packs_root = packs_dir.resolve()
        for existing in packs_dir.iterdir():
            if not existing.is_dir():
                continue
            if not PACK_ID_RE.match(existing.name):
                continue
            try:
                resolved = existing.resolve()
            except OSError:
                continue
            # Defence against symlinks pointing outside packs_dir.
            if not str(resolved).startswith(str(packs_root)):
                continue
            shutil.rmtree(resolved, ignore_errors=True)

        # Extract pack files from the allow-list.
        extracted_pack_ids: Set[str] = set()
        for entry in zf.infolist():
            _validate_archive_entry(entry)
            if not _allowed_archive_member(entry.filename):
                continue
            parts = entry.filename.split("/")
            if len(parts) != 3 or parts[0] != "packs":
                continue
            pack_id, filename = parts[1], parts[2]
            if not is_valid_pack_id(pack_id):
                continue
            if filename not in _PACK_FILES:
                continue
            dest_dir = packs_dir / pack_id
            dest_file = dest_dir / filename
            tmp = dest_file.with_suffix(dest_file.suffix + ".importing")
            try:
                # mkdir and the copy are wrapped together: an OSError from
                # either (a pack id that is fine by the regex but still
                # unrepresentable on this filesystem, a permissions issue,
                # a locked file) must skip just this one archive member,
                # not abort the rest of the import when model files,
                # analytics and snippets have already been replaced.
                dest_dir.mkdir(parents=True, exist_ok=True)
                with zf.open(entry) as src_f, open(tmp, "wb") as dst_f:
                    total_uncompressed_read = _bounded_copy(
                        src_f, dst_f, entry.filename, total_uncompressed_read
                    )
                tmp.replace(dest_file)
                extracted_pack_ids.add(pack_id)
            except OSError as exc:
                _logger.warning("Skipping pack file %r during import: %s", entry.filename, exc)
                continue
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass

    _logger.info(
        "Imported %d files (%d packs) from %s",
        len(summary.files),
        len(summary.pack_ids),
        src,
    )
    return summary
