import json
from typing import Protocol
from culsma_os.resource_manager.repository import InventoryInspectionRepository

class StateInspectionRepository(Protocol):
    def current_stock(self): ...
    def posted(self, evidence_id): ...
    def load_receipt(self, request_id): ...
    def supply_loads(self): ...
    def recent_loads(self, device_id, mode, limit): ...
    def accounting(self, loads): ...
    def locks(self): ...
    def permits(self): ...
    def reservations(self): ...
    def station_locks(self): ...
    def run_stores(self): ...
    def usage(self): ...

class SqliteStateInspectionRepository:
    def __init__(self, snapshot, *, scope=None):
        self.scope = scope
        self.snapshot = snapshot
        self.inventory = InventoryInspectionRepository(snapshot)


    def load_receipt(self, request_id):
        return self.inventory.load_receipt(request_id)

    def current_stock(self):
        if 'os_open_attempts' not in self.snapshot.tables:
            return None
        return self.inventory.current()

    def posted(self, evidence_id):
        return self.inventory.posted(evidence_id)

    def accounting(self, loads):
        return {'local_accounting': 'recorded' if {'os_resource_locks', 'os_permits'} <= self.snapshot.tables else 'unavailable',
                'station_accounting': 'unresolved_supply' if any(r['status']=='applying' for r in loads) else 'recorded' if self.inventory.available() and {'os_run_reservations', 'os_run_resources'} <= self.snapshot.tables else 'unavailable'}

    def locks(self):
        return [dict(zip(('resource_id', 'attempt_id'), row)) for row in self.snapshot.rows(
            'os_resource_locks', 'SELECT resource_id,attempt_id FROM os_resource_locks ORDER BY resource_id')]

    def permits(self):
        return [{'attempt_id': row[0], 'effect_id': row[1], 'resources': json.loads(row[2]), 'status': row[3]}
            for row in self.snapshot.rows('os_permits',
                "SELECT attempt_id,effect_id,resources,status FROM os_permits WHERE status != 'released' ORDER BY attempt_id")]

    def reservations(self):
        records = [json.loads(row[0]) for row in self.snapshot.rows(
            'os_run_reservations', "SELECT record FROM os_run_reservations WHERE json_extract(record,'$.status')='active' ORDER BY run_id")]
        return [r for r in records if r['status'] == 'active']

    def run_stores(self):
        if 'os_run_stores' in self.snapshot.tables:
            columns = self.snapshot.rows('os_run_stores', 'PRAGMA table_info(os_run_stores)')
            if self.scope is not None and any(row[1] == 'environment' for row in columns):
                return [row[0] for row in self.snapshot.rows('os_run_stores',
                    "SELECT DISTINCT path FROM os_run_stores WHERE environment IN (?,?) ORDER BY path",
                    self.scope.history_environments)]
            return [row[0] for row in self.snapshot.rows('os_run_stores', 'SELECT path FROM os_run_stores ORDER BY path')]
        return sorted({json.loads(row[0])['run_store'] for row in self.snapshot.rows(
            'os_run_reservations', 'SELECT record FROM os_run_reservations')})

    def station_locks(self):
        return [dict(zip(('resource_id', 'run_id'), row)) for row in self.snapshot.rows(
            'os_run_resources', 'SELECT resource_id,run_id FROM os_run_resources ORDER BY resource_id')]


    def recent_loads(self, device_id, mode, limit):
        return self.inventory.recent_loads(device_id, mode, limit)

    def supply_loads(self):
        return self.inventory.supply_loads()

    def usage(self):
        return self.inventory.usage()
