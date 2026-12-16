"""One station's live services. Domain modules receive only the dependencies they use."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from culsma_os.device_manager.interactors import DeviceInteractor
    from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
    from culsma_os.lifecycle_manager.run.lifecycle import RunLifecycle
    from culsma_os.lifecycle_manager.run.recovery import RunRecovery
    from culsma_os.material_system.interactors import MaterialInteractor
    from culsma_os.program_manager.interactors.execution import ExecutionHostInteractor
    from culsma_os.program_manager.interactors.external_simulation import ExternalSimulationHandoffInteractor
    from culsma_os.program_manager.interactors.host import RunReportInteractor
    from culsma_os.program_manager.interactors.runs import TaskInteractor
    from culsma_os.resource_manager.interactors import InventoryUsageInteractor
    from culsma_os.scheduler.interactors import RunSchedulerInteractor
    from .layout.catalogue import SystemLayout
    from .state.manager import SystemStateManager


@dataclass(frozen=True, slots=True, eq=False)
class System:
    """Runtime entry point. References live services, never copies their mutable facts."""

    station_id: str
    layout: SystemLayout
    state: SystemStateManager
    devices: DeviceInteractor
    programs: TaskInteractor
    materials: MaterialInteractor
    resources: InventoryUsageInteractor
    scheduler: RunSchedulerInteractor
    journal: EvidenceInteractor
    lifecycle: RunLifecycle
    execution: ExecutionHostInteractor
    report: RunReportInteractor
    external_simulation: ExternalSimulationHandoffInteractor | None = None

    @property
    def recovery(self) -> RunRecovery:
        return self.lifecycle.recovery

    @property
    def system_id(self) -> str:
        return self.state.system_id
