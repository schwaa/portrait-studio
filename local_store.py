"""Shared local-library storage helpers: sibling roots, the metadata lock and atomic writes."""

import os
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock, RLock

# Serializes every read-modify-write of library metadata (person.json, profiles, vision records).
metadata_lock = RLock()


def _default_mode():
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


FILE_MODE = _default_mode()


def sibling_root(library, suffix):
    """Directory next to the library that stores one kind of derived data, e.g. `-edits`."""
    return library.with_name(f'{library.name}-{suffix}')


class SqliteQueue:
    """Create a sqlite file once, then yield row connections inside a transaction."""

    def __init__(self, path, schema):
        self.path = Path(path)
        self.schema = schema
        self.lock = Lock()
        self.ready = False

    @contextmanager
    def connect(self):
        with self.lock:
            if not self.ready:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(self.path)) as db:
                    db.executescript(self.schema)
                self.ready = True
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            yield db


def write_atomic(target, data, *, staging_dir=None):
    with tempfile.NamedTemporaryFile(dir=staging_dir or target.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            with output:
                os.fchmod(output.fileno(), FILE_MODE)
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
