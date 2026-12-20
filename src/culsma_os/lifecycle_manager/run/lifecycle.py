from .recovery import RecoveryDecision
from culsma_os.scheduler.models import RunExecutionPort


class RunLifecycle:

    def __init__(
        self, tasks, runs, operations, recovery, state, device, evidence, device_id, conditions=None, finalization=None,
        *, run_execution: RunExecutionPort, external_simulation=False
    ):
        self.tasks = tasks
        self.runs = runs
        self.operations = operations
        self.run_execution = run_execution
        self.external_simulation = external_simulation
        self.recovery = recovery
        self.state = state
        self.device = device
        self.evidence = evidence
        self.device_id = device_id
        self.ready = False
        self.conditions = conditions
        self.finalization = finalization
        self.reservations = operations.resource.reservations

    def start_and_reconcile(self):
        if self.ready:
            return ()
        self.operations.resource.system_state.restore(self.device_id, self.reservations)
        self.device.restore_consumables(self.device_id, self.evidence)
        decisions = self.recovery.reconcile_unfinished_runs()
        self.state.publish_pending_events()
        self.ready = True
        return decisions

    def require_run_mode(self, record):
        if not record.simulation_only:
            return
        snapshot = self.device.configured_snapshot
        if getattr(snapshot, 'mode', None) != 'simulation':
            raise ValueError('RUN_SIMULATION_MODE_REQUIRED')
        if not self.external_simulation:
            raise ValueError('EXTERNAL_SIMULATION_DISABLED')
        if snapshot.execution_identity(self.reservations.station_id) != record.simulation_station:
            raise ValueError('EXTERNAL_STATION_CHANGED')

    def schedule_once(self, run_id):
        if not self.ready:
            raise ValueError("OS_NOT_STARTED")
        self.state.publish_pending_events()
        self.require_run_mode(self.tasks.get(run_id))
        if self.evidence.cancellation_requested(run_id):
            return self.finish_terminal(self.tasks.get(run_id))
        record = self.run_execution.execute(run_id)
        if record.status not in {"ready", "waiting"}:
            return self.finish_terminal(record)
        return record

    def run_until_settled(self, run_id):
        if not self.ready:
            raise ValueError("OS_NOT_STARTED")
        for _ in range(10000):
            before = self.tasks.get(run_id)
            record = self.schedule_once(run_id)
            if record.status not in {"ready", "waiting"} or record.revision == before.revision:
                return record
        raise RuntimeError("OS_LIFECYCLE_GUARD")

    def stop_and_reconcile(self):
        self.ready = False


    def finish_terminal(self, record):
        result = self.finalization.finalize(record.run_id)
        self.state.publish_pending_events()
        return result

    def take_over_run(self, run_id):
        record = self.tasks.get(run_id)
        self.require_run_mode(record)
        owner = self.reservations.get(run_id)
        if owner is not None and owner.status == "released":
            self.finalization.finalize(run_id)
            return RecoveryDecision(run_id, "unchanged", "RUN_ALREADY_RELEASED")
        if owner is None and record.body_outcome is not None:
            self.finalization.finalize(run_id)
            return RecoveryDecision(run_id, "unchanged", "NO_ACTIVE_RESERVATION")
        if owner is not None:
            self.device.require_session_configuration()
        if owner is None:
            self.reservations.acquire(run_id)
        elif owner.owner_id != self.reservations.owner_id:
            self.reservations.take_over(run_id)
        with self.reservations.run_guard(run_id):
            self.device.admit_session(allow_reconfiguration=owner is None)
            return self.recovery.reconcile(run_id)

    def pause_run(self, run_id):
        return self.tasks.pause_dispatch(run_id)

    def resume_run(self, run_id):
        record = self.tasks.get(run_id)
        self.require_run_mode(record)
        if record.body_outcome is not None or record.status in {"completed", "failed", "cancelled"}:
            return self.finalization.finalize(run_id)
        if record.status not in {"paused", "needs_reconciliation"}:
            return record
        owner = self.reservations.get(run_id)
        if owner is None:
            # A queued run can be paused before admission. Only the owner may
            # repair a previously dispatched action.
            return self.tasks.resume_dispatch(run_id)
        with self.reservations.run_guard(run_id):
            self.device.require_session_configuration()
            if record.status == "needs_reconciliation":
                return self.recovery.resume(run_id, self.device_id)
            return self.tasks.resume_dispatch(run_id)

    def cancel_run(self, run_id):
        from culsma_os.scheduler.access.occupancy import ResourceConflict
        current = self.tasks.get(run_id)
        if current.status in ('completed', 'failed', 'cancelled'):
            return current
        self.evidence.request_cancellation(run_id)
        record = self.tasks.request_cancel(run_id)
        try:
            owner = self.reservations.get(run_id) if self.reservations else None
            if owner is not None and owner.status == 'active' and owner.owner_id != self.reservations.owner_id:
                self.device.require_session_configuration()
                self.reservations.take_over(run_id)
            return self.finish_terminal(record)
        except ResourceConflict:
            return record
