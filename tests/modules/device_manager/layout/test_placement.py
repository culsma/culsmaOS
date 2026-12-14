from types import SimpleNamespace
import pytest

from culsma_os.device_manager.layout.placement import DevicePlacement


def test_route_checks_use_frozen_device_constraints_and_projected_positions():
    caps = {'movable_labware': ['plate'], 'destinations': ['slot', 'module:heat'],
            'docks': {'module:heat': {'labware': ['other']}}}
    positions = {'plate': 'home'}
    placement = DevicePlacement(SimpleNamespace(motion_capabilities=caps),
                                positions=lambda: (1, positions), require_known=lambda: None)
    caps['docks']['module:heat']['labware'].append('plate')
    placement.require_route('plate', 'slot', positions)
    for destination, current, code in [
        ('missing', positions, 'MOTION_ROUTE_UNSUPPORTED'),
        ('slot', {'plate': 'home', 'other': 'slot'}, 'MOTION_DESTINATION_OCCUPIED'),
        ('module:heat', positions, 'MOTION_DOCK_INCOMPATIBLE'),
    ]:
        with pytest.raises(ValueError, match=code):
            placement.require_route('plate', destination, current)
    assert positions == {'plate': 'home'}
