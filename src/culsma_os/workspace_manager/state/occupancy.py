from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .storage.occupancy import OccupancyRepository
    from .reservations import RunReservation


@dataclass(frozen=True)
class ExecutionPermit:
    effect_id: str
    attempt_id: str
    resources: tuple[str, ...]
    run_reservation: "RunReservation | None" = None


class ResourceConflict(ValueError):
    pass


class ResourceOccupancy:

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
