"""Thread-safe access to SQLite databases from the web server's worker threads."""

import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)


class ThreadLocalConnection:
    """Gives each thread its own connection to the same database.

    Sharing one sqlite3 connection between threads mixes up their statements and
    transactions ("bad parameter or other API misuse"). In-memory databases only
    exist within one connection, so those are still shared.
    """

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._local = threading.local()
        self._shared = self._connect() if db_path == ":memory:" else None

    def _connect(self) -> sqlite3.Connection:
        # A connection may be finalised by another thread once its own has ended.
        conn = sqlite3.connect(self._db_path, check_same_thread=False, timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def get(self) -> sqlite3.Connection:
        """Return the calling thread's connection, opening it if needed."""
        if self._shared is not None:
            return self._shared
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = self._connect()
        return conn

    def close(self) -> None:
        """Close the calling thread's connection."""
        self.get().close()
        self._local = threading.local()


class PrivateDatabase:
    """A small database readable by its owner only, opened for each operation."""

    def __init__(self, db_path: str | Path, schema: str) -> None:
        self._db_path = Path(db_path).expanduser()
        self._schema = schema
        self._ready = False

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Open the database, creating it on first use, and commit on success."""
        if not self._ready:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self._db_path.touch(mode=0o600)
                self._db_path.chmod(0o600)
            except OSError as exc:
                logger.warning("Could not restrict permissions of %s: %s", self._db_path, exc)
        conn = sqlite3.connect(self._db_path, timeout=30.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if not self._ready:
                conn.executescript(self._schema)
                self._ready = True
            with conn:
                yield conn
        finally:
            conn.close()
