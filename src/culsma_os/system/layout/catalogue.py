"""One system-owned index of configured liquid addresses, independent of live state."""
from math import isfinite
from types import MappingProxyType

from .models import LayoutPosition, WorkspaceAddress
from .ports import LayoutPort


class SystemLayout:
    def __init__(self, positions: tuple[LayoutPosition, ...]):
        index = {}
        for position in positions:
            self.validate(position)
            if position.address in index:
                raise ValueError('SETUP_LOCATION_DUPLICATE')
            index[position.address] = position
        self._positions = MappingProxyType(index)

    def allocate(self, demands, locations, preferences, *, column_first=False):
        from .position_allocation import PositionAllocation
        return PositionAllocation(self).allocate(demands, locations, preferences, column_first=column_first)

    def matches(self, other: 'SystemLayout') -> bool:
        return self._positions == other._positions

    def describe(self) -> tuple[LayoutPosition, ...]:
        return tuple(self._positions.values())

    def resolve(self, address: WorkspaceAddress) -> LayoutPosition:
        try:
            return self._positions[address]
        except KeyError:
            raise ValueError('WORKSPACE_ADDRESS_UNCONFIGURED') from None

    @classmethod
    def from_driver(cls, driver: LayoutPort, catalogue, capacities, geometries):
        if callable(getattr(driver, 'describe_layout', None)):
            return cls(driver.describe_layout())
        # Older loading catalogues can still declare typed locations. Volume and
        # row/column counts alone cannot distinguish a tube rack from a plate.
        if catalogue is not None:
            return cls.from_catalogue(catalogue)
        if capacities:
            raise ValueError('SETUP_CATALOGUE_INVALID: driver must declare liquid position kinds')
        return cls(())

    @classmethod
    def from_catalogue(cls, catalogue):
        if not isinstance(catalogue, dict) or catalogue.get('schema') != 'culsma_workspace_catalogue_v1':
            raise ValueError('SETUP_CATALOGUE_UNSUPPORTED')
        locations = catalogue.get('locations')
        if not isinstance(locations, list) or len(locations) > 4096:
            raise ValueError('SETUP_CATALOGUE_INVALID')
        return cls(tuple(cls.read_position(item) for item in locations))

    @staticmethod
    def read_position(item):
        if not isinstance(item, dict) or not isinstance(item.get('kinds'), list) or not item['kinds']:
            raise ValueError('SETUP_CATALOGUE_INVALID')
        placement = item.get('placement') or {}
        display = item.get('display') or {}
        geometry = item.get('geometry')
        if (not isinstance(placement, dict) or not isinstance(display, dict)
                or (geometry is not None and not isinstance(geometry, (tuple, list)))):
            raise ValueError('SETUP_CATALOGUE_INVALID')
        kind = item.get('labware_kind', display.get('kind'))
        if display.get('kind', kind) != kind:
            raise ValueError('SETUP_CATALOGUE_INVALID: conflicting labware roles')
        return LayoutPosition(WorkspaceAddress(item.get('labware'), item.get('well')),
                              item.get('capacity_uL'), item.get('model'), kind,
                              tuple(item['kinds']), tuple(geometry) if geometry is not None else None,
                              placement.get('carrier'), placement.get('site'), item.get('occupancy_group'))

    @staticmethod
    def validate(position):
        if (not isinstance(position, LayoutPosition) or not isinstance(position.address, WorkspaceAddress)
                or any(type(v) is not str or not v for v in (position.address.labware, position.address.well))
                or type(position.capacity_uL) not in (int, float)
                or not isfinite(position.capacity_uL) or position.capacity_uL <= 0
                or (position.geometry is not None and (
                    not isinstance(position.geometry, tuple) or len(position.geometry) != 2
                    or any(type(n) is not int or n <= 0 for n in position.geometry)))
                or not isinstance(position.kinds, tuple) or not position.kinds
                or any(k not in ('tube', 'well') for k in position.kinds)
                or (position.occupancy_group is not None and
                    (not isinstance(position.occupancy_group, str) or not position.occupancy_group))):
            raise ValueError('SETUP_CATALOGUE_INVALID')
        if ((position.labware_kind == 'plate' and 'tube' in position.kinds)
                or (position.labware_kind in ('tube', 'tube_rack', 'reservoir') and 'well' in position.kinds)
                or position.labware_kind == 'tips'):
            raise ValueError('SETUP_CATALOGUE_INVALID: incompatible labware and position kinds')
