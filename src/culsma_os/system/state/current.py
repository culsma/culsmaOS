from contextlib import contextmanager
from dataclasses import replace
from .ownership import StateScope
from .storage.connections import SystemStateStore
from culsma_os.resource_manager.interactors import InventoryAccounting
from .storage.current_state import StateInspectionRepository


class CurrentSystemState:
    """Read current placement, occupancy and stock without storing another copy."""
    def __init__(self, repository: StateInspectionRepository, store: SystemStateStore, positions, evidence):
        self.repository, self.store = repository, store
        self.positions, self.evidence = positions, evidence

    @contextmanager
    def session(self):
        """One read transaction per store, shared by every projection in a request."""
        with self.store.read():
            yield self.observe()

    HISTORY_LIMIT = 50

    def editor(self, device, require_idle):
        """Publish editable choices and recorded counts without opening a device."""
        with self.session() as resources:
            current = self.current(device, resources)
            loads, updates = self.editor_records(device, resources)
            truncated = {'loads': len(loads) > self.HISTORY_LIMIT,
                         'position_updates': len(updates) > self.HISTORY_LIMIT}
            loads, updates = loads[-self.HISTORY_LIMIT:], updates[-self.HISTORY_LIMIT:]
        placement = current['positions']
        positions = placement['current']
        caps = device.motion_capabilities
        current_loads = {r['resource_id']: r for r in resources['supply_loads']
                         if r['status'] == 'applied' and StateScope.matches_update(r, device)}
        reason = None
        try:
            require_idle()
            self.require_settled(resources, (current,), stock=bool(device.consumable_positions) and StateScope.station_stock(device))
        except ValueError as error:
            reason = str(error)
        supplies = {}
        for resource, choices in device.consumable_positions.items():
            stock = current['consumables'][resource]
            supplies[resource] = {'position_choices': list(choices),
                'current_load': current_loads.get(resource),
                'available_positions': stock.get('available_positions') if reason is None else None,
                'available_count': stock['available_from_records'] if reason is None else None,
                'used_count': stock['current_load_consumed'],
                'returned_tip_positions': stock.get('returned_tip_positions', []),
                'history': [r for r in loads if r['resource_id'] == resource]}
        destinations = caps.get('destinations', [])
        movable = caps.get('movable_labware', [])
        position_choices = {name: [location for location in destinations
            if not any(other != name and current == location for other, current in positions.items())
            and (location not in caps.get('docks', {}) or name in caps['docks'][location]['labware'])]
            for name in movable} if positions is not None else {}
        return {'device_id': device.device_id, 'mode': device.mode,
                'configuration_revision': device.configuration_revision,
                'revision': placement['revision'], 'positions': positions, 'position_state': placement,
                'destinations': destinations,
                'movable_labware': movable, 'position_choices': position_choices,
                'consumable_positions': device.consumable_positions, 'supplies': supplies,
                'stock_editable': StateScope.station_stock(device),
                'editable': reason is None, 'reason': reason, 'loads': loads,
                'position_updates': updates, 'history_truncated': truncated,
                'source': 'os_records', 'hardware_observed': False}

    def changes(self, device, run_id):
        """Return run facts in this device and mode. Never post consumption here."""
        from copy import deepcopy
        with self.store.read():
            report = self.evidence.inspect_run(run_id)
            operations = tuple(op for op in report.operations if self.owns(device, op.attempt))
        confirmed, reserved = {}, {}
        for op in operations:
            if op.evidence:
                for item in op.evidence.consumables:
                    confirmed[item.resource_id] = confirmed.get(item.resource_id, 0) + item.quantity
            if op.stop:
                for key, amount in op.stop['reserved_consumption'].items():
                    reserved[key] = reserved.get(key, 0) + amount
        return {'run_id': run_id, 'device_id': device.device_id, 'mode': device.mode,
                'accounting': report.accounting, 'operations': deepcopy(operations),
                'known_consumed': confirmed, 'unconfirmed_reserved': reserved}

    def update_receipt(self, request_id):
        with self.store.read():
            return (self.positions.repository.manual_update(request_id)
                    or self.repository.load_receipt(request_id))

    def owns(self, device, attempt):
        return self.store.scope.owns(attempt, device, legacy=self.store.legacy_owner)

    def observation(self, device, resources):
        if StateScope.station_stock(device) and resources.get('current_stock') is not None:
            pending = self.evidence.pending(device.device_id, device.mode)
            return replace(pending, operations=tuple(
                op for op in pending.operations if self.owns(device, op.attempt)))
        # Run-only simulations expose history. Older offline snapshots can predate migration.
        return self.evidence.inspect(device.device_id, mode=device.mode,
                                     include=lambda attempt: self.owns(device, attempt))

    def current(self, device, resources):
        evidence = self.observation(device, resources)
        positions = self.positions.inspect(device, evidence, resources, self.store.local.path)
        unresolved = [op for op in evidence.operations if op.attempt.mode == device.mode and op.stop is None and
                      (op.evidence is None or op.evidence.outcome not in {'completed', 'rejected'})]
        state = {'positions': positions, 'unresolved_operations': unresolved,
                 'evidence_accounting': evidence.accounting}
        state['consumables'] = self.consumables(device, evidence, resources, StateScope.stock_uncertain(state))
        return state

    def editor_records(self, device, resources):
        """Return operator history separately from the current state, in the same read scope."""
        args = device.device_id, device.mode, self.HISTORY_LIMIT + 1
        loads = self.repository.recent_loads(*args) if StateScope.station_stock(device) else []
        updates = self.positions.repository.recent_updates(*args)
        return loads, updates

    @staticmethod
    def unoccupied(resources):
        return (resources.get('local_accounting') == 'recorded'
                and resources.get('station_accounting') == 'recorded'
                and not any(resources.get(key) for key in ('permits', 'locks', 'station_reservations', 'station_locks')))

    @classmethod
    def require_settled(cls, resources, devices, *, stock=False):
        if not cls.unoccupied(resources) or any(
                StateScope.stock_uncertain(device) if stock else
                (device['unresolved_operations'] or device['positions']['status'] == 'unknown')
                for device in devices):
            raise ValueError('HOST_CONFIGURATION_RESOURCES_UNRESOLVED')

    def for_update(self, device, *, stock=False):
        """Read again under the writer's dispatch guard, never reuse a panel preview."""
        with self.session() as resources:
            current = self.current(device, resources)
            self.require_settled(resources, (current,), stock=stock)
            if StateScope.station_stock(device) and resources.get('current_stock') is not None:
                evidence = self.observation(device, resources)
                rows, _, _, pending = self.current_counts(device, evidence, resources['current_stock'])
                current['unposted'] = {key: {**row.get('prior_pending', {}), **pending.get(key, {})}
                                       for key, row in rows.items()}
            return current

    def stock(self, device):
        """Account for a supplied configuration without treating it as the active layout."""
        with self.session() as resources:
            evidence = self.observation(device, resources)
            return self.consumables(device, evidence, resources, False)

    def observe(self):
        current = self.repository.current_stock()
        stocks, loads = current if current is not None else (None, self.repository.supply_loads())
        return {'locks': self.repository.locks(), 'permits': self.repository.permits(),
                'station_reservations': self.repository.reservations(),
                'station_locks': self.repository.station_locks(),
                'station_run_stores': self.repository.run_stores(),
                'current_stock': stocks, 'station_usage': self.repository.usage() if stocks is None else (),
                'supply_loads': loads, **self.repository.accounting(loads)}

    def current_counts(self, device, evidence, stocks):
        rows = {name: stocks.get((device.device_id, device.mode, name), {})
                for name in device.consumable_capacities}
        totals = {k: row.get('total', 0) for k, row in rows.items()}
        reserved = {k: row.get('reserved', 0) for k, row in rows.items()}
        # Only outstanding receipts need an indexed check for interrupted application.
        pending = {}
        for op in evidence.operations:
            entries = []
            if op.evidence:
                entries.append((op.evidence.evidence_id, op.evidence.consumed_resources, False))
            if op.stop:
                entries.append((op.stop['stop_id'], op.stop['reserved_consumption'], True))
            for identity, counts, stopped in entries:
                if counts and not self.repository.posted(identity):
                    for key, amount in counts.items():
                        totals[key] = totals.get(key, 0) + amount
                        pending.setdefault(key, {})[identity] = amount
                        if stopped:
                            reserved[key] = reserved.get(key, 0) + amount
        for key, row in rows.items():
            for identity, amount in row.get('prior_pending', {}).items():
                if identity not in pending.get(key, {}):
                    totals[key] += amount
                    if identity.endswith(':stop'):
                        reserved[key] += amount
                elif pending[key][identity] == amount:
                    del pending[key][identity]
                    if not pending[key]:
                        del pending[key]
        return rows, totals, reserved, pending

    def legacy_counts(self, device, evidence, resources):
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
        return {}, totals, reserved, set()

    def consumables(self, device, evidence, resources, unresolved):
        if not StateScope.station_stock(device):
            result = {}
            for name, capacity in device.consumable_capacities.items():
                known = evidence.known_consumption.get(name, 0)
                reserved = evidence.reserved_consumption.get(name, 0)
                result[name] = {'configured_capacity': capacity, 'known_consumed': known,
                    'unconfirmed_reserved': reserved, 'accounted_consumption': known + reserved,
                    'scope': device.simulation_scope, 'status': 'history_only',
                    'loaded_capacity': None, 'current_load_id': None, 'current_load_consumed': None,
                    'remaining_upper_bound': None, 'available_from_records': None,
                    'guidance': 'Historical consumption across experiments. Read the experiment loading plan for this run; this total is not current stock.'}
            return result
        stocks = resources.get('current_stock')
        rows, totals, reserved, pending = (self.current_counts(device, evidence, stocks)
            if stocks is not None else self.legacy_counts(device, evidence, resources))
        # Parent ownership can span a different run store: do not infer idleness from local attempts alone.
        uncertain = bool(unresolved or not self.unoccupied(resources) or evidence.accounting != 'recorded')
        inventory = InventoryAccounting()
        records = (r for r in resources['supply_loads'] if r['device_id'] == device.device_id)
        loads = inventory.active_loads(records, device.mode)
        capacities = inventory.capacities(device.consumable_capacities, loads)
        consumed = inventory.usage_since_load(
            {key: value for key, value in device.consumable_capacities.items() if not rows.get(key) or key in pending},
            totals, loads)
        result={}
        for name,capacity in device.consumable_capacities.items():
            load = loads.get(name)
            row = rows.get(name, {})
            loaded = capacities[name]
            active = consumed[name] if name in consumed else row['consumed']
            remaining = row.get('remaining')
            if remaining is None or name in pending or (not load and row.get('capacity') != capacity):
                remaining = max(0, loaded - active)
            unknown = uncertain or not 0 <= active <= loaded
            result[name]={'configured_capacity':capacity,'loaded_capacity':loaded,'known_consumed':totals.get(name,0)-reserved.get(name,0),
                'unconfirmed_reserved':reserved.get(name,0),'accounted_consumption':totals.get(name,0),
                'current_load_id':load['request_id'] if load else 'initial','current_load_consumed':active,
                'remaining_upper_bound':remaining,
                'available_from_records':None if unknown else remaining,'status':'unknown' if unknown else 'recorded'}
            if row.get('returned_tip_positions'):
                result[name]['returned_tip_positions'] = list(row['returned_tip_positions'])
            if not unknown and name not in pending and row.get('available') is not None and (
                    load or row.get('initial') == device.consumable_positions.get(name)):
                result[name]['available_positions'] = list(row['available'])
        return result
