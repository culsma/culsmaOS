from types import SimpleNamespace
import pytest
from culsma_os.device_manager.interactors import DeviceInteractor

def test_configure_only_seeds_station_scoped_stock():
    from unittest.mock import Mock
    from culsma_os.workspace_manager.state.consumables import LoadedConsumables

    snapshot = SimpleNamespace(simulation_scope='run', mode='simulation',
                               consumable_capacities={'tips': 2}, consumable_positions={'tips': ['1', '2']})
    stock = Mock()
    loads = LoadedConsumables(lambda _: snapshot, None, stock=stock)
    loads.configure('robot')
    stock.configure.assert_not_called()
    assert loads.current_loads('robot') == ({}, {'tips': 0})
    stock.current.assert_not_called()
    snapshot.simulation_scope = 'station'
    loads.configure('robot')
    stock.configure.assert_called_once_with('robot', 'simulation', {'tips': 2}, {'tips': ['1', '2']})


def test_simulated_tip_replacement_does_not_change_physical_stock():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from culsma_os.workspace_manager.state.consumables import LoadedConsumables
    device = SimpleNamespace(get=lambda _: SimpleNamespace(mode='physical', consumable_capacities={'tips': 10}))
    evidence = Mock(); evidence.known_consumption.return_value = {'tips': 2}
    loads = Mock()
    loads.records.return_value = [{'status': 'applied', 'resource_id': 'tips', 'positions': ['1'], 'baseline': 20},
                                 {'status': 'applying'}]
    stock = LoadedConsumables(device.get, evidence, loads)
    assert stock.capacities('hamilton') == {'tips': 10}
    assert stock.current_consumption('hamilton') == {'tips': 2}
    stock.require('hamilton', {'tips': 8})
    with pytest.raises(ValueError, match='OS_CONSUMABLES_INSUFFICIENT'):
        stock.require('hamilton', {'tips': 9})
    assert stock.active_loads('hamilton') == {}  # Simulation declarations never become physical stock.


def test_restore_after_tip_rack_change_uses_current_driver_session():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from culsma_os.workspace_manager.state.consumables import LoadedConsumables
    previous = SimpleNamespace(device_id='hamilton', mode='simulation', consumable_capacities={'B4': 96})
    current = SimpleNamespace(device_id='hamilton', mode='physical', consumable_capacities={'B5': 8})
    device = DeviceInteractor(SimpleNamespace(get=lambda _: previous), None, current)
    evidence = Mock()
    evidence.known_consumption.return_value = {'B4': 10, 'B5': 2}
    stock = LoadedConsumables(device.get, evidence)
    assert device.get('hamilton') is current
    with pytest.raises(KeyError):
        device.get('previous-device')
    assert DeviceInteractor.restore_supply_loads(Mock(), stock.current_loads('hamilton')) == {'B5': 2}
    evidence.known_consumption.assert_called_once_with('hamilton', mode='physical')
    assert stock.capacities('hamilton') == {'B5': 8}


def test_consumable_history_uses_session_mode_and_run_scope():
    from unittest.mock import Mock
    from culsma_os.workspace_manager.state.consumables import LoadedConsumables
    evidence = Mock()
    snapshot = SimpleNamespace(device_id='robot',mode='physical')
    stock = LoadedConsumables(DeviceInteractor(None, None, snapshot).get,evidence)
    stock.position_history('robot')
    evidence.consumable_position_history.assert_called_once_with('robot','physical')
    snapshot.mode='simulation'; stock.simulation_run_id='run'
    stock.position_history('robot')
    evidence.consumable_position_history.assert_called_with('robot','simulation','run')
