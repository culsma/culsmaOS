from __future__ import annotations
from dataclasses import dataclass
from typing import ClassVar, Protocol
from culsma_os.program_manager.models import PendingEffect
from culsma_os.device_manager.layout.models import ResolvedContainerRef


@dataclass(frozen=True)
class ProcessingMaterialVolume:
    reference: ResolvedContainerRef
    volume_uL: float | None


@dataclass(frozen=True)
class EnvironmentCondition:
    name: str
    value: float
    unit: str


@dataclass(frozen=True)
class ProcessingWaveIntent:
    """One host-selected set of independent loads from the same material effect."""
    step_id: str
    members: tuple

    @property
    def capability(self):
        return self.members[0].capability


@dataclass(frozen=True)
class ThermalHoldIntent:
    capability: ClassVar[str] = "thermal_hold"
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    temperature_celsius: float
    duration_seconds: float
    material_volumes: tuple[ProcessingMaterialVolume, ...] = ()
    environment_conditions: tuple[EnvironmentCondition, ...] = ()

    @property
    def instrument_kind(self):
        if any(isinstance(condition, EnvironmentCondition) and condition.name in {'co2', 'o2', 'humidity'}
               for condition in self.environment_conditions or ()):
            return 'incubator'
        return None


@dataclass(frozen=True)
class OrbitalShakeIntent:
    capability: ClassVar[str] = "orbital_shake"
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    rate_rpm: int
    duration_seconds: float
    environment_conditions: tuple[EnvironmentCondition, ...] = ()
    requires_motion_default: bool = False


@dataclass(frozen=True)
class VortexIntent:
    capability: ClassVar[str] = "vortex"
    instrument_kind: ClassVar[str] = "vortexer"
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    duration_seconds: float
    rate_rpm: int | None = None
    environment_conditions: tuple[EnvironmentCondition, ...] = ()


@dataclass(frozen=True)
class ProcessingMethodProfile:
    profile_id: str
    revision: str
    duration_seconds: float


@dataclass(frozen=True)
class CentrifugeSeparationIntent:
    capability: ClassVar[str] = "centrifuge"
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    drive_value: float
    drive_unit: str
    duration_seconds: float | None = None
    environment_conditions: tuple[EnvironmentCondition, ...] = ()
    program_kind: str = "centrifuge_program"
    requires_coast: bool = False


@dataclass(frozen=True)
class CentrifugeIntent:
    capability: ClassVar[str] = "centrifuge"
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    drive_value: float
    drive_unit: str
    duration_seconds: float
    method_profile: ProcessingMethodProfile | None = None
    program_kind: str | None = None
    environment_conditions: tuple[EnvironmentCondition, ...] = ()
    requires_coast: bool = False
    rotor_loading: dict | None = None


class ProcessingIntentPort(Protocol):
    def resolve_intent(self, pending: PendingEffect) -> ThermalHoldIntent | OrbitalShakeIntent | VortexIntent | CentrifugeIntent | CentrifugeSeparationIntent | MagneticSeparationIntent: ...


from culsma_os.device_manager.instruments.magnet.models import MagneticSeparationIntent


@dataclass(frozen=True)
class MagneticReleaseIntent:
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    producer_step_id: str


@dataclass(frozen=True)
class ProjectedConditionRelease:
    module_id: str
    labware: str
    source: str
    destination: str


class ProcessingIntentBindingPort(Protocol):
    def bind(self, intent, capability): ...
