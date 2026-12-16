"""Layout is independent of observed state and supplied through the same plugin port."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from culsma_os.system.layout.catalogue import SystemLayout
from culsma_os.system.layout.models import LayoutPosition, WorkspaceAddress


def test_system_layout_reads_one_declared_address_without_resolving_vendor_coordinates():
    address = WorkspaceAddress('assay', 'B5')
    position = LayoutPosition(address, 360, 'model', 'plate', ('well',), (8, 12), 'deck', '3')
    layout = SystemLayout.from_driver(SimpleNamespace(describe_layout=lambda: (position,)), None, {}, {})
    assert layout.describe() == (position,)
    assert layout.resolve(address) is position
    with pytest.raises(ValueError, match='WORKSPACE_ADDRESS_UNCONFIGURED'):
        layout.resolve(WorkspaceAddress('assay', 'A1'))
    with pytest.raises(ValueError, match='SETUP_LOCATION_DUPLICATE'):
        SystemLayout((position, replace(position, capacity_uL=200)))


@pytest.mark.parametrize('kind,kinds', [(None, []), ('plate', ['tube']), ('tube', ['well']), ('tips', ['well']),
                                         ('plate', []), ('tube', []), ('reservoir', ['well'])])
def test_conflicting_position_roles_rejected_in_online_and_offline_catalogues(kind, kinds):
    item = dict(labware='rack', well='A1', capacity_uL=2000, display={'kind': kind}, kinds=kinds)
    with pytest.raises(ValueError, match='SETUP_CATALOGUE_INVALID'):
        SystemLayout.from_catalogue(dict(schema='culsma_workspace_catalogue_v1', locations=[item]))
    with pytest.raises(ValueError, match='SETUP_CATALOGUE_INVALID'):
        SystemLayout((LayoutPosition(WorkspaceAddress('rack','A1'), 2000, labware_kind=kind, kinds=tuple(kinds)),))


def test_legacy_allocation_ids_cannot_override_the_physical_kind():
    item = dict(labware='rack', well='1', capacity_uL=2000, display={'kind':'plate'},
                kinds=['well'], bound_allocations=['alloc1'])
    pos = SystemLayout.from_catalogue(dict(schema='culsma_workspace_catalogue_v1',
                                          locations=[item])).describe()[0]
    assert not pos.accepts('tube')
    assert pos.accepts('well')
    assert pos.accepts('container')


def test_capacity_and_geometry_cannot_substitute_for_a_declared_role():
    capacities = {('carrier', 'A1'): 2000}
    with pytest.raises(ValueError, match='SETUP_CATALOGUE_INVALID'):
        SystemLayout.from_driver(SimpleNamespace(), None, capacities, {'carrier':(8,12)})
    catalogue = {'schema':'culsma_workspace_catalogue_v1', 'locations':[
        dict(labware='carrier', well='A1', capacity_uL=2000, kinds=['well'])]}
    layout = SystemLayout.from_driver(SimpleNamespace(), catalogue, capacities, {})
    assert not layout.describe()[0].accepts('tube')
    assert SystemLayout.from_driver(SimpleNamespace(), None, {}, {}).describe() == ()
