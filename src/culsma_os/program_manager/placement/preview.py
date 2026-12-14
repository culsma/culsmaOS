"""Preview an isolated layout. No station database or motion writer is opened."""
from copy import deepcopy


class WorkspacePreview:
    def __init__(self, positions):
        self.initial = deepcopy(positions)

    def positions(self):
        return 0, deepcopy(self.initial)

    def require_known(self):
        # The preview receives a complete starting layout from its caller.
        return None

    @staticmethod
    def build(connection, snapshot, catalogue, loading, positions):
        """Create isolated planning objects, with no station connection."""
        from culsma_os.device_manager.layout.models import WorkspaceAddress
        from .address_bindings import WorkspaceAddressBindings
        from ..repositories.address_bindings import SqliteSpaceRepository
        from .movement_planning import MovementPlanner

        space = WorkspaceAddressBindings(SqliteSpaceRepository(connection),
            {k: WorkspaceAddress(**v) for k, v in loading['bindings'].items()},
            {(p['labware'], p['well']): p['capacity_uL'] for p in catalogue['locations']},
            snapshot.labware_geometries)
        space.setup_addresses = set(space.capacities)
        preview = WorkspacePreview(positions)
        return space, MovementPlanner(space, snapshot, positions=preview.positions,
                                      require_known=preview.require_known)
