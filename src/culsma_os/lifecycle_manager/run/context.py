"""One run owns its status and one serialized checkpoint. No duplicate environment."""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    status: str
    checkpoint: str
    revision: int = 0
    error: str | None = None
    body_outcome: str | None = None
    body_error: str | None = None
    faults: tuple[dict, ...] = ()
    simulation_station: dict[str, str] | None = None

    @property
    def simulation_only(self) -> bool:
        return self.simulation_station is not None

    def build_summary(self) -> dict:
        """Public run state, independent of the serialized execution context."""
        return {"run_id": self.run_id, "status": self.status, "revision": self.revision,
                "error": self.error, "body_outcome": self.body_outcome, "body_error": self.body_error,
                "ok": self.status == "completed"}


class SemanticHostPort(Protocol):

    def create(self, plan, state, scope_id, *, workflow_simulation=None) -> str: ...

    def prepare_next_action(self, checkpoint: str) -> str: ...

    def resume(self, checkpoint: str, resolution) -> str: ...

    def get_pending_action(self, checkpoint: str): ...

    def decode_checkpoint(self, checkpoint: str): ...

    def build_result(self, data): ...

    def get_result(self, checkpoint: str): ...

    def resume_batch(self, checkpoint: str, confirmations): ...

    def batch_applied(self, checkpoint: str, effect_ids: tuple[str, ...]) -> bool: ...


@dataclass(frozen=True)
class RunStateEvent:
    event_id: str
    run_id: str
    status: str
    revision: int
