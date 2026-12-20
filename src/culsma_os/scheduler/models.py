from dataclasses import dataclass
from typing import Protocol


class ScheduledRun(Protocol):
    """Only the identity and status of a run are needed for scheduling."""

    @property
    def run_id(self) -> str: ...

    @property
    def status(self) -> str: ...


@dataclass(frozen=True)
class OperationRequest:
    run_id: str
    effect_id: str
    status: str = "queued"


class OperationConditionPort(Protocol):
    def before_effect(self, run_id, pending) -> bool: ...
    def after_effect(self, run_id, pending) -> None: ...

    def resume_operations(self, run_id, operations): ...


class RestartPreparationPort(Protocol):
    def prepare(self, run_id: str) -> ScheduledRun | None: ...


class RunExecutionPort(Protocol):
    """Execute the scheduled work subject to OS safeguards."""

    def execute(self, run_id: str) -> ScheduledRun: ...


class ExecutionRecoveryPort(Protocol):
    """Reconcile recorded effects regardless of the driver submission format."""

    interrupted: RestartPreparationPort

    def reconcile(self, run_id: str) -> ScheduledRun | None: ...

    def record_completion(self, effect_id: str) -> None: ...
