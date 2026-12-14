"""Operator declarations update station facts; they never dispatch hardware."""
from dataclasses import dataclass
from datetime import datetime, timezone
import re

from culsma_os.diagnostics.definitions.workspace import WorkspaceCode
from culsma_os.diagnostics.models import DiagnosticContext
from culsma_os.diagnostics.reporting import DiagnosticReporter
from .ownership import StateScope


@dataclass(frozen=True)
class InstalledRackPositions:
    resource_id: str
    positions: tuple[str, ...] | None

    @classmethod
    def from_snapshot(cls, snapshot, resource_id):
        choices = snapshot.consumable_positions.get(resource_id)
        return cls(resource_id, None if choices is None else tuple(choices))

    def validate_positions(self, positions, context):
        if self.positions is None or not set(positions).issubset(self.positions):
            raise DiagnosticReporter().error(WorkspaceCode.TIP_POSITIONS_UNAVAILABLE,
                context=context, facts=dict(resource_id=self.resource_id, requested=tuple(positions),
                    installed=self.positions or (), rack_installed=self.positions is not None))


class ManualWorkspaceUpdate:
    def __init__(self, positions, loads, state, guard, snapshot, require_idle):
        self.positions, self.loads, self.state = positions, loads, state
        self.guard, self.snapshot, self.require_idle = guard, snapshot, require_idle

    @staticmethod
    def validate_request(request):
        context = DiagnosticContext.workspace(request)
        if not isinstance(request, dict):
            raise DiagnosticReporter().error(WorkspaceCode.UPDATE_INVALID, context=context)
        action = request.get('action')
        if (action != 'update' or set(request) not in (
                {'action', 'request_id', 'labware_positions'},
                {'action', 'request_id', 'resource_id', 'available_positions'})
                or not isinstance(request.get('request_id'), str)
                or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request['request_id']) is None):
            raise DiagnosticReporter().error(WorkspaceCode.UPDATE_INVALID, context=context)
        if 'labware_positions' in request:
            values = request['labware_positions']
            if not isinstance(values, dict) or not values or any(
                    not isinstance(k, str) or not k or not isinstance(v, str) or not v for k, v in values.items()):
                raise DiagnosticReporter().error(WorkspaceCode.POSITIONS_INVALID, context=context)
        else:
            values = request['available_positions']
            if (not isinstance(request['resource_id'], str) or not request['resource_id']
                    or not isinstance(values, list) or any(not isinstance(p, str) or not p for p in values)
                    or len(values) != len(set(values))):
                raise DiagnosticReporter().error(WorkspaceCode.TIP_POSITIONS_INVALID, context=context)

    def receipt(self, request_id):
        return self.positions.manual_update(request_id) or self.loads.get(request_id)

    def execute(self, request, origin):
        context = DiagnosticContext.workspace(request)
        self.validate_request(request)
        with self.guard.guard():
            old = self.receipt(request['request_id'])
            if old is not None:
                if (old.get('payload') != request or old.get('origin') != origin
                        or not StateScope.matches_update(old, self.snapshot)):
                    raise DiagnosticReporter().error(WorkspaceCode.UPDATE_REQUEST_CONFLICT, context=context)
                return old
            self.require_idle()
            record = {'request_id': request['request_id'], 'payload': request, 'origin': origin,
                      'system_id': self.state.store.scope.system_id,
                      'device_id': self.snapshot.device_id, 'mode': self.snapshot.mode,
                      'source': 'operator_declaration', 'hardware_observed': False, 'status': 'applied',
                      'recorded_at': datetime.now(timezone.utc).isoformat()}
            if 'labware_positions' in request:
                return self.update_positions(record)
            return self.update_supply(record)

    def update_positions(self, record):
        placement = self.state.for_update(self.snapshot)['positions']
        revision, before = placement['revision'], placement['current'] or {}
        context = DiagnosticContext.workspace(record['payload'])
        changes = record['payload']['labware_positions']
        caps = self.snapshot.motion_capabilities
        if not set(changes) <= set(caps.get('movable_labware', [])):
            raise DiagnosticReporter().error(WorkspaceCode.LABWARE_UNAVAILABLE, context=context)
        after = {**before, **changes}
        if any(location not in caps.get('destinations', []) for location in changes.values()):
            raise DiagnosticReporter().error(WorkspaceCode.DESTINATION_UNAVAILABLE, context=context)
        if len(set(after.values())) != len(after):
            raise DiagnosticReporter().error(WorkspaceCode.DESTINATION_OCCUPIED, context=context)
        for labware, location in changes.items():
            dock = caps.get('docks', {}).get(location)
            if dock is not None and labware not in dock['labware']:
                raise DiagnosticReporter().error(WorkspaceCode.DOCK_INCOMPATIBLE, context=context)
        record = {**record, 'before': before, 'positions': after, 'revision': revision + 1}
        self.positions.update_manual(self.snapshot.device_id, self.snapshot.configuration_revision,
                                     before, revision, after, record)
        return record

    def update_supply(self, record):
        request = record['payload']
        context = DiagnosticContext.workspace(request)
        resource, positions = request['resource_id'], request['available_positions']
        if not StateScope.station_stock(self.snapshot):
            raise DiagnosticReporter().error(WorkspaceCode.UPDATE_REQUIRES_STATION_STOCK, context=context)
        InstalledRackPositions.from_snapshot(self.snapshot, resource).validate_positions(positions, context)
        state = self.state.for_update(self.snapshot, stock=True)
        baseline = state['consumables'][resource]['accounted_consumption']
        # The operator declares the available fresh positions now. Old receipts remain immutable.
        record = {**record, 'status': 'applied', 'resource_id': resource, 'positions': positions, 'baseline': baseline,
                  'physical_observation': self.snapshot.mode == 'physical', 'receipt': None}
        prior = state.get('unposted', {}).get(resource)
        if prior:
            record['prior_pending'] = prior
        self.loads.insert(record)
        return record
