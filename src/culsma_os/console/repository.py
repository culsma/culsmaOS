"""Bind the bundled desktop clients to their resident's SQLite file."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import sqlite3

from culsma_os.console_interaction.repository import SqliteViewInteractionRepository
from culsma_os.device_manager.configuration.repository import SqliteStationConfigurationRepository
from culsma_os.device_manager.instruments.providers import InstrumentProfileStorage
from culsma_os.storage import DatabaseConnection


class ConsoleStorage:
    # Persisted import keys must survive changes in the order of the view tables.
    view_import_key = 'console_renderer_sessions'
    drafts = {'configuration_drafts': 'draft_id,revision,record'}
    profiles = {'module_profile_revisions': 'sequence,device_id,module_id,profile_id,revision,payload'}
    views = {
        'console_renderer_sessions': 'session_id,owner,epoch,revision,last_seen,closed,state',
        'console_view_requests': 'request_id,session_id,epoch,payload,created_at,expires_at,status,outcome',
        'console_activity': 'sequence,payload',
    }

    @staticmethod
    def station_id(settings):
        if settings.system_database is not None and settings.view_store_id is not None:
            return settings.view_store_id
        return ConsoleStorage.legacy_station_id(settings)

    @staticmethod
    def legacy_station_id(settings):
        """Only standalone view files use the resident address as their binding."""
        return sha256(str(settings.socket_path.resolve()).encode()).hexdigest()

    @staticmethod
    def view_path(settings):
        return settings.view_store_path or settings.socket_path.with_name(settings.socket_path.name + '.views.sqlite3')

    @staticmethod
    def profile_path(settings):
        return settings.system_database or (settings.drafts_path or Path(
            'run-artifacts/console/drafts.sqlite3')).with_suffix('.instrument-profiles.sqlite3')

    @classmethod
    def bind(cls, settings):
        path = settings.system_database
        if path is None:
            return settings
        if path.is_symlink():
            raise ValueError('CONSOLE_VIEW_STORE_SYMLINK')
        drafts = settings.drafts_path or path.with_name('drafts.sqlite3')
        with closing(DatabaseConnection(path).open()) as db, DatabaseConnection.transaction(db):
            SqliteStationConfigurationRepository.initialize_schema(db)
            InstrumentProfileStorage.initialize_schema(db)
            db.execute('CREATE TABLE IF NOT EXISTS console_imports(category TEXT PRIMARY KEY, source TEXT)')
            imported = {row[0] for row in db.execute('SELECT category FROM console_imports')}
            # Only a previously bundled store can carry its identity across addresses.
            # An existing standalone view file must still match on first import.
            expected = None
            if cls.view_import_key not in imported and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='console_view_station'"
            ).fetchone():
                expected = cls.legacy_station_id(settings)
            view_id = SqliteViewInteractionRepository.create_tables(db, expected)
            for key, source, tables in (
                ('configuration_drafts', drafts, cls.drafts),
                ('module_profile_revisions', drafts.with_suffix('.instrument-profiles.sqlite3'), cls.profiles),
                (cls.view_import_key, cls.view_path(settings), cls.views),
            ):
                if key in imported:
                    continue
                if source.is_file() and not source.samefile(path):
                    cls.copy_tables(db, source, tables, cls.legacy_station_id(settings))
                db.execute('INSERT INTO console_imports VALUES(?,?)', (key, str(source)))
        return replace(settings, drafts_path=path, view_store_path=path, view_store_id=view_id)

    @staticmethod
    def copy_tables(db, source, tables, station):
        if source.is_symlink():
            raise ValueError('CONSOLE_VIEW_STORE_SYMLINK')
        with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as old:
            old.execute('PRAGMA trusted_schema=OFF')
            old.execute('BEGIN')
            names = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'console_activity' in tables and names.intersection(tables):
                if ('console_view_station' not in names or
                        old.execute('SELECT station_id FROM console_view_station').fetchone() != (station,)):
                    raise ValueError('CONSOLE_VIEW_STORE_STATION_MISMATCH')
            for table, fields in tables.items():
                if table in names:
                    marks = ','.join('?' for _ in fields.split(','))
                    db.executemany(f'INSERT INTO {table}({fields}) VALUES({marks})',
                                   old.execute(f'SELECT {fields} FROM {table}'))
