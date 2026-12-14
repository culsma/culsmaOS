from contextlib import contextmanager
import json
from typing import Protocol
from ..occupancy import ResourceConflict
from ..reservations import RunReservation


class RunReservationRepository(Protocol):
    def run_stores(self): ...
    def guard(self): ...
    def claim(self, station_id, run_id, owner_id, run_store, resources): ...
    def get(self, run_id): ...
    def take_over(self, run_id, owner_id, run_store): ...
    def validate_owner(self, reservation): ...
    def release_run(self, reservation, proof): ...
    def release_proof(self, run_id): ...

class SqliteRunReservationRepository:
    """Station persistence and a process-shared dispatch guard."""

    def __init__(self, connection, guard_path, *, scope=None):
        self.scope = scope
        import os
        from threading import RLock, local
        self.connection = connection
        self.lock = RLock()
        self.depth = local()
        from pathlib import Path
        Path(guard_path).parent.mkdir(parents=True, exist_ok=True)
        self.guard_fd = os.open(guard_path, os.O_RDWR | os.O_CREAT, 0o600)
        with connection:
            connection.execute("CREATE TABLE IF NOT EXISTS os_run_reservations(run_id TEXT PRIMARY KEY,record TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS os_run_resources(resource_id TEXT PRIMARY KEY,run_id TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS os_run_releases(run_id TEXT PRIMARY KEY,proof TEXT NOT NULL)")
            connection.execute("""CREATE INDEX IF NOT EXISTS os_active_reservations
                ON os_run_reservations(run_id) WHERE json_extract(record,'$.status')='active'""")
            connection.execute('BEGIN IMMEDIATE')
            columns = {row[1] for row in connection.execute("PRAGMA table_info(os_run_stores)")}
            if 'environment' not in columns:
                # A path may be used in several environments. Keep old paths
                # unattributed for legacy placement checks. Locks stay shared.
                connection.execute("""CREATE TABLE scoped_run_stores(
                    path TEXT NOT NULL, environment TEXT NOT NULL, PRIMARY KEY(path,environment))""")
                if columns:
                    connection.execute("INSERT INTO scoped_run_stores SELECT path,'' FROM os_run_stores")
                    connection.execute("DROP TABLE os_run_stores")
                else:
                    connection.execute("""INSERT OR IGNORE INTO scoped_run_stores
                        SELECT json_extract(record,'$.run_store'),'' FROM os_run_reservations""")
                connection.execute('ALTER TABLE scoped_run_stores RENAME TO os_run_stores')


    @contextmanager
    def guard(self):
        from culsma_os.platform_support import ProcessFileLock
        if not self.lock.acquire(blocking=False):
            raise ResourceConflict("STATION_DISPATCH_ACTIVE")
        outer = not getattr(self.depth, "value", 0)
        try:
            if outer:
                try:
                    ProcessFileLock.acquire(self.guard_fd)
                except BlockingIOError as error:
                    raise ResourceConflict("STATION_DISPATCH_ACTIVE") from error
            self.depth.value = getattr(self.depth, "value", 0) + 1
            try:
                yield
            finally:
                self.depth.value -= 1
                if outer:
                    ProcessFileLock.release(self.guard_fd)
        finally:
            self.lock.release()

    def get(self, run_id):
        row = self.connection.execute("SELECT record FROM os_run_reservations WHERE run_id=?", (run_id,)).fetchone()
        if not row:
            return None
        value = json.loads(row[0]); value["resources"] = tuple(value["resources"])
        return RunReservation(**value)

    def store(self, reservation):
        from dataclasses import asdict
        self.connection.execute('INSERT OR IGNORE INTO os_run_stores VALUES(?,?)',
                                (reservation.run_store, self.scope.environment if self.scope else ''))
        self.connection.execute("INSERT INTO os_run_reservations VALUES(?,?) ON CONFLICT(run_id) DO UPDATE SET record=excluded.record",
                                (reservation.run_id, json.dumps(asdict(reservation), sort_keys=True)))

    def claim(self, station_id, run_id, owner_id, run_store, resources):
        with self.guard(), self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            existing = self.get(run_id)
            if existing:
                if existing.run_store != run_store or existing.station_id != station_id:
                    raise ResourceConflict("RUN_STORE_MISMATCH")
                if existing.status != "active":
                    raise ResourceConflict("RUN_RESERVATION_CLOSED")
                if existing.owner_id != owner_id:
                    raise ResourceConflict("RUN_OWNER_STALE: explicit takeover required")
                if existing.resources != resources:
                    raise ResourceConflict("RUN_RESOURCE_SET_CHANGED")
                self.validate_owner(existing)
                return existing
            for resource in resources:
                if self.connection.execute("SELECT run_id FROM os_run_resources WHERE resource_id=?", (resource,)).fetchone():
                    raise ResourceConflict("RUN_RESERVATION_OCCUPIED")
                self.connection.execute("INSERT INTO os_run_resources VALUES(?,?)", (resource, run_id))
            value = RunReservation(station_id, run_id, owner_id, 1, run_store, resources)
            self.store(value)
            return value

    def validate_owner(self, reservation):
        current = self.get(reservation.run_id)
        if current != reservation or current.status != "active":
            raise ResourceConflict("RUN_OWNER_STALE")
        if any(self.connection.execute("SELECT run_id FROM os_run_resources WHERE resource_id=?", (resource,)).fetchone() != (reservation.run_id,)
               for resource in reservation.resources):
            raise ResourceConflict("RUN_RESERVATION_OWNERSHIP_LOST")

    def take_over(self, run_id, owner_id, run_store):
        from dataclasses import replace
        with self.guard(), self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            existing = self.get(run_id)
            if existing is None or existing.status != "active":
                raise ResourceConflict("RUN_RESERVATION_CLOSED")
            if existing.run_store != run_store:
                raise ResourceConflict("RUN_STORE_MISMATCH")
            self.validate_owner(existing)
            value = replace(existing, owner_id=owner_id, generation=existing.generation + 1)
            self.store(value)
            return value

    def release_run(self, reservation, proof):
        from dataclasses import replace
        with self.guard(), self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.validate_owner(reservation)
            self.connection.execute("DELETE FROM os_run_resources WHERE run_id=?", (reservation.run_id,))
            self.store(replace(reservation, status="released"))
            self.connection.execute("INSERT INTO os_run_releases VALUES(?,?)", (reservation.run_id, json.dumps(proof, sort_keys=True)))

    def release_proof(self, run_id):
        row = self.connection.execute("SELECT proof FROM os_run_releases WHERE run_id=?", (run_id,)).fetchone()
        return json.loads(row[0]) if row else None


    def run_stores(self):
        if self.scope is None:
            return tuple(row[0] for row in self.connection.execute('SELECT DISTINCT path FROM os_run_stores ORDER BY path'))
        return tuple(row[0] for row in self.connection.execute(
            "SELECT DISTINCT path FROM os_run_stores WHERE environment IN (?,?) ORDER BY path",
            self.scope.history_environments))

    def close(self):
        import os
        os.close(self.guard_fd)
        self.connection.close()
