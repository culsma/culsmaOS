"""Single registry for the manual workspace entry points, including legacy codes."""
from enum import StrEnum

from ..models import DiagnosticDefinition, EvidenceBasis, OperationKind, Recovery


class WorkspaceCode(StrEnum):
    UPDATE_INVALID = 'WORKSPACE_UPDATE_INVALID'
    POSITIONS_INVALID = 'WORKSPACE_POSITIONS_INVALID'
    TIP_POSITIONS_INVALID = 'WORKSPACE_TIP_POSITIONS_INVALID'
    UPDATE_NOT_FOUND = 'WORKSPACE_UPDATE_NOT_FOUND'
    UPDATE_REQUEST_CONFLICT = 'WORKSPACE_UPDATE_REQUEST_CONFLICT'
    LABWARE_UNAVAILABLE = 'WORKSPACE_LABWARE_UNAVAILABLE'
    DESTINATION_UNAVAILABLE = 'WORKSPACE_DESTINATION_UNAVAILABLE'
    DESTINATION_OCCUPIED = 'WORKSPACE_DESTINATION_OCCUPIED'
    DOCK_INCOMPATIBLE = 'WORKSPACE_DOCK_INCOMPATIBLE'
    UPDATE_REQUIRES_STATION_STOCK = 'WORKSPACE_UPDATE_REQUIRES_STATION_STOCK'
    TIP_POSITIONS_UNAVAILABLE = 'WORKSPACE_TIP_POSITIONS_UNAVAILABLE'
    UPDATE_HOST_UNAVAILABLE = 'WORKSPACE_UPDATE_HOST_UNAVAILABLE'
    UPDATE_REJECTED = 'WORKSPACE_UPDATE_REJECTED'
    DEVICE_UNAVAILABLE = 'WORKSPACE_DEVICE_UNAVAILABLE'


class WorkspaceDefinitions:
    @staticmethod
    def entries():
        write = (OperationKind.STATE_UPDATE,)
        read = (OperationKind.STATE_READ,)
        both = write + read
        state = EvidenceBasis.DECLARED_STATE
        geometry = EvidenceBasis.INSTALLED_GEOMETRY
        correct, review = Recovery.CORRECT_INPUT, Recovery.REVIEW_STATE
        c = WorkspaceCode
        rows = (
            (c.UPDATE_INVALID, both, state, correct),
            (c.POSITIONS_INVALID, write, state, correct),
            (c.TIP_POSITIONS_INVALID, write, state, correct),
            (c.UPDATE_NOT_FOUND, read, state, correct),
            (c.UPDATE_REQUEST_CONFLICT, write, state, review),
            (c.LABWARE_UNAVAILABLE, write, geometry, correct),
            (c.DESTINATION_UNAVAILABLE, write, geometry, correct),
            (c.DESTINATION_OCCUPIED, write, state, review),
            (c.DOCK_INCOMPATIBLE, write, geometry, correct),
            (c.UPDATE_REQUIRES_STATION_STOCK, write, state, review),
            (c.TIP_POSITIONS_UNAVAILABLE, write, geometry, correct),
            (c.UPDATE_HOST_UNAVAILABLE, both, EvidenceBasis.TRANSPORT_OBSERVATION, Recovery.CHECK_CONNECTION),
            (c.UPDATE_REJECTED, both, state, review),
            (c.DEVICE_UNAVAILABLE, both, state, review),
        )
        positions = (('resource_id', 'str'), ('requested', 'positions'),
                     ('installed', 'positions'), ('rack_installed', 'bool'))
        return tuple(DiagnosticDefinition('os', code.value, 'workspace_manager', operations,
                     basis, (recovery,), positions if code is c.TIP_POSITIONS_UNAVAILABLE else ())
                     for code, operations, basis, recovery in rows)
