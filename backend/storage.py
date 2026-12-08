import sqlite3
from time import monotonic, sleep
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def sqlite_connection(path: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(path, timeout=10, isolation_level=None)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        if write:
            connection.execute("BEGIN IMMEDIATE")
        yield connection
        if write:
            connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def _enable_wal(connection: sqlite3.Connection) -> None:
    deadline = monotonic() + 10
    while True:
        try:
            if connection.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                connection.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as error:
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if code not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED} or monotonic() >= deadline:
                raise
            sleep(0.05)


def initialize_database(path: Path) -> None:
    """Apply the shared schema in order before an API or worker starts."""
    migrations = Path(__file__).resolve().parent.parent / "database" / "migrations"
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite_connection(path) as connection:
        _enable_wal(connection)
        for migration in sorted(migrations.glob("[0-9][0-9][0-9]_*.sql")):
            connection.executescript(migration.read_text(encoding="utf-8"))
