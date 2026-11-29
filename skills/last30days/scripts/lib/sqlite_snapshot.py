"""Bounded, consistent snapshots of browser SQLite databases."""

from contextlib import closing, nullcontext
import hashlib
from pathlib import Path
import sqlite3
import struct
import tempfile
import time


_WAL_SHM_ERRORS = {
    sqlite3.SQLITE_IOERR_SHMOPEN,
    sqlite3.SQLITE_IOERR_SHMSIZE,
    sqlite3.SQLITE_IOERR_SHMLOCK,
    sqlite3.SQLITE_IOERR_SHMMAP,
}
_LOCK_ERRORS = {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
_DATABASE_HEADER_SIZE = 100
_WAL_FILE_FORMAT = 2
_WAL_HEADER_SIZE = 32
_WAL_FRAME_HEADER_SIZE = 24


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise sqlite3.OperationalError("Timed out taking browser database snapshot")


def _backup(source_uri: str, destination: str, deadline: float) -> None:
    def check_deadline(_status: int, _remaining: int, _total: int) -> None:
        _check_deadline(deadline)

    _check_deadline(deadline)
    with (
        closing(sqlite3.connect(source_uri, uri=True, timeout=0)) as reader,
        closing(sqlite3.connect(destination, timeout=0)) as writer,
    ):
        reader.backup(writer, pages=128, progress=check_deadline, sleep=0.01)


def _file_state(path: Path) -> tuple[int, int, int, int, int]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _fingerprint(source: Path, deadline: float, *, copy_to: Path | None = None) -> bytes:
    digest = hashlib.sha256()
    with source.open("rb") as reader, (copy_to.open("xb") if copy_to else nullcontext()) as target:
        while True:
            _check_deadline(deadline)
            block = reader.read(128 * 1024)
            if not block:
                return digest.digest()
            digest.update(block)
            if target is not None:
                target.write(block)


def _validate_wal(wal: Path) -> None:
    with wal.open("rb") as reader:
        header = reader.read(_WAL_HEADER_SIZE)
    if len(header) != _WAL_HEADER_SIZE:
        raise sqlite3.OperationalError("Browser WAL has an incomplete header")
    magic, version, page_size = struct.unpack_from(">III", header)
    if (
        magic not in (0x377F0682, 0x377F0683)
        or version != 3_007_000
        or not 512 <= page_size <= 65536
        or page_size & (page_size - 1)
    ):
        raise sqlite3.OperationalError("Browser WAL has an invalid header")
    # SQLite silently ignores a torn first frame. Leave recovery of any
    # committed prefix ahead of a torn trailing frame to SQLite.
    if wal.stat().st_size < _WAL_HEADER_SIZE + _WAL_FRAME_HEADER_SIZE + page_size:
        raise sqlite3.OperationalError("Browser WAL has no complete frame")


def _is_wal_database(source: Path) -> bool:
    with source.open("rb") as reader:
        header = reader.read(_DATABASE_HEADER_SIZE)
    return len(header) == _DATABASE_HEADER_SIZE and header[18] == header[19] == _WAL_FILE_FORMAT


def _refuses_readers(source_uri: str) -> bool:
    try:
        with closing(sqlite3.connect(source_uri, uri=True, timeout=0)) as probe:
            probe.execute("PRAGMA schema_version").fetchone()
    except sqlite3.OperationalError as exc:
        return getattr(exc, "sqlite_errorcode", None) in _LOCK_ERRORS
    return False


def _backup_file_copies(source: Path, destination: str, deadline: float, *, require_wal: bool) -> None:
    wal = source.with_name(source.name + "-wal")
    has_wal = wal.exists() and wal.stat().st_size > 0
    if require_wal and not has_wal:
        raise sqlite3.OperationalError("Browser WAL is empty")
    files = [source, wal] if has_wal else [source]
    states = [_file_state(path) for path in files]

    with tempfile.TemporaryDirectory(prefix="last30days-browser-db-") as scratch:
        copies = [Path(scratch) / path.name for path in files]
        hashes = [_fingerprint(path, deadline, copy_to=copy) for path, copy in zip(files, copies)]

        # A checkpoint or WAL reset can race the copy. Re-read every file
        # and reject changes before letting SQLite replay the private copies
        # using its own local shared-memory index.
        if (
            hashes != [_fingerprint(path, deadline) for path in files]
            or states != [_file_state(path) for path in files]
        ):
            raise sqlite3.OperationalError("Browser database changed during snapshot")
        if has_wal:
            _validate_wal(copies[1])
        _backup(copies[0].as_uri() + "?mode=ro", destination, deadline)


def copy_snapshot(
    source: Path, destination: str, *, timeout: float = 1.0, wsl_wal_fallback: bool = False,
) -> None:
    """Back up committed database state, including WAL, to a private temp file."""
    source = Path(source)
    # Preserve the OS permission error used to explain browser-access denials;
    # sqlite3.connect otherwise turns it into a generic OperationalError.
    with source.open("rb"):
        pass

    deadline = time.monotonic() + timeout
    source = source.resolve()
    source_uri = source.as_uri() + "?mode=ro"
    if _is_wal_database(source) and _refuses_readers(source_uri):
        _backup_file_copies(source, destination, deadline, require_wal=False)
        return
    try:
        _backup(source_uri, destination, deadline)
    except sqlite3.OperationalError as exc:
        if not wsl_wal_fallback or getattr(exc, "sqlite_errorcode", None) not in _WAL_SHM_ERRORS:
            raise
        _backup_file_copies(source, destination, deadline, require_wal=True)
