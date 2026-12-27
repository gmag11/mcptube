"""Thread-safe access to SQLite databases from the web server's worker threads."""

import sqlite3
import threading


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
