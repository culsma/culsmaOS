from types import SimpleNamespace
import pytest

def test_simulated_tip_replacement_does_not_change_physical_stock():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from culsma_os.workspace_manager.state.loading import LoadedConsumablesInteractor
    device = SimpleNamespace(get=lambda _: SimpleNamespace(mode='physical', consumable_capacities={'tips': 10}))
    evidence = Mock(); evidence.known_consumption.return_value = {'tips': 2}
    loads = Mock()
    loads.records.return_value = [{'status': 'applied', 'resource_id': 'tips', 'positions': ['1'], 'baseline': 20},
                                 {'status': 'applying'}]
    stock = LoadedConsumablesInteractor(device, evidence, loads)
    assert stock.capacities('hamilton') == {'tips': 10}
    assert stock.current_consumption('hamilton') == {'tips': 2}
    stock.require('hamilton', {'tips': 8})
    with pytest.raises(ValueError, match='OS_CONSUMABLES_INSUFFICIENT'):
        stock.require('hamilton', {'tips': 9})
    assert stock.active_loads('hamilton') == {}  # Simulation declarations never become physical stock.


def test_restore_after_tip_rack_change_uses_current_driver_session():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from culsma_os.workspace_manager.state.loading import LoadedConsumablesInteractor
    previous = SimpleNamespace(device_id='hamilton', mode='simulation', consumable_capacities={'B4': 96})
    current = SimpleNamespace(device_id='hamilton', mode='physical', consumable_capacities={'B5': 8})
    device = SimpleNamespace(get=lambda _: previous, configured_snapshot=current)
    evidence = Mock()
    evidence.known_consumption.return_value = {'B4': 10, 'B5': 2}
    stock = LoadedConsumablesInteractor(device, evidence)
    assert stock.session_configuration('hamilton') is current
    assert stock.restore(Mock(), 'hamilton') == {'B5': 2}
    evidence.known_consumption.assert_called_once_with('hamilton', mode='physical')
    assert stock.capacities('hamilton') == {'B5': 8}


def test_consumable_history_uses_session_mode_and_run_scope():
    from unittest.mock import Mock
    from culsma_os.workspace_manager.state.loading import LoadedConsumablesInteractor
    evidence = Mock()
    snapshot = SimpleNamespace(device_id='robot',mode='physical')
    stock = LoadedConsumablesInteractor(SimpleNamespace(configured_snapshot=snapshot),evidence)
    stock.position_history('robot')
    evidence.consumable_position_history.assert_called_once_with('robot','physical')
    snapshot.mode='simulation'; stock.simulation_run_id='run'
    stock.position_history('robot')
    evidence.consumable_position_history.assert_called_with('robot','simulation','run')
