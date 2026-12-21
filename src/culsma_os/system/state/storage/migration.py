"""Import pre-unification SQLite stores once, leaving the sources untouched."""
from contextlib import closing
import sqlite3

from culsma_os.storage import DatabaseConnection
from culsma_os.resource_manager.repositories.current_stock import SqliteCurrentStock


class SystemDatabaseMigration:
    # Never execute DDL from the old database. Receipts retain their original
    # identities. Autoincrement load sequences are local to the destination.
    shared = {
        'os_run_reservations': 'run_id,record',
        'os_run_resources': 'resource_id,run_id',
        'os_run_releases': 'run_id,proof',
        'station_floor_plan': 'id,revision,record',
        'os_station_services': 'request_id,identity,state,result',
        'os_workflow_simulation_settings': 'driver,enabled,revision',
    }
    state = {
        'os_devices': 'device_id,snapshot',
        'os_labware_positions': 'device_id,configuration_revision,revision,positions',
        'os_workspace_updates': 'request_id,device_id,record',
        'os_station_motion_intents': 'effect_id,device_id,record',
        'os_supply_loads': 'request_id,device_id,record',
        'os_station_usage': 'evidence_id,device_id,consumption,mode',
        'os_pending_loads': 'request_id,record',
        'os_current_stock': 'device_id,mode,resource_id,state',
    }
    identities = {
        'os_motion_registrations': 'effect_id,record',
        'os_tip_returns': 'evidence_id,positions',
        'os_station_usage_positions': 'evidence_id,positions',
    }

    def __init__(self, store):
        self.store = store

    def apply(self, db):
        with DatabaseConnection.transaction(db):
            db.execute("CREATE TABLE IF NOT EXISTS os_state_imports(environment TEXT PRIMARY KEY, source TEXT)")
            self.import_file(db, self.store.legacy_station, '', shared=True)
            if self.store.legacy_simulation is not None:
                self.import_file(db, self.store.legacy_simulation, self.store.scope.partition)

    def import_file(self, db, path, environment, *, shared=False):
        if db.execute('SELECT 1 FROM os_state_imports WHERE environment=?', (environment,)).fetchone():
            return
        if path.is_file() and not path.samefile(self.store.local.path):
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as old:
                old.execute('PRAGMA trusted_schema=OFF')
                old.execute('BEGIN')
                self.copy_state(db, old, environment, shared)
        db.execute('INSERT INTO os_state_imports VALUES(?,?)', (environment, str(path)))

    def copy_state(self, db, old, environment, shared):
        tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        current = ('os_current_stock' in tables and 'os_stock_initialized' in tables
                   and old.execute('SELECT 1 FROM os_stock_initialized').fetchone())
        schemas = {**self.state, **self.identities}
        if shared:
            schemas.update(self.shared)
        for table, columns in schemas.items():
            if table not in tables or (not current and table in ('os_current_stock', 'os_pending_loads')):
                continue
            fields = columns.split(',')
            selection = columns
            if table == 'os_station_usage' and 'mode' not in {r[1] for r in old.execute('PRAGMA table_info(os_station_usage)')}:
                selection = columns.replace(',mode', ",'simulation'")
            rows = old.execute(f'SELECT {selection} FROM {table} ORDER BY rowid')
            if table in self.state:
                fields.append('environment')
                rows = ((*row, environment) for row in rows)
            # Refuse conflicting facts instead of silently losing inventory.
            values = ','.join('?' for _ in fields)
            sql = f"INSERT INTO {table}({','.join(fields)}) VALUES({values})"
            if table == 'os_devices':
                sql += ' ON CONFLICT(environment,device_id) DO UPDATE SET snapshot=excluded.snapshot'
            db.executemany(sql, rows)
        if not current and tables.intersection(('os_station_usage', 'os_supply_loads')):
            SqliteCurrentStock(db).replay(environment)
