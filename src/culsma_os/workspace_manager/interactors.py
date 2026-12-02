from copy import deepcopy
from math import isfinite
from .repository import WorkspaceInspectionRepository
from .models import WorkspacePlanningError
from hashlib import sha256
import json
from culsma.runtime.material.args import arg_string
from culsma.domains.labware import PlateGeometry
from .models import ResolvedContainerRef, LayoutSnapshot, SpaceBinding, WorkspaceAddress, ProgramWorkspacePort
from .repository import SpaceRepository, LabwarePositionRepository
from culsma_os.driver_framework.models import ConfiguredLayoutReadPort


class SpaceInteractor:

    def __init__(self, repository: SpaceRepository, configured_positions, well_capacities, labware_geometries=None, workspaces: ProgramWorkspacePort | None = None):
        self.repository = repository
        self.positions = configured_positions
        self.capacities = well_capacities
        self.geometries = dict(labware_geometries or {})
        self.workspaces = workspaces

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
            value = (b.reference.container_id, b.labware, b.well, b.capacity_uL)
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
        if capacity is None or (address.labware, address.well) not in self.capacities or capacity > self.capacities[address.labware, address.well]:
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
            geometry = self.declared_geometry(step)
            if self.geometries.get(address.labware) != geometry:
                raise ValueError("WORKSPACE_PLATE_GEOMETRY_UNSUPPORTED")
            PlateGeometry(*geometry).validate_position(position)
            if position != address.well:
                raise ValueError("WORKSPACE_WELL_POSITION_MISMATCH")
            if metadata.get('plate_ref') is not None:
                from culsma.runtime.material.refs import resolve_plate_reference, MaterialReferenceError
                try:
                    reference = resolve_plate_reference(material_state or {}, metadata['plate_ref'])
                except MaterialReferenceError as error:
                    raise ValueError('WORKSPACE_PLATE_REFERENCE_INVALID') from error
                if reference.rows is not None and (reference.rows, reference.cols) != geometry:
                    raise ValueError('WORKSPACE_PLATE_GEOMETRY_UNSUPPORTED')
                instance = reference.id
        return SpaceBinding(ResolvedContainerRef(identity), address.labware, address.well, float(capacity), allocation, carrier, namespace, position, geometry, instance)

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

    def routes(self, run_id, legacy_routes):
        workspace = self.program_workspace(run_id)
        return workspace['routes'] if workspace is not None else legacy_routes

    @staticmethod
    def scope_for_effect(pending):
        suffix = ':' + pending.prepared.runtime_step.step_id
        if not pending.effect_id.endswith(suffix):
            raise ValueError('WORKSPACE_EFFECT_SCOPE_INVALID')
        return pending.effect_id[:-len(suffix)]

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
            if b.capacity_uL > self.capacities.get((b.labware, b.well), 0):
                raise ValueError("WORKSPACE_CAPACITY_STALE")
            if b.carrier_id is not None and (b.carrier_geometry is None or self.geometries.get(b.labware) != b.carrier_geometry or b.carrier_position != b.well):
                raise ValueError("WORKSPACE_LAYOUT_STALE")

    def locate(self, run_id, reference):
        if not isinstance(reference, ResolvedContainerRef):
            raise TypeError("Typed reference required")
        return next((b for b in self.get(run_id).bindings if b.reference == reference))


class LabwareMotionInteractor:
    """Own carrier mapping and physical placement, never experimental material."""
    def __init__(self, repository: LabwarePositionRepository, space, snapshot, run_store=None):
        from copy import deepcopy
        self.repository, self.space, self.run_store = repository, space, run_store
        self.snapshot = deepcopy(snapshot)
        self.capabilities = self.snapshot.motion_capabilities

    def initialize(self, evidence, reservations):
        import hashlib
        import json
        from pathlib import Path
        if not self.capabilities:
            current = self.repository.get(self.snapshot.device_id)
            if current is not None and current[0] != self.snapshot.configuration_revision:
                raise ValueError('MOTION_CONFIGURATION_MISMATCH')
            return
        with reservations.station_guard():
            attempts = tuple(a for a in evidence.attempts_for_device(self.snapshot.device_id) if self.is_move_attempt(a))
            legacy = self.repository.legacy_position(self.snapshot.device_id)
            registrations = self.repository.legacy_registrations({a.effect_id for a in attempts})
            current = self.repository.get(self.snapshot.device_id)
            if current is None and any(Path(store).resolve() != Path(self.run_store).resolve()
                                       for store in reservations.run_stores()):
                raise ValueError('STATION_WORKSPACE_LEGACY_AMBIGUOUS')
            if legacy is not None:
                if legacy[0] != self.snapshot.configuration_revision:
                    raise ValueError('MOTION_CONFIGURATION_MISMATCH')
                self.validate_legacy(legacy, registrations, attempts, evidence)
                digest = hashlib.sha256(json.dumps([legacy, registrations], sort_keys=True).encode()).hexdigest()
                self.repository.adopt(self.snapshot.device_id, legacy, registrations, digest)
            elif registrations:
                raise ValueError('STATION_WORKSPACE_LEGACY_INCOMPLETE')
            self.repository.initialize(self.snapshot.device_id, self.snapshot.configuration_revision,
                                       self.capabilities['initial_locations'])
            self.positions()  # Configuration must match the shared registry.
            for attempt in attempts:
                fact = evidence.find_evidence(attempt.effect_id)
                if self.registered(attempt.effect_id, fact) or fact is not None and fact.outcome == 'rejected':
                    continue
                self.record_intent(attempt, fact)

    def record_intent(self, attempt, evidence=None):
        from dataclasses import asdict
        if not self.is_move_attempt(attempt):
            raise ValueError('MOTION_ATTEMPT_INVALID')
        self.repository.record_pending(self.snapshot.device_id, {'attempt': asdict(attempt),
            'run_store': self.run_store,
            'outcome': evidence.outcome if evidence is not None else 'awaiting_evidence'})

    def reject(self, attempt, evidence):
        if (evidence is None or evidence.outcome != 'rejected' or evidence.mode != attempt.mode
                or evidence.run_id != attempt.run_id or evidence.effect_id != attempt.effect_id
                or evidence.attempt_id != attempt.attempt_id):
            raise ValueError('MOTION_REJECTION_UNCONFIRMED')
        self.repository.reject(attempt.effect_id)

    def require_known(self):
        if self.repository.pending(self.snapshot.device_id):
            raise ValueError('STATION_MOTION_UNCONFIRMED')

    def positions(self):
        from copy import deepcopy
        initial = self.capabilities.get("initial_locations", {})
        stored = self.repository.get(self.snapshot.device_id)
        if stored is None:
            return 0, deepcopy(initial)
        configuration, revision, positions = stored
        if configuration != self.snapshot.configuration_revision:
            raise ValueError("MOTION_CONFIGURATION_MISMATCH")
        return revision, positions

    def validate_routes(self, plan, run_id=None):
        from culsma.pipeline.plan_nodes import PlanStepTree
        routes = self.space.routes(run_id, self.capabilities.get("before_steps", {}))
        steps = {s.step_id: s for p in plan.plans for s in PlanStepTree.leaves(p.steps)}
        # A group is a separate execution envelope. This slice does not attach moves inside one.
        scalar = {s.step_id for p in plan.plans for s in p.steps if s.op in {"Mutation", "env_hold", "agit", "sep", "frac"}}
        if not isinstance(routes, dict) or set(routes) - scalar:
            raise ValueError("MOTION_ROUTE_STEP_UNSUPPORTED")
        if any(steps[key].op not in {"Mutation", "env_hold", "agit", "sep", "frac"} for key in routes):
            raise ValueError("MOTION_ROUTE_STEP_UNSUPPORTED")

    def route_intents(self, pending, allocations, positions, revision, start=0):
        self.require_known()
        from .models import CarrierRef, LabwareMoveIntent
        from copy import deepcopy
        layout = None
        intents = []
        current = deepcopy(positions)
        step = pending.prepared.runtime_step
        run_id = self.space.scope_for_effect(pending)
        routes = self.space.routes(run_id, self.capabilities.get("before_steps", {}))
        remaining = routes.get(step.step_id, ())[start:]
        if remaining:
            self.snapshot.require_motion()
        for offset, route in enumerate(remaining):
            ordinal = start + offset
            if layout is None:
                layout = self.space.preview(run_id, pending.physical_material_state(), allocations)
            labware, destination = route["labware"], route["destination"]
            candidates = [b for b in layout.bindings if b.labware == labware]
            carriers = {(b.carrier_namespace, b.carrier_id, b.carrier_instance_id) for b in candidates}
            if not candidates or len(carriers) != 1 or any(None in identity[:2] for identity in carriers):
                raise ValueError("MOTION_TYPED_CARRIER_REQUIRED")
            if (labware not in self.capabilities.get("movable_labware", ())
                    or labware not in current or destination not in self.capabilities.get("destinations", ())):
                raise ValueError("MOTION_ROUTE_UNSUPPORTED")
            dock = self.capabilities.get("docks", {}).get(destination)
            if dock is not None and labware not in dock["labware"]:
                raise ValueError("MOTION_DOCK_INCOMPATIBLE")
            if destination in current.values():
                raise ValueError("MOTION_DESTINATION_OCCUPIED")
            carrier = CarrierRef(*next(iter(carriers)))
            intents.append(LabwareMoveIntent(f"{step.step_id}/motion/{ordinal}", carrier, labware,
                current[labware], destination, revision + offset))
            current[labware] = destination
        return tuple(intents), current

    def round_routes(self, bindings, labwares, module, positions=None):
        """Check each plate can visit and leave the same empty processing dock."""
        from .models import CarrierRef
        self.require_known()
        self.snapshot.require_motion()
        if positions is None:
            _, positions = self.positions()
        dock = f'module:{module}'
        routes = {}
        for plate in sorted(labwares):
            home = positions.get(plate)
            if home is None or home.startswith('module:'):
                raise ValueError('PROCESSING_ROUND_HOME_REQUIRED')
            identities = {(b.carrier_namespace, b.carrier_id, b.carrier_instance_id) for b in bindings if b.labware == plate}
            if len(identities) != 1:
                raise ValueError('MOTION_TYPED_CARRIER_REQUIRED')
            self.project_move(plate, home, dock, (0, positions))
            if home not in self.capabilities['destinations']:
                raise ValueError('PROCESSING_ROUND_HOME_REQUIRED')
            routes[plate] = (CarrierRef(*identities.pop()), home, dock)
        return routes


    def select_module(self, labware, modules, positions=None):
        if not modules:
            raise ValueError("PROCESSING_MODULE_UNAVAILABLE")
        docks = self.capabilities.get("docks", {})
        if any(f"module:{name}" in docks for name in modules):
            if positions is None:
                self.require_known()
                _, positions = self.positions()
            selected = [name for name in modules if positions.get(labware) == f"module:{name}"]
            if len(selected) != 1:
                raise ValueError("PROCESSING_LABWARE_NOT_DOCKED")
            return selected[0]
        if len(modules) != 1:
            raise ValueError("PROCESSING_MODULE_AMBIGUOUS")
        return modules[0]

    def require_module(self, labware, module, positions=None):
        dock = f"module:{module}"
        if dock not in self.capabilities.get("docks", {}):
            return  # Existing fixed-position profiles preserve their binding contract.
        if positions is None:
            _, positions = self.positions()
        if positions.get(labware) != dock:
            raise ValueError("PROCESSING_LABWARE_NOT_DOCKED")

    def project_move(self, labware, source, destination, projected):
        """Validate a proposed placement without changing registered station state."""
        from copy import deepcopy
        self.require_known()
        revision, positions = projected
        if (labware not in self.capabilities.get("movable_labware", ())
                or positions.get(labware) != source
                or destination not in self.capabilities.get("destinations", ())):
            raise ValueError("MOTION_PROJECTED_ROUTE_INVALID")
        if destination in positions.values():
            raise ValueError("MOTION_DESTINATION_OCCUPIED")
        dock = self.capabilities.get("docks", {}).get(destination)
        if dock is not None and labware not in dock["labware"]:
            raise ValueError("MOTION_DOCK_INCOMPATIBLE")
        after = deepcopy(positions)
        after[labware] = destination
        return revision + 1, after

    def validate_preflight(self, pending, allocations, projected):
        self.require_known()
        revision, positions = projected
        intents, after = self.route_intents(pending, allocations, positions, revision)
        return revision + len(intents), after

    def is_move_attempt(self, attempt):
        return attempt.context.get("description", {}).get("operation_kind") == "labware_move"

    def registered(self, effect_id, evidence=None):
        record = self.repository.registration(effect_id)
        return (record is not None and (evidence is None or
            record["evidence_id"] == evidence.evidence_id and record["effect_id"] == evidence.effect_id))

    def condition_release_intent(self, activation):
        from .models import CarrierRef, LabwareMoveIntent
        self.require_known()
        condition = activation.context["description"]["retained_condition"]
        route = condition["release_motion"]
        labware, source, destination = (route[key] for key in ("labware", "source", "destination"))
        revision, positions = self.positions()
        if (positions.get(labware) != source or destination in positions.values()
                or destination not in self.capabilities.get("destinations", ())
                or destination.startswith("module:")
                or labware not in self.capabilities.get("movable_labware", ())):
            raise ValueError("PROCESSING_RELEASE_PLACEMENT_INVALID")
        layout = self.space.get(activation.run_id)
        candidates = [b for b in layout.bindings if b.labware == labware]
        carriers = {(b.carrier_namespace, b.carrier_id, b.carrier_instance_id) for b in candidates}
        if not candidates or len(carriers) != 1 or any(None in key[:2] for key in carriers):
            raise ValueError("MOTION_TYPED_CARRIER_REQUIRED")
        return LabwareMoveIntent(f"{activation.effect_id}/condition-release/motion",
            CarrierRef(*next(iter(carriers))), labware, source, destination, revision)

    def validate_completion(self, attempt, evidence):
        if not self.is_move_attempt(attempt):
            raise ValueError('MOTION_ATTEMPT_INVALID')
        desc = attempt.context["description"]
        intent = desc["motion_intent"]
        expected = {key: intent[key] for key in ("step_id", "labware", "source", "destination", "position_revision")}
        if (evidence is None or evidence.outcome != "completed" or evidence.mode != "simulation"
                or evidence.attempt_id != attempt.attempt_id or evidence.run_id != attempt.run_id
                or evidence.effect_id != attempt.effect_id or evidence.payload.get("operation_kind") != "labware_move"
                or evidence.payload.get("request") != expected
                or evidence.payload.get("phases") != {"move": "returned"}
                or (desc.get("required_access") and evidence.payload.get("completed_access") != desc["required_access"])
                or attempt.context["configuration_revision"] != self.snapshot.configuration_revision):
            raise ValueError("MOTION_COMPLETION_UNCONFIRMED")
        return intent

    def validate_legacy(self, position, registrations, attempts, evidence):
        from copy import deepcopy
        current = deepcopy(self.capabilities['initial_locations'])
        indexed = {attempt.effect_id: attempt for attempt in attempts}
        intents = []
        for effect, record in registrations.items():
            attempt = indexed.get(effect)
            if attempt is None:
                raise ValueError('STATION_WORKSPACE_LEGACY_PROOF_MISSING')
            fact = evidence.find_evidence(effect)
            intent = self.validate_completion(attempt, fact)
            if record != {'effect_id': effect, 'evidence_id': fact.evidence_id, 'intent': intent}:
                raise ValueError('STATION_WORKSPACE_LEGACY_PROOF_MISMATCH')
            intents.append(intent)
        ordered = sorted(intents, key=lambda intent: intent['position_revision'])
        if [intent['position_revision'] for intent in ordered] != list(range(position[1])):
            raise ValueError('STATION_WORKSPACE_LEGACY_HISTORY_INCOMPLETE')
        for intent in ordered:
            if current.get(intent['labware']) != intent['source'] or intent['destination'] in current.values():
                raise ValueError('STATION_WORKSPACE_LEGACY_POSITION_MISMATCH')
            current[intent['labware']] = intent['destination']
        if current != position[2]:
            raise ValueError('STATION_WORKSPACE_LEGACY_POSITION_MISMATCH')

    def register(self, attempt, evidence):
        from copy import deepcopy
        self.record_intent(attempt, evidence)
        intent = self.validate_completion(attempt, evidence)
        if self.registered(attempt.effect_id, evidence):
            return
        revision, before = self.positions()
        if revision != intent["position_revision"] or before.get(intent["labware"]) != intent["source"] or intent["destination"] in before.values():
            raise ValueError("MOTION_POSITION_REVISION_CONFLICT")
        after = deepcopy(before)
        after[intent["labware"]] = intent["destination"]
        self.repository.apply(self.snapshot.device_id, self.snapshot.configuration_revision,
            self.capabilities["initial_locations"], revision, after,
            {"effect_id": attempt.effect_id, "evidence_id": evidence.evidence_id, "intent": intent})


class WorkspaceInspectionInteractor:
    def __init__(self, repository: WorkspaceInspectionRepository):
        self.repository = repository

    def inspect(self, device, evidence):
        stored = self.repository.position(device.device_id)
        initial = device.motion_capabilities.get('initial_locations', {})
        revision, positions = (stored[1], stored[2]) if stored else (0, initial)
        status = 'registered' if stored and revision > 0 else ('configured' if initial else 'not_declared')
        reasons = []
        if stored and stored[0] != device.configuration_revision:
            reasons.append('configuration_mismatch')
        registrations = self.repository.registrations()
        for operation in evidence.operations:
            attempt, receipt = operation.attempt, operation.evidence
            description = attempt.context.get('description', {})
            if description.get('operation_kind') != 'labware_move':
                continue
            if receipt is not None and receipt.outcome == 'rejected':
                continue
            record = registrations.get(attempt.effect_id)
            if (receipt is None or receipt.outcome != 'completed' or record is None
                    or record.get('evidence_id') != receipt.evidence_id
                    or record.get('intent') != description.get('motion_intent')
                    or not stored or revision <= description['motion_intent']['position_revision']):
                reasons.append(attempt.effect_id)
        pending = self.repository.pending(device.device_id)
        reasons.extend(record['attempt']['effect_id'] for record in pending)
        return {'status': 'unknown' if reasons else status, 'basis': status,
                'scope': self.repository.scope(device.device_id),
                'pending_motion': [{'run_id': record['attempt']['run_id'], 'effect_id': record['attempt']['effect_id'],
                    'attempt_id': record['attempt']['attempt_id'], 'run_store': record['run_store'],
                    'status': record['outcome']} for record in pending],
                'configuration_revision': stored[0] if stored else device.configuration_revision,
                'revision': revision, 'last_confirmed': positions if stored and revision > 0 else None,
                'configured_initial': initial, 'current': None if reasons or not positions else positions,
                'unresolved_motion': list(dict.fromkeys(reasons))}


class WorkspaceProfileInteractor:
    """Validate program-local bindings/routes without knowing a vendor or device."""
    def validate(self, identity, plan, bindings, routes):
        from copy import deepcopy
        from culsma.pipeline.plan_nodes import PlanStepTree
        if type(identity) is not str or not identity.strip():
            raise ValueError('WORKSPACE_PROFILE_INVALID')
        steps = tuple(s for p in plan.plans for s in PlanStepTree.leaves(p.steps))
        allocations = {s.step_id for s in steps if s.op == 'AllocContainer'}
        if not isinstance(bindings, dict) or set(bindings) != allocations:
            raise ValueError('WORKSPACE_BINDINGS_MISMATCH')
        addresses = set()
        for address in bindings.values():
            if (not isinstance(address, dict) or set(address) != {'labware', 'well'}
                    or any(type(address[k]) is not str or not address[k] for k in ('labware', 'well'))):
                raise ValueError('WORKSPACE_PROFILE_INVALID')
            value = address['labware'], address['well']
            if value in addresses:
                raise ValueError('WORKSPACE_LOCATION_CONFLICT')
            addresses.add(value)
        scalar = {s.step_id for p in plan.plans for s in p.steps if s.op in {'Mutation', 'env_hold', 'agit', 'sep', 'frac'}}
        if not isinstance(routes, dict) or set(routes) - scalar:
            raise ValueError('WORKSPACE_ROUTE_INVALID')
        labware = {address[0] for address in addresses}
        for moves in routes.values():
            if not isinstance(moves, list) or not moves:
                raise ValueError('WORKSPACE_ROUTE_INVALID')
            for move in moves:
                if (not isinstance(move, dict) or set(move) != {'labware', 'destination'}
                        or any(type(move[k]) is not str or not move[k] for k in move)
                        or move['labware'] not in labware):
                    raise ValueError('WORKSPACE_ROUTE_INVALID')
        return {'schema': 'culsma_run_workspace_v1', 'id': identity,
                'bindings': deepcopy(bindings), 'routes': deepcopy(routes)}


from culsma_os.auth.interactors import AuthorizedInteractor
from .repositories.configuration import StationConfigurationRepository
from .models import ConfigurationError, StationConfigurationRequest


class StationConfigurationInteractor(AuthorizedInteractor):
    required_capability = 'configuration:drafts'

    def __init__(self, tokens, repository: StationConfigurationRepository, profiles, execution_factory=None):
        super().__init__(tokens)
        self.repository, self.profiles = repository, profiles
        self.execution_factory = execution_factory

    def perform(self, request):
        import hashlib
        import json
        import re
        from uuid import uuid4
        if not isinstance(request,StationConfigurationRequest):
            raise ConfigurationError('CONFIGURATION_REQUEST_INVALID')
        if request.action in {'execution_options', 'select_execution'}:
            return self.execution_selection(request)
        if request.action == 'import_layout':
            return self.import_layout(request)
        if request.action == 'profiles':
            return self.profiles.describe()
        if request.action == 'list':
            return {'drafts':[draft.as_dict() for draft in self.repository.list()]}
        if request.action not in {'create','get','save','validate','export','export_layout'}:
            raise ConfigurationError('CONFIGURATION_ACTION_UNSUPPORTED')
        if request.action != 'create' and (not isinstance(request.draft_id,str)
                or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',request.draft_id) is None):
            raise ConfigurationError('CONFIGURATION_ID_INVALID')
        if (request.action in {'save','validate','export','export_layout'} or (request.action == 'get' and request.revision is not None)) and (type(request.revision) is not int or request.revision < 1):
            raise ConfigurationError('CONFIGURATION_REVISION_REQUIRED')
        if request.action in {'create','save'}:
            if (not isinstance(request.title,str) or not 1 <= len(request.title.strip()) <= 120
                    or not isinstance(request.driver,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,100}',request.driver) is None
                    or not isinstance(request.configuration,dict)):
                raise ConfigurationError('CONFIGURATION_DRAFT_INVALID')
            try:
                encoded = json.dumps(request.configuration,sort_keys=True,separators=(',',':'),allow_nan=False)
            except (ValueError,TypeError,RecursionError):
                raise ConfigurationError('CONFIGURATION_JSON_INVALID') from None
            if len(encoded.encode()) > 1024 * 1024:
                raise ConfigurationError('CONFIGURATION_TOO_LARGE')
            value = {'title':request.title.strip(),'driver':request.driver,
                     'configuration':json.loads(encoded),'fingerprint':hashlib.sha256(encoded.encode()).hexdigest()}
            if request.action == 'create':
                return {'draft':self.repository.save(str(uuid4()),0,value).as_dict()}
            self.repository.get(request.draft_id)
            return {'draft':self.repository.save(request.draft_id,request.revision,value).as_dict()}
        record = self.repository.get(request.draft_id,request.revision).as_dict()
        if request.action == 'get':
            return {'draft':record}
        current = self.repository.get(request.draft_id)
        if current.revision != request.revision:
            raise ConfigurationError('CONFIGURATION_REVISION_CONFLICT','conflict')
        validation = self.profiles.validate(record['driver'],record['configuration'])
        result = {'draft_id':record['draft_id'],'revision':record['revision'],
                  'fingerprint':record['fingerprint'],'validation':validation,'activation':'not_applied'}
        if request.action in {'export','export_layout'}:
            if not validation['valid']:
                raise ConfigurationError('CONFIGURATION_EXPORT_INVALID')
            result['configuration'] = record['configuration']
        if request.action == 'export_layout':
            export = getattr(self.profiles, 'export_layout', None)
            try:
                artifact = export(record['driver'], record['configuration']) if callable(export) else None
            except ValueError as error:
                raise ConfigurationError(getattr(error, 'code', 'CONFIGURATION_LAYOUT_EXPORT_FAILED')) from error
            if artifact is None:
                raise ConfigurationError('CONFIGURATION_LAYOUT_EXPORT_UNAVAILABLE')
            result['layout_artifact'] = artifact
        return result


    def execution_selection(self, request):
        from types import SimpleNamespace
        from culsma_os.driver_framework.execution_mode import ExecutionSelectionInteractor, ExecutionSelection
        if not isinstance(request.draft_id, str) or type(request.revision) is not int or request.revision < 1:
            raise ConfigurationError('CONFIGURATION_REVISION_REQUIRED')
        record = self.repository.get(request.draft_id, request.revision).as_dict()
        try:
            if self.execution_factory is None:
                raise ConfigurationError('EXECUTION_SELECTION_PROVIDER_UNAVAILABLE')
            factory = self.execution_factory(record['driver'])
            choices = ExecutionSelectionInteractor()
            if request.action == 'execution_options':
                current = choices.selection(factory, SimpleNamespace(execution_selection=None), record['configuration'])
                return {'selected': current.as_record(),
                        'implementations': [v.describe() for v in choices.implementations(factory)]}
            selection = ExecutionSelection.from_record(request.configuration)
            if self.repository.get(request.draft_id).revision != request.revision:
                raise ConfigurationError('CONFIGURATION_REVISION_CONFLICT', 'conflict')
            current = choices.selection(factory, SimpleNamespace(execution_selection=None), record['configuration'])
            if selection == current:
                choices.select(factory, selection)
                return {'draft': record}
            configuration = choices.prepare_configuration(factory, record['configuration'], selection)
            return self.perform(StationConfigurationRequest('save', record['draft_id'], request.revision,
                                record['title'], record['driver'], configuration))
        except ConfigurationError:
            raise
        except ValueError as error:
            raise ConfigurationError(str(error)) from error


    def import_layout(self, request):
        import re
        if not isinstance(request.driver,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,100}',request.driver) is None:
            raise ConfigurationError('CONFIGURATION_DRIVER_INVALID')
        try:
            result = self.profiles.import_layout(request.driver,request.layout_source)
        except ValueError as error:
            raise ConfigurationError(getattr(error,'code','CONFIGURATION_LAYOUT_IMPORT_FAILED')) from error
        if result is None:
            raise ConfigurationError('CONFIGURATION_LAYOUT_IMPORT_UNAVAILABLE')
        return {'driver':request.driver,'import_report':result}


class ProgramBindingInteractor(AuthorizedInteractor):
    """Read-only review of exact saved configuration and source identities."""
    required_capability = 'configuration:drafts'
    validation_scope = 'Allocation coverage and static address checks only. Capacity, geometry, routes, live resources and execution constraints remain resident worker preflight responsibilities.'

    def __init__(self, tokens, repository: StationConfigurationRepository, profiles, programs):
        super().__init__(tokens)
        self.repository, self.profiles, self.programs = repository, profiles, programs

    def perform(self, request):
        import re
        from .models import ProgramBindingRequest
        if (not isinstance(request,ProgramBindingRequest)
                or not isinstance(request.draft_id,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',request.draft_id) is None
                or type(request.revision) is not int or request.revision < 1
                or not isinstance(request.program_id,str) or not request.program_id
                or not isinstance(request.snapshot_id,str) or re.fullmatch(r'[a-f0-9]{64}',request.snapshot_id) is None):
            raise ConfigurationError('CONFIGURATION_BINDING_REQUEST_INVALID')
        draft = self.repository.get(request.draft_id).as_dict()
        if draft['revision'] != request.revision:
            raise ConfigurationError('CONFIGURATION_REVISION_CONFLICT','conflict')
        program = self.programs.review(request.program_id,request.snapshot_id)
        validation = self.profiles.validate(draft['driver'],draft['configuration'])
        diagnostics = [{**item,'owner':'program'} for item in program['diagnostics']]
        diagnostics += [{**item,'owner':'configuration'} for item in validation['diagnostics']]
        rows = []
        if program['valid'] and validation['valid']:
            bindings = self.profiles.program_bindings(draft['driver'],draft['configuration'])
            rows, issues = self.compare(program['allocations'],bindings)
            diagnostics.extend(issues)
        # A concurrent save does not invalidate historical data, but must reject a current-review claim.
        if self.repository.get(request.draft_id).revision != request.revision:
            raise ConfigurationError('CONFIGURATION_REVISION_CONFLICT','conflict')
        return {'schema':'culsma_program_bindings_v1','draft_id':draft['draft_id'],'revision':draft['revision'],
                'fingerprint':draft['fingerprint'],'program_id':request.program_id,'snapshot_id':request.snapshot_id,
                'valid':program['valid'] and validation['valid'] and not any(d.get('severity','error')=='error' for d in diagnostics),
                'diagnostics':diagnostics,'bindings':rows,'scope':self.validation_scope,'activation':'not_applied'}

    def compare(self, allocations, bindings):
        if bindings is None:
            return [],[{'owner':'workspace','code':'CONFIGURATION_BINDINGS_UNAVAILABLE',
                        'message':'This driver does not expose offline program bindings'}]
        if (not isinstance(bindings,dict) or any(not isinstance(key,str) or not isinstance(value,dict)
                or set(value)!={'labware','well'} or any(not isinstance(v,str) or not v for v in value.values())
                for key,value in bindings.items())):
            raise ConfigurationError('CONFIGURATION_BINDINGS_RESPONSE_INVALID','bad_response')
        expected = {item['allocation_id']:item for item in allocations}
        used, rows, diagnostics = set(), [], []
        for identity in sorted(expected.keys() | bindings.keys()):
            allocation, address = expected.get(identity), bindings.get(identity)
            status = 'missing' if address is None else 'extra' if allocation is None else 'matched'
            if address is not None:
                physical = (address['labware'],address['well'])
                if physical in used:
                    status = 'duplicate'
                used.add(physical)
            rows.append({'allocation_id':identity,'name':allocation.get('name') if allocation else None,
                         'address':address,'status':status})
            if status != 'matched':
                diagnostics.append({'owner':'workspace','code':'CONFIGURATION_BINDING_'+status.upper(),
                                    'allocation_id':identity,'message':status.capitalize()+' allocation binding'})
        return rows,diagnostics


class ConfigurationDraftInteractor:
    def __init__(self, repository: StationConfigurationRepository, profiles):
        self.repository, self.profiles = repository, profiles

    def read_for_instrument_profiles(self, draft_id, revision):
        import re
        if (not isinstance(draft_id, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', draft_id) is None
                or type(revision) is not int or revision < 1):
            raise ConfigurationError('CONFIGURATION_REQUEST_INVALID')
        return self.repository.get(draft_id, revision).as_dict()

    def validated(self, draft_id, revision):
        import re
        if (not isinstance(draft_id,str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}',draft_id) is None
                or type(revision) is not int or revision < 1):
            raise ConfigurationError('CONFIGURATION_REQUEST_INVALID')
        draft = self.repository.get(draft_id).as_dict()
        if draft['revision'] != revision:
            raise ConfigurationError('CONFIGURATION_REVISION_CONFLICT','conflict')
        profile = next((p for p in self.profiles.describe()['profiles'] if p['driver'] == draft['driver']), None)
        if profile is not None and profile.get('activation_supported') is False:
            raise ConfigurationError('CONFIGURATION_OFFLINE_ONLY')
        if not self.profiles.validate(draft['driver'],draft['configuration'])['valid']:
            raise ConfigurationError('CONFIGURATION_ACTIVATION_INVALID')
        return draft




class WorkspacePlanningInteractor:
    """Deterministic allocation over driver-declared locations; never invent hardware."""
    def validate_catalogue(self, catalogue):
        if not isinstance(catalogue, dict) or catalogue.get('schema') != 'culsma_workspace_catalogue_v1':
            raise ValueError('SETUP_CATALOGUE_UNSUPPORTED')
        locations = catalogue.get('locations')
        if not isinstance(locations, list) or not locations or len(locations) > 4096:
            raise ValueError('SETUP_CATALOGUE_INVALID')
        seen = set()
        for item in locations:
            if (not isinstance(item, dict) or any(type(item.get(k)) is not str or not item[k] for k in ('labware', 'well'))
                    or type(item.get('capacity_uL')) not in (int, float)
                    or not isfinite(item['capacity_uL']) or item['capacity_uL'] <= 0
                    or not isinstance(item.get('kinds'), list) or not item['kinds']
                    or set(item['kinds']) - {'tube', 'well'}
                    or ('occupancy_group' in item and (type(item['occupancy_group']) is not str
                        or not item['occupancy_group']))):
                raise ValueError('SETUP_CATALOGUE_INVALID')
            key = item['labware'], item['well']
            if key in seen:
                raise ValueError('SETUP_LOCATION_DUPLICATE')
            seen.add(key)
        return deepcopy(locations)

    def compatible(self, demand, location):
        if location.get('available', True) is not True:
            return False
        # A generic language container imposes no tube/plate shape requirement.
        # Candidates still come exclusively from driver-declared liquid locations.
        if demand['kind'] != 'container' and demand['kind'] not in location['kinds']:
            return False
        if max(demand['capacity_uL'], demand.get('initial_volume_uL', 0)) > location['capacity_uL']:
            return False
        if 'processing_labware' in demand and location['labware'] not in demand['processing_labware']:
            return False
        if demand.get('carrier') is not None:
            return (location.get('geometry') == demand['geometry'] and location['well'] == demand['well'])
        return True

    def plan(self, demands, catalogue, preferences=None):
        locations = self.validate_catalogue(catalogue)
        order = {(p['labware'], p['well']): n for n, p in enumerate(locations)}
        preferences = {} if preferences is None else deepcopy(preferences)
        auxiliary = None
        if isinstance(preferences, dict) and 'counterbalance' in preferences:
            from culsma_os.device_manager.instruments.centrifuge.preparation.loading import CounterbalanceLoading
            auxiliary = CounterbalanceLoading.resolve_loading_resources(preferences.pop('counterbalance'), locations)
            water = auxiliary['water_source']
            counterplates = {auxiliary['plate'], *auxiliary.get('alternative_plates', {})}
            reserved = [row for row in locations if row['labware'] in counterplates
                        or (row['labware'] == water['labware'] and
                            (auxiliary['source_geometry'] or row['well'] == water['well']))]
            occupied = {(row['labware'], row['occupancy_group']) for row in reserved if row.get('occupancy_group')}
            locations = [row for row in locations if row not in reserved and (row['labware'], row.get('occupancy_group')) not in occupied]
        if not isinstance(preferences, dict) or set(preferences) - {'fixed', 'preferred'}:
            raise ValueError('SETUP_PREFERENCES_INVALID')
        ids = {d['allocation_id'] for d in demands}
        if len(ids) != len(demands):
            raise ValueError('SETUP_ALLOCATION_DUPLICATE')
        declared = catalogue.get('preferred_bindings', {})
        if not isinstance(declared, dict):
            raise ValueError('SETUP_PREFERENCES_INVALID')
        defaults = {key: deepcopy(value) for key, value in declared.items() if key in ids}
        for values in [*preferences.values(), defaults]:
            if not isinstance(values, dict) or set(values) - ids:
                raise ValueError('SETUP_PREFERENCES_INVALID')
            for address in values.values():
                if (not isinstance(address, dict) or set(address) != {'labware', 'well'}
                        or any(type(v) is not str or not v for v in address.values())):
                    raise ValueError('SETUP_PREFERENCES_INVALID')
        fixed = preferences.get('fixed', {})
        preferred = {**defaults, **preferences.get('preferred', {})}
        units = {}
        for demand in demands:
            key = demand.get('carrier') or demand['allocation_id']
            units.setdefault(key, []).append(demand)
        choices = []
        for group in units.values():
            # An entire semantic plate is one allocation unit; never scatter its wells.
            options = []
            if group[0].get('carrier'):
                for labware in sorted({p['labware'] for p in locations}):
                    rows = []
                    for demand in group:
                        candidate = next((p for p in locations if p['labware'] == labware and self.compatible(demand, p)), None)
                        if candidate is None:
                            break
                        rows.append(candidate)
                    if len(rows) == len(group):
                        options.append(rows)
            else:
                options = [[p] for p in locations if self.compatible(group[0], p)]
            options = [rows for rows in options if all(
                d['allocation_id'] not in fixed or fixed[d['allocation_id']] == {'labware': p['labware'], 'well': p['well']}
                for d, p in zip(group, rows))]
            options.sort(key=lambda rows: (
                -sum(preferred.get(d['allocation_id']) == {'labware': p['labware'], 'well': p['well']}
                     for d, p in zip(group, rows)),
                sum(p['capacity_uL'] - d['capacity_uL'] for d, p in zip(group, rows)
                    if d['kind'] == 'container'),
                tuple(order[p['labware'], p['well']] for p in rows)))
            if not options:
                raise self.explain_conflict('SETUP_NO_FEASIBLE_LOCATION', group, locations, fixed)
            choices.append((group, options))
        # Constrained units first, then stable input order; bounded complete search.
        choices.sort(key=lambda value: len(value[1]))
        budget = [10000]
        selected = self.assign(choices, 0, set(), {}, set(), budget)
        if selected is None:
            raise self.explain_conflict('SETUP_NO_FEASIBLE_LAYOUT', demands, locations, fixed)
        bindings, items = {}, []
        for demand in demands:
            location = selected[demand['allocation_id']]
            address = {'labware': location['labware'], 'well': location['well']}
            bindings[demand['allocation_id']] = address
            items.append({**deepcopy(demand), 'address': address, 'placement': deepcopy(location.get('placement', {})),
                          'model': location.get('model'), 'display': deepcopy(location.get('display', {})), 'selection': 'fixed' if demand['allocation_id'] in fixed else 'automatic',
                          'preferred_satisfied': demand['allocation_id'] not in preferred or preferred[demand['allocation_id']] == address})
        return {'bindings': bindings, 'items': items, 'candidates': deepcopy(locations),
                'loadout': self.loading_checklist(items) + (CounterbalanceLoading.describe_auxiliary_loadout(auxiliary) if auxiliary else []),
                **({'counterbalance': auxiliary} if auxiliary else {}),
                **({'layout': deepcopy(catalogue['layout'])} if catalogue.get('layout') is not None else {}),
                'supplies': deepcopy(catalogue.get('supplies', [])),
                **({'installed_fixtures': deepcopy(catalogue['installed_fixtures'])}
                   if catalogue.get('installed_fixtures') else {}),
                'scope': 'Declared layout and initial material only; not sensed inventory, calibration or collision proof'}

    def explain_conflict(self, code, demands, locations, fixed):
        """Describe declared constraints; never infer physical occupancy."""
        rows = []
        for demand in demands:
            address = fixed.get(demand['allocation_id'])
            candidates = [p for p in locations if self.compatible(demand, p)]
            rows.append({'allocation_id': demand['allocation_id'],
                'name': (f"{demand['carrier']} / {demand.get('well', '')}" if demand.get('carrier') else demand.get('name') or demand['allocation_id']),
                'fixed': deepcopy(address), 'required_capacity_uL': demand['capacity_uL'],
                'kind': demand['kind'], 'geometry': deepcopy(demand.get('geometry')),
                **({'processing_labware': demand['processing_labware']} if 'processing_labware' in demand else {}),
                'compatible_locations': [{'labware': p['labware'], 'well': p['well'],
                    'placement': deepcopy(p.get('placement', {}))} for p in candidates]})
        overlaps = {}
        for row in rows:
            if row['fixed']:
                key = (row['fixed']['labware'], row['fixed']['well'])
                overlaps.setdefault(key, []).append(row['name'])
        collisions = [(key, names) for key, names in overlaps.items() if len(names) > 1]
        if collisions:
            messages = []
            for key, names in collisions:
                location = next((p for p in locations if (p['labware'], p['well']) == key), {})
                placement = location.get('placement', {})
                label = f"track {placement['track']}, site {placement.get('site', '?')} ({key[0]} / {key[1]})" if placement.get('track') else f'{key[0]} / {key[1]}'
                messages.append(f"{', '.join(names)} are fixed to {label}")
            message = '; '.join(messages)
            action = 'Choose different positions or change a fixed placement to automatic.'
        elif code == 'SETUP_NO_FEASIBLE_LOCATION':
            message = '; '.join(f"{r['name']} requires {r['kind']} capacity {r['required_capacity_uL']} µL"
                + (f" and a location usable by all required processing steps ({', '.join(r['processing_labware']) or 'none'})"
                   if 'processing_labware' in r else '')
                + (f" at {r['fixed']['labware']} / {r['fixed']['well']}" if r['fixed'] else '') for r in rows)
            action = 'Check the selected position, declared availability, container capacity and plate geometry. Change the placement or configure compatible labware.'
        else:
            message = 'The declared positions cannot accommodate these items together: ' + ', '.join(r['name'] for r in rows)
            action = 'Free or configure compatible positions, or relax fixed placements. Wells from one plate must stay on that plate.'
        return WorkspacePlanningError(code, message + '. ' + action,
            [{'code': code, 'message': message, 'action': action, 'items': rows,
              'basis': 'declared_layout', 'physical_observation': False}])

    def loading_checklist(self, items):
        labware = {}
        for item in items:
            name = item['address']['labware']
            row = labware.setdefault(name, {'labware': name, 'model': item.get('model'),
                'placement': deepcopy(item.get('placement', {})), 'display': deepcopy(item.get('display', {})), 'containers': [],
                'instruction': 'Place or confirm this labware, then load the listed initial contents'})
            row['containers'].append({'name': item.get('name'), 'well': item['address']['well'],
                'volume_uL': item.get('initial_volume_uL', 0), 'contents': deepcopy(item.get('initial_contents', {}))})
        return list(labware.values())

    def assign(self, choices, index, occupied, selected, plates, budget):
        budget[0] -= 1
        if budget[0] < 0:
            raise ValueError('SETUP_SEARCH_LIMIT')
        if index == len(choices):
            return selected
        group, options = choices[index]
        for rows in options:
            # Multiple aspiration points can share a single physical liquid container.
            keys = {(p['labware'], p.get('occupancy_group', p['well'])) for p in rows}
            labware = {p['labware'] for p in rows}
            whole_plate = group[0].get('carrier') is not None
            if (len(keys) != len(rows) or keys & occupied or labware & plates
                    or whole_plate and any(name in labware for name, _ in occupied)):
                continue
            answer = self.assign(choices, index + 1, occupied | keys,
                {**selected, **{d['allocation_id']: p for d, p in zip(group, rows)}},
                plates | labware if whole_plate else plates, budget)
            if answer is not None:
                return answer
        return None


class ConfiguredLayoutInteractor:
    """Inspect the current host configuration through an offline driver read port."""
    def __init__(self, reader: ConfiguredLayoutReadPort | None, configuration, context):
        self.reader, self.configuration, self.context = reader, configuration, context
        self.cached = None
        self.cached_identity = None

    def execute(self):
        from copy import deepcopy
        import json
        self.configuration.verify(self.context)
        identity = self.configuration.fingerprint
        base = {'schema': 'culsma_configured_layout_v1', 'configuration_fingerprint': identity,
                'driver': self.context.driver_name, 'source': 'active_host_configuration',
                'hardware_observed': False}
        if self.reader is None:
            return {**base, 'status': 'unsupported', 'layout': None}
        if self.cached is None or self.cached_identity != identity:
            layout = self.reader.execute(self.context.config_path)
            if (not isinstance(layout, dict) or set(layout) != {'definition', 'configuration'}
                    or not isinstance(layout['definition'], dict) or not isinstance(layout['configuration'], dict)
                    or layout['definition'].get('schema') not in {'culsma_layout_v1', 'culsma_layout_instances_v1'}
                    or len(json.dumps(layout, allow_nan=False).encode()) > 1500000):
                raise ValueError('CONFIGURED_LAYOUT_RESPONSE_INVALID')
            self.configuration.verify(self.context)
            self.cached = deepcopy(layout)
            self.cached_identity = identity
        return {**base, 'status': 'available', 'layout': deepcopy(self.cached)}


import hashlib
import json
import re
from uuid import uuid4
from culsma_os.auth.interactors import AuthorizedInteractor
from culsma_os.driver_framework.models import LabwareEditorPort
from .models import LabwareRequest, ConfigurationError


class ResidentLabwareInteractor:
    def __init__(self, editor: LabwareEditorPort, configuration, context):
        self.editor, self.configuration, self.context = editor, configuration, context

    def execute(self, request):
        self.configuration.verify(self.context)
        if request.configuration_fingerprint != self.configuration.fingerprint:
            raise ValueError('HOST_CONFIGURATION_STALE')
        if request.action == 'labware-catalogue':
            result = {'catalogue': self.editor.catalogue(self.context.config_path)}
            self.validate_catalogue(result['catalogue'])
        elif request.action == 'labware-prepare':
            result = self.editor.prepare(self.context.config_path, request.labware_change)
            if (not isinstance(result, dict) or (not {'configuration','layout'} <= set(result) or set(result)-{'configuration','layout','impact'})
                    or not isinstance(result['configuration'], dict)
                    or not isinstance(result['layout'], dict)):
                raise ValueError('LABWARE_PREPARATION_INVALID')
            if ('impact' in result and (not isinstance(result['impact'],list) or len(result['impact'])>128
                    or any(not isinstance(v,str) or len(v)>1024 for v in result['impact']))):
                raise ValueError('LABWARE_PREPARATION_INVALID')
        else:
            raise ValueError('LABWARE_REQUEST_INVALID')
        self.configuration.verify(self.context)
        if len(json.dumps(result, allow_nan=False).encode()) > 2 * 1024 * 1024:
            raise ValueError('LABWARE_RESPONSE_TOO_LARGE')
        return {**result, 'driver': self.context.driver_name,
                'configuration_fingerprint': self.configuration.fingerprint}

    def validate_catalogue(self, value):
        if (not isinstance(value, dict) or value.get('schema') != 'culsma_labware_catalogue_v1'
                or not isinstance(value.get('models'), list) or len(value['models']) > 2048
                or not isinstance(value.get('targets'), list) or len(value['targets']) > 4096):
            raise ValueError('LABWARE_CATALOGUE_INVALID')
        models, targets = set(), set()
        for row in value['models']:
            if (not isinstance(row, dict) or any(not isinstance(row.get(k), str) or not row[k] for k in ('id','label','category'))
                    or row['id'] in models):
                raise ValueError('LABWARE_CATALOGUE_INVALID')
            models.add(row['id'])
        for row in value['targets']:
            if (not isinstance(row, dict) or any(not isinstance(row.get(k), str) or not row[k] for k in ('id','parent','site','label'))
                    or row['id'] in targets or not isinstance(row.get('models'), list)
                    or any(not isinstance(m, str) or m not in models for m in row['models'])
                    or not isinstance(row.get('occupants'), list) or any(not isinstance(v, str) for v in row['occupants'])
                    or row.get('reason') is not None and not isinstance(row['reason'], str)
                    or not isinstance(row.get('kind', 'labware'), str)
                    or row.get('kind', 'labware') not in {'carrier','labware'}):
                raise ValueError('LABWARE_CATALOGUE_INVALID')
            if row.get('kind') == 'carrier':
                self.validate_carrier_target(row, models)
            targets.add(row['id'])

    def validate_carrier_target(self, row, models):
        if (len(row['occupants']) != 1 or not isinstance(row.get('current_model'), str)
                or row.get('span') is not None and (type(row['span']) is not int or not 1 <= row['span'] <= 256)
                or not isinstance(row.get('contents'), list) or any(not isinstance(v,str) for v in row['contents'])
                or not isinstance(row.get('blocked_models'), list)):
            raise ValueError('LABWARE_CATALOGUE_INVALID')
        for choice in row['blocked_models']:
            if (not isinstance(choice,dict) or not isinstance(choice.get('id'),str) or choice['id'] not in models
                    or not isinstance(choice.get('reason'),str)):
                raise ValueError('LABWARE_CATALOGUE_INVALID')


class LabwareConfigurationInteractor(AuthorizedInteractor):
    required_capability = 'configuration:drafts'

    def __init__(self, tokens, repository, resident):
        super().__init__(tokens)
        self.repository, self.resident = repository, resident

    def perform(self, request):
        if (not isinstance(request, LabwareRequest) or request.action not in {'catalogue','prepare'}
                or not isinstance(request.expected_fingerprint, str)
                or re.fullmatch(r'[a-f0-9]{64}', request.expected_fingerprint) is None
                or request.action == 'catalogue' and request.change is not None
                or request.action == 'prepare' and (not isinstance(request.change, dict)
                    or set(request.change) - {'action','target','model','name'}
                    or not {'action','target'} <= set(request.change)
                    or any(not isinstance(v, str) or not 1 <= len(v) <= 256 for v in request.change.values()))):
            raise ConfigurationError('LABWARE_REQUEST_INVALID')
        try:
            result = self.resident.execute({'action': 'labware-' + request.action,
                'configuration_fingerprint': request.expected_fingerprint, 'labware_change': request.change})
        except OSError as error:
            raise ConfigurationError('LABWARE_HOST_UNAVAILABLE', 'unavailable') from error
        except ValueError as error:
            code = str(error)
            if re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', code) is None:
                code = 'LABWARE_CHANGE_REJECTED'
            raise ConfigurationError(code, 'conflict') from error
        if result.get('configuration_fingerprint') != request.expected_fingerprint:
            raise ConfigurationError('HOST_CONFIGURATION_STALE', 'conflict')
        if request.action == 'catalogue':
            return {'catalogue': result['catalogue'], 'configuration_fingerprint': request.expected_fingerprint}
        encoded = json.dumps(result['configuration'], sort_keys=True, separators=(',', ':'), allow_nan=False)
        if len(encoded.encode()) > 1024 * 1024:
            raise ConfigurationError('LABWARE_CONFIGURATION_TOO_LARGE')
        draft = self.repository.save(str(uuid4()), 0, {'title': 'Workstation layout change',
            'driver': result['driver'], 'configuration': json.loads(encoded),
            'fingerprint': hashlib.sha256(encoded.encode()).hexdigest()}).as_dict()
        return {'draft': {key: draft[key] for key in ('draft_id','revision','fingerprint','title','driver')},
                'layout': result['layout'], 'expected_fingerprint': request.expected_fingerprint,
                'activation': 'not_applied', 'physical_observation': False, 'impact': result.get('impact',[])}
