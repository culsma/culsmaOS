from culsma_os.driver_framework.execution_mode import ExecutionSelection
from dataclasses import dataclass
from typing import Protocol
from culsma.pipeline.plan_nodes import PlanProgram
from culsma.runtime.state import RuntimeState
from pathlib import Path
from typing import Any
from culsma.pipeline.plan_nodes import PlanStep
from culsma.runtime.material.result import MaterialUpdateResult
from culsma.runtime.executor import RunResult
from dataclasses import field
from culsma_os.scheduler.access.reservations import RunReleaseConfirmation


@dataclass(frozen=True)
class RunRequest:
    plan: PlanProgram
    state: RuntimeState
    setup_preferences: dict | None = None
    workflow_simulation: dict | None = field(default=None, kw_only=True)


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


class SemanticHostPort(Protocol):

    def create(self, plan, state, scope_id, *, workflow_simulation=None) -> str: ...

    def advance(self, checkpoint: str) -> str: ...

    def resume(self, checkpoint: str, resolution) -> str: ...

    def pending(self, checkpoint: str): ...

    def restore(self, checkpoint: str): ...

    def result(self, checkpoint: str): ...

    def resume_batch(self, checkpoint: str, confirmations): ...

    def batch_applied(self, checkpoint: str, effect_ids: tuple[str, ...]) -> bool: ...


@dataclass(frozen=True)
class RunStateEvent:
    event_id: str
    run_id: str
    status: str
    revision: int


class OperationPreflightPort(Protocol):
    def preflight(self, pending, space, device, scope_id, allocation_steps, physical_positions=None): ...


class ConditionPreflightPort(Protocol):
    def before_effect(self, pending, retained, projected): ...

    def after_effect(self, pending, allocations, retained, projected): ...

    def release(self, retained, projected): ...


class ProgramPreflightPort(Protocol):
    def inspect(self, plan, state, scope_id, *, workflow=None, counterbalance=None, current=None, completed=()): ...


class RunConflict(ValueError):
    pass


@dataclass(frozen=True)
class PreparedRuntimeStep:
    runtime_step: PlanStep
    driver_step: PlanStep
    material_result: MaterialUpdateResult | None


@dataclass(frozen=True)
class PendingEffect:
    effect_id: str
    prepared: PreparedRuntimeStep
    before_material_state: dict[str, Any]
    declaration_base_fingerprint: str | None = None
    in_place_outputs: dict[str, tuple[str, str, str]] | None = None

    def physical_id(self, logical_id):
        output = (self.in_place_outputs or {}).get(logical_id)
        return output[0] if output is not None else logical_id

    def exclusive_physical_id(self, logical_id):
        location = self.physical_id(logical_id)
        if self.in_place_outputs:
            for identity, container in self.before_material_state["containers"].items():
                if identity != logical_id and self.physical_id(identity) == location and (
                        container["volume_uL"] > 0 or any(
                            q.get("status") == "unknown" or q.get("value")
                            for q in container.get("component_quantities", {}).values()
                        )):
                    raise ValueError("WORKSPACE_SEPARATION_PARTS_SHARE_LOCATION")
        return location

    def physical_material_state(self):
        """Build the device's volume view while keeping the language ledger intact."""
        if not self.in_place_outputs:
            return self.before_material_state
        containers = dict(self.before_material_state["containers"])
        for identity, (location, _, _) in self.in_place_outputs.items():
            part = containers.pop(identity, None)
            if part is not None:
                source = containers[location]
                containers[location] = {**source,
                    "volume_uL": source["volume_uL"] + part["volume_uL"]}
        return {**self.before_material_state, "containers": containers}


@dataclass(frozen=True)
class EffectResolution:
    effect_id: str
    evidence_id: str
    registration_id: str
    proposed_state_fingerprint: str
    mode: str
    code: str
    payload: dict[str, Any]

    def __post_init__(self):
        if not all(
            (
                self.effect_id,
                self.evidence_id,
                self.registration_id,
                self.proposed_state_fingerprint,
            )
        ):
            raise ValueError("HOST_RESOLUTION_UNREGISTERED")
        if self.mode not in ("simulation", "physical"):
            raise ValueError("HOST_RESOLUTION_MODE_UNSUPPORTED")


@dataclass(frozen=True)
class HostBuildContext:
    database_path: Path
    driver_name: str
    config_path: Path | None
    artifacts_dir: Path
    station_id: str | None = None
    station_root: Path | None = None
    device_state_dir: Path | None = None
    workspace_config_path: Path | None = None
    execution_selection: "ExecutionSelection | None" = None


class RunHostPort(Protocol):
    def execute(self, plan: PlanProgram, state: RuntimeState) -> RunResult: ...
    def close(self) -> None: ...


class RunHostFactory(Protocol):
    def build(self, context: HostBuildContext) -> RunHostPort: ...


class HostContractError(ValueError):
    pass


@dataclass(frozen=True)
class RecordedEffect:
    effect_id: str
    prepared_fingerprint: str
    before_fingerprint: str
    resolution: EffectResolution


@dataclass(frozen=True)
class HostedRunResult(RunResult):
    settled: bool = False

    @property
    def ok(self):
        return self.settled and super().ok


class HostedEffectPending(Exception):
    pass


@dataclass(frozen=True)
class CommandRequest:
    input_paths: list[Path]
    fail_ops: set[str] = field(default_factory=set)
    material_state_path: Path | None = None
    inventory_check: bool | dict[str, Any] | None = None
    inventory_path: Path | None = None
    library_roots: list[Path] = field(default_factory=list)
    driver_name: str = "stub"
    driver_config_path: Path | None = None
    driver_artifacts_dir: Path | None = None
    execution_mode: str = "os"
    host_database_path: Path | None = None
    station_id: str | None = None
    workspace_config_path: Path | None = None


@dataclass(frozen=True)
class PendingEffectGroup:
    effect_id: str
    step_id: str
    members: tuple[PendingEffect, ...]
    source_member_ids: tuple[str, ...]

    @property
    def before_material_state(self):
        return self.members[0].before_material_state


@dataclass(frozen=True)
class GroupEffectResolution:
    effect_id: str
    members: tuple[EffectResolution, ...]


@dataclass(frozen=True)
class RecordedEffectGroup:
    effect_id: str
    prepared_fingerprint: str
    resolution: GroupEffectResolution


@dataclass(frozen=True)
class ProjectedMaterialEffect:
    effect_id: str
    before: dict[str, Any]
    after: dict[str, Any]
    semantic_state_fingerprint: str


class GroupProjectionPort(Protocol):
    def prepare(self, pending: PendingEffectGroup, waves) -> tuple[ProjectedMaterialEffect, ...]: ...

    def certificate(self, pending: PendingEffectGroup, projections) -> dict: ...


@dataclass(frozen=True)
class RunControlRequest:
    action: str
    run_id: str
    context: HostBuildContext


@dataclass(frozen=True)
class RunFinalizationProof:
    run_id: str
    revision: int
    body_outcome: str
    evidence_ids: tuple[str, ...]
    release: "RunReleaseConfirmation | None"


@dataclass(frozen=True)
class CompiledProgram:
    frontend: Any
    ir: Any
    semantic: Any
    typed: Any
    plan: PlanProgram
    state: RuntimeState
    initial_material_state: dict


@dataclass(frozen=True)
class QueueSubmission:
    request_id: str
    fingerprint: str
    source: str
    startup: str = "manual"


@dataclass(frozen=True)
class QueuedRun:
    sequence: int
    run_id: str
    source: str
    request_id: str
    fingerprint: str
    startup: str = "manual"


@dataclass(frozen=True)
class ResidentCommand:
    action: str
    run_id: str | None = None
    source: Path | None = None
    material_state: Path | None = None
    library_roots: tuple[Path, ...] = ()
    request_id: str | None = None

    configuration: dict | None = None
    configuration_origin: dict | None = None
    configuration_fingerprint: str | None = None
    driver: str | None = None
    setup_fingerprint: str | None = None
    setup_preferences: dict | None = None
    setup_acknowledged: bool = False
    setup_origin: str | None = None
    labware_change: dict | None = None
    supply_change: dict | None = None
    supply_origin: str | None = None
    developer_scenario: str | None = None
    profile_request: dict | None = None
    workflow_enabled: bool | None = field(default=None, kw_only=True)
    workflow_revision: int | None = field(default=None, kw_only=True)
    floor_plan_request: dict | None = field(default=None, kw_only=True)
    station_service_request: dict | None = field(default=None, kw_only=True)
    workspace_state_request: dict | None = field(default=None, kw_only=True)
    workspace_state_origin: str | None = field(default=None, kw_only=True)

class ResidentAdmissionError(ValueError):
    def __init__(self, code, diagnostics=()):
        super().__init__(code)
        self.diagnostics = tuple(diagnostics)


@dataclass(frozen=True)
class ConsoleReadRequest:
    resource: str
    run_id: str | None = None


@dataclass(frozen=True)
class ConsoleReadResponse:
    resource: str
    observed_at: str
    data: dict[str, Any]

    def as_dict(self):
        return {"schema": "culsma_console_v1", "ok": True, "resource": self.resource,
                "observed_at": self.observed_at, "source": "resident_service",
                "consistency": "independent_resident_reads", "data": self.data}


class ConsoleReadError(ValueError):
    def __init__(self, code: str, kind: str):
        super().__init__(code)
        self.code, self.kind = code, kind


class ResidentReadPort(Protocol):
    def execute(self, payload: dict[str, Any]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ConsoleProgramRequest:
    action: str
    program_id: str | None = None
    snapshot_id: str | None = None
    request_id: str | None = None
    run_id: str | None = None

    configuration_fingerprint: str | None = None
    source_scope: str = "programs"
    workflow_revision: int | None = field(default=None, kw_only=True)

class ConsoleProgramError(ValueError):
    def __init__(self, code, kind='invalid_request', diagnostics=()):
        super().__init__(code)
        self.code, self.kind, self.diagnostics = code, kind, tuple(diagnostics)


@dataclass(frozen=True)
class ProgramSourceSnapshot:
    snapshot_id: str
    directory: Path
    files: tuple[str, ...]


class ProgramSourceRepository(Protocol):
    def read_live_source(self, program_id: str) -> str: ...
    def store_snapshot(self, sources: dict[str,str]) -> ProgramSourceSnapshot: ...
    def enabled(self) -> bool: ...
    def list(self) -> dict: ...
    def capture(self) -> ProgramSourceSnapshot: ...
    def load(self, snapshot_id: str) -> ProgramSourceSnapshot: ...
    def read_source(self, snapshot: ProgramSourceSnapshot, program_id: str) -> str: ...


class ResidentCommandPort(Protocol):
    def execute(self, payload: dict[str, Any]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class RunSetupCommandRequest:
    action: str
    run_id: str
    context: HostBuildContext
    fingerprint: str | None = None
    preferences: dict | None = None
    acknowledged: bool = False


@dataclass(frozen=True)
class SetupInteractionRequest:
    action: str
    run_id: str
    request_id: str | None = None
    fingerprint: str | None = None
    preferences: dict | None = None
    acknowledged: bool = False


@dataclass(frozen=True)
class FaultGuidance:
    reason: str
    title: str
    check: str


@dataclass(frozen=True)
class FaultGuidanceCatalog:
    entries: tuple[FaultGuidance, ...]
