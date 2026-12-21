"""Public workstation boundary. All roles share one system database."""
from .current import CurrentSystemState
from .ownership import StateScope
from .update import ManualWorkspaceUpdate


class SystemStateManager:
    """Coordinate state changes without giving callers access to the write repositories."""

    def __init__(self, inspection, *, device=None, consumables=None, positions=None, evidence=None, usage=None):
        self.device = device
        self.inspection = inspection
        self.consumables = consumables
        self.positions = positions
        self.journal = evidence
        self.usage = usage
        self.scope = inspection.store.scope
        self.station_stock = device is not None and StateScope.station_stock(device)
        self.selector = self.scope.selector(device, usage.occupancy) if usage is not None else None

    @property
    def system_id(self):
        return self.scope.system_id

    def owns(self, attempt):
        return self.device is not None and self.selector is not None and self.selector(attempt)

    def require_owner(self, attempt):
        if attempt is None or not self.owns(attempt):
            raise ValueError('EVIDENCE_ATTEMPT_MISMATCH')

    def select_simulation_run(self, run_id):
        self.consumables.simulation_run_id = run_id

    def current_loads(self, device_id):
        return self.consumables.current_loads(device_id)

    def position_history(self, device_id):
        return self.consumables.position_history(device_id)

    def get(self, device=None, resources=None):
        """Read a committed view, optionally sharing the caller's inspection session."""
        if device is None:
            device = self.device
        if resources is None:
            with self.session() as resources:
                return self.get(device, resources)
        return {'system_id': self.system_id, **self.inspection.current(device, resources)}

    def session(self):
        return self.inspection.session()

    def projection_snapshot(self, device=None):
        """Read placement and loaded stock at one committed revision. No driver or writer."""
        from copy import deepcopy
        device = device or self.device
        with self.session() as resources:
            current = self.get(device, resources)
            rows = resources.get('current_stock') or {}
            loads = {r['resource_id']: r for r in resources['supply_loads']
                     if r['status'] == 'applied' and StateScope.matches_update(r, device)}
            for name, item in current['consumables'].items():
                row = rows.get((device.device_id, device.mode, name), {})
                item['load'] = loads.get(name)
                item['blocked'] = row.get('blocked', [])
            return deepcopy(current)

    def resource_view(self, devices, resources):
        public = {key: value for key, value in resources.items()
                  if key not in ('station_usage', 'current_stock')}
        public['supply_loads'] = [row for row in resources['supply_loads']
                                  if any(StateScope.matches_update(row, device) for device in devices)]
        return public

    def sources(self):
        path = str(self.inspection.store.local.path.resolve())
        # Both field names are part of the existing client response.
        return {'system_id': self.system_id, 'run_store': path, 'station_store': path}

    def stock(self, candidate):
        return self.inspection.stock(candidate)

    def changes(self, device, run_id):
        return self.inspection.changes(device, run_id)

    def editor(self, device, require_idle):
        return {'system_id': self.system_id, **self.inspection.editor(device, require_idle)}

    def update_receipt(self, request_id, device=None):
        receipt = self.inspection.update_receipt(request_id)
        device = device or self.device
        if device is None or StateScope.matches_update(receipt, device):
            return receipt

    def require_settled(self, resources, devices):
        CurrentSystemState.require_settled(resources, devices)

    def update(self, device, request, origin, guard, require_idle):
        """The guard and host-idle check are supplied by the resident, never by the client."""
        ManualWorkspaceUpdate.validate_request(request)
        with self.inspection.store.operator_repositories() as (positions, loads):
            return ManualWorkspaceUpdate(positions, loads, self.inspection, guard, device,
                                         require_idle).execute(request, origin)

    def record_intent(self, plan, attempt_id):
        """Persist the attempt only after pre-dispatch validation succeeds."""
        if (self.selector is None or self.device is None or
                (plan.context.device_id, plan.context.mode) != (self.device.device_id, self.device.mode)):
            raise ValueError('EVIDENCE_ATTEMPT_MISMATCH')
        attempt = self.journal.record_intent(plan, attempt_id, state_owner=self.scope.owner(self.device))
        if self.positions is not None and self.positions.is_move_attempt(attempt):
            self.positions.record_intent(attempt)
        return attempt

    def apply(self, result):
        """Keep device evidence durable even when applying its effects is interrupted."""
        attempt = self.journal.find_attempt(result.effect_id)
        self.require_owner(attempt)
        with self.usage.occupancy.guard():
            fact = self.journal.ingest(result)
            move = self.positions is not None and self.positions.is_move_attempt(attempt)
            if not (move or fact.consumed_resources):
                return fact
            with self.usage.transaction():
                if self.station_stock and fact.consumed_resources:
                    self.usage.record(fact, attempt.context['device_id'])
                if move and fact.outcome == 'unknown':
                    self.positions.record_intent(attempt, fact)
                elif move:
                    self.apply_motion(attempt, fact)
                else:
                    self.journal.acknowledge(attempt.attempt_id)
            if move and fact.outcome == 'unknown':
                # Persist the observation, but never let dispatch treat it as a completed move.
                raise ValueError('MOTION_COMPLETION_UNCONFIRMED')
            return fact

    def apply_stop(self, attempt, proof):
        self.require_owner(attempt)
        with self.usage.occupancy.guard(), self.usage.transaction():
            receipt = self.journal.find_evidence(attempt.effect_id)
            reserved, positions = self.usage.stop_reservation(attempt, proof, receipt)
            stop = self.journal.record_stop(attempt, proof, reserved, positions)
            self.reconcile_consumption(attempt, receipt, stop)
            return stop

    def restore_consumption(self, device_id, *, run_id=None):
        pending = tuple(entry for entry in self.journal.pending_for_device(device_id)
                        if (run_id is None or entry.attempt.run_id == run_id) and self.owns(entry.attempt))
        self.restore_stock(device_id, pending)
        return pending

    def restore(self, device_id, reservations=None):
        pending = self.restore_consumption(device_id)
        if self.positions is not None:
            self.positions.initialize(self.journal, reservations, pending)
        if self.consumables is not None:
            self.consumables.configure(device_id)

    def restore_stock(self, device_id, pending):
        inventory, source = self.usage.inventory, self.usage.source
        importing = (self.station_stock and source is not None
                     and not inventory.source_imported(device_id, source))
        if not importing and not pending:
            return
        with self.usage.occupancy.guard(), self.usage.transaction():
            if importing:
                outstanding = {entry.attempt.attempt_id for entry in pending}
                for attempt in self.journal.attempts_for_device(device_id):
                    if attempt.attempt_id not in outstanding and self.owns(attempt):
                        self.usage.reconcile(attempt, self.journal.find_evidence(attempt.effect_id),
                                             self.journal.find_stop(attempt.attempt_id))
            for entry in pending:
                self.reconcile_consumption(entry.attempt, entry.evidence, entry.stop)
            if importing:
                inventory.finish_import(device_id, source)

    def movement_registered(self, attempt, evidence):
        return (self.positions is not None and self.owns(attempt) and self.positions.is_move_attempt(attempt)
                and self.positions.registered(attempt.effect_id, evidence))

    def apply_motion(self, attempt, fact):
        self.require_owner(attempt)
        if fact is not None and fact.outcome == 'rejected':
            self.positions.reject(attempt, fact)
        else:
            self.positions.register(attempt, fact)
        self.journal.acknowledge(attempt.attempt_id)

    def manual_placement(self, device_id):
        return self.positions.manual_placement(device_id) if self.positions is not None else None

    def require_consumables(self, plan):
        from culsma_os.resource_manager.models import ConsumableContract
        if not ('resource_requirements' in plan.description or 'consumables' in plan.description):
            raise ValueError('OS_RESOURCE_REQUIREMENTS_INVALID')
        self.consumables.require(plan.context.device_id, ConsumableContract.from_plan(plan))

    def reconcile_consumption(self, attempt, receipt, stop):
        """Post missing usage before the execution owner releases the attempt."""
        self.require_owner(attempt)
        if self.station_stock:
            self.usage.reconcile(attempt, receipt, stop)
        # A movement can also consume stock. Never close its position work
        # merely because its inventory effect was posted.
        if self.positions is not None and self.positions.is_move_attempt(attempt):
            return
        if stop or (receipt and receipt.consumed_resources):
            self.journal.acknowledge(attempt.attempt_id)
