import json
from typing import Protocol
from ..occupancy import ExecutionPermit, ResourceConflict

class OccupancyRepository(Protocol):

    def acquire(self, permit: ExecutionPermit) -> None: ...

    def authorize(self, permit: ExecutionPermit) -> None: ...

    def validate_authorized(self, permit: ExecutionPermit) -> None: ...

    def validate(self, permit: ExecutionPermit) -> None: ...

    def release(self, attempt_id: str) -> None: ...

    def occupied(self) -> tuple[str, ...]: ...

    def abandon_reserved(self, attempt_id: str) -> None: ...

    def active_attempts(self) -> tuple[str, ...]: ...


class SqliteOccupancyRepository:

    def __init__(self, connection):
        self.connection = connection
        with connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS os_resource_locks(resource_id TEXT PRIMARY KEY,attempt_id TEXT)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS os_permits(attempt_id TEXT PRIMARY KEY,effect_id TEXT,resources TEXT,status TEXT)"
            )

            connection.execute("CREATE INDEX IF NOT EXISTS os_active_permits ON os_permits(attempt_id) WHERE status!='released'")

    def acquire(self, permit):
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            existing = self.connection.execute(
                "SELECT effect_id,resources,status FROM os_permits WHERE attempt_id=?",
                (permit.attempt_id,),
            ).fetchone()
            if existing:
                if existing != (
                    permit.effect_id,
                    json.dumps(permit.resources),
                    "reserved",
                ):
                    raise ResourceConflict("PERMIT_ALREADY_DISPATCHED")
                self.validate(permit)
                return
            for resource in permit.resources:
                if self.connection.execute(
                    "SELECT 1 FROM os_resource_locks WHERE resource_id=?", (resource,)
                ).fetchone():
                    raise ResourceConflict("RESOURCE_OCCUPIED")
                self.connection.execute(
                    "INSERT INTO os_resource_locks VALUES(?,?)",
                    (resource, permit.attempt_id),
                )
            self.connection.execute(
                "INSERT INTO os_permits VALUES(?,?,?,'reserved')",
                (permit.attempt_id, permit.effect_id, json.dumps(permit.resources)),
            )

    def validate(self, permit):
        row = self.connection.execute(
            "SELECT effect_id,resources,status FROM os_permits WHERE attempt_id=?",
            (permit.attempt_id,),
        ).fetchone()
        if row != (permit.effect_id, json.dumps(permit.resources), "reserved"):
            raise ResourceConflict("PERMIT_INVALID")
        for resource in permit.resources:
            row = self.connection.execute(
                "SELECT attempt_id FROM os_resource_locks WHERE resource_id=?",
                (resource,),
            ).fetchone()
            if row != (permit.attempt_id,):
                raise ResourceConflict("RESOURCE_OWNERSHIP_LOST")

    def validate_authorized(self, permit):
        row = self.connection.execute("SELECT effect_id,resources,status FROM os_permits WHERE attempt_id=?", (permit.attempt_id,)).fetchone()
        if row != (permit.effect_id, json.dumps(permit.resources), "authorized"):
            raise ResourceConflict("GROUP_PERMIT_NOT_AUTHORIZED")
        if any(self.connection.execute("SELECT attempt_id FROM os_resource_locks WHERE resource_id=?", (resource,)).fetchone() != (permit.attempt_id,) for resource in permit.resources):
            raise ResourceConflict("RESOURCE_OWNERSHIP_LOST")

    def authorize(self, permit):
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.validate(permit)
            self.connection.execute(
                "UPDATE os_permits SET status='authorized' WHERE attempt_id=?",
                (permit.attempt_id,),
            )

    def release(self, attempt_id):
        with self.connection:
            self.connection.execute(
                "DELETE FROM os_resource_locks WHERE attempt_id=?", (attempt_id,)
            )
            self.connection.execute(
                "UPDATE os_permits SET status='released' WHERE attempt_id=?",
                (attempt_id,),
            )

    def abandon_reserved(self, attempt_id):
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            row = self.connection.execute(
                "SELECT status FROM os_permits WHERE attempt_id=?", (attempt_id,)
            ).fetchone()
            if row != ("reserved",):
                raise ResourceConflict("PERMIT_MAY_BE_ACTIVE")
            self.connection.execute(
                "DELETE FROM os_resource_locks WHERE attempt_id=?", (attempt_id,)
            )
            self.connection.execute(
                "UPDATE os_permits SET status='released' WHERE attempt_id=?",
                (attempt_id,),
            )

    def occupied(self):
        return tuple(
            (
                r[0]
                for r in self.connection.execute(
                    "SELECT resource_id FROM os_resource_locks ORDER BY resource_id"
                )
            )
        )

    def active_attempts(self):
        return tuple(
            (
                row[0]
                for row in self.connection.execute(
                    "SELECT attempt_id FROM os_permits WHERE status!='released'"
                )
            )
        )
