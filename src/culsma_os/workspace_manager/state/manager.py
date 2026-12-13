"""Public workstation boundary. Each role uses its own connections to the same stores."""
from culsma_os.event_journal.movement import MovementReceipt
from .current import CurrentWorkspaceState
from .update import ManualWorkspaceUpdate


class WorkspaceStateManager:
    """Coordinate state changes without giving callers access to the write repositories."""

    def __init__(self, inspection, *, occupancy=None, positions=None, evidence=None, usage=None):
        self.inspection = inspection
        self.occupancy = occupancy
        self.positions = positions
        self.journal = evidence
        self.usage = usage

    def select_simulation_run(self, run_id):
        self.occupancy.consumables.simulation_run_id = run_id

    def current_loads(self, device_id):
        return self.occupancy.consumables.current_loads(device_id)

    def position_history(self, device_id):
        return self.occupancy.consumables.position_history(device_id)

    def get(self, device, resources=None):
        """Read a committed view, optionally sharing the caller's inspection session."""
        if resources is None:
            with self.session() as resources:
                return self.inspection.current(device, resources)
        return self.inspection.current(device, resources)

    def session(self):
        return self.inspection.session()

    def sources(self):
        store = self.inspection.store
        return {'run_store': str(store.local.path.resolve()), 'station_store': str(store.station.path.resolve())}

    def stock(self, candidate):
        return self.inspection.stock(candidate)

    def changes(self, device, run_id):
        return self.inspection.changes(device, run_id)

    def editor(self, device, require_idle):
        return self.inspection.editor(device, require_idle)

    def update_receipt(self, request_id):
        return self.inspection.update_receipt(request_id)

    def require_settled(self, resources, devices):
        CurrentWorkspaceState.require_settled(resources, devices)

    def update(self, device, request, origin, guard, require_idle):
        """The guard and host-idle check are supplied by the resident, never by the client."""
        ManualWorkspaceUpdate.validate_request(request)
        with self.inspection.store.operator_repositories() as (positions, loads):
            return ManualWorkspaceUpdate(positions, loads, self.inspection, guard, device,
                                         require_idle).execute(request, origin)

    def begin(self, plan, attempt_id):
        """Reserve execution resources. A reservation is not a recorded consumption."""
        return self.occupancy.acquire(plan, attempt_id)

    def record_intent(self, plan, attempt_id):
        """Persist the attempt only after pre-dispatch validation succeeds."""
        attempt = self.journal.record_intent(plan, attempt_id)
        if self.positions is not None and MovementReceipt.is_move_attempt(attempt):
            self.positions.record_intent(attempt)
        return attempt

    def apply(self, result):
        """Durable evidence precedes the idempotent application of a physical effect."""
        fact = self.journal.ingest(result)
        attempt = self.journal.find_attempt(fact.effect_id)
        if fact.consumed_resources:
            self.usage.record(fact, attempt.context['device_id'])
        if self.positions is not None and MovementReceipt.is_move_attempt(attempt):
            self.apply_motion(attempt, fact)
        elif fact.consumed_resources:
            self.journal.acknowledge(attempt.attempt_id)
        return fact

    def apply_stop(self, attempt, proof):
        receipt = self.journal.find_evidence(attempt.effect_id)
        reserved, positions = self.usage.stop_reservation(attempt, proof, receipt)
        stop = self.journal.record_stop(attempt, proof, reserved, positions)
        self.usage.reconcile(attempt, receipt, stop)
        self.journal.acknowledge(attempt.attempt_id)
        return stop

    def restore(self, device_id):
        pending = self.journal.pending_for_device(device_id)
        if self.positions is not None:
            self.positions.initialize(self.journal, self.reservations, pending)
        self.usage.restore(self.journal, device_id, pending)
        if self.occupancy is not None and self.occupancy.consumables is not None:
            self.occupancy.consumables.configure(device_id)

    def movement_registered(self, attempt, evidence):
        return MovementReceipt.is_move_attempt(attempt) and self.positions.registered(attempt.effect_id, evidence)

    def apply_motion(self, attempt, fact):
        if fact is not None and fact.outcome == 'rejected':
            self.positions.reject(attempt, fact)
        else:
            self.positions.register(attempt, fact)
        self.journal.acknowledge(attempt.attempt_id)

    def manual_placement(self, device_id):
        return self.positions.manual_placement(device_id) if self.positions is not None else None

    @property
    def reservations(self):
        return self.occupancy.reservations

    def require_consumables(self, plan):
        self.occupancy.require_consumables(plan)

    def validate_permit(self, permit):
        self.occupancy.validate_permit(permit)

    def authorize_dispatch(self, permit):
        self.occupancy.authorize_dispatch(permit)

    def validate_active_permit(self, permit):
        self.occupancy.validate_active_permit(permit)

    def abandon_preparation(self, permit):
        self.occupancy.abandon_preparation(permit)

    def settle_run(self, run_id):
        """Check station posting before releasing ownership, without dispatching anything."""
        for attempt in self.journal.attempts_for_run(run_id):
            receipt = self.journal.find_evidence(attempt.effect_id)
            stop = self.journal.find_stop(attempt.attempt_id)
            self.usage.reconcile(attempt, receipt, stop)
            if stop or (receipt and receipt.consumed_resources):
                self.journal.acknowledge(attempt.attempt_id)
            if stop is not None:
                self.settle_stop(attempt, stop)
            if receipt is not None:
                self.settle(attempt.attempt_id, receipt)

    def settle(self, attempt_id, evidence):
        self.occupancy.settle(attempt_id, evidence)

    def settle_stop(self, attempt, stop):
        self.occupancy.settle_stop(attempt, stop)

    def occupied(self):
        return self.occupancy.occupied()

    def active_attempts(self):
        return self.occupancy.active_attempts()
