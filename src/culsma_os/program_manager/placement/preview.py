"""Preview an isolated layout. No station database or motion writer is opened."""
from copy import deepcopy


class WorkspacePreview:
    def __init__(self, positions, workspace=None):
        self.initial = deepcopy(positions)
        self.workspace = deepcopy(workspace)

    def workspace_for_run(self, run_id):
        return deepcopy(self.workspace)

    def positions(self):
        return 0, deepcopy(self.initial)

    def require_known(self):
        # The preview receives a complete starting layout from its caller.
        return None

    @staticmethod
    def build(connection, snapshot, catalogue, loading, positions):
        """Create isolated planning objects, with no station connection."""
        from culsma_os.system.layout.catalogue import SystemLayout
        from culsma_os.system.layout.models import WorkspaceAddress
        from .address_bindings import WorkspaceAddressBindings
        from ..repositories.address_bindings import SqliteSpaceRepository
        from .movement_planning import MovementPlanner

        preview = WorkspacePreview(positions, loading.get('workspace'))
        space = WorkspaceAddressBindings(SqliteSpaceRepository(connection),
            {k: WorkspaceAddress(**v) for k, v in loading['bindings'].items()},
            SystemLayout(tuple(SystemLayout.read_position(p) for p in catalogue['locations'])),
            snapshot.labware_geometries, workspaces=preview)
        space.setup_addresses = {(p.address.labware, p.address.well) for p in space.layout.describe()}
        return space, MovementPlanner(space, snapshot, positions=preview.positions,
                                      require_known=preview.require_known)
