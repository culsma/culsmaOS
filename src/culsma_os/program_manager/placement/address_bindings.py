from hashlib import sha256
import json
from culsma.runtime.material.args import arg_string
from culsma.domains.labware import PlateGeometry
from culsma_os.system.layout.catalogue import SystemLayout
from culsma_os.system.layout.models import ResolvedContainerRef, LayoutSnapshot, SpaceBinding, WorkspaceAddress
from culsma_os.program_manager.placement.models import ProgramWorkspacePort
from ..repositories.address_bindings import SpaceRepository

class WorkspaceAddressBindings:

    def __init__(self, repository: SpaceRepository, configured_positions, well_capacities, labware_geometries=None, workspaces: ProgramWorkspacePort | None = None):
        self.repository = repository
        self.positions = configured_positions
        self.layout = well_capacities if isinstance(well_capacities, SystemLayout) else None
        self.capacities = None if self.layout is not None else well_capacities
        self.geometries = dict(labware_geometries or {})
        self.workspaces = workspaces

    def capacity(self, labware, well, kind=None):
        if self.layout is not None:
            location = self.layout.resolve(WorkspaceAddress(labware, well))
            if not location.accepts(kind or 'container'):
                raise ValueError('WORKSPACE_CONTAINER_KIND_UNSUPPORTED')
            return location.capacity_uL
        return self.capacities.get((labware, well))

    def bind(self, run_id, material_state, allocation_steps=()):
        snapshot = self.preview(run_id, material_state, allocation_steps)
        self.repository.put(snapshot)
        return snapshot

    def preview(self, run_id, material_state, allocation_steps=()):
        declarations = {}
        for step in allocation_steps:
            if step.op != "AllocContainer" or step.step_id in declarations:
                raise ValueError("WORKSPACE_ALLOCATION_DECLARATION_INVALID")
            declarations[step.step_id] = step
        workspace = self.program_workspace(run_id)
        positions = self.configured_positions(workspace)
        bindings = tuple(
            self.resolve_binding(identity, container, declarations, material_state, positions)
            for identity, container in material_state.get("containers", {}).items()
        )
        self.validate_carriers(bindings)
        payload = []
        for b in bindings:
            value = (b.reference.container_id, b.labware, b.well, b.capacity_uL, b.container_kind)
            if b.carrier_id is not None:
                value += (b.carrier_namespace, b.carrier_id, b.carrier_position, b.carrier_geometry)
            if b.carrier_instance_id is not None:
                value += (b.carrier_instance_id,)
            payload.append(value)
        if workspace is not None:
            payload.append(('workspace', workspace['id'], workspace['plan_fingerprint']))
        revision = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        return LayoutSnapshot(run_id, revision, bindings)

    def resolve_binding(self, identity, container, declarations, material_state=None, positions=None):
        metadata = container.get("metadata", {})
        kind = metadata.get("kind")
        if kind not in {None, "tube", "well"}:
            raise ValueError("WORKSPACE_CONTAINER_KIND_UNSUPPORTED")
        allocation = metadata.get("allocation_step_id")
        if allocation is None:
            raise ValueError("WORKSPACE_EXTERNAL_BINDING_UNSUPPORTED")
        address = (self.positions if positions is None else positions).get(allocation)
        if address is None:
            raise ValueError("WORKSPACE_BINDING_MISSING")
        capacity = metadata.get("capacity_uL")
        limit = self.capacity(address.labware, address.well, kind)
        if capacity is None or limit is None or capacity > limit:
            raise ValueError("WORKSPACE_CAPACITY_MISMATCH")
        carrier = namespace = position = geometry = instance = None
        if kind == "well":
            step = declarations.get(allocation)
            if step is None or arg_string(step.args.get("kind")) != "well" or arg_string(step.args.get("carrier_kind")) != "plate":
                raise ValueError("WORKSPACE_WELL_DECLARATION_REQUIRED")
            carrier = arg_string(step.args.get("carrier_id"))
            namespace = arg_string(step.args.get("container_namespace"))
            position = arg_string(step.args.get("carrier_position"))
            if not carrier or not namespace or not position:
                raise ValueError("WORKSPACE_WELL_DECLARATION_REQUIRED")
            geometry = self.binding_geometry(step, address.labware, metadata)
            if self.geometries.get(address.labware) != geometry:
                raise ValueError("WORKSPACE_PLATE_GEOMETRY_UNSUPPORTED")
            PlateGeometry(*geometry).validate_position(position)
            if metadata.get('plate_ref') is not None:
                from culsma.runtime.material.refs import resolve_plate_reference, MaterialReferenceError
                try:
                    reference = resolve_plate_reference(material_state or {}, metadata['plate_ref'])
                except MaterialReferenceError as error:
                    raise ValueError('WORKSPACE_PLATE_REFERENCE_INVALID') from error
                if reference.rows is not None and (reference.rows, reference.cols) != geometry:
                    raise ValueError('WORKSPACE_PLATE_GEOMETRY_UNSUPPORTED')
                instance = reference.id
        return SpaceBinding(ResolvedContainerRef(identity), address.labware, address.well, float(capacity), allocation, carrier, namespace, position, geometry, instance, kind)

    def program_workspace(self, run_id):
        return self.workspaces.workspace_for_run(run_id) if self.workspaces is not None else None

    def configured_positions(self, workspace):
        if workspace is None:
            return self.positions
        allowed = getattr(self, 'setup_addresses', {(a.labware, a.well) for a in self.positions.values()})
        positions = {}
        for step_id, value in workspace['bindings'].items():
            address = WorkspaceAddress(**value)
            if (address.labware, address.well) not in allowed:
                raise ValueError('WORKSPACE_ADDRESS_UNCONFIGURED')
            positions[step_id] = address
        return positions

    @staticmethod
    def select_routes(workspace, defaults):
        # A supplied empty route map explicitly disables the station defaults.
        return (workspace or {}).get('routes', defaults)

    def routes(self, run_id, legacy_routes):
        return self.select_routes(self.program_workspace(run_id), legacy_routes)

    @staticmethod
    def scope_for_effect(pending):
        suffix = ':' + pending.prepared.runtime_step.step_id
        if not pending.effect_id.endswith(suffix):
            raise ValueError('WORKSPACE_EFFECT_SCOPE_INVALID')
        return pending.effect_id[:-len(suffix)]

    def binding_geometry(self, step, labware, metadata):
        """Bind standalone wells to the configured carrier; retain declared plate geometry."""
        declared = self.well_geometry_requirement(step, metadata)
        if declared is not None:
            return declared
        geometry = self.geometries.get(labware)
        if geometry is None:
            raise ValueError('WORKSPACE_PLATE_GEOMETRY_REQUIRED')
        PlateGeometry(*geometry)
        return geometry

    @staticmethod
    def well_geometry_requirement(step, metadata):
        """A named standalone well does not declare the dimensions of its carrier."""
        if ('carrier_rows' not in step.args and 'carrier_cols' not in step.args
                and metadata.get('plate_ref') is None):
            return None
        return WorkspaceAddressBindings.declared_geometry(step)

    @staticmethod
    def declared_geometry(step):
        dimensions = []
        for name in ("carrier_rows", "carrier_cols"):
            value = step.args.get(name)
            if (not isinstance(value, dict) or value.get("kind") != "IRQuantity"
                    or value.get("unit") is not None):
                raise ValueError("WORKSPACE_PLATE_GEOMETRY_REQUIRED")
            raw = value.get("value")
            if type(raw) not in {int, float} or not 0 < raw < float("inf") or int(raw) != raw:
                raise ValueError("WORKSPACE_PLATE_GEOMETRY_REQUIRED")
            dimensions.append(int(raw))
        return tuple(dimensions)

    def validate_carriers(self, bindings):
        if len({(b.labware, b.well) for b in bindings}) != len(bindings):
            raise ValueError("WORKSPACE_LOCATION_CONFLICT")
        carriers = {}
        physical = {}
        for b in bindings:
            if b.carrier_id is None:
                continue
            key = (('instance', b.carrier_instance_id) if b.carrier_instance_id is not None
                   else ('legacy', b.carrier_namespace, b.carrier_id))
            if key in carriers and carriers[key] != b.labware:
                raise ValueError("WORKSPACE_CARRIER_SPLIT")
            if b.labware in physical and physical[b.labware] != key:
                raise ValueError("WORKSPACE_CARRIER_COLLISION")
            carriers[key] = b.labware
            physical[b.labware] = key

    def get(self, run_id):
        return self.repository.get(run_id)

    def validate_snapshot(self, run_id, revision):
        snapshot = self.get(run_id)
        if snapshot.revision != revision:
            raise ValueError("WORKSPACE_LAYOUT_STALE")
        self.validate_carriers(snapshot.bindings)
        positions = self.configured_positions(self.program_workspace(run_id))
        for b in snapshot.bindings:
            position = positions.get(b.allocation_step_id)
            if position is None or (position.labware, position.well) != (b.labware, b.well):
                raise ValueError("WORKSPACE_LAYOUT_STALE")
            if b.capacity_uL > (self.capacity(b.labware, b.well, b.container_kind) or 0):
                raise ValueError("WORKSPACE_CAPACITY_STALE")
            if b.carrier_id is not None and (b.carrier_geometry is None or self.geometries.get(b.labware) != b.carrier_geometry):
                raise ValueError("WORKSPACE_LAYOUT_STALE")

    def locate(self, run_id, reference):
        if not isinstance(reference, ResolvedContainerRef):
            raise TypeError("Typed reference required")
        return next((b for b in self.get(run_id).bindings if b.reference == reference))
