from types import SimpleNamespace

import pytest

from culsma_os.program_manager.placement.address_bindings import WorkspaceAddressBindings


def test_standalone_well_uses_configured_carrier_geometry():
    space = WorkspaceAddressBindings(None, {}, {}, {'plate': (8, 12)})
    assert space.binding_geometry(SimpleNamespace(args={}), 'plate', {}) == (8, 12)


def test_standalone_well_requires_known_configured_geometry():
    space = WorkspaceAddressBindings(None, {}, {})
    with pytest.raises(ValueError, match='WORKSPACE_PLATE_GEOMETRY_REQUIRED'):
        space.binding_geometry(SimpleNamespace(args={}), 'plate', {})


@pytest.mark.parametrize('args,metadata', [
    ({'carrier_rows': {'kind': 'IRQuantity', 'value': 8, 'unit': None}}, {}),
    ({}, {'plate_ref': {'id': 'declared-plate'}}),
])
def test_incomplete_declared_plate_geometry_is_not_replaced(args, metadata):
    space = WorkspaceAddressBindings(None, {}, {}, {'plate': (8, 12)})
    with pytest.raises(ValueError, match='WORKSPACE_PLATE_GEOMETRY_REQUIRED'):
        space.binding_geometry(SimpleNamespace(args=args), 'plate', metadata)


def test_saved_tube_cannot_be_reused_at_same_address_after_role_change():
    import sqlite3
    from culsma_os.program_manager.repositories.address_bindings import SqliteSpaceRepository
    from culsma_os.system.layout.catalogue import SystemLayout
    from culsma_os.system.layout.models import LayoutPosition, WorkspaceAddress
    address = WorkspaceAddress('slot', 'A1')
    tube = LayoutPosition(address, 2000, labware_kind='tube', kinds=('tube',))
    plate = LayoutPosition(address, 2000, labware_kind='plate', kinds=('well',))
    conn = sqlite3.connect(':memory:')
    try:
        repo = SqliteSpaceRepository(conn)
        space = WorkspaceAddressBindings(repo, {'a':address}, SystemLayout((tube,)))
        state = {'containers': {'sample': {'metadata': {
            'kind':'tube', 'capacity_uL':2000, 'allocation_step_id':'a'}}}}
        saved = space.bind('run', state)
        assert repo.get('run').bindings[0].container_kind == 'tube'
        space.validate_snapshot('run', saved.revision)
        changed = WorkspaceAddressBindings(repo, {'a':address}, SystemLayout((plate,)))
        with pytest.raises(ValueError, match='WORKSPACE_CONTAINER_KIND_UNSUPPORTED'):
            changed.validate_snapshot('run', saved.revision)
        with pytest.raises(ValueError, match='WORKSPACE_CONTAINER_KIND_UNSUPPORTED'):
            changed.preview('run', state)
    finally:
        conn.close()
