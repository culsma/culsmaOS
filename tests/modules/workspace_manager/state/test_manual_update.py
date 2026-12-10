"""Operator update changes current facts without erasing receipts or moving hardware."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
import sqlite3
import pytest

from culsma_os.device_manager.models import DeviceConfigurationSnapshot
from culsma_os.resource_manager.repository import SqliteSupplyLoadRepository, SqliteInventoryUsageRepository
from culsma_os.workspace_manager.state.positions_repository import SqliteLabwarePositionRepository
from culsma_os.workspace_manager.state.occupancy_repository import SqliteRunReservationRepository
from culsma_os.workspace_manager.state.manual_update import WorkspaceStateUpdateInteractor, ConsoleWorkspaceStateInteractor
from culsma_os.workspace_manager.state.loading import LoadedConsumablesInteractor


@pytest.fixture
def station(tmp_path):
    path = tmp_path / 'station.sqlite3'
    connection = sqlite3.connect(path)
    positions = SqliteLabwarePositionRepository(connection)
    loads = SqliteSupplyLoadRepository(connection)
    inventory = SqliteInventoryUsageRepository(connection)
    guard = SqliteRunReservationRepository(sqlite3.connect(path), tmp_path / 'dispatch.lock')
    snapshot = DeviceConfigurationSnapshot('robot', 'physical', 'config-a', ('robot',),
        consumable_capacities={'tips': 3}, consumable_positions={'tips': ['1', '2', '3']},
        motion_capabilities={'initial_locations': {'plate': 'E4'}, 'destinations': ['E3', 'E4'],
                             'movable_labware': ['plate']})
    idle = Mock()
    entry = WorkspaceStateUpdateInteractor(positions, loads, inventory, guard, snapshot, idle)
    yield SimpleNamespace(path=path, connection=connection, positions=positions, loads=loads, inventory=inventory,
                          guard=guard, snapshot=snapshot, idle=idle, entry=entry)
    connection.close()
    guard.close()


def test_manual_plate_update_persists_and_replay_cannot_undo_newer_update(station):
    s = station
    first = {'action': 'update', 'request_id': 'move-1', 'labware_positions': {'plate': 'E3'}}
    receipt = s.entry.execute(first, 'operator')
    assert receipt['before'] == {'plate': 'E4'} and receipt['positions'] == {'plate': 'E3'}
    assert receipt['revision'] == 1 and receipt['source'] == 'operator_declaration'
    s.entry.execute({**first, 'request_id': 'move-2', 'labware_positions': {'plate': 'E4'}}, 'operator')
    assert s.entry.execute(first, 'operator') == receipt
    assert s.entry.execute({'action': 'status', 'request_id': 'move-1'}, 'reader') == receipt
    assert s.positions.get('robot')[1:] == (2, {'plate': 'E4'})
    with sqlite3.connect(s.path) as reopened:
        repository = SqliteLabwarePositionRepository(reopened)
        assert repository.get('robot')[1:] == (2, {'plate': 'E4'})
        assert len(repository.manual_updates('robot')) == 2
    changed_config = replace(s.snapshot, configuration_revision='config-b')
    s.entry.snapshot = changed_config
    assert s.entry.execute({'action': 'read'}, 'reader')['positions'] == {'plate': 'E4'}
    with pytest.raises(ValueError, match='REQUEST_CONFLICT'):
        s.entry.execute({**first, 'labware_positions': {'plate': 'E4'}}, 'operator')


def test_physical_tip_update_uses_new_baseline_and_next_actual_position(station):
    from culsma_driver_hamilton.instruments.pipetting.tips.state import HamiltonTipState
    s = station
    s.inventory.record_usage('old-box', 'robot', {'tips': 2}, mode='physical', positions={'tips': ['1', '2']})
    request = {'action': 'update', 'request_id': 'box-2', 'resource_id': 'tips', 'available_positions': ['2', '3']}
    receipt = s.entry.execute(request, 'operator')
    assert receipt['baseline'] == 2
    device = SimpleNamespace(configured_snapshot=s.snapshot, readiness=SimpleNamespace(simulation_scope='station'))
    evidence = SimpleNamespace(known_consumption=lambda d, mode='simulation': s.inventory.usage(d, mode=mode),
                               consumable_position_history=s.inventory.position_history)
    consumables = LoadedConsumablesInteractor(device, evidence, s.loads)
    tip_state = HamiltonTipState({'device_id': 'robot', 'execution': {'tips': {
        'labware': 'tips', 'available_positions': ['1', '2', '3']}}})
    counts = consumables.restore(tip_state, 'robot')
    tip_state.restore_consumable_positions(counts, consumables.position_history('robot'))
    assert counts == {'tips': 0} and tip_state.remaining_tip_positions() == ['2', '3']
    s.inventory.record_usage('new-pick', 'robot', {'tips': 1}, mode='physical', positions={'tips': ['2']})
    counts = consumables.restore(tip_state, 'robot')
    tip_state.restore_consumable_positions(counts, consumables.position_history('robot'))
    assert tip_state.remaining_tip_positions() == ['3']
    assert s.inventory.usage('robot', mode='physical') == {'tips': 3}
    assert s.entry.execute(request, 'operator') == receipt  # Retry does not reset consumption.
    assert consumables.current_consumption('robot') == {'tips': 1}
    assert len(s.inventory.position_history('robot', 'physical')) == 2
    with pytest.raises(ValueError, match='INSUFFICIENT'):
        consumables.require('robot', {'tips': 2})
    s.entry.execute({**request, 'request_id': 'empty', 'available_positions': []}, 'operator')
    counts = consumables.restore(tip_state, 'robot')
    tip_state.restore_consumable_positions(counts, consumables.position_history('robot'))
    assert tip_state.remaining_tip_positions() == []
    with pytest.raises(ValueError, match='INSUFFICIENT'):
        consumables.require('robot', {'tips': 1})


def test_simulation_and_physical_updates_are_separate(station):
    s = station
    req = {'action': 'update', 'request_id': 'physical', 'resource_id': 'tips', 'available_positions': ['3']}
    s.entry.execute(req, 'operator')
    s.entry.snapshot = replace(s.snapshot, mode='simulation')
    s.entry.execute({**req, 'request_id': 'simulated', 'available_positions': ['1', '2']}, 'operator')
    for mode, expected in [('physical', ['3']), ('simulation', ['1', '2'])]:
        device = SimpleNamespace(configured_snapshot=replace(s.snapshot, mode=mode))
        loads = LoadedConsumablesInteractor(device, None, s.loads).active_loads('robot')
        assert loads['tips']['positions'] == expected


def test_busy_invalid_and_conflicting_updates_leave_state_unchanged(station):
    s = station
    request = {'action': 'update', 'request_id': 'change', 'labware_positions': {'plate': 'E3'}}
    s.idle.side_effect = ValueError('HOST_CONFIGURATION_BUSY')
    with pytest.raises(ValueError, match='BUSY'):
        s.entry.execute(request, 'operator')
    assert s.positions.get('robot') is None
    s.idle.side_effect = None
    for changes, code in [({'unknown': 'E3'}, 'LABWARE'), ({'plate': 'unknown'}, 'DESTINATION')]:
        with pytest.raises(ValueError, match=code):
            s.entry.execute({**request, 'labware_positions': changes}, 'operator')
    s.positions.initialize('robot', 'config', {'plate': 'E4', 'other': 'E3'})
    with pytest.raises(ValueError, match='OCCUPIED'):
        s.entry.execute(request, 'operator')
    assert s.positions.get('robot')[1] == 0
    assert s.positions.manual_updates('robot') == []
    with s.guard.guard():
        with pytest.raises(ValueError, match='DISPATCH_ACTIVE'):
            # Use an independent guard as another resident/process would.
            other_guard = SqliteRunReservationRepository(sqlite3.connect(s.path), s.path.parent/'dispatch.lock')
            try:
                WorkspaceStateUpdateInteractor(s.positions, s.loads, s.inventory, other_guard, s.snapshot, s.idle).execute(request, 'operator')
            finally:
                other_guard.close()


def test_position_write_and_history_roll_back_together(station):
    s = station
    req = {'action': 'update', 'request_id': 'change', 'labware_positions': {'plate': 'E3'}}
    result = s.entry.execute(req, 'operator')
    with pytest.raises(sqlite3.IntegrityError):
        s.positions.update_manual('robot', 'config', {}, 1, {'plate': 'E4'}, result)
    assert s.positions.get('robot')[1:] == (1, {'plate': 'E3'})
    with pytest.raises(ValueError, match='REVISION_CONFLICT'):
        s.positions.update_manual('robot', 'config', {}, 0, {'plate': 'E4'}, {**result, 'request_id': 'later'})
    assert s.positions.manual_update('later') is None


@pytest.mark.parametrize('payload', [None, {}, {'action':'update','request_id':'x'},
    {'action':'update','request_id':'x','labware_positions':{}},
    {'action':'update','request_id':'x','resource_id':'tips','available_positions':['1','1']},
    {'action':'update','request_id':'x','resource_id':'tips','available_positions':[1]}])
def test_request_validation(payload):
    with pytest.raises(ValueError):
        WorkspaceStateUpdateInteractor.validate_request(payload)


def test_authorized_mcp_and_transport_use_same_update_entry(station):
    from culsma_os.auth.interactors import TokenInteractor
    from culsma_os.auth.repository import SessionCredentialRepository
    from culsma_os.auth.models import ConsoleAccessError
    from culsma_os.console.adapters.mcp import MCPServerAdapter
    from culsma_os.program_manager.adapters.resident import ResidentProtocolAdapter
    tokens = TokenInteractor(SessionCredentialRepository())
    calls = []
    def execute(payload):
        command = ResidentProtocolAdapter.request(payload)
        calls.append(command)
        return station.entry.execute(command.workspace_state_request, command.workspace_state_origin)
    authorized = ConsoleWorkspaceStateInteractor(tokens, SimpleNamespace(execute=execute))
    bridge = MCPServerAdapter(None, None, None, workspace_state=authorized)
    bridge.raw_credential = 'Bearer ' + tokens.issue_automation_session()
    result = bridge.update_workspace_state('operator-move', labware_positions={'plate':'E3'})
    assert result['status'] == 'applied'
    assert bridge.workspace_state_status()['positions'] == {'plate':'E3'}
    assert bridge.workspace_update_status('operator-move') == result
    assert calls[0].workspace_state_origin == 'local-mcp-process'
    with pytest.raises(ConsoleAccessError):
        authorized.execute('Bearer ' + tokens.issue_renderer_session(), {'action':'read'})


def test_empty_one_rack_keeps_other_tip_models_available(station):
    from culsma_driver_hamilton.instruments.pipetting.tips.state import HamiltonTipState
    s = station
    s.entry.snapshot = replace(s.snapshot, consumable_capacities={'small':2,'large':2},
                              consumable_positions={'small':['1','2'],'large':['1','2']})
    s.entry.execute({'action':'update','request_id':'empty-small','resource_id':'small','available_positions':[]}, 'operator')
    state = HamiltonTipState({'device_id':'robot','execution':{'tips':{
        'labware':None, 'available_positions':['small/1','small/2','large/1','large/2']}, 'tip_methods':{}}})
    evidence = SimpleNamespace(known_consumption=lambda d, mode='simulation': s.inventory.usage(d, mode=mode),
                               consumable_position_history=s.inventory.position_history)
    stock = LoadedConsumablesInteractor(SimpleNamespace(configured_snapshot=s.entry.snapshot), evidence, s.loads)
    counts = stock.restore(state, 'robot')
    state.restore_consumable_positions(counts, stock.position_history('robot'))
    assert state.remaining_tip_positions() == ['large/1','large/2']


def test_legacy_simulated_replacement_does_not_select_physical_manual_load(station):
    from culsma_os.workspace_manager.state.loading import SupplyReplacementInteractor
    s = station
    s.entry.execute({'action':'update','request_id':'physical-box','resource_id':'tips','available_positions':['3']}, 'operator')
    port = SimpleNamespace(describe=lambda: {'supported':True,'mode':'simulation','device_id':'robot',
        'resource_id':'tips','revision':'driver-revision'})
    view = SupplyReplacementInteractor(s.loads, s.guard, port, None).current()
    assert view['current_load'] is None


def test_direct_position_update_checks_dock_compatibility_and_records_before(station):
    s = station
    s.entry.snapshot = replace(s.snapshot, motion_capabilities={**s.snapshot.motion_capabilities,
        'docks': {'E3': {'labware': ['other']}}})
    record = {'request_id':'dock-update','device_id':'robot','mode':'physical',
              'payload':{'labware_positions':{'plate':'E3'}}}
    with pytest.raises(ValueError, match='DOCK_INCOMPATIBLE'):
        s.entry.update_positions(record)
    assert s.entry.current_positions() == (0, {'plate':'E4'})
    s.entry.snapshot = s.snapshot
    applied = s.entry.update_positions(record)
    assert s.entry.receipt('dock-update') == applied
    assert applied['before'] == {'plate':'E4'} and applied['positions'] == {'plate':'E3'}


def test_direct_supply_update_rejects_unconfigured_positions_without_new_baseline(station):
    s = station
    record = {'request_id':'stock-update','device_id':'robot','mode':'physical',
              'payload':{'resource_id':'tips','available_positions':['99']}}
    with pytest.raises(ValueError, match='UNAVAILABLE'):
        s.entry.update_supply(record)
    assert not s.loads.records()
    record['payload']['available_positions'] = ['3']
    applied = s.entry.update_supply(record)
    assert s.entry.receipt('stock-update') == applied
    assert applied['positions'] == ['3'] and applied['baseline'] == 0


@pytest.mark.integration
def test_mcp_tools_publish_manual_state_contract():
    import asyncio
    pytest.importorskip('mcp.server.mcpserver')
    from culsma_os.console.adapters.mcp import MCPServerAdapter
    server = MCPServerAdapter(None, None, None, workspace_state=SimpleNamespace()).make_server('test')
    published = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    assert {'workspace_state_status', 'update_workspace_state', 'workspace_update_status'} <= published.keys()
    update = published['update_workspace_state']
    assert update.input_schema['required'] == ['request_id']
    assert 'configuration_fingerprint' not in update.input_schema['properties']
    assert update.annotations.idempotent_hint is True


def test_legacy_supply_query_does_not_restore_model_inventory(station):
    from culsma_os.workspace_manager.state.loading import SupplyReplacementInteractor
    s = station
    s.entry.snapshot = replace(s.snapshot, mode='simulation')
    s.entry.execute({'action':'update','request_id':'model-box','resource_id':'tips','available_positions':['3']}, 'operator')
    restore = Mock()
    port = SimpleNamespace(restore_operator_loads=restore, describe=lambda: {
        'supported':True,'mode':'simulation','device_id':'robot','resource_id':'tips','revision':'driver-revision'})
    result = SupplyReplacementInteractor(s.loads, s.guard, port, None).execute('show',{},'reader',lambda:None)
    assert result['current_load']['request_id'] == 'model-box'
    restore.assert_not_called()


def test_describe_counts_follow_modes_baselines_and_empty_boxes(station):
    s = station
    s.entry.snapshot = replace(s.snapshot, consumable_positions={'tips': ['1','2','3'], 'other': ['A','B']})
    s.inventory.record_usage('physical-used', 'robot', {'tips': 2}, mode='physical')
    s.inventory.record_usage('simulation-used', 'robot', {'tips': 1}, mode='simulation')
    view = s.entry.describe()
    assert view['supplies']['tips']['available_count'] == 1
    assert view['supplies']['other']['available_count'] == 2
    assert view['stock_editable'] and view['editable']
    s.entry.execute({'action':'update','request_id':'refill','resource_id':'tips','available_positions':['2','3']}, 'operator')
    s.inventory.record_usage('next-pick', 'robot', {'tips':1}, mode='physical', positions={'tips':['2']})
    view = s.entry.describe()
    assert view['supplies']['tips']['available_count'] == 1
    assert view['supplies']['tips']['used_count'] == 1
    assert view['supplies']['tips']['current_load']['request_id'] == 'refill'
    s.entry.execute({'action':'update','request_id':'empty','resource_id':'other','available_positions':[]}, 'operator')
    assert s.entry.describe()['supplies']['other']['available_count'] == 0
    s.entry.snapshot = replace(s.entry.snapshot, mode='simulation')
    assert s.entry.describe()['supplies']['tips']['available_count'] == 2
    assert not s.entry.describe()['loads']


def test_describe_filters_occupied_and_incompatible_destinations_without_writes(station):
    s = station
    s.entry.snapshot = replace(s.snapshot, motion_capabilities={
        'initial_locations': {'plate':'E4','other':'E3'}, 'movable_labware':['plate'],
        'destinations':['E3','E4','dock','E5'], 'docks': {'dock':{'labware':['other']}}})
    assert s.entry.describe()['position_choices'] == {'plate':['E4','E5']}
    s.idle.side_effect = ValueError('HOST_CONFIGURATION_BUSY')
    result = s.entry.describe()
    assert not result['editable'] and result['reason'] == 'HOST_CONFIGURATION_BUSY'
    assert result['supplies']['tips']['available_count'] is None
    assert s.positions.get('robot') is None and not s.loads.records()
    s.entry.snapshot = replace(s.entry.snapshot, simulation_scope='run', mode='simulation')
    assert not s.entry.describe()['stock_editable']
