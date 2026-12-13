import json
from typing import Protocol

class LabwarePositionRepository(Protocol):
    def manual_update(self, request_id): ...
    def has_manual_update(self, device_id): ...
    def manual_updates(self, device_id): ...
    def update_manual(self, device_id, configuration_revision, initial, expected_revision, positions, record): ...
    def get(self, device_id): ...
    def registration(self, effect_id): ...
    def apply(self, device_id, configuration_revision, initial, expected_revision, positions, registration): ...
    def initialize(self, device_id, configuration_revision, initial): ...
    def legacy_verified(self, device_id, mode): ...
    def mark_legacy_verified(self, device_id, mode, digest): ...
    def legacy_position(self, device_id): ...
    def legacy_registrations(self): ...
    def adopt(self, device_id, position, registrations, digest): ...
    def pending(self, device_id): ...
    def record_pending(self, device_id, record): ...
    def reject(self, effect_id): ...


class SqliteLabwarePositionRepository:
    """Position revisions govern updates; configuration_revision is legacy provenance only."""
    def __init__(self, connection, legacy=None, run_store=None):
        self.connection, self.legacy, self.run_store = connection, legacy, run_store
        with connection:
            connection.execute('CREATE TABLE IF NOT EXISTS os_workspace_updates(request_id TEXT PRIMARY KEY,device_id TEXT NOT NULL,record TEXT NOT NULL)')
            connection.execute("CREATE TABLE IF NOT EXISTS os_labware_positions(device_id TEXT PRIMARY KEY,configuration_revision TEXT,revision INTEGER,positions TEXT)")
            connection.execute("CREATE TABLE IF NOT EXISTS os_motion_registrations(effect_id TEXT PRIMARY KEY,record TEXT)")
            connection.execute("CREATE TABLE IF NOT EXISTS os_station_motion_intents(effect_id TEXT PRIMARY KEY,device_id TEXT,record TEXT)")
            connection.execute("CREATE TABLE IF NOT EXISTS os_workspace_imports(run_store TEXT,device_id TEXT,digest TEXT,PRIMARY KEY(run_store,device_id))")

            connection.execute('CREATE INDEX IF NOT EXISTS os_manual_device ON os_workspace_updates(device_id)')

    def has_manual_update(self, device_id):
        return self.connection.execute(
            'SELECT 1 FROM os_workspace_updates WHERE device_id=? LIMIT 1', (device_id,)).fetchone() is not None

    def manual_update(self, request_id):
        row = self.connection.execute('SELECT record FROM os_workspace_updates WHERE request_id=?', (request_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def manual_updates(self, device_id):
        return [json.loads(row[0]) for row in self.connection.execute(
            'SELECT record FROM os_workspace_updates WHERE device_id=? ORDER BY rowid', (device_id,))]

    def update_manual(self, device_id, configuration_revision, initial, expected_revision, positions, record):
        with self.connection:
            self.connection.execute('INSERT OR IGNORE INTO os_labware_positions VALUES(?,?,0,?)',
                                    (device_id, configuration_revision, json.dumps(initial, sort_keys=True)))
            cursor = self.connection.execute('UPDATE os_labware_positions SET revision=revision+1,positions=? '
                                             'WHERE device_id=? AND revision=?',
                                             (json.dumps(positions, sort_keys=True), device_id, expected_revision))
            if cursor.rowcount != 1:
                raise ValueError('MOTION_POSITION_REVISION_CONFLICT')
            self.connection.execute('INSERT INTO os_workspace_updates VALUES(?,?,?)',
                                    (record['request_id'], device_id, json.dumps(record, sort_keys=True)))

    def get(self, device_id):
        row = self.connection.execute("SELECT configuration_revision,revision,positions FROM os_labware_positions WHERE device_id=?", (device_id,)).fetchone()
        return None if row is None else (row[0], row[1], json.loads(row[2]))

    def registration(self, effect_id):
        row = self.connection.execute("SELECT record FROM os_motion_registrations WHERE effect_id=?", (effect_id,)).fetchone()
        return None if row is None else json.loads(row[0])

    def apply(self, device_id, configuration_revision, initial, expected_revision, positions, registration):
        with self.connection:
            self.connection.execute("INSERT OR IGNORE INTO os_labware_positions VALUES(?,?,0,?)", (device_id, configuration_revision, json.dumps(initial, sort_keys=True)))
            cursor = self.connection.execute("UPDATE os_labware_positions SET revision=revision+1,positions=?,configuration_revision=? WHERE device_id=? AND revision=?",
                (json.dumps(positions, sort_keys=True), configuration_revision, device_id, expected_revision))
            if cursor.rowcount != 1:
                raise ValueError("MOTION_POSITION_REVISION_CONFLICT")
            self.connection.execute("INSERT INTO os_motion_registrations VALUES(?,?)", (registration["effect_id"], json.dumps(registration, sort_keys=True)))
            self.connection.execute('DELETE FROM os_station_motion_intents WHERE effect_id=?', (registration['effect_id'],))


    def initialize(self, device_id, configuration_revision, initial):
        with self.connection:
            self.connection.execute('INSERT OR IGNORE INTO os_labware_positions VALUES(?,?,0,?)',
                                    (device_id, configuration_revision, json.dumps(initial, sort_keys=True)))

    def legacy_rows(self, table, statement, parameters=()):
        if self.legacy is None or not self.legacy.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            return ()
        return tuple(self.legacy.execute(statement, parameters))

    def legacy_verified(self, device_id, mode):
        """A migration receipt is valid only for the same source and destination."""
        verified = self.legacy_rows('os_verified_motion_imports',
            'SELECT digest FROM os_verified_motion_imports WHERE device_id=? AND mode=?',
            (device_id, mode))
        if not verified:
            return False
        imported = self.connection.execute(
            'SELECT digest FROM os_workspace_imports WHERE run_store=? AND device_id=?',
            (self.run_store, device_id)).fetchone()
        return imported == verified[0] and self.get(device_id) is not None

    def mark_legacy_verified(self, device_id, mode, digest):
        # Only old run databases have these position tables. Invalidate the
        # migration receipt on changes without modifying archived positions.
        with self.legacy:
            self.legacy.execute("""CREATE TABLE IF NOT EXISTS os_verified_motion_imports(
                device_id TEXT, mode TEXT, digest TEXT, PRIMARY KEY(device_id,mode))""")
            for table in ('os_labware_positions', 'os_motion_registrations'):
                if not self.legacy.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                           (table,)).fetchone():
                    continue
                for event in ('INSERT', 'UPDATE', 'DELETE'):
                    self.legacy.execute(f"""CREATE TRIGGER IF NOT EXISTS invalidate_{table}_{event}
                        AFTER {event} ON {table} BEGIN DELETE FROM os_verified_motion_imports; END""")
            self.legacy.execute('INSERT OR REPLACE INTO os_verified_motion_imports VALUES(?,?,?)',
                                (device_id, mode, digest))

    def legacy_position(self, device_id):
        rows = self.legacy_rows('os_labware_positions',
            'SELECT configuration_revision,revision,positions FROM os_labware_positions WHERE device_id=?', (device_id,))
        return None if not rows else (rows[0][0], rows[0][1], json.loads(rows[0][2]))

    def legacy_registrations(self):
        return {row[0]: json.loads(row[1]) for row in self.legacy_rows(
            'os_motion_registrations', 'SELECT effect_id,record FROM os_motion_registrations')}

    def adopt(self, device_id, position, registrations, digest):
        with self.connection:
            self.connection.execute('BEGIN IMMEDIATE')
            imported = self.connection.execute('SELECT digest FROM os_workspace_imports WHERE run_store=? AND device_id=?',
                                                (self.run_store, device_id)).fetchone()
            if imported:
                if imported[0] != digest:
                    raise ValueError('STATION_WORKSPACE_LEGACY_CHANGED')
                return
            current = self.get(device_id)
            if current is not None and current[1:] != position[1:]:
                raise ValueError('STATION_WORKSPACE_LEGACY_CONFLICT')
            for effect, record in registrations.items():
                old = self.registration(effect)
                if (old is not None and old != record) or (current is not None and old is None):
                    raise ValueError('STATION_WORKSPACE_PROOF_CONFLICT')
                self.connection.execute('INSERT OR IGNORE INTO os_motion_registrations VALUES(?,?)',
                                        (effect, json.dumps(record, sort_keys=True)))
            self.connection.execute('INSERT OR IGNORE INTO os_labware_positions VALUES(?,?,?,?)',
                (device_id, position[0], position[1], json.dumps(position[2], sort_keys=True)))
            self.connection.execute('INSERT INTO os_workspace_imports VALUES(?,?,?)', (self.run_store, device_id, digest))

    def pending(self, device_id):
        return tuple(json.loads(row[0]) for row in self.connection.execute(
            'SELECT record FROM os_station_motion_intents WHERE device_id=? ORDER BY effect_id', (device_id,)))

    def record_pending(self, device_id, record):
        encoded = json.dumps(record, sort_keys=True)
        record = json.loads(encoded)
        effect = record['attempt']['effect_id']
        with self.connection:
            self.connection.execute('BEGIN IMMEDIATE')
            if self.registration(effect) is not None:
                return
            old = self.connection.execute('SELECT record FROM os_station_motion_intents WHERE effect_id=?', (effect,)).fetchone()
            if old and any(json.loads(old[0])[key] != record[key] for key in ('attempt', 'run_store')):
                raise ValueError('STATION_MOTION_INTENT_CONFLICT')
            self.connection.execute('INSERT INTO os_station_motion_intents VALUES(?,?,?) ON CONFLICT(effect_id) DO UPDATE SET record=excluded.record',
                                    (effect, device_id, encoded))

    def reject(self, effect_id):
        with self.connection:
            self.connection.execute('DELETE FROM os_station_motion_intents WHERE effect_id=?', (effect_id,))


class WorkspaceInspectionRepository(Protocol):
    def manual_update(self, request_id): ...
    def manual_updates(self, device_id): ...
    def position(self, device_id): ...
    def registrations(self): ...
    def scope(self, device_id): ...
    def pending(self, device_id): ...


class SqliteWorkspaceInspectionRepository:
    def __init__(self, snapshot, legacy=None):
        self.snapshot, self.legacy = snapshot, legacy

    def manual_update(self, request_id):
        rows = self.snapshot.rows('os_workspace_updates',
            'SELECT record FROM os_workspace_updates WHERE request_id=?', (request_id,))
        return json.loads(rows[0][0]) if rows else None

    def manual_updates(self, device_id):
        return [json.loads(row[0]) for row in self.snapshot.rows('os_workspace_updates',
            'SELECT record FROM os_workspace_updates WHERE device_id=? ORDER BY rowid', (device_id,))]

    def position_from(self, source, device_id):
        rows = source.rows('os_labware_positions',
            'SELECT configuration_revision,revision,positions FROM os_labware_positions WHERE device_id=?', (device_id,))
        return None if not rows else (rows[0][0], rows[0][1], json.loads(rows[0][2]))

    def position(self, device_id):
        current = self.position_from(self.snapshot, device_id)
        return current if current is not None or self.legacy is None else self.position_from(self.legacy, device_id)

    def scope(self, device_id):
        return 'station' if self.position_from(self.snapshot, device_id) is not None else 'run_store_legacy'

    def registrations(self):
        sources = (self.legacy, self.snapshot) if self.legacy is not None else (self.snapshot,)
        result = {}
        for source in sources:
            result.update({row[0]: json.loads(row[1]) for row in source.rows(
                'os_motion_registrations', 'SELECT effect_id,record FROM os_motion_registrations')})
        return result

    def pending(self, device_id):
        return tuple(json.loads(row[0]) for row in self.snapshot.rows('os_station_motion_intents',
            'SELECT record FROM os_station_motion_intents WHERE device_id=? ORDER BY effect_id', (device_id,)))
