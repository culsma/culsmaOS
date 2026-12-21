from culsma_os.resource_manager.interactors import InventoryAccounting
from culsma_os.resource_manager.models import ConsumableContract
from .ownership import StateScope


class ConsumableLedger:
    """Serialize stock writes with workstation dispatch and loading changes."""

    def __init__(self, inventory, occupancy, source=None, *, transaction=None):
        from contextlib import nullcontext
        self.transaction = transaction or nullcontext
        self.source = source
        self.inventory = inventory
        self.occupancy = occupancy

    def record(self, evidence, device_id):
        with self.occupancy.guard():
            self.inventory.record(evidence, device_id)

    @staticmethod
    def started_resources(attempt, receipt, requirements, planned):
        """Bound possible consumption to returned and interrupted steps of a stopped method."""
        description = attempt.context.get('description', {})
        owners = description.get('resource_step_ids')
        if not isinstance(owners, dict):
            return requirements, planned
        candidate = attempt.stop_boundary(receipt)
        if not candidate:
            return requirements, planned
        steps = description['member_step_ids']
        order = {step: i for i, step in enumerate(steps)}
        if len(order) != len(steps):
            return requirements, planned
        boundary = len(candidate['returned_step_ids']) + len(candidate['interrupted_step_ids'])
        counts, positions = dict(requirements), dict(planned)
        actual = {item.resource_id: item for item in ConsumableContract.from_receipt(receipt)}
        for resource, count in requirements.items():
            # Missing or contradictory ownership keeps this resource's original maximum.
            ids = owners.get(resource)
            if (not isinstance(ids, list) or len(ids) != count
                    or any(not isinstance(step, str) or step not in order for step in ids)
                    or ids != sorted(ids, key=order.get)):
                continue
            started = sum(order[step] < boundary for step in ids)
            pickup = actual.get(resource)
            used = pickup.quantity if pickup else 0
            observed = (pickup.positions or ()) if pickup else ()
            if used > started or (observed and resource not in planned):
                continue
            if resource in planned:
                addresses = planned[resource]
                if (not isinstance(addresses, list) or len(addresses) != count
                        or len(set(addresses)) != count or len(observed) != used or len(set(observed)) != used
                        or not set(observed).issubset(addresses[:started])):
                    continue
                positions[resource] = addresses[:started]
            counts[resource] = started
        return counts, positions

    @classmethod
    def stop_reservation(cls, attempt, proof, receipt):
        description = attempt.context.get('description', {})
        items = ConsumableContract.requirements(description)
        requirements = ConsumableContract.quantities(items)
        planned = ConsumableContract.positions(items)
        if 'child_evidence_ids' in proof and (description.get('processing_rounds')
                                             or 'dispatch_stages' in description):
            requirements = {}  # Only the dispatched children physically consumed supplies.
        elif receipt is not None and receipt.outcome == 'unknown':
            requirements, planned = cls.started_resources(attempt, receipt, requirements, planned)
        consumed = receipt.consumed_resources if receipt is not None else {}
        remaining = ({key: max(0, count - consumed.get(key, 0)) for key, count in requirements.items()}
                     if receipt is None or receipt.outcome == 'unknown' else {})
        if any(type(count) is not int or count < 0 for count in remaining.values()):
            raise ValueError('ATTEMPT_STOP_CONSUMPTION_INVALID')
        confirmed = ConsumableContract.positions(ConsumableContract.from_receipt(receipt)) if receipt else {}
        positions = {}
        for resource, count in remaining.items():
            available = [p for p in planned.get(resource, []) if p not in confirmed.get(resource, [])]
            if count and len(available) == count:
                positions[resource] = available
        return remaining, positions

    @staticmethod
    def stop_evidence(attempt, stop):
        from culsma_os.event_journal.models import ExecutionEvidence
        return ExecutionEvidence(stop['stop_id'], attempt.run_id, attempt.effect_id,
            attempt.attempt_id, attempt.mode, 'unknown',
            {'stop': stop, 'consumable_positions': stop.get('reserved_positions', {})},
            stop['reserved_consumption'])

    def reconcile(self, attempt, receipt, stop):
        """Close the gap after a durable receipt but before the station commit."""
        device_id = attempt.context['device_id']
        for fact in (receipt, self.stop_evidence(attempt, stop) if stop else None):
            if fact and fact.consumed_resources and not self.inventory.recorded(fact, device_id):
                self.record(fact, device_id)

    def known(self, device_id, excluded_evidence_ids=(), mode='simulation'):
        return self.inventory.known(device_id, excluded_evidence_ids, mode=mode)

    def position_history(self, device_id, mode):
        return self.inventory.position_history(device_id, mode)


# Compatibility for existing workstation callers. The usage value lives in resource_manager.models.
ConsumableUsage = ConsumableLedger


class LoadedConsumables:
    def __init__(self, get_configuration, evidence, loads=None, *, stock=None):
        self.stock = stock
        self.get_configuration = get_configuration
        self.evidence = evidence
        self.loads = loads
        self.simulation_run_id = None

    def configure(self, device_id):
        snapshot = self.get_configuration(device_id)
        if self.stock is not None and StateScope.station_stock(snapshot):
            self.stock.configure(device_id, snapshot.mode, snapshot.consumable_capacities,
                                 snapshot.consumable_positions)

    def current(self, device_id):
        if self.stock is None or not StateScope.station_stock(self.get_configuration(device_id)):
            return None
        return self.stock.current(device_id, self.get_configuration(device_id).mode)

    def require(self, device_id, requirements):
        capacities = self.capacities(device_id)
        consumed = self.current_consumption(device_id)
        if (StateScope.station_stock(self.get_configuration(device_id))
                and getattr(self.get_configuration(device_id), 'mode', 'simulation') == 'simulation'
                and (self.stock.applying() if self.stock is not None else
                     self.loads and any(r['status']=='applying' for r in self.loads.records()))):
            raise ValueError('SUPPLY_REPLACEMENT_UNRESOLVED')
        InventoryAccounting().require(capacities, consumed, requirements)

    def active_loads(self, device_id):
        # Old replacement records are simulation-only; manual declarations carry their mode.
        if not StateScope.station_stock(self.get_configuration(device_id)):
            return {}
        current = self.current(device_id)
        if current is not None:
            return {key: row['load'] for key, row in current.items() if row['load']}
        records = self.loads.records(device_id) if self.loads else ()
        return InventoryAccounting().active_loads(records, getattr(self.get_configuration(device_id), 'mode', 'simulation'))

    def capacities(self, device_id):
        return InventoryAccounting().capacities(
            self.get_configuration(device_id).consumable_capacities, self.active_loads(device_id))

    def current_consumption(self,device_id):
        if not StateScope.station_stock(self.get_configuration(device_id)):
            if self.simulation_run_id is None:
                return {key:0 for key in self.get_configuration(device_id).consumable_capacities}
            return self.evidence.known_run_consumption(device_id, self.simulation_run_id)
        current = self.current(device_id)
        if current is not None:
            used = {key: current.get(key, {}).get('consumed', 0)
                    for key in self.get_configuration(device_id).consumable_capacities}
            if any(value < 0 for value in used.values()):
                raise ValueError('SUPPLY_ACCOUNTING_STALE')
            return used
        totals = (self.evidence.known_consumption(device_id, mode="physical")
            if getattr(self.get_configuration(device_id), "mode", "simulation") == "physical"
            else self.evidence.known_consumption(device_id))
        loads=self.active_loads(device_id)
        return InventoryAccounting().consumption(
            self.get_configuration(device_id).consumable_capacities, totals, loads)

    def current_loads(self, device_id):
        loads = self.active_loads(device_id)
        capacities = self.get_configuration(device_id).consumable_capacities
        return ({key: value for key, value in loads.items() if key in capacities},
                self.current_consumption(device_id))

    def position_history(self, device_id):
        if self.simulation_run_id is not None:
            return self.evidence.consumable_position_history(device_id, 'simulation', self.simulation_run_id)
        if not StateScope.station_stock(self.get_configuration(device_id)):
            return []
        current = self.current(device_id)
        if current is not None:
            # The driver accepts count and position batches. Unidentified usage
            # remains in the count passed to restore_consumable_positions.
            return [{'consumption': {key: len(row['blocked'])}, 'positions': {key: row['blocked']}}
                    for key, row in current.items() if row['blocked']]
        mode = getattr(self.get_configuration(device_id), 'mode', 'simulation')
        return self.evidence.consumable_position_history(device_id, mode)


class SupplyLoadState:
    """Track a replacement until the simulator confirms or rejects the new load."""
    def __init__(self, repository):
        self.repository = repository

    def close(self):
        self.repository.connection.close()

    def current(self, device, mode, resource, *, include_history):
        stock = self.repository.stock.current(device, mode)
        return {
            'current_load': stock.get(resource, {}).get('load'),
            'pending': [row for row in self.repository.stock.pending_loads(device)
                        if StateScope.matches_record(row, device, mode)],
            'history': [row for row in self.repository.records(device)
                        if StateScope.matches_record(row, device, mode)] if include_history else [],
        }

    def require_settled(self):
        if self.repository.stock.applying():
            raise ValueError('SUPPLY_REPLACEMENT_UNRESOLVED')

    def request(self, request_id, device):
        record = self.repository.get(request_id)
        if StateScope.matches_update(record, device):
            return record
        if record is not None:
            from culsma_os.resource_manager.models import SupplyReplacementError
            raise SupplyReplacementError('SUPPLY_REQUEST_NOT_FOUND', 'not_found')

    def begin(self, payload, origin, view, baseline):
        record = {
            'request_id': payload['request_id'], 'payload': payload, 'origin': origin,
            'status': 'applying', 'device_id': view['device_id'], 'resource_id': view['resource_id'],
            'positions': payload['positions'], 'baseline': baseline, 'driver_token': view['stock']['token'],
            'previous_load': view['stock']['load_id'], 'source': 'simulation_declaration',
            'physical_observation': False, 'receipt': None,
        }
        self.repository.insert(record)
        return record

    def accept_receipt(self, record, receipt):
        if not isinstance(receipt,dict) or receipt.get('request_id')!=record['request_id']:return record
        if receipt.get('status')=='applied':
            if (receipt.get('resource_id')!=record['resource_id'] or receipt.get('positions')!=record['positions']
                    or receipt.get('load_id')!=record['request_id'] or receipt.get('source')!='local_model'
                    or receipt.get('physical_observation') is not False):return record
            return self.repository.settle(record['request_id'],'applied',receipt)
        if receipt.get('status') in {'rejected','not_applied'}:
            return self.repository.settle(record['request_id'],'rejected',receipt)
        return record
