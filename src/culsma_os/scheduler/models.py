from dataclasses import dataclass
from typing import Protocol
from culsma_os.program_manager.models import RunRecord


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
    def prepare(self, run_id: str) -> RunRecord | None: ...


class RunExecutionPort(Protocol):
    """Advance a run through OS coordination, including its execution safeguards."""

    def execute(self, run_id: str) -> RunRecord: ...


class ExecutionRecoveryPort(Protocol):
    """Reconcile recorded effects regardless of the driver submission format."""

    interrupted: RestartPreparationPort

    def reconcile(self, run_id: str) -> RunRecord | None: ...

    def record_completion(self, effect_id: str) -> None: ...
