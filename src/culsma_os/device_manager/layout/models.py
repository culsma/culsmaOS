"""Physical addresses, carrier identities and device placement contracts."""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ResolvedContainerRef:
    container_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.container_id, str) or not self.container_id.strip():
            raise ValueError("container_id must be a resolved nonempty identity")


@dataclass(frozen=True)
class SpaceBinding:
    reference: ResolvedContainerRef
    labware: str
    well: str
    capacity_uL: float
    allocation_step_id: str
    carrier_id: str | None = None
    carrier_namespace: str | None = None
    carrier_position: str | None = None
    carrier_geometry: tuple[int, int] | None = None
    carrier_instance_id: str | None = None


@dataclass(frozen=True)
class LayoutSnapshot:
    run_id: str
    revision: str
    bindings: tuple[SpaceBinding, ...]


@dataclass(frozen=True)
class CarrierRef:
    namespace: str
    carrier_id: str
    instance_id: str | None = None

    def __post_init__(self):
        if any(not isinstance(v, str) or not v.strip() for v in (self.namespace, self.carrier_id)):
            raise ValueError("MOTION_CARRIER_REFERENCE_INVALID")
        if self.instance_id is not None and (not isinstance(self.instance_id, str) or not self.instance_id):
            raise ValueError("MOTION_CARRIER_REFERENCE_INVALID")


@dataclass(frozen=True)
class LabwareMoveIntent:
    step_id: str
    carrier: CarrierRef
    labware: str
    source: str
    destination: str
    position_revision: int


class MotionDevicePort(Protocol):
    def prepare_labware_move(self, intent): ...
    def describe_labware_move(self, prepared): ...


class ProcessingPlacementPort(Protocol):
    def project_move(self, labware: str, source: str, destination: str, projected): ...

    def select_module(self, labware: str, modules: tuple[str, ...], positions: dict | None = None) -> str: ...

    def round_routes(self, bindings, labwares, module, positions=None) -> dict: ...
    def require_module(self, labware: str, module: str, positions: dict | None = None) -> None: ...


@dataclass(frozen=True)
class WorkspaceAddress:
    labware: str
    well: str


class WorkspaceCataloguePort(Protocol):
    """Driver-declared loading candidates, independent of vendor coordinates."""
    def describe_workspace(self) -> dict: ...
