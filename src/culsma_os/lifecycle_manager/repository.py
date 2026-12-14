"""Process ownership and durable host binding, with no device knowledge."""
from culsma_os.platform_support import ProcessFileLock, HostFileIO
from pathlib import Path
from typing import Protocol


class HostLeaseRepository(Protocol):
    def acquire(self) -> None: ...
    def close(self) -> None: ...


class ResidentConfigurationRepository(Protocol):
    def bind(self, fingerprint: str) -> None: ...
    def initialize_activation(self) -> None: ...
    def active(self) -> dict | None: ...
    def receipt(self, request_id=None) -> dict | None: ...
    def prepare(self, request_id, fingerprint, record) -> dict: ...
    def activate(self, request_id, record, expected_fingerprint) -> None: ...
    def starting(self, request_id) -> None: ...
    def settle(self, request_id, status, error=None) -> None: ...
    def interrupt_pending(self) -> None: ...
    def snapshot(self, directory, configuration) -> Path: ...


class LocalHostLeaseRepository:
    def __init__(self, paths):
        self.paths = tuple(sorted(set(Path(p).resolve() for p in paths)))
        self.handles = []

    def acquire(self):
        if self.handles:
            raise ValueError('HOST_LEASE_ALREADY_ACQUIRED')
        try:
            for path in self.paths:
                path.parent.mkdir(parents=True, exist_ok=True)
                handle = path.open('a+')
                self.handles.append(handle)
                try:
                    ProcessFileLock.acquire(handle.fileno())
                except BlockingIOError as error:
                    raise ValueError('HOST_ALREADY_RUNNING') from error
        except BaseException:
            self.close()
            raise

    def close(self):
        for handle in reversed(self.handles):
            handle.close()
        self.handles.clear()


class SqliteResidentConfigurationRepository:
    def __init__(self, connection):
        self.connection = connection
        with connection:
            connection.execute('CREATE TABLE IF NOT EXISTS os_resident_configuration(id INTEGER PRIMARY KEY CHECK(id=1), fingerprint TEXT NOT NULL)')

    def initialize_activation(self):
        with self.connection:
            self.connection.execute('CREATE TABLE IF NOT EXISTS os_configuration_activations(request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, status TEXT NOT NULL, error TEXT, record TEXT NOT NULL)')
            self.connection.execute('CREATE TABLE IF NOT EXISTS os_active_configuration(id INTEGER PRIMARY KEY CHECK(id=1),record TEXT NOT NULL)')

    def active(self):
        import json
        row = self.connection.execute('SELECT record FROM os_active_configuration WHERE id=1').fetchone()
        return json.loads(row[0]) if row else None

    def receipt(self, request_id=None):
        import json
        row = self.connection.execute('SELECT request_id,fingerprint,status,error,record FROM os_configuration_activations '+
            ('WHERE request_id=?' if request_id else 'ORDER BY rowid DESC LIMIT 1'), (request_id,) if request_id else ()).fetchone()
        if row is None:
            return None
        return {'request_id':row[0],'request_fingerprint':row[1],'status':row[2],'error':row[3],**json.loads(row[4])}

    def prepare(self, request_id, fingerprint, record):
        import json
        with self.connection:
            self.connection.execute('INSERT INTO os_configuration_activations VALUES(?,?,?,NULL,?)',
                                    (request_id,fingerprint,'accepted',json.dumps(record,sort_keys=True)))
        return self.receipt(request_id)

    def activate(self, request_id, record, expected_fingerprint):
        import json
        with self.connection:
            self.connection.execute('BEGIN IMMEDIATE')
            current = self.connection.execute('SELECT fingerprint FROM os_resident_configuration WHERE id=1').fetchone()
            if current != (expected_fingerprint,):
                raise ValueError('HOST_CONFIGURATION_STALE')
            self.connection.execute('UPDATE os_resident_configuration SET fingerprint=? WHERE id=1',(record['fingerprint'],))
            self.connection.execute('INSERT OR REPLACE INTO os_active_configuration VALUES(1,?)',(json.dumps(record,sort_keys=True),))
            self.connection.execute("UPDATE os_configuration_activations SET status='applied',error=NULL WHERE request_id=?",(request_id,))

    def starting(self, request_id):
        with self.connection:
            self.connection.execute("UPDATE os_configuration_activations SET status='starting' WHERE request_id=?", (request_id,))

    def settle(self, request_id, status, error=None):
        with self.connection:
            self.connection.execute('UPDATE os_configuration_activations SET status=?,error=? WHERE request_id=?',(status,error,request_id))

    def interrupt_pending(self):
        with self.connection:
            self.connection.execute("UPDATE os_configuration_activations SET status='interrupted',error='HOST_ACTIVATION_INTERRUPTED' WHERE status IN ('accepted','starting')")

    def snapshot(self, directory, configuration):
        import hashlib
        import json
        import os
        encoded = (json.dumps(configuration,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()
        directory = Path(directory);directory.mkdir(parents=True,exist_ok=True)
        path = directory/(hashlib.sha256(encoded).hexdigest()+'.json')
        try:
            descriptor = os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        except FileExistsError:
            if path.is_symlink() or path.read_bytes() != encoded:
                raise ValueError('HOST_CONFIGURATION_SNAPSHOT_CHANGED')
        else:
            with os.fdopen(descriptor,'wb') as stream:
                stream.write(encoded);stream.flush();os.fsync(stream.fileno())
        return path

    def bind(self, fingerprint):
        with self.connection:
            current = self.connection.execute('SELECT fingerprint FROM os_resident_configuration WHERE id=1').fetchone()
            if current is not None and current[0] != fingerprint:
                raise ValueError('HOST_CONFIGURATION_MISMATCH')
            self.connection.execute('INSERT OR IGNORE INTO os_resident_configuration VALUES(1,?)', (fingerprint,))


class StationSelectionRepository(Protocol):
    def read(self) -> str: ...
    def profiles(self) -> list[dict]: ...
    def select(self, profile_id: str, expected: str) -> None: ...


class FileStationSelectionRepository:
    """Product-local startup preference only; no device or runtime persistence."""
    def __init__(self, path, catalogue, default_profile):
        self.path, self.catalogue, self.default_profile = Path(path), tuple(catalogue), default_profile

    def profiles(self):
        return [{'id':row['id'], 'label':row['label'], 'driver':row['driver'],
                 'available':all(Path(item).exists() for item in row.get('required_paths', ())) }
                for row in self.catalogue]

    def read(self):
        import json
        from .models import StationSelectionError
        if self.path.is_symlink():
            raise StationSelectionError('STATION_SELECTION_FILE_IS_LINK')
        if not self.path.exists():
            return self.default_profile
        try:
            value=json.loads(self.path.read_text())
            if not isinstance(value,dict) or set(value)!={'profile'} or not isinstance(value['profile'],str):
                raise ValueError()
            return value['profile']
        except (ValueError,OSError) as error:
            raise StationSelectionError('STATION_SELECTION_FILE_INVALID') from error

    def select(self, profile_id, expected):
        import json
        import os
        import tempfile
        from .models import StationSelectionError
        self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        if self.path.parent.is_symlink():
            raise StationSelectionError('STATION_SELECTION_DIRECTORY_IS_LINK')
        descriptor=HostFileIO.open(self.path.with_suffix('.lock'),os.O_RDWR|os.O_CREAT|HostFileIO.O_NOFOLLOW,0o600)
        with os.fdopen(descriptor,'a+') as lock:
            ProcessFileLock.acquire(lock.fileno(), blocking=True)
            current=self.read()
            if current!=expected:
                raise StationSelectionError('STATION_SELECTION_CONFLICT','conflict')
            if current==profile_id:
                return
            descriptor,name=tempfile.mkstemp(prefix='.station-',dir=self.path.parent)
            temporary=Path(name)
            try:
                with os.fdopen(descriptor,'w') as stream:
                    json.dump({'profile':profile_id},stream)
                    stream.flush();os.fsync(stream.fileno())
                os.replace(temporary,self.path)
            finally:
                temporary.unlink(missing_ok=True)



class SqliteWorkflowSimulationSettingRepository:
    def __init__(self, connection, driver):
        from culsma_os.storage import DatabaseConnection
        self.connection = connection
        self.driver = driver
        self.environment = getattr(connection, 'environment', '')
        with DatabaseConnection.transaction(connection):
            self.initialize_schema(connection)
            connection.execute("""INSERT OR IGNORE INTO os_workflow_simulation_settings
                (environment,driver,enabled,revision) VALUES (?,?,0,0)""", (self.environment, driver))

    @staticmethod
    def initialize_schema(connection):
        from culsma_os.storage import DatabaseConnection
        with DatabaseConnection.transaction(connection):
            DatabaseConnection.scoped_table(connection, 'os_workflow_simulation_settings',
                """driver TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
                   revision INTEGER NOT NULL, PRIMARY KEY(environment,driver)""")

    def read(self):
        enabled, revision = self.connection.execute(
            "SELECT enabled, revision FROM os_workflow_simulation_settings WHERE environment=? AND driver=?",
            (self.environment, self.driver)).fetchone()
        return {"enabled": bool(enabled), "revision": revision}

    def update(self, enabled, revision):
        with self.connection:
            result = self.connection.execute("""UPDATE os_workflow_simulation_settings
                SET enabled=?, revision=revision+1 WHERE environment=? AND driver=? AND revision=?""",
                (enabled, self.environment, self.driver, revision))
            if result.rowcount != 1:
                raise ValueError("WORKFLOW_SIMULATION_SETTING_STALE")
            return self.read()
