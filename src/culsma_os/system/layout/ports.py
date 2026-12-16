"""Layout contracts implemented by driver integrations."""
from pathlib import Path
from typing import Protocol

from .models import LayoutPosition


class LayoutPort(Protocol):
    """Report configured liquid addresses without observing stock or moving equipment."""
    def describe_layout(self) -> tuple[LayoutPosition, ...]: ...


class LayoutExportProfilePort(Protocol):
    """Optional vendor-owned native layout export; no station activation."""
    def export_layout(self, configuration: dict) -> dict: ...


class LayoutImportProfilePort(Protocol):
    """Optional vendor parser; returns detached configuration and conversion diagnostics."""
    def import_layout(self, content: bytes, source_name: str) -> dict: ...


class ConfiguredLayoutReadPort(Protocol):
    """Offline projection only; the returned descriptor contains no connection secrets."""
    def execute(self, path: Path) -> dict: ...


class LabwareEditorPort(Protocol):
    """Optional offline capability on an OS device factory.

    Catalogue exposes only declarative choices. Prepare returns a detached full
    configuration and generic diagram, never writes files or contacts hardware.
    The resident retains configuration ownership; the UI receives no native data.
    """
    def catalogue(self, path: Path) -> dict: ...
    def prepare(self, path: Path, change: dict) -> dict: ...


class WorkspaceCatalogueReadPort(Protocol):
    """Offline declared positions/supplies. Implementations must not connect to hardware."""
    def execute(self, path: Path) -> dict: ...


class MotionDevicePort(Protocol):
    def prepare_labware_move(self, intent): ...
    def describe_labware_move(self, prepared): ...


class ProcessingPlacementPort(Protocol):
    def project_move(self, labware: str, source: str, destination: str, projected): ...

    def select_module(self, labware: str, modules: tuple[str, ...], positions: dict | None = None) -> str: ...

    def round_routes(self, bindings, labwares, module, positions=None) -> dict: ...
    def require_module(self, labware: str, module: str, positions: dict | None = None) -> None: ...


class WorkspaceCataloguePort(Protocol):
    """Driver-declared loading candidates, independent of vendor coordinates."""
    def describe_workspace(self) -> dict: ...
