from contextlib import contextmanager
from .occupancy_repository import OccupancyRepository
from .models import ExecutionPermit, ResourceConflict

class WorkspaceOccupancyInteractor:

    def __init__(self, repository: OccupancyRepository, consumables, reservations=None):
        self.repository = repository
        self.consumables = consumables
        self.reservations = reservations

    def acquire(self, plan, attempt_id):
        parent = self.reservations.owned(plan.context.run_id) if self.reservations else None
        permit = ExecutionPermit(plan.effect_id, attempt_id, plan.context.resource_ids, parent)
        self.repository.acquire(permit)
        return permit

    def validate_permit(self, permit):
        self.repository.validate(permit)

    def authorize_dispatch(self, permit):
        self.repository.authorize(permit)

    def validate_active_permit(self, permit):
        self.repository.validate_authorized(permit)

    def settle(self, attempt_id, evidence):
        if (
            evidence.outcome in {"completed", "rejected"}
            and evidence.mode in ("simulation", "physical")
        ):
            self.repository.release(attempt_id)

    def abandon_preparation(self, permit):
        self.repository.abandon_reserved(permit.attempt_id)

    def settle_stop(self, attempt, stop):
        if (stop.get('attempt_id'), stop.get('run_id'), stop.get('mode'), stop.get('state')) != (
                attempt.attempt_id, attempt.run_id, attempt.mode, 'stopped'):
            raise ValueError('RESOURCE_STOP_MISMATCH')
        self.repository.release(attempt.attempt_id)

    def occupied(self):
        return self.repository.occupied()

    def active_attempts(self):
        return self.repository.active_attempts()

    def require_consumables(self, plan):
        self.consumables.require(
            plan.context.device_id, plan.description["resource_requirements"]
        )


class RunReservationInteractor:
    def __init__(self, repository, safety, station_id, run_store, device, usage, owner_id=None):
        from uuid import uuid4
        self.repository, self.safety = repository, safety
        self.station_id, self.run_store, self.device = station_id, run_store, device
        self.usage = usage
        self.owner_id = owner_id or str(uuid4())

    def acquire(self, run_id):
        self.safety.require_run(run_id)
        resources = tuple(sorted({f"{self.device.mode}:device:{self.device.device_id}", *self.device.shared_resources}))
        return self.repository.claim(self.station_id, run_id, self.owner_id, self.run_store, resources)

    def owned(self, run_id):
        value = self.repository.get(run_id)
        if value is None or value.status != "active" or value.owner_id != self.owner_id or value.run_store != self.run_store:
            raise ResourceConflict("RUN_OWNER_STALE")
        self.repository.validate_owner(value)
        return value

    @contextmanager
    def run_guard(self, run_id):
        with self.repository.guard():
            value = self.owned(run_id)
            yield value

    @contextmanager
    def permit_guard(self, permit, run_id):
        with self.repository.guard():
            current = self.owned(run_id)
            if permit.run_reservation != current:
                raise ResourceConflict("RUN_OWNER_STALE")
            yield

    def take_over(self, run_id):
        self.safety.require_run(run_id)
        return self.repository.take_over(run_id, self.owner_id, self.run_store)

    def finish(self, run_id):
        with self.run_guard(run_id) as reservation:
            proof = self.safety.release_proof(run_id)
            if proof is None:
                return False
            self.safety.synchronize_usage(run_id)
            self.repository.release_run(reservation, proof)
            return True

    def get(self, run_id):
        return self.repository.get(run_id)

    def release_confirmation(self, run_id):
        from .models import RunReleaseConfirmation
        with self.repository.guard():
            value = self.repository.get(run_id)
            if value is None or value.status != "released" or value.run_store != self.run_store:
                return None
            stored = self.repository.release_proof(run_id)
            current = self.safety.release_proof(run_id)
            if (stored is None or current is None or stored.get("run_id") != run_id
                    or stored.get("mode") != current["mode"] or type(stored.get("revision")) is not int
                    or stored.get("evidence_ids") != current["evidence_ids"]
                    or stored.get("reason") != current["reason"]
                    or stored.get("body_outcome", current["body_outcome"]) != current["body_outcome"]):
                return None
            return RunReleaseConfirmation(run_id, value.run_store, value.generation,
                stored["revision"], tuple(stored["evidence_ids"]))

    def released_safely(self, run_id):
        return self.release_confirmation(run_id) is not None

    @contextmanager
    def station_guard(self):
        with self.repository.guard():
            yield

    def run_stores(self):
        return self.repository.run_stores()

    def close(self):
        self.repository.close()
