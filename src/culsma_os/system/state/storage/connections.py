from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
import os
from pathlib import Path

from ..ownership import StateScope
from culsma_os.storage import DatabaseConnection, ReadOnlyDatabaseSnapshot


@dataclass(frozen=True)
class SystemStateStore:
    """One host file and one read snapshot. The environment is a row key."""
    local: ReadOnlyDatabaseSnapshot
    scope: StateScope
    legacy_station: Path
    legacy_simulation: Path | None

    @classmethod
    def for_context(cls, context):
        paths = StationPathInteractor()
        selection = context.execution_selection
        simulator = selection.simulator if selection else None
        scope = StateScope(paths.station_id(context), simulator)
        snapshot = ReadOnlyDatabaseSnapshot(paths.database_path(context))
        snapshot.environment = scope.partition
        legacy = paths.simulation_path(context, simulator) if simulator else None
        return cls(snapshot, scope, paths.legacy_database_path(context), legacy)

    def open(self):
        return DatabaseConnection(self.local.path).open(self.scope.partition)

    def legacy_owner(self, attempt):
        # Pre-migration offline reports lack an open-attempt index. Their
        # historical observations are never submitted to a writable ledger.
        if 'os_open_attempts' not in self.local.tables:
            return True
        rows = self.local.rows('os_run_reservations',
            "SELECT json_extract(record, '$.station_id') FROM os_run_reservations WHERE run_id=?",
            (attempt.run_id,))
        return bool(rows and rows[0][0] == self.scope.station_id)

    @property
    def dispatch_lock_path(self):
        return self.legacy_station.with_suffix('.dispatch.lock')

    def read(self):
        return self.local

    @contextmanager
    def operator_repositories(self):
        from culsma_os.resource_manager.repository import SqliteSupplyLoadRepository
        from .positions import SqliteLabwarePositionRepository

        with closing(self.open()) as db:
            yield SqliteLabwarePositionRepository(db), SqliteSupplyLoadRepository(db)


class StationPathInteractor:
    @staticmethod
    def station_id(context):
        return context.station_id or os.environ.get('CULSMA_OS_STATION_ID', 'local')

    @staticmethod
    def station_root(context):
        return context.station_root or Path(os.environ.get(
            'CULSMA_OS_STATION_ROOT', str(Path.home() / '.local/state/culsma-os/stations')))

    def bind(self, context):
        """Freeze environment defaults before constructing the worker and its drivers."""
        context = replace(context, station_id=self.station_id(context), station_root=self.station_root(context))
        return replace(context, database_path=self.database_path(context),
                       device_state_dir=self.device_state_directory(context))

    def host_lock_path(self, context):
        return self.legacy_database_path(context).with_suffix('.host.lock')

    def locator(self, context):
        return self.legacy_database_path(context).with_suffix('.system-path')

    def database_path(self, context):
        """Read-only resolution never creates a database or registers a system."""
        locator = self.locator(context)
        if not locator.exists():
            return context.database_path
        path = Path(locator.read_text(encoding='utf-8'))
        if not path.is_absolute() or not path.is_file():
            raise FileNotFoundError(f'System database is missing at {path}')
        requested = context.database_path
        if requested.is_file() and requested.stat().st_size and not requested.samefile(path):
            raise ValueError(f'System database is {path}. Separate existing database preserved at {requested}')
        return path

    def activate(self, context):
        """Pin the first writable host path across changes of launch directory."""
        from culsma_os.platform_support import ProcessFileLock
        locator = self.locator(context)
        if not locator.exists():
            locator.parent.mkdir(parents=True, exist_ok=True)
            with locator.with_suffix('.dispatch.lock').open('a+b') as lock:
                ProcessFileLock.acquire(lock.fileno(), blocking=True)
                if not locator.exists():
                    path = context.database_path.resolve()
                    with closing(DatabaseConnection(path).open()):
                        pass
                    pending = locator.with_suffix('.pending')
                    pending.write_text(str(path), encoding='utf-8')
                    pending.replace(locator)
        return replace(context, database_path=self.database_path(context))

    def legacy_database_path(self, context):
        from hashlib import sha256
        # Preserve the existing station database, lock identity and driver directory.
        return self.station_root(context) / (sha256(self.station_id(context).encode()).hexdigest() + '.sqlite3')

    @staticmethod
    def scope_key(value):
        """Escape path separators, special names and case differences reversibly."""
        parts = []
        for byte in value.encode('utf-8'):
            if byte in b'abcdefghijklmnopqrstuvwxyz0123456789-_':
                parts.append(chr(byte))
            elif 65 <= byte <= 90:
                parts.append('~' + chr(byte))
            else:
                parts.append(f'%{byte:02x}')
        return ''.join(parts)

    @classmethod
    def scope_path(cls, kind, value):
        # Split long identifiers without truncation. Prefix every component, including Windows reserved names.
        key = cls.scope_key(value)
        return Path(*(f'{kind}-{key[i:i+128]}' for i in range(0, len(key), 128)))

    def simulation_workspace(self, context, simulator, device_id, root):
        """Partition a driver-supplied simulation root using the same station and simulator keys."""
        return (Path(root) / self.scope_path('station', self.station_id(context))
                / self.scope_path('simulator', simulator) / self.scope_path('device', device_id))

    def simulation_path(self, context, simulator):
        """The old global simulation file has no station owner. Never guess one."""
        root = self.station_root(context)
        station = self.scope_path('station', self.station_id(context))
        name = self.scope_path('simulator', simulator)
        path = root / 'simulation' / station / name.with_suffix('.sqlite3')
        if not path.exists():
            self.warn_shared_simulation(root, simulator)
        return path

    @staticmethod
    def warn_shared_simulation(root, simulator):
        """Recognize only the previous filename. No digest is used for new simulated positions."""
        import warnings
        from hashlib import sha256
        if not any(root.glob('motion-simulation-*.sqlite3')):
            return
        previous = root / ('motion-simulation-' + sha256(simulator.encode()).hexdigest()[:12] + '.sqlite3')
        if previous.is_file():
            warnings.warn(f'Legacy simulation positions at {previous} have no station identity. '
                          'The original is preserved. Registered positions start separately for this station.',
                          RuntimeWarning, stacklevel=2)

    def device_state_directory(self, context):
        from hashlib import sha256
        path = self.legacy_database_path(context)
        directory = path.parent / (path.stem + '-devices') / sha256(context.driver_name.encode()).hexdigest()
        selection = context.execution_selection
        if selection and selection.simulator:
            return directory / self.scope_path('simulator', selection.simulator)
        return directory
