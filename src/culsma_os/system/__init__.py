"""One station's live services. Domain modules receive only the dependencies they use."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from culsma_os.device_manager.interactors import DeviceInteractor
    from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
    from culsma_os.lifecycle_manager.interactors import LifecycleInteractor
    from culsma_os.material_system.interactors import MaterialInteractor
    from culsma_os.program_manager.interactors.execution import ExecutionHostInteractor
    from culsma_os.program_manager.interactors.external_simulation import ExternalSimulationHandoffInteractor
    from culsma_os.program_manager.interactors.host import RunReportInteractor
    from culsma_os.program_manager.interactors.runs import TaskInteractor
    from culsma_os.recovery_manager.interactors import RecoveryInteractor
    from culsma_os.resource_manager.interactors import InventoryUsageInteractor
    from culsma_os.scheduler.interactors import RunSchedulerInteractor
    from .state.manager import SystemStateManager


@dataclass(frozen=True, slots=True, eq=False)
class System:
    """Runtime entry point. References live services, never copies their mutable facts."""

    station_id: str
    state: SystemStateManager
    devices: DeviceInteractor
    programs: TaskInteractor
    materials: MaterialInteractor
    resources: InventoryUsageInteractor
    scheduler: RunSchedulerInteractor
    journal: EvidenceInteractor
    recovery: RecoveryInteractor
    lifecycle: LifecycleInteractor
    execution: ExecutionHostInteractor
    report: RunReportInteractor
    external_simulation: ExternalSimulationHandoffInteractor | None = None

    @property
    def system_id(self) -> str:
        return self.state.system_id
