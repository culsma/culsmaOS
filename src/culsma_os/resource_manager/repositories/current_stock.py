"""Current stock is updated in the transaction that appends the inventory fact."""
from culsma_os.storage import DatabaseConnection
import json


class SqliteCurrentStock:
    def __init__(self, connection):
        self.connection = connection
        self.environment = getattr(connection, 'environment', '')
        with DatabaseConnection.transaction(connection):
            DatabaseConnection.scoped_table(connection, 'os_current_stock',
                'device_id TEXT, mode TEXT, resource_id TEXT, state TEXT NOT NULL, '
                'PRIMARY KEY(environment,device_id,mode,resource_id)')
            DatabaseConnection.scoped_table(connection, 'os_pending_loads',
                'request_id TEXT,record TEXT NOT NULL,PRIMARY KEY(environment,request_id)')
            DatabaseConnection.scoped_table(connection, 'os_stock_sources',
                'device_id TEXT, source TEXT, PRIMARY KEY(environment,device_id,source)')
            connection.execute('CREATE TABLE IF NOT EXISTS os_stock_initialized(version INTEGER PRIMARY KEY)')
            if not connection.execute('SELECT 1 FROM os_stock_initialized').fetchone():
                self.migrate()

    def migrate(self):
        """One pass on first writable open, including databases predating position receipts."""
        db = self.connection
        db.execute('DELETE FROM os_stock_sources')
        db.execute('DELETE FROM os_current_stock')
        db.execute('DELETE FROM os_pending_loads')
        for env, in db.execute('SELECT environment FROM os_supply_loads UNION SELECT environment FROM os_station_usage'):
            self.replay(env)
        db.execute('INSERT INTO os_stock_initialized VALUES(1)')
        # Offline ledger repairs invalidate the projection. A read never attempts to repair it.
        db.execute('''CREATE TRIGGER IF NOT EXISTS os_stock_ledger_removed AFTER DELETE ON os_station_usage
                      BEGIN DELETE FROM os_stock_initialized; END''')

    def replay(self, environment):
        """Rebuild only the newly imported partition from its ledger, inside the migration."""
        db = self.connection
        selected = self.environment
        self.environment = environment
        try:
            for record, in db.execute(
                    'SELECT record FROM os_supply_loads WHERE environment=? ORDER BY sequence', (environment,)):
                self.load(json.loads(record))
            for identity, device, mode, counts, positions, returns in db.execute(
                    'SELECT u.evidence_id,u.device_id,u.mode,u.consumption,p.positions,t.positions FROM os_station_usage u '
                    'LEFT JOIN os_tip_returns t USING(evidence_id) '
                    'LEFT JOIN os_station_usage_positions p USING(evidence_id) WHERE u.environment=? ORDER BY u.rowid',
                    (environment,)):
                self.consume(identity, device, mode, json.loads(counts), json.loads(positions) if positions else {},
                             json.loads(returns) if returns else {})
        finally:
            self.environment = selected

    def source_imported(self, device, source):
        return self.connection.execute(
            'SELECT 1 FROM os_stock_sources WHERE environment=? AND device_id=? AND source=?', (self.environment, device, source)
        ).fetchone() is not None

    def finish_import(self, device, source):
        with DatabaseConnection.transaction(self.connection):
            self.connection.execute('INSERT OR IGNORE INTO os_stock_sources VALUES(?,?,?)', (self.environment, device, source))

    def read(self, device, mode, resource):
        row = self.connection.execute(
            'SELECT state FROM os_current_stock WHERE environment=? AND device_id=? AND mode=? AND resource_id=?',
            (self.environment, device, mode, resource)).fetchone()
        return json.loads(row[0]) if row else dict(total=0, reserved=0, load=None, blocked=[],
                                                  capacity=None, initial=None, consumed=0)

    def save(self, device, mode, resource, state):
        load = state['load']
        capacity = len(load['positions']) if load else state['capacity']
        positions = load['positions'] if load else state['initial']
        used = state['total'] + sum(state.get('prior_pending', {}).values()) - (load['baseline'] if load else 0)
        state['consumed'] = used
        state['remaining'] = None if capacity is None else max(0, capacity - used)
        state['available'] = None
        if positions is not None and used == len(state['blocked']):
            blocked = set(state['blocked'])
            available = [p for p in positions if p not in blocked]
            if len(available) == state['remaining']:
                state['available'] = available
        self.connection.execute('''INSERT INTO os_current_stock VALUES(?,?,?,?,?)
            ON CONFLICT(environment,device_id,mode,resource_id) DO UPDATE SET state=excluded.state''',
            (self.environment, device, mode, resource, json.dumps(state, sort_keys=True)))

    def configure(self, device, mode, capacities, choices):
        """An installed position is not necessarily loaded. Only a full set is unambiguous."""
        with DatabaseConnection.transaction(self.connection):
            for resource, capacity in capacities.items():
                state = self.read(device, mode, resource)
                positions = choices.get(resource)
                initial = list(positions) if positions is not None and len(positions) == capacity else None
                if (state['capacity'], state['initial']) != (capacity, initial):
                    state.update(capacity=capacity, initial=initial)
                    self.save(device, mode, resource, state)

    def load(self, record):
        if record['status'] == 'applying':
            self.connection.execute('INSERT INTO os_pending_loads VALUES(?,?,?)',
                                    (self.environment, record['request_id'], json.dumps(record)))
            return
        self.connection.execute('DELETE FROM os_pending_loads WHERE environment=? AND request_id=?', (self.environment, record['request_id']))
        if record['status'] == 'applied':
            key = record['device_id'], record.get('mode', 'simulation'), record['resource_id']
            state = self.read(*key)
            state.pop("returned_tip_positions", None)
            state.update(load=record, blocked=[], prior_pending=dict(record.get('prior_pending', {})))
            self.save(*key, state)

    def consume(self, identity, device, mode, counts, positions, returned=None):
        for resource, amount in counts.items():
            state = self.read(device, mode, resource)
            # Ignore all positions covered by the operator's baseline, including late postings.
            prior = state.get('prior_pending', {}).pop(identity, None)
            if prior is None and state['consumed'] >= 0 and len(positions.get(resource, ())) == amount:
                state['blocked'].extend(positions.get(resource, ()))
                if returned and resource in returned:
                    state.setdefault('returned_tip_positions', []).extend(returned[resource])
            state['total'] += amount
            if identity.endswith(':stop'):
                state['reserved'] += amount
            self.save(device, mode, resource, state)

    def rebuild_positions(self, device, mode, resource):
        """Backfill an old count-only receipt without charging its quantity again."""
        state = self.read(device, mode, resource)
        pending = state['consumed']
        blocked, returned = [], []
        covered = (state['load'] or {}).get('prior_pending', {})
        for identity, counts, positions, returns in self.connection.execute(
                'SELECT u.evidence_id,u.consumption,p.positions,t.positions FROM os_station_usage u '
                'LEFT JOIN os_tip_returns t USING(evidence_id) LEFT JOIN os_station_usage_positions p '
                'USING(evidence_id) WHERE u.environment=? AND u.device_id=? AND u.mode=? ORDER BY u.rowid DESC', (self.environment, device, mode)):
            if pending <= 0:
                break
            if identity in covered:
                continue
            amount = json.loads(counts).get(resource, 0)
            if amount and amount <= pending and positions:
                blocked.extend(reversed(json.loads(positions).get(resource, [])))
                if returns:
                    returned.extend(reversed(json.loads(returns).get(resource, [])))
            pending -= amount
        state['blocked'] = blocked[::-1]
        if returned:
            state['returned_tip_positions'] = returned[::-1]
        else:
            state.pop('returned_tip_positions', None)
        self.save(device, mode, resource, state)

    def current(self, device, mode):
        return {key: json.loads(value) for key, value in self.connection.execute(
            'SELECT resource_id,state FROM os_current_stock WHERE environment=? AND device_id=? AND mode=?', (self.environment, device, mode))}

    def pending_loads(self, device):
        return [json.loads(row[0]) for row in self.connection.execute(
            "SELECT record FROM os_pending_loads WHERE environment=? AND json_extract(record,'$.device_id')=? ORDER BY rowid",
            (self.environment, device))]

    def applying(self):
        return self.connection.execute('SELECT 1 FROM os_pending_loads WHERE environment=? LIMIT 1', (self.environment,)).fetchone() is not None
