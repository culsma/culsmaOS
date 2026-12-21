from culsma_os.storage import DatabaseConnection
import json
from typing import Protocol
from .repositories.current_stock import SqliteCurrentStock
from .models import ConsumableContract, ConsumableHistory, ConsumableUsage

class SqliteInventoryUsageRepository:
    """Inventory evidence ledger; legacy table names remain readable in place.

    The historical device_id key is an opaque inventory scope here, not a
    device or workspace object. Dispatch guards belong to the caller.
    """

    def __init__(self, connection):
        self.connection = connection
        self.environment = getattr(connection, 'environment', '')
        with DatabaseConnection.transaction(connection):
            connection.execute("CREATE TABLE IF NOT EXISTS os_station_usage(evidence_id TEXT PRIMARY KEY,device_id TEXT NOT NULL,consumption TEXT NOT NULL)")
            if 'mode' not in {row[1] for row in connection.execute('PRAGMA table_info(os_station_usage)')}:
                connection.execute("ALTER TABLE os_station_usage ADD COLUMN mode TEXT NOT NULL DEFAULT 'simulation'")
            connection.execute('CREATE TABLE IF NOT EXISTS os_tip_returns(evidence_id TEXT PRIMARY KEY, positions TEXT NOT NULL)')
            connection.execute('CREATE TABLE IF NOT EXISTS os_station_usage_positions(evidence_id TEXT PRIMARY KEY, positions TEXT NOT NULL)')

            if 'environment' not in {row[1] for row in connection.execute('PRAGMA table_info(os_station_usage)')}:
                connection.execute("ALTER TABLE os_station_usage ADD COLUMN environment TEXT NOT NULL DEFAULT ''")
            connection.execute('CREATE INDEX IF NOT EXISTS os_usage_device ON os_station_usage(environment,device_id,mode)')
            DatabaseConnection.scoped_table(connection, 'os_supply_loads',
                'sequence INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL,device_id TEXT NOT NULL,'
                'record TEXT NOT NULL, UNIQUE(environment,request_id)')
            connection.execute("""CREATE INDEX IF NOT EXISTS os_load_recent ON os_supply_loads(
                environment,device_id,coalesce(json_extract(record,'$.mode'),'simulation'),sequence)""")
        self.stock = SqliteCurrentStock(connection)

    def matches_consumables(self, evidence_id, device_id, mode, items: tuple[ConsumableUsage, ...]):
        ConsumableContract.checked(items, ConsumableUsage)
        return self.matches_usage(evidence_id, device_id, ConsumableContract.quantities(items), mode,
                                  ConsumableContract.positions(items), ConsumableContract.returns(items))

    def record_consumables(self, evidence_id, device_id, mode, items: tuple[ConsumableUsage, ...]):
        ConsumableContract.checked(items, ConsumableUsage)
        self._record_usage(evidence_id, device_id, ConsumableContract.quantities(items), mode,
                           ConsumableContract.positions(items), ConsumableContract.returns(items))

    def matches_usage(self, evidence_id, device_id, consumption, mode, positions, returned=None):
        """A missing or inconsistent row must pass through the normal guarded write."""
        row = self.connection.execute(
            'SELECT u.device_id,u.consumption,u.mode,p.positions,t.positions FROM os_station_usage u '
            'LEFT JOIN os_tip_returns t USING(evidence_id) '
            'LEFT JOIN os_station_usage_positions p USING(evidence_id) WHERE u.environment=? AND u.evidence_id=?',
            (self.environment, evidence_id)).fetchone()
        return row == (device_id, json.dumps(consumption, sort_keys=True), mode,
                       json.dumps(positions, sort_keys=True) if positions else None,
                       json.dumps(returned, sort_keys=True) if returned else None)

    def record_usage(self, evidence_id, device_id, consumption, mode='simulation', positions=None, returned=None):
        """Compatibility entry for callers with separate v1 fields."""
        items = ConsumableContract.from_maps(consumption, {} if positions is None else positions,
                                             {} if returned is None else returned)
        self.record_consumables(evidence_id, device_id, mode, items)

    def _record_usage(self, evidence_id, device_id, consumption, mode, positions, returned):
        """Persist quantity and identity together, including idempotent evidence replay."""
        if mode not in ('simulation', 'physical'):
            raise ValueError('STATION_USAGE_MODE_UNSUPPORTED')
        encoded = json.dumps(consumption, sort_keys=True)
        encoded_positions = json.dumps(positions, sort_keys=True) if positions else None
        with DatabaseConnection.transaction(self.connection):
            row = self.connection.execute("SELECT device_id,consumption,mode,environment FROM os_station_usage WHERE evidence_id=?", (evidence_id,)).fetchone()
            if row and row != (device_id, encoded, mode, self.environment):
                raise ValueError("STATION_USAGE_CONFLICT")
            old = self.connection.execute('SELECT positions FROM os_station_usage_positions WHERE evidence_id=?', (evidence_id,)).fetchone()
            returns = self.connection.execute('SELECT positions FROM os_tip_returns WHERE evidence_id=?', (evidence_id,)).fetchone()
            encoded_returns = json.dumps(returned, sort_keys=True) if returned else None
            if (returns and returns[0] != encoded_returns) or (old and not returns and returned):
                raise ValueError('STATION_TIP_RETURNS_CONFLICT')
            if old is not None and old[0] != encoded_positions:
                raise ValueError('STATION_USAGE_POSITIONS_CONFLICT')
            self.connection.execute("INSERT OR IGNORE INTO os_station_usage(evidence_id,device_id,consumption,mode,environment) VALUES(?,?,?,?,?)", (evidence_id, device_id, encoded, mode, self.environment))
            if encoded_positions is not None:
                self.connection.execute('INSERT OR IGNORE INTO os_station_usage_positions VALUES(?,?)', (evidence_id, encoded_positions))

            if returned and not returns:
                self.connection.execute('INSERT INTO os_tip_returns VALUES(?,?)', (evidence_id, encoded_returns))
            if row is None:
                self.stock.consume(evidence_id, device_id, mode, consumption, positions or {}, returned)
            elif old is None and positions:
                for resource in positions:
                    self.stock.rebuild_positions(device_id, mode, resource)

    def usage(self, device_id, excluded_evidence_ids=(), mode='simulation'):
        excluded = set(excluded_evidence_ids)
        totals = {}
        for identity, encoded in self.connection.execute("SELECT evidence_id,consumption FROM os_station_usage WHERE environment=? AND device_id=? AND mode=?", (self.environment, device_id, mode)):
            if identity in excluded:
                continue
            for resource, amount in json.loads(encoded).items():
                totals[resource] = totals.get(resource, 0) + amount
        return totals

    def position_history(self, device_id, mode) -> list[ConsumableHistory]:
        return [ConsumableContract.history(ConsumableContract.from_maps(
                    json.loads(counts), json.loads(positions) if positions else {}, json.loads(returns) if returns else {}))
                for counts, positions, returns in self.connection.execute(
                    'SELECT u.consumption,p.positions,t.positions FROM os_station_usage u '
                    'LEFT JOIN os_tip_returns t USING(evidence_id) LEFT JOIN os_station_usage_positions p '
                    'ON p.evidence_id=u.evidence_id WHERE u.environment=? AND u.device_id=? AND u.mode=? ORDER BY u.rowid', (self.environment, device_id, mode))]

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
        self.connection = connection
        self.environment = getattr(connection, 'environment', '')
        self.stock = SqliteInventoryUsageRepository(connection).stock

    def records(self, device_id=None):
        sql = 'SELECT record FROM os_supply_loads WHERE environment=?'
        rows = self.connection.execute(sql + (' AND device_id=?' if device_id else '') + ' ORDER BY sequence',
                                       (self.environment, device_id) if device_id else (self.environment,))
        return [json.loads(row[0]) for row in rows]

    def get(self, request_id):
        row=self.connection.execute('SELECT record FROM os_supply_loads WHERE environment=? AND request_id=?',(self.environment, request_id)).fetchone()
        return json.loads(row[0]) if row else None

    def insert(self, record):
        with DatabaseConnection.transaction(self.connection):
            self.connection.execute('INSERT INTO os_supply_loads(environment,request_id,device_id,record) VALUES(?,?,?,?)',
                (self.environment, record['request_id'],record['device_id'],json.dumps(record,sort_keys=True)))

            self.stock.load(record)

    def settle(self, request_id, status, receipt):
        with DatabaseConnection.transaction(self.connection):
            value=self.get(request_id)
            if value['status']!='applying':
                if value['status']!=status or value['receipt']!=receipt:raise ValueError('SUPPLY_RECEIPT_CONFLICT')
                return value
            value.update(status=status,receipt=receipt)
            self.connection.execute('UPDATE os_supply_loads SET record=? WHERE environment=? AND request_id=?',
                (json.dumps(value,sort_keys=True), self.environment,request_id))
            self.stock.load(value)
            return value


class InventoryInspectionRepository:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def current(self):
        if not self.snapshot.rows('os_stock_initialized', 'SELECT 1 FROM os_stock_initialized'):
            return None
        stocks = {(device, mode, resource): json.loads(state) for device, mode, resource, state in
                  self.snapshot.scoped_rows('os_current_stock', 'SELECT device_id,mode,resource_id,state FROM os_current_stock WHERE {scope}')}
        loads = [s['load'] for s in stocks.values() if s['load']]
        loads.extend(json.loads(row[0]) for row in self.snapshot.scoped_rows('os_pending_loads', 'SELECT record FROM os_pending_loads WHERE {scope}'))
        return stocks, loads

    def posted(self, evidence_id):
        return bool(self.snapshot.scoped_rows('os_station_usage',
            'SELECT 1 FROM os_station_usage WHERE {scope} AND evidence_id=?', (evidence_id,)))

    def available(self):
        return 'os_station_usage' in self.snapshot.tables

    def load_receipt(self, request_id):
        rows = self.snapshot.scoped_rows('os_supply_loads',
            'SELECT record FROM os_supply_loads WHERE {scope} AND request_id=?', (request_id,))
        return json.loads(rows[0][0]) if rows else None

    def recent_loads(self, device_id, mode, limit):
        rows = self.snapshot.scoped_rows('os_supply_loads',
            "SELECT record FROM os_supply_loads WHERE {scope} AND device_id=? "
            "AND coalesce(json_extract(record,'$.mode'),'simulation')=? ORDER BY sequence DESC LIMIT ?",
            (device_id, mode, limit))
        return [json.loads(row[0]) for row in reversed(rows)]

    def supply_loads(self):
        return [json.loads(r[0]) for r in self.snapshot.scoped_rows('os_supply_loads','SELECT record FROM os_supply_loads WHERE {scope} ORDER BY sequence')]

    def usage(self):
        # Reading an older installation must not require a schema mutation.
        columns = self.snapshot.rows('os_station_usage', 'PRAGMA table_info(os_station_usage)')
        mode = 'mode' if any(row[1] == 'mode' for row in columns) else "'simulation'"
        return [{'evidence_id': row[0], 'device_id': row[1], 'consumption': json.loads(row[2]), 'mode': row[3]}
            for row in self.snapshot.scoped_rows('os_station_usage',
                f'SELECT evidence_id,device_id,consumption,{mode} FROM os_station_usage WHERE {{scope}} ORDER BY evidence_id')]
