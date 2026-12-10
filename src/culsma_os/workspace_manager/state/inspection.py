from .inspection_repository import StateInspectionRepository

class WorkspaceStateInspectionInteractor:
    def __init__(self, repository: StateInspectionRepository, station):
        self.repository, self.station = repository, station

    def inspect(self):
        if self.station.active:
            return self.observe()
        with self.station:
            return self.observe()

    def observe(self):
        return {'locks': self.repository.locks(), 'permits': self.repository.permits(),
                'station_reservations': self.repository.reservations(),
                'station_locks': self.repository.station_locks(),
                'station_run_stores': self.repository.run_stores(),
                'station_usage': self.repository.usage(), 'supply_loads':self.repository.supply_loads(), **self.repository.accounting()}

    def consumables(self, device, evidence, resources, unresolved):
        totals = dict(evidence.known_consumption)
        reserved = dict(evidence.reserved_consumption)
        for name, amount in reserved.items():
            totals[name] = totals.get(name, 0) + amount
        local_ids = set(evidence.evidence_ids)
        for record in resources['station_usage']:
            if (record['device_id'] == device.device_id and record.get('mode', 'simulation') == device.mode
                    and record['evidence_id'] not in local_ids):
                for name, amount in record['consumption'].items():
                    totals[name] = totals.get(name, 0) + amount
                    # Stop observations use their own stable ledger identity.
                    if record['evidence_id'].endswith(':stop'):
                        reserved[name] = reserved.get(name, 0) + amount
        # Parent ownership can span a different run store: do not infer idleness from local attempts alone.
        occupied = bool(resources['permits'] or resources['locks'] or resources['station_reservations']
                        or resources['station_locks'])
        uncertain = bool(unresolved or occupied or evidence.accounting != 'recorded'
                         or resources['local_accounting'] != 'recorded'
                         or resources['station_accounting'] != 'recorded')
        loads={}
        for row in resources.get('supply_loads',[]):
            if row.get('mode', 'simulation') == device.mode and row['device_id']==device.device_id and row['status']=='applied':loads[row['resource_id']]=row
        result={}
        for name,capacity in device.consumable_capacities.items():
            load=loads.get(name);baseline=load['baseline'] if load else 0
            loaded=len(load['positions']) if load else capacity
            active=totals.get(name,0)-baseline
            unknown=uncertain or active<0
            if device.mode == 'simulation' and device.simulation_scope != 'station':
                result[name] = {'configured_capacity': capacity, 'known_consumed': totals.get(name, 0) - reserved.get(name, 0),
                    'unconfirmed_reserved': reserved.get(name, 0), 'accounted_consumption': totals.get(name, 0),
                    'scope': device.simulation_scope, 'status': 'history_only',
                    'loaded_capacity': None, 'current_load_id': None, 'current_load_consumed': None,
                    'remaining_upper_bound': None, 'available_from_records': None,
                    'guidance': 'Historical consumption across experiments. Read the experiment loading plan for this run; this total is not current stock.'}
                continue
            result[name]={'configured_capacity':capacity,'loaded_capacity':loaded,'known_consumed':totals.get(name,0)-reserved.get(name,0),
                'unconfirmed_reserved':reserved.get(name,0),'accounted_consumption':totals.get(name,0),
                'current_load_id':load['request_id'] if load else 'initial','current_load_consumed':active,
                'remaining_upper_bound':max(0,loaded-active),
                'available_from_records':None if unknown else max(0,loaded-active),'status':'unknown' if unknown else 'recorded'}
        return result
