from culsma_os.storage import DatabaseConnection
import json
from dataclasses import asdict
from typing import Protocol
from .models import DeviceConfigurationSnapshot, ExecutionFeedbackCapabilities, LimitationStatus, TransferLimitation


class DeviceRepository(Protocol):

    def put(self, snapshot: DeviceConfigurationSnapshot) -> None: ...

    def get(self, device_id: str) -> DeviceConfigurationSnapshot: ...


class SqliteDeviceRepository:

    def __init__(self, connection, legacy=None):
        self.connection, self.legacy = connection, legacy
        self.environment = getattr(connection, 'environment', '')
        with DatabaseConnection.transaction(connection):
            DatabaseConnection.scoped_table(connection, 'os_devices',
                'device_id TEXT,snapshot TEXT,PRIMARY KEY(environment,device_id)')

    def put(self, snapshot):
        with DatabaseConnection.transaction(self.connection):
            self.connection.execute(
                "INSERT INTO os_devices VALUES(?,?,?) ON CONFLICT(environment,device_id) DO UPDATE SET snapshot=excluded.snapshot",
                (self.environment, snapshot.device_id, json.dumps(asdict(snapshot))),
            )

    def get(self, device_id):
        row = self.connection.execute(
            "SELECT snapshot FROM os_devices WHERE environment=? AND device_id=?", (self.environment, device_id)
        ).fetchone()
        if row is None and self.legacy is not None and self.legacy.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='os_devices'").fetchone():
            row = self.legacy.execute('SELECT snapshot FROM os_devices WHERE device_id=?', (device_id,)).fetchone()
        if row is None:
            raise KeyError(device_id)
        return self.decode_snapshot(row[0])

    @staticmethod
    def decode_snapshot(payload):
        data = json.loads(payload)
        data.setdefault('simulation_scope', 'unknown' if data.get('mode') == 'simulation' else 'station')
        data["shared_resources"] = tuple(data["shared_resources"])
        if "tip_capacity" in data:
            capacity = data.pop("tip_capacity")
            data.setdefault("consumable_capacities", {"tips": capacity})
        data["labware_geometries"] = {name: tuple(shape) for name, shape in data.get("labware_geometries", {}).items()}
        data["transfer_selection_capabilities"] = tuple(data.get("transfer_selection_capabilities", ()))
        data["transfer_requirements"] = tuple(data.get("transfer_requirements", ()))
        data["transfer_limitations"] = tuple(
            TransferLimitation(row["requirement"], LimitationStatus(row["status"]), row["reason"])
            for row in data.get("transfer_limitations", ()))
        if data.get("instrument_drivers") is not None:
            data["instrument_drivers"] = {kind: tuple(operations)
                                          for kind, operations in data["instrument_drivers"].items()}
        feedback = data.get("feedback_capabilities")
        if feedback is not None:
            data["feedback_capabilities"] = ExecutionFeedbackCapabilities(tuple(feedback["completion_units"]))
        return DeviceConfigurationSnapshot(**data)


class DeviceInspectionRepository(Protocol):
    def registered(self, device_id: str) -> bool: ...
    def snapshots(self) -> tuple[DeviceConfigurationSnapshot, ...]: ...


class SqliteDeviceInspectionRepository:
    def __init__(self, snapshot, legacy=None):
        self.snapshot, self.legacy = snapshot, legacy

    def registered(self, device_id):
        return any(source.scoped_rows('os_devices', 'SELECT 1 FROM os_devices WHERE {scope} AND device_id=?', (device_id,))
                   for source in (self.snapshot, self.legacy) if source is not None)

    def snapshots(self):
        sources = (self.legacy, self.snapshot) if self.legacy is not None else (self.snapshot,)
        devices = {}
        for source in sources:
            for row in source.scoped_rows('os_devices', 'SELECT snapshot FROM os_devices WHERE {scope} ORDER BY device_id'):
                device = SqliteDeviceRepository.decode_snapshot(row[0])
                devices[device.device_id] = device
        return tuple(devices[key] for key in sorted(devices))
