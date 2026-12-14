"""Device layout constraints shared by run planning and operation preparation."""
from copy import deepcopy

from .models import CarrierRef


class DevicePlacement:
    def __init__(self, snapshot, *, positions, require_known):
        self.snapshot = deepcopy(snapshot)
        self.capabilities = self.snapshot.motion_capabilities
        self.positions = positions
        self.require_known = require_known

    def require_route(self, labware, destination, current):
        """Check a configured route against the projected positions before creating an intent."""
        if (labware not in self.capabilities.get("movable_labware", ())
                or labware not in current or destination not in self.capabilities.get("destinations", ())):
            raise ValueError("MOTION_ROUTE_UNSUPPORTED")
        dock = self.capabilities.get("docks", {}).get(destination)
        if dock is not None and labware not in dock["labware"]:
            raise ValueError("MOTION_DOCK_INCOMPATIBLE")
        if destination in current.values():
            raise ValueError("MOTION_DESTINATION_OCCUPIED")

    def round_routes(self, bindings, labwares, module, positions=None):
        """Check each plate can visit and leave the same empty processing dock."""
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
