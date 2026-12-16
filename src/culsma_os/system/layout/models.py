"""Physical addresses, carrier identities and device placement contracts."""
from dataclasses import dataclass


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
    container_kind: str | None = None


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


@dataclass(frozen=True)
class WorkspaceAddress:
    labware: str
    well: str


@dataclass(frozen=True, slots=True)
class LayoutPosition:
    """One configured liquid address. No stock, measured volume or current occupancy."""
    address: WorkspaceAddress
    capacity_uL: float
    model: str | None = None
    labware_kind: str | None = None
    kinds: tuple[str, ...] = ()
    geometry: tuple[int, int] | None = None
    parent: str | None = None
    site: str | None = None
    occupancy_group: str | None = None

    def accepts(self, kind):
        """A program or run preference cannot change the role of a location."""
        return kind == 'container' or kind in self.kinds
