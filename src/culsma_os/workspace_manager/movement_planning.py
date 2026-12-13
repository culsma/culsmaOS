"""Project movements against observed positions without changing the workstation."""
from copy import deepcopy


class MovementPlanner:
    def __init__(self, space, snapshot, *, positions, require_known):
        self.space = space
        self.snapshot = deepcopy(snapshot)
        self.capabilities = self.snapshot.motion_capabilities
        self.positions = positions
        self.require_known = require_known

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

    def routes_for_step(self, run_id, step_id):
        """Use the frozen run routes even if they explicitly specify no moves."""
        routes = self.space.routes(run_id, self.capabilities.get("before_steps", {}))
        return tuple(deepcopy(routes.get(step_id, ())))

    def route_intents(self, pending, allocations, positions, revision, start=0):
        run_id = self.space.scope_for_effect(pending)
        routes = self.routes_for_step(run_id, pending.prepared.runtime_step.step_id)
        return self.project_routes(pending, allocations, positions, revision, routes, start)

    def project_routes(self, pending, allocations, positions, revision, routes, start=0):
        """Project the uncompleted suffix of the same route selected for dispatch."""
        self.require_known()
        from culsma_os.workspace_manager.models import CarrierRef, LabwareMoveIntent
        layout = None
        intents = []
        current = deepcopy(positions)
        step = pending.prepared.runtime_step
        run_id = self.space.scope_for_effect(pending)
        remaining = routes[start:]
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
        from culsma_os.workspace_manager.models import CarrierRef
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

    def condition_release_intent(self, activation):
        from culsma_os.workspace_manager.models import CarrierRef, LabwareMoveIntent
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
