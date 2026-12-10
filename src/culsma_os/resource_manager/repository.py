import json
from typing import Protocol

class SqliteInventoryUsageRepository:
    """Inventory evidence ledger; legacy table names remain readable in place.

    The historical device_id key is an opaque inventory scope here, not a
    device or workspace object. Dispatch guards belong to the caller.
    """

    def __init__(self, connection):
        self.connection = connection
        with connection:
            connection.execute("CREATE TABLE IF NOT EXISTS os_station_usage(evidence_id TEXT PRIMARY KEY,device_id TEXT NOT NULL,consumption TEXT NOT NULL)")
            if 'mode' not in {row[1] for row in connection.execute('PRAGMA table_info(os_station_usage)')}:
                connection.execute("ALTER TABLE os_station_usage ADD COLUMN mode TEXT NOT NULL DEFAULT 'simulation'")
            connection.execute('CREATE TABLE IF NOT EXISTS os_station_usage_positions(evidence_id TEXT PRIMARY KEY, positions TEXT NOT NULL)')

    def record_usage(self, evidence_id, device_id, consumption, mode='simulation', positions=None):
        """Persist quantity and identity together, including idempotent evidence replay."""
        if mode not in ('simulation', 'physical'):
            raise ValueError('STATION_USAGE_MODE_UNSUPPORTED')
        encoded = json.dumps(consumption, sort_keys=True)
        encoded_positions = json.dumps(positions, sort_keys=True) if positions else None
        with self.connection:
            self.connection.execute('BEGIN IMMEDIATE')
            row = self.connection.execute("SELECT device_id,consumption,mode FROM os_station_usage WHERE evidence_id=?", (evidence_id,)).fetchone()
            if row and row != (device_id, encoded, mode):
                raise ValueError("STATION_USAGE_CONFLICT")
            old = self.connection.execute('SELECT positions FROM os_station_usage_positions WHERE evidence_id=?', (evidence_id,)).fetchone()
            if old is not None and old[0] != encoded_positions:
                raise ValueError('STATION_USAGE_POSITIONS_CONFLICT')
            self.connection.execute("INSERT OR IGNORE INTO os_station_usage(evidence_id,device_id,consumption,mode) VALUES(?,?,?,?)", (evidence_id, device_id, encoded, mode))
            if encoded_positions is not None:
                self.connection.execute('INSERT OR IGNORE INTO os_station_usage_positions VALUES(?,?)', (evidence_id, encoded_positions))

    def usage(self, device_id, excluded_evidence_ids=(), mode='simulation'):
        excluded = set(excluded_evidence_ids)
        totals = {}
        for identity, encoded in self.connection.execute("SELECT evidence_id,consumption FROM os_station_usage WHERE device_id=? AND mode=?", (device_id, mode)):
            if identity in excluded:
                continue
            for resource, amount in json.loads(encoded).items():
                totals[resource] = totals.get(resource, 0) + amount
        return totals

    def position_history(self, device_id, mode):
        return [{'consumption': json.loads(counts), 'positions': json.loads(positions) if positions else {}}
                for counts, positions in self.connection.execute(
                    'SELECT u.consumption,p.positions FROM os_station_usage u LEFT JOIN os_station_usage_positions p '
                    'ON p.evidence_id=u.evidence_id WHERE u.device_id=? AND u.mode=? ORDER BY u.rowid', (device_id, mode))]

    def close(self):
        self.connection.close()

class SupplyLoadRepository(Protocol):
    def records(self, device_id=None): ...
    def get(self, request_id): ...
    def insert(self, record): ...
    def settle(self, request_id, status, receipt): ...


class SqliteSupplyLoadRepository:
    """Inventory replacement baselines and immutable terminal receipts."""
    def __init__(self, connection):
        self.connection=connection
        with connection:
            connection.execute('CREATE TABLE IF NOT EXISTS os_supply_loads(sequence INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT UNIQUE NOT NULL,device_id TEXT NOT NULL,record TEXT NOT NULL)')

    def records(self, device_id=None):
        rows=self.connection.execute('SELECT record FROM os_supply_loads'+(' WHERE device_id=?' if device_id else '')+' ORDER BY sequence', (device_id,) if device_id else ())
        return [json.loads(row[0]) for row in rows]

    def get(self, request_id):
        row=self.connection.execute('SELECT record FROM os_supply_loads WHERE request_id=?',(request_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def insert(self, record):
        with self.connection:
            self.connection.execute('INSERT INTO os_supply_loads(request_id,device_id,record) VALUES(?,?,?)',
                (record['request_id'],record['device_id'],json.dumps(record,sort_keys=True)))

    def settle(self, request_id, status, receipt):
        with self.connection:
            value=self.get(request_id)
            if value['status']!='applying':
                if value['status']!=status or value['receipt']!=receipt:raise ValueError('SUPPLY_RECEIPT_CONFLICT')
                return value
            value.update(status=status,receipt=receipt)
            self.connection.execute('UPDATE os_supply_loads SET record=? WHERE request_id=?',
                (json.dumps(value,sort_keys=True),request_id))
            return value


class InventoryInspectionRepository:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def available(self):
        return 'os_station_usage' in self.snapshot.tables

    def supply_loads(self):
        return [json.loads(r[0]) for r in self.snapshot.rows('os_supply_loads','SELECT record FROM os_supply_loads ORDER BY sequence')]

    def usage(self):
        # Reading an older installation must not require a schema mutation.
        columns = self.snapshot.rows('os_station_usage', 'PRAGMA table_info(os_station_usage)')
        mode = 'mode' if any(row[1] == 'mode' for row in columns) else "'simulation'"
        return [{'evidence_id': row[0], 'device_id': row[1], 'consumption': json.loads(row[2]), 'mode': row[3]}
            for row in self.snapshot.rows('os_station_usage',
                f'SELECT evidence_id,device_id,consumption,{mode} FROM os_station_usage ORDER BY evidence_id')]
