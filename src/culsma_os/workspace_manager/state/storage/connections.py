from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass

from culsma_os.storage import DatabaseConnection, ReadOnlyDatabaseSnapshot


@dataclass(frozen=True)
class WorkspaceStateStore:
    """Share the selected run, inventory and placement stores across reads and edits."""
    local: ReadOnlyDatabaseSnapshot
    station: ReadOnlyDatabaseSnapshot
    motion: ReadOnlyDatabaseSnapshot

    @contextmanager
    def read(self):
        separate = self.motion if self.motion is not self.station else nullcontext()
        with self.local, self.station, separate:
            yield

    @contextmanager
    def operator_repositories(self):
        from culsma_os.resource_manager.repository import SqliteSupplyLoadRepository
        from .positions import SqliteLabwarePositionRepository

        with closing(DatabaseConnection(self.station.path).open()) as inventory:
            placement = (nullcontext(inventory) if self.motion is self.station
                         else closing(DatabaseConnection(self.motion.path).open()))
            with placement as positions:
                yield SqliteLabwarePositionRepository(positions), SqliteSupplyLoadRepository(inventory)


class StationPathInteractor:
    def database_path(self, context):
        import os
        from pathlib import Path
        from hashlib import sha256
        station_id = context.station_id or os.environ.get('CULSMA_OS_STATION_ID', 'local')
        station_root = context.station_root or Path(os.environ.get(
            'CULSMA_OS_STATION_ROOT', str(Path.home() / '.local/state/culsma-os/stations')))
        return station_root / (sha256(station_id.encode()).hexdigest() + '.sqlite3')

    def device_state_directory(self, context):
        from hashlib import sha256
        path = self.database_path(context)
        return path.parent / (path.stem + '-devices') / sha256(context.driver_name.encode()).hexdigest()
