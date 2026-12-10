import json
from typing import Protocol
from culsma_os.resource_manager.repository import InventoryInspectionRepository

class StateInspectionRepository(Protocol):
    def supply_loads(self): ...
    def accounting(self): ...
    def locks(self): ...
    def permits(self): ...
    def reservations(self): ...
    def station_locks(self): ...
    def run_stores(self): ...
    def usage(self): ...

class SqliteStateInspectionRepository:
    def __init__(self, local, station):
        self.local, self.station = local, station
        self.inventory = InventoryInspectionRepository(station)


    def accounting(self):
        return {'local_accounting': 'recorded' if {'os_resource_locks', 'os_permits'} <= self.local.tables else 'unavailable',
                'station_accounting': 'unresolved_supply' if any(r['status']=='applying' for r in self.supply_loads()) else 'recorded' if self.inventory.available() and {'os_run_reservations', 'os_run_resources'} <= self.station.tables else 'unavailable'}

    def locks(self):
        return [dict(zip(('resource_id', 'attempt_id'), row)) for row in self.local.rows(
            'os_resource_locks', 'SELECT resource_id,attempt_id FROM os_resource_locks ORDER BY resource_id')]

    def permits(self):
        return [{'attempt_id': row[0], 'effect_id': row[1], 'resources': json.loads(row[2]), 'status': row[3]}
            for row in self.local.rows('os_permits',
                "SELECT attempt_id,effect_id,resources,status FROM os_permits WHERE status != 'released' ORDER BY attempt_id")]

    def reservations(self):
        records = [json.loads(row[0]) for row in self.station.rows(
            'os_run_reservations', 'SELECT record FROM os_run_reservations ORDER BY run_id')]
        return [r for r in records if r['status'] == 'active']

    def run_stores(self):
        return sorted({json.loads(row[0])['run_store'] for row in self.station.rows(
            'os_run_reservations', 'SELECT record FROM os_run_reservations')})

    def station_locks(self):
        return [dict(zip(('resource_id', 'run_id'), row)) for row in self.station.rows(
            'os_run_resources', 'SELECT resource_id,run_id FROM os_run_resources ORDER BY resource_id')]


    def supply_loads(self):
        return self.inventory.supply_loads()

    def usage(self):
        return self.inventory.usage()
