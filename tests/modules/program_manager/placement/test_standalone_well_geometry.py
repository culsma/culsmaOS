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
