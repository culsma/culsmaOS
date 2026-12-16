import json
from dataclasses import asdict
from typing import Protocol
from culsma_os.system.layout.models import ResolvedContainerRef, LayoutSnapshot, SpaceBinding

class SpaceRepository(Protocol):

    def put(self, snapshot: LayoutSnapshot) -> None: ...

    def get(self, run_id: str) -> LayoutSnapshot: ...


class SqliteSpaceRepository:

    def __init__(self, connection):
        self.connection = connection
        with connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS os_layouts(run_id TEXT PRIMARY KEY,snapshot TEXT)"
            )

    def put(self, snapshot):
        with self.connection:
            self.connection.execute(
                "INSERT INTO os_layouts VALUES(?,?) ON CONFLICT(run_id) DO UPDATE SET snapshot=excluded.snapshot",
                (snapshot.run_id, json.dumps(asdict(snapshot))),
            )

    def get(self, run_id):
        row = self.connection.execute(
            "SELECT snapshot FROM os_layouts WHERE run_id=?", (run_id,)
        ).fetchone()
        if row is None:
            raise KeyError(run_id)
        data = json.loads(row[0])
        data["bindings"] = tuple(
            (
                SpaceBinding(
                    ResolvedContainerRef(b["reference"]["container_id"]),
                    b["labware"],
                    b["well"],
                    b["capacity_uL"],
                    b["allocation_step_id"],
                    b.get("carrier_id"),
                    b.get("carrier_namespace"),
                    b.get("carrier_position"),
                    tuple(b["carrier_geometry"]) if b.get("carrier_geometry") is not None else None,
                    b.get("carrier_instance_id"),
                    b.get("container_kind"),
                )
                for b in data["bindings"]
            )
        )
        return LayoutSnapshot(**data)
