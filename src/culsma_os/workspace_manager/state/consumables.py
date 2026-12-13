from culsma_os.resource_manager.interactors import InventoryAccounting


class ConsumableUsage:
    """Serialize stock writes with workstation dispatch and loading changes."""

    def __init__(self, inventory, occupancy, source=None):
        self.source = source
        self.inventory = inventory
        self.occupancy = occupancy

    def record(self, evidence, device_id):
        with self.occupancy.guard():
            self.inventory.record(evidence, device_id)

    @staticmethod
    def stop_reservation(attempt, proof, receipt):
        # Unknown consumption reserves the planned maximum; it is not a claim
        # that tips were actually picked up. Never reuse a possibly used tip.
        requirements = attempt.context.get('description', {}).get('resource_requirements', {})
        if 'child_evidence_ids' in proof and (attempt.context['description'].get('processing_rounds')
                                             or 'dispatch_stages' in attempt.context['description']):
            requirements = {}  # Only the dispatched children physically consumed supplies.
        consumed = receipt.consumed_resources if receipt is not None else {}
        remaining = ({key: max(0, count - consumed.get(key, 0)) for key, count in requirements.items()}
                     if receipt is None or receipt.outcome == 'unknown' else {})
        if any(type(count) is not int or count < 0 for count in remaining.values()):
            raise ValueError('ATTEMPT_STOP_CONSUMPTION_INVALID')
        planned = attempt.context.get('description', {}).get('resource_positions', {})
        confirmed = receipt.payload.get('consumable_positions', {}) if receipt is not None else {}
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

    def restore(self, journal, device_id, pending):
        """One-time adoption covers old journals and replacement station databases."""
        importing = self.source is not None and not self.inventory.source_imported(device_id, self.source)
        if not importing and not pending:
            return
        with self.occupancy.guard():
            if importing:
                outstanding = {entry.attempt.attempt_id for entry in pending}
                for attempt in journal.attempts_for_device(device_id):
                    if attempt.attempt_id not in outstanding:
                        self.reconcile(attempt, journal.find_evidence(attempt.effect_id),
                                       journal.find_stop(attempt.attempt_id))
            for entry in pending:
                attempt, receipt, stop = entry.attempt, entry.evidence, entry.stop
                self.reconcile(attempt, receipt, stop)
                if stop or (receipt and receipt.consumed_resources):
                    journal.acknowledge(attempt.attempt_id)
            if importing:
                self.inventory.finish_import(device_id, self.source)

    def known(self, device_id, excluded_evidence_ids=(), mode='simulation'):
        return self.inventory.known(device_id, excluded_evidence_ids, mode=mode)

    def position_history(self, device_id, mode):
        return self.inventory.position_history(device_id, mode)


class LoadedConsumables:
    def __init__(self, get_configuration, evidence, loads=None, *, stock=None):
        self.stock = stock
        self.get_configuration = get_configuration
        self.evidence = evidence
        self.loads = loads
        self.simulation_run_id = None

    def configure(self, device_id):
        snapshot = self.get_configuration(device_id)
        if self.stock is not None and snapshot.simulation_scope == 'station':
            self.stock.configure(device_id, snapshot.mode, snapshot.consumable_capacities,
                                 snapshot.consumable_positions)

    def current(self, device_id):
        if self.stock is None or getattr(self.get_configuration(device_id), 'simulation_scope', 'station') == 'run':
            return None
        return self.stock.current(device_id, self.get_configuration(device_id).mode)

    def require(self, device_id, requirements):
        capacities = self.capacities(device_id)
        consumed = self.current_consumption(device_id)
        if (getattr(self.get_configuration(device_id), 'mode', 'simulation') == 'simulation'
                and (self.stock.applying() if self.stock is not None else
                     self.loads and any(r['status']=='applying' for r in self.loads.records()))):
            raise ValueError('SUPPLY_REPLACEMENT_UNRESOLVED')
        InventoryAccounting().require(capacities, consumed, requirements)

    def active_loads(self, device_id):
        # Old replacement records are simulation-only; manual declarations carry their mode.
        if getattr(self.get_configuration(device_id), 'simulation_scope', 'station') == 'run':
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
        if getattr(self.get_configuration(device_id), 'simulation_scope', 'station') == 'run':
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
            'pending': self.repository.stock.pending_loads(device),
            'history': self.repository.records(device) if include_history else [],
        }

    def require_settled(self):
        if self.repository.stock.applying():
            raise ValueError('SUPPLY_REPLACEMENT_UNRESOLVED')

    def request(self, request_id):
        return self.repository.get(request_id)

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
