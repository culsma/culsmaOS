"""Operator declarations update station facts; they never dispatch hardware."""
from datetime import datetime, timezone
import re

from culsma_os.auth.interactors import AuthorizedInteractor
from culsma_os.workspace_manager.models import ConfigurationError


class WorkspaceStateUpdateInteractor:
    def __init__(self, positions, loads, inventory, guard, snapshot, require_idle):
        self.positions, self.loads, self.inventory = positions, loads, inventory
        self.guard, self.snapshot, self.require_idle = guard, snapshot, require_idle

    @staticmethod
    def validate_request(request):
        if not isinstance(request, dict):
            raise ValueError('WORKSPACE_UPDATE_INVALID')
        action = request.get('action')
        if action == 'read' and set(request) == {'action'}:
            return
        if (action == 'status' and set(request) == {'action', 'request_id'}
                and isinstance(request['request_id'], str) and request['request_id']):
            return
        if (action != 'update' or set(request) not in (
                {'action', 'request_id', 'labware_positions'},
                {'action', 'request_id', 'resource_id', 'available_positions'})
                or not isinstance(request.get('request_id'), str)
                or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request['request_id']) is None):
            raise ValueError('WORKSPACE_UPDATE_INVALID')
        if 'labware_positions' in request:
            values = request['labware_positions']
            if not isinstance(values, dict) or not values or any(
                    not isinstance(k, str) or not k or not isinstance(v, str) or not v for k, v in values.items()):
                raise ValueError('WORKSPACE_POSITIONS_INVALID')
        else:
            values = request['available_positions']
            if (not isinstance(request['resource_id'], str) or not request['resource_id']
                    or not isinstance(values, list) or any(not isinstance(p, str) or not p for p in values)
                    or len(values) != len(set(values))):
                raise ValueError('WORKSPACE_TIP_POSITIONS_INVALID')

    def current_positions(self):
        stored = self.positions.get(self.snapshot.device_id)
        return (stored[1], stored[2]) if stored else (0, dict(self.snapshot.motion_capabilities.get('initial_locations', {})))

    def receipt(self, request_id):
        return self.positions.manual_update(request_id) or self.loads.get(request_id)

    def describe(self):
        """Publish editable choices and recorded counts without opening a device."""
        revision, positions = self.current_positions()
        caps = self.snapshot.motion_capabilities
        loads = [r for r in self.loads.records(self.snapshot.device_id)
                 if r.get('mode', 'simulation') == self.snapshot.mode]
        active = {r['resource_id']: r for r in loads if r['status'] == 'applied'}
        totals = self.inventory.usage(self.snapshot.device_id, mode=self.snapshot.mode)
        reason = None
        try:
            self.require_idle()
        except ValueError as error:
            reason = str(error)
        supplies = {}
        for resource, choices in self.snapshot.consumable_positions.items():
            load = active.get(resource)
            used = totals.get(resource, 0) - (load['baseline'] if load else 0)
            capacity = len(load['positions'] if load else choices)
            supplies[resource] = {'position_choices': list(choices), 'current_load': load,
                'available_count': capacity - used if reason is None and self.snapshot.simulation_scope != 'run' and 0 <= used <= capacity else None,
                'used_count': used, 'history': [r for r in loads if r['resource_id'] == resource]}
        destinations = caps.get('destinations', [])
        movable = caps.get('movable_labware', [])
        position_choices = {name: [location for location in destinations
            if not any(other != name and current == location for other, current in positions.items())
            and (location not in caps.get('docks', {}) or name in caps['docks'][location]['labware'])]
            for name in movable}
        return {'device_id': self.snapshot.device_id, 'mode': self.snapshot.mode,
                'revision': revision, 'positions': positions, 'destinations': destinations,
                'movable_labware': movable, 'position_choices': position_choices,
                'consumable_positions': self.snapshot.consumable_positions, 'supplies': supplies,
                'stock_editable': self.snapshot.simulation_scope != 'run',
                'editable': reason is None, 'reason': reason, 'loads': loads,
                'position_updates': self.positions.manual_updates(self.snapshot.device_id),
                'source': 'os_records', 'hardware_observed': False}

    def execute(self, request, origin):
        self.validate_request(request)
        if request['action'] == 'read':
            return self.describe()
        with self.guard.guard():
            old = self.receipt(request['request_id'])
            if request['action'] == 'status':
                if old is None:
                    raise ValueError('WORKSPACE_UPDATE_NOT_FOUND')
                return old
            if old is not None:
                if (old.get('payload') != request or old.get('origin') != origin
                        or old.get('device_id') != self.snapshot.device_id
                        or old.get('mode', 'simulation') != self.snapshot.mode):
                    raise ValueError('WORKSPACE_UPDATE_REQUEST_CONFLICT')
                return old
            self.require_idle()
            record = {'request_id': request['request_id'], 'payload': request, 'origin': origin,
                      'device_id': self.snapshot.device_id, 'mode': self.snapshot.mode,
                      'source': 'operator_declaration', 'hardware_observed': False, 'status': 'applied',
                      'recorded_at': datetime.now(timezone.utc).isoformat()}
            if 'labware_positions' in request:
                return self.update_positions(record)
            return self.update_supply(record)

    def update_positions(self, record):
        revision, before = self.current_positions()
        changes = record['payload']['labware_positions']
        caps = self.snapshot.motion_capabilities
        if not set(changes) <= set(caps.get('movable_labware', [])):
            raise ValueError('WORKSPACE_LABWARE_UNAVAILABLE')
        after = {**before, **changes}
        if any(location not in caps.get('destinations', []) for location in changes.values()):
            raise ValueError('WORKSPACE_DESTINATION_UNAVAILABLE')
        if len(set(after.values())) != len(after):
            raise ValueError('WORKSPACE_DESTINATION_OCCUPIED')
        for labware, location in changes.items():
            dock = caps.get('docks', {}).get(location)
            if dock is not None and labware not in dock['labware']:
                raise ValueError('WORKSPACE_DOCK_INCOMPATIBLE')
        record = {**record, 'before': before, 'positions': after, 'revision': revision + 1}
        self.positions.update_manual(self.snapshot.device_id, self.snapshot.configuration_revision,
                                     before, revision, after, record)
        return record

    def update_supply(self, record):
        request = record['payload']
        resource, positions = request['resource_id'], request['available_positions']
        if self.snapshot.simulation_scope == 'run':
            raise ValueError('WORKSPACE_UPDATE_REQUIRES_STATION_STOCK')
        choices = self.snapshot.consumable_positions
        if resource not in choices or not set(positions) <= set(choices[resource]):
            raise ValueError('WORKSPACE_TIP_POSITIONS_UNAVAILABLE')
        baseline = self.inventory.usage(self.snapshot.device_id, mode=self.snapshot.mode).get(resource, 0)
        # The operator declares the available fresh positions now. Old receipts remain immutable.
        record = {**record, 'resource_id': resource, 'positions': positions, 'baseline': baseline,
                  'physical_observation': self.snapshot.mode == 'physical', 'receipt': None}
        self.loads.insert(record)
        return record


class ConsoleWorkspaceStateInteractor(AuthorizedInteractor):
    required_capability = 'configuration:activate'

    def __init__(self, tokens, resident):
        super().__init__(tokens)
        self.resident = resident

    def perform_authorized(self, caller, request):
        try:
            WorkspaceStateUpdateInteractor.validate_request(request)
            return self.resident.execute({'action': 'workspace-state', 'workspace_state_request': request,
                                          'workspace_state_origin': caller.subject})
        except OSError as error:
            raise ConfigurationError('WORKSPACE_UPDATE_HOST_UNAVAILABLE', 'unavailable') from error
        except ValueError as error:
            code = str(error)
            raise ConfigurationError(code if re.fullmatch(r'[A-Z][A-Z0-9_]{0,79}', code)
                                     else 'WORKSPACE_UPDATE_REJECTED', 'conflict') from error


class ResidentWorkspaceStateInteractor:
    """Use the resident's selected station and mode; open no device connection."""
    def __init__(self, context, devices, guard, snapshot_reader=None):
        self.context, self.devices, self.guard, self.snapshot_reader = context, devices, guard, snapshot_reader

    def execute(self, request, origin, require_idle):
        from contextlib import ExitStack
        from culsma_os.storage import DatabaseConnection
        from culsma_os.resource_manager.repository import SqliteSupplyLoadRepository, SqliteInventoryUsageRepository
        from .positions_repository import SqliteLabwarePositionRepository
        from .storage import StationPathInteractor
        if self.snapshot_reader is not None:
            snapshot = self.snapshot_reader.execute(self.context.config_path)
        else:
            with self.devices.snapshot, self.devices.station_snapshot:
                snapshots = self.devices.repository.snapshots()
            if len(snapshots) != 1:
                raise ValueError('WORKSPACE_DEVICE_UNAVAILABLE')
            snapshot = snapshots[0]
        station = StationPathInteractor().database_path(self.context)
        path = self.devices.workspace_snapshot.path if self.devices.workspace_snapshot is not None else station
        with ExitStack() as stack:
            inventory_connection = DatabaseConnection(station).open()
            stack.callback(inventory_connection.close)
            position_connection = DatabaseConnection(path).open()
            stack.callback(position_connection.close)
            return WorkspaceStateUpdateInteractor(
                SqliteLabwarePositionRepository(position_connection), SqliteSupplyLoadRepository(inventory_connection),
                SqliteInventoryUsageRepository(inventory_connection), self.guard, snapshot, require_idle).execute(request, origin)
