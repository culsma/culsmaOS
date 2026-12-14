"""Connection infrastructure only; repositories own their SQL and tables."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3


class SystemConnection(sqlite3.Connection):
    environment = ''


class DatabaseConnection:

    def __init__(self, path: Path):
        self.path = path

    @staticmethod
    @contextmanager
    def transaction(connection):
        """Only the outer owner commits. Nested repository operations join it."""
        if connection.in_transaction:
            yield
            return
        with connection:
            connection.execute('BEGIN IMMEDIATE')
            yield

    @staticmethod
    def scoped_table(db, name, definition):
        """Add a partition to a legacy primary key once. Names and DDL are repository constants."""
        columns = [row[1] for row in db.execute(f'PRAGMA table_info({name})')]
        if 'environment' in columns:
            return
        if columns:
            db.execute(f'ALTER TABLE {name} RENAME TO {name}_unscoped')
        db.execute(f"CREATE TABLE {name}(environment TEXT NOT NULL DEFAULT '', {definition})")
        if columns:
            fields = ','.join(columns)
            db.execute(f'INSERT INTO {name}({fields}) SELECT {fields} FROM {name}_unscoped')
            db.execute(f'DROP TABLE {name}_unscoped')

    def open(self, environment=''):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10, factory=SystemConnection)
        connection.environment = environment
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection


class ReadOnlyDatabaseSnapshot:
    environment = ''
    """Short-lived read transaction; missing stores and tables stay absent."""
    def __init__(self, path: Path):
        self.path = Path(path)
        self.connection = None
        self.tables = frozenset()
        self.active = False

    def __enter__(self):
        if self.active:
            raise RuntimeError("READ_SNAPSHOT_ALREADY_OPEN")
        self.active = True
        try:
            if self.path.exists():
                self.connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
                self.connection.execute("PRAGMA query_only=ON")
                self.connection.execute("BEGIN")
                self.tables = frozenset(row[0] for row in self.connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"))
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def scoped_rows(self, table, statement, parameters=()):
        """Only offline pre-upgrade tables may lack the partition column."""
        if table not in self.tables:
            return ()
        if not any(row[1] == 'environment' for row in self.rows(table, f'PRAGMA table_info({table})')):
            if self.environment:
                return ()
            return self.rows(table, statement.format(scope='1'), parameters)
        return self.rows(table, statement.format(scope='environment=?'), (self.environment, *parameters))

    def rows(self, table, statement, parameters=()):
        if not self.active:
            raise RuntimeError("READ_SNAPSHOT_NOT_OPEN")
        if table not in self.tables:
            return ()
        return tuple(self.connection.execute(statement, parameters))

    def __exit__(self, *args):
        try:
            if self.connection is not None:
                try:
                    self.connection.rollback()
                finally:
                    self.connection.close()
        finally:
            self.connection = None
            self.tables = frozenset()
            self.active = False
