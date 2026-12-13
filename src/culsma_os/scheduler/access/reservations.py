from contextlib import contextmanager
from dataclasses import dataclass
from .occupancy import ResourceConflict


@dataclass(frozen=True)
class RunReservation:
    station_id: str
    run_id: str
    owner_id: str
    generation: int
    run_store: str
    resources: tuple[str, ...]
    status: str = "active"


@dataclass(frozen=True)
class RunReleaseConfirmation:
    run_id: str
    run_store: str
    generation: int
    revision: int
    evidence_ids: tuple[str, ...]


class RunReservations:
    def __init__(self, repository, safety, station_id, run_store, device, owner_id=None):
        from uuid import uuid4
        self.repository, self.safety = repository, safety
        self.station_id, self.run_store, self.device = station_id, run_store, device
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
            self.repository.release_run(reservation, proof)
            return True

    def get(self, run_id):
        return self.repository.get(run_id)

    def release_confirmation(self, run_id):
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
