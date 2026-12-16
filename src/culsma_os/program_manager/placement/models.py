"""Program and run placement interfaces."""
from dataclasses import dataclass
from typing import Protocol
from culsma_os.system.layout.models import LayoutSnapshot


class WorkspaceAccessPort(Protocol):

    def bind(self, run_id: str, material_state: dict, allocation_steps=()) -> LayoutSnapshot: ...

    def preview(self, run_id: str, material_state: dict, allocation_steps=()) -> LayoutSnapshot: ...

    def validate_snapshot(self, run_id: str, revision: str) -> None: ...


class ProgramWorkspacePort(Protocol):
    def workspace_for_run(self, run_id: str) -> dict | None: ...


@dataclass(frozen=True)
class ProgramBindingRequest:
    draft_id: str
    revision: int
    program_id: str
    snapshot_id: str
