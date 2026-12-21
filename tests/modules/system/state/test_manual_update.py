"""Operator update changes current facts without erasing receipts or moving hardware."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
import sqlite3
import pytest

from culsma_os.device_manager.models import DeviceConfigurationSnapshot
from culsma_os.device_manager.interactors import DeviceInteractor
from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.program_manager.models import HostBuildContext
from culsma_os.system.state.storage.connections import StationPathInteractor
from culsma_os.event_journal.repositories.evidence import SqliteEvidenceRepository
from culsma_os.scheduler.access.storage.occupancy import SqliteOccupancyRepository
from culsma_os.resource_manager.repository import SqliteSupplyLoadRepository, SqliteInventoryUsageRepository
from culsma_os.system.state.storage.positions import SqliteLabwarePositionRepository
from culsma_os.scheduler.access.storage.reservations import SqliteRunReservationRepository
from culsma_os.system.state.update import ManualWorkspaceUpdate
from culsma_os.system.operator_requests import ConsoleWorkspaceStateInteractor
from culsma_os.system.state.consumables import LoadedConsumables, SupplyLoadState


@pytest.fixture
def station(tmp_path):
    context = HostBuildContext(tmp_path / 'local.sqlite3', 'unused', None, tmp_path, station_root=tmp_path)
    path = StationPathInteractor().database_path(context)
    with sqlite3.connect(context.database_path) as local:
        SqliteEvidenceRepository(local)
        SqliteOccupancyRepository(local)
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
    inspector = OSApplicationFactory({}).build_device_inspector(context, lambda: snapshot)
    entry = ManualWorkspaceUpdate(positions, loads, inspector.state.inspection, guard, snapshot, idle)
    yield SimpleNamespace(path=path, connection=connection, positions=positions, loads=loads, inventory=inventory,
                          guard=guard, snapshot=snapshot, idle=idle, entry=entry, inspector=inspector,
                          owner=entry.state.store.scope.owner(snapshot))
    connection.close()
    guard.close()


def test_current_stock_tracks_local_receipt_before_sync_and_deduplicates_after_reload(station):
    from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
    from culsma_os.event_journal.models import AttemptRecord, ExecutionEvidence
    from culsma_os.resource_manager.interactors import InventoryUsageInteractor
    s = station
    with sqlite3.connect(s.entry.state.store.local.path) as connection:
        journal = SqliteEvidenceRepository(connection)
        journal.record_intent(AttemptRecord('a', 'r', 'effect', 'physical', {'device_id': 'robot', 'state_owner': s.owner}))
        journal.ingest(ExecutionEvidence('pick', 'r', 'effect', 'a', 'physical', 'completed', {}, {'tips': 1}))
        worker = LoadedConsumables(DeviceInteractor(None, None, s.snapshot).get,
            EvidenceInteractor(journal, None, InventoryUsageInteractor(s.inventory)), s.loads)

        def check(used, available):
            overview = s.inspector.execute()['devices'][0]['consumables']['tips']
            editor = s.inspector.state.editor(s.entry.snapshot, s.idle)['supplies']['tips']
            assert overview['current_load_consumed'] == editor['used_count'] == worker.current_consumption('robot')['tips'] == used
            assert overview['available_from_records'] == editor['available_count'] == available
            worker.require('robot', {'tips': available})
            with pytest.raises(ValueError, match='INSUFFICIENT'):
                worker.require('robot', {'tips': available + 1})

        check(1, 2)
        assert s.inventory.usage('robot', mode='physical') == {}
        receipt = s.entry.execute({'action':'update', 'request_id':'refill', 'resource_id':'tips',
                                   'available_positions':['2','3']}, 'operator')
        assert receipt['baseline'] == 1
        check(0, 2)
        s.inventory.record_usage('pick', 'robot', {'tips': 1}, mode='physical')
        check(0, 2)
        s.inventory.record_usage('after', 'robot', {'tips': 1}, mode='physical')
        check(1, 1)


def test_preview_is_read_only_and_an_update_rechecks_new_occupancy(station, monkeypatch):
    from culsma_os.system.operator_requests import ResidentWorkspaceStateInteractor
    s = station
    state = s.entry.state
    panel = ResidentWorkspaceStateInteractor(lambda: s.snapshot, s.inspector.state, s.guard)
    with monkeypatch.context() as change:
        def unexpected_writer(*args):
            pytest.fail('A state preview opened a writable database')
        change.setattr('culsma_os.storage.DatabaseConnection.open', unexpected_writer)
        assert panel.execute({'action': 'read'}, 'operator', s.idle)['editable']
    with state.session() as resources:
        assert state.unoccupied(resources)
        assert state.editor_records(s.snapshot, resources) == ([], [])
    with s.connection:
        s.connection.execute("INSERT INTO os_run_resources VALUES('gantry','run')")
    with state.session() as resources:
        assert not state.unoccupied(resources)
        with pytest.raises(ValueError, match='RESOURCES_UNRESOLVED'):
            state.require_settled(resources, ())
    view = panel.execute({'action':'read'}, 'operator', s.idle)
    assert not view['editable'] and view['supplies']['tips']['available_count'] is None
    with pytest.raises(ValueError, match='RESOURCES_UNRESOLVED'):
        panel.execute({'action':'update', 'request_id':'late', 'resource_id':'tips',
                       'available_positions':['1']}, 'operator', s.idle)
    assert not s.loads.records()


def test_state_store_uses_one_connection_for_operator_writes(station):
    store = station.entry.state.store
    with store.operator_repositories() as (positions, loads):
        assert positions.connection is loads.connection
        positions.initialize('robot', 'config-a', {'plate': 'E3'})
    with store.read():
        assert store.local.active and store.local.path == station.path
        assert store.local.rows('os_labware_positions', 'SELECT device_id FROM os_labware_positions') == (('robot',),)
    assert not store.local.active and station.positions.get('robot')[2] == {'plate': 'E3'}


def test_manual_plate_update_persists_and_replay_cannot_undo_newer_update(station):
    s = station
    first = {'action': 'update', 'request_id': 'move-1', 'labware_positions': {'plate': 'E3'}}
    receipt = s.entry.execute(first, 'operator')
    assert receipt['before'] == {'plate': 'E4'} and receipt['positions'] == {'plate': 'E3'}
    assert receipt['revision'] == 1 and receipt['source'] == 'operator_declaration'
    s.entry.execute({**first, 'request_id': 'move-2', 'labware_positions': {'plate': 'E4'}}, 'operator')
    assert s.entry.execute(first, 'operator') == receipt
    assert s.inspector.state.update_receipt('move-1') == receipt
    assert s.positions.get('robot')[1:] == (2, {'plate': 'E4'})
    with sqlite3.connect(s.path) as reopened:
        repository = SqliteLabwarePositionRepository(reopened)
        assert repository.get('robot')[1:] == (2, {'plate': 'E4'})
        assert len(repository.manual_updates('robot')) == 2
    changed_config = replace(s.snapshot, configuration_revision='config-b')
    s.entry.snapshot = changed_config
    assert s.inspector.state.editor(s.entry.snapshot, s.idle)['positions'] == {'plate': 'E4'}
    with pytest.raises(ValueError, match='REQUEST_CONFLICT'):
        s.entry.execute({**first, 'labware_positions': {'plate': 'E4'}}, 'operator')


def test_physical_tip_update_uses_new_baseline_and_next_actual_position(station):
    from culsma_driver_hamilton.instruments.pipetting.tips.state import HamiltonTipState
    s = station
    s.inventory.record_usage('old-box', 'robot', {'tips': 2}, mode='physical', positions={'tips': ['1', '2']})
    request = {'action': 'update', 'request_id': 'box-2', 'resource_id': 'tips', 'available_positions': ['2', '3']}
    receipt = s.entry.execute(request, 'operator')
    assert receipt['baseline'] == 2
    device = DeviceInteractor(None, SimpleNamespace(simulation_scope='station'), s.snapshot)
    evidence = SimpleNamespace(known_consumption=lambda d, mode='simulation': s.inventory.usage(d, mode=mode),
                               consumable_position_history=s.inventory.position_history)
    consumables = LoadedConsumables(device.get, evidence, s.loads)
    tip_state = HamiltonTipState({'device_id': 'robot', 'execution': {'tips': {
        'labware': 'tips', 'available_positions': ['1', '2', '3']}}})
    counts = DeviceInteractor.restore_supply_loads(tip_state, consumables.current_loads('robot'))
    tip_state.restore_consumable_positions(counts, consumables.position_history('robot'))
    assert counts == {'tips': 0} and tip_state.remaining_tip_positions() == ['2', '3']
    s.inventory.record_usage('new-pick', 'robot', {'tips': 1}, mode='physical', positions={'tips': ['2']})
    counts = DeviceInteractor.restore_supply_loads(tip_state, consumables.current_loads('robot'))
    tip_state.restore_consumable_positions(counts, consumables.position_history('robot'))
    assert tip_state.remaining_tip_positions() == ['3']
    assert s.inventory.usage('robot', mode='physical') == {'tips': 3}
    assert s.entry.execute(request, 'operator') == receipt  # Retry does not reset consumption.
    assert consumables.current_consumption('robot') == {'tips': 1}
    assert len(s.inventory.position_history('robot', 'physical')) == 2
    with pytest.raises(ValueError, match='INSUFFICIENT'):
        consumables.require('robot', {'tips': 2})
    s.entry.execute({**request, 'request_id': 'empty', 'available_positions': []}, 'operator')
    counts = DeviceInteractor.restore_supply_loads(tip_state, consumables.current_loads('robot'))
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
        device = DeviceInteractor(None, None, replace(s.snapshot, mode=mode))
        loads = LoadedConsumables(device.get, None, s.loads).active_loads('robot')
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
                ManualWorkspaceUpdate(s.positions, s.loads, s.entry.state, other_guard, s.snapshot,
                                               s.idle).execute(request, 'operator')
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
        ManualWorkspaceUpdate.validate_request(payload)


def test_authorized_mcp_and_transport_use_same_update_entry(station):
    from culsma_os.auth.interactors import TokenInteractor
    from culsma_os.auth.repository import SessionCredentialRepository
    from culsma_os.auth.models import ConsoleAccessError
    from culsma_os.console.adapters.mcp import MCPServerAdapter
    from culsma_os.program_manager.adapters.resident import ResidentProtocolAdapter
    tokens = TokenInteractor(SessionCredentialRepository())
    calls = []
    from culsma_os.system.operator_requests import ResidentWorkspaceStateInteractor
    resident = ResidentWorkspaceStateInteractor(lambda: station.snapshot, station.inspector.state, station.guard)

    def execute(payload):
        command = ResidentProtocolAdapter.request(payload)
        calls.append(command)
        return resident.execute(command.workspace_state_request, command.workspace_state_origin, station.idle)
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
    stock = LoadedConsumables(DeviceInteractor(None, None, s.entry.snapshot).get, evidence, s.loads)
    counts = DeviceInteractor.restore_supply_loads(state, stock.current_loads('robot'))
    state.restore_consumable_positions(counts, stock.position_history('robot'))
    assert state.remaining_tip_positions() == ['large/1','large/2']


def test_legacy_simulated_replacement_does_not_select_physical_manual_load(station):
    from culsma_os.system.supply_replacement import SupplyReplacement
    s = station
    s.entry.execute({'action':'update','request_id':'physical-box','resource_id':'tips','available_positions':['3']}, 'operator')
    port = SimpleNamespace(describe=lambda: {'supported':True,'mode':'simulation','device_id':'robot',
        'resource_id':'tips','revision':'driver-revision'})
    replacement = SupplyReplacement(SupplyLoadState(s.loads), s.guard, port, s.inspector.state,
                                    lambda: replace(s.snapshot, mode='simulation'))
    view = replacement.current()
    assert view['current_load'] is None
    assert view['history'] == []
    from culsma_os.resource_manager.models import SupplyReplacementError
    with pytest.raises(SupplyReplacementError, match='SUPPLY_REQUEST_NOT_FOUND'):
        replacement.execute('status', {'request_id': 'physical-box'}, 'operator', s.idle)


def test_direct_position_update_checks_dock_compatibility_and_records_before(station):
    s = station
    s.entry.snapshot = replace(s.snapshot, motion_capabilities={**s.snapshot.motion_capabilities,
        'docks': {'E3': {'labware': ['other']}}})
    record = {'request_id':'dock-update','device_id':'robot','mode':'physical',
              'payload':{'labware_positions':{'plate':'E3'}}}
    with pytest.raises(ValueError, match='DOCK_INCOMPATIBLE'):
        s.entry.update_positions(record)
    placement = s.entry.state.for_update(s.snapshot)['positions']
    assert (placement['revision'], placement['current']) == (0, {'plate':'E4'})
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
    from culsma_os.system.supply_replacement import SupplyReplacement
    s = station
    s.entry.snapshot = replace(s.snapshot, mode='simulation')
    s.entry.execute({'action':'update','request_id':'model-box','resource_id':'tips','available_positions':['3']}, 'operator')
    restore = Mock()
    port = SimpleNamespace(restore_operator_loads=restore, describe=lambda: {
        'supported':True,'mode':'simulation','device_id':'robot','resource_id':'tips','revision':'driver-revision'})
    result = SupplyReplacement(SupplyLoadState(s.loads), s.guard, port, s.inspector.state, s.inspector.current_device).execute('show',{},'reader',lambda:None)
    assert result['current_load']['request_id'] == 'model-box'
    restore.assert_not_called()


def test_describe_counts_follow_modes_baselines_and_empty_boxes(station):
    s = station
    s.entry.snapshot = replace(s.snapshot, consumable_capacities={'tips': 3, 'other': 2},
                              consumable_positions={'tips': ['1','2','3'], 'other': ['A','B']})
    s.inventory.record_usage('physical-used', 'robot', {'tips': 2}, mode='physical')
    s.inventory.record_usage('simulation-used', 'robot', {'tips': 1}, mode='simulation')
    view = s.inspector.state.editor(s.entry.snapshot, s.idle)
    assert view['supplies']['tips']['available_count'] == 1
    assert view['supplies']['other']['available_count'] == 2
    assert view['stock_editable'] and view['editable']
    s.entry.execute({'action':'update','request_id':'refill','resource_id':'tips','available_positions':['2','3']}, 'operator')
    s.inventory.record_usage('next-pick', 'robot', {'tips':1}, mode='physical', positions={'tips':['2']})
    view = s.inspector.state.editor(s.entry.snapshot, s.idle)
    assert view['supplies']['tips']['available_count'] == 1
    assert view['supplies']['tips']['used_count'] == 1
    assert view['supplies']['tips']['current_load']['request_id'] == 'refill'
    s.entry.execute({'action':'update','request_id':'empty','resource_id':'other','available_positions':[]}, 'operator')
    assert s.inspector.state.editor(s.entry.snapshot, s.idle)['supplies']['other']['available_count'] == 0
    s.entry.snapshot = replace(s.entry.snapshot, mode='simulation')
    assert s.inspector.state.editor(s.entry.snapshot, s.idle)['supplies']['tips']['available_count'] == 2
    assert not s.inspector.state.editor(s.entry.snapshot, s.idle)['loads']


def test_describe_filters_occupied_and_incompatible_destinations_without_writes(station):
    s = station
    s.entry.snapshot = replace(s.snapshot, motion_capabilities={
        'initial_locations': {'plate':'E4','other':'E3'}, 'movable_labware':['plate'],
        'destinations':['E3','E4','dock','E5'], 'docks': {'dock':{'labware':['other']}}})
    assert s.inspector.state.editor(s.entry.snapshot, s.idle)['position_choices'] == {'plate':['E4','E5']}
    s.idle.side_effect = ValueError('HOST_CONFIGURATION_BUSY')
    result = s.inspector.state.editor(s.entry.snapshot, s.idle)
    assert not result['editable'] and result['reason'] == 'HOST_CONFIGURATION_BUSY'
    assert result['supplies']['tips']['available_count'] is None
    assert s.positions.get('robot') is None and not s.loads.records()
    s.entry.snapshot = replace(s.entry.snapshot, simulation_scope='run', mode='simulation')
    assert not s.inspector.state.editor(s.entry.snapshot, s.idle)['stock_editable']


def test_installed_holes_are_not_initial_stock_and_new_load_keeps_history(station):
    s = station
    s.entry.snapshot = replace(s.snapshot, consumable_capacities={'tips': 5},
                              consumable_positions={'tips': [str(i) for i in range(1, 97)]})
    s.inventory.record_usage('old-pick', 'robot', {'tips': 1}, mode='physical', positions={'tips': ['61']})
    assert s.inspector.state.editor(s.entry.snapshot, s.idle)['supplies']['tips']['available_count'] == 4
    req = {'action': 'update', 'request_id': 'fresh-columns', 'resource_id': 'tips',
           'available_positions': [str(i) for i in range(9, 33)]}
    receipt = s.entry.execute(req, 'operator')
    assert receipt['baseline'] == 1
    assert s.inspector.state.editor(s.entry.snapshot, s.idle)['supplies']['tips']['available_count'] == 24
    assert s.inventory.usage('robot', mode='physical') == {'tips': 1}
    s.inventory.record_usage('next-pick', 'robot', {'tips': 1}, mode='physical', positions={'tips': ['9']})
    assert s.entry.execute(req, 'operator') == receipt
    assert s.inspector.state.editor(s.entry.snapshot, s.idle)['supplies']['tips']['available_count'] == 23


def test_public_update_does_not_confuse_a_request_named_initial_with_another_rack(station):
    s = station
    device = replace(s.snapshot, consumable_capacities={'a': 2, 'b': 2},
                     consumable_positions={'a': ['1', '2'], 'b': ['1', '2']})
    manager = s.inspector.state
    request = {'action': 'update', 'request_id': 'initial', 'resource_id': 'a', 'available_positions': ['2']}
    first = manager.update(device, request, 'operator', s.guard, s.idle)
    assert manager.update(device, request, 'operator', s.guard, s.idle) == first
    panel = manager.editor(device, s.idle)
    assert panel['supplies']['a']['current_load']['resource_id'] == 'a'
    assert panel['supplies']['b']['current_load'] is None
    assert panel['supplies']['b']['available_count'] == 2


def test_manager_isolates_mode_specific_attempts_but_observes_shared_locks(station):
    from culsma_os.event_journal.models import AttemptRecord
    s = station
    manager = s.inspector.state
    with sqlite3.connect(s.entry.state.store.local.path) as connection:
        SqliteEvidenceRepository(connection).record_intent(
            AttemptRecord('a', 'r', 'e', 'simulation', {'device_id': 'robot', 'state_owner': s.owner}))
    assert manager.get(s.snapshot)['unresolved_operations'] == []
    assert manager.get(s.snapshot)['consumables']['tips']['available_from_records'] == 3
    assert len(manager.get(replace(s.snapshot, mode='simulation'))['unresolved_operations']) == 1
    with s.connection:
        s.connection.execute("INSERT INTO os_run_resources VALUES('gantry','run')")
    assert manager.get(s.snapshot)['consumables']['tips']['available_from_records'] is None
    assert not manager.editor(s.snapshot, s.idle)['editable']


def test_manager_applies_only_once_and_history_reads_do_not_post_inventory(station):
    from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
    from culsma_os.event_journal.models import AttemptRecord, ExecutionEvidence
    from culsma_os.resource_manager.interactors import InventoryUsageInteractor
    from culsma_os.system.state.consumables import ConsumableUsage
    from culsma_os.system.state.manager import SystemStateManager
    s = station
    with sqlite3.connect(s.entry.state.store.local.path) as connection:
        repo = SqliteEvidenceRepository(connection)
        usage = ConsumableUsage(InventoryUsageInteractor(s.inventory), s.guard)
        journal = EvidenceInteractor(repo, None, usage)
        manager = SystemStateManager(s.entry.state, device=s.snapshot, evidence=journal, usage=usage)
        for key, mode, robot, run in [('a','physical','robot','r'), ('b','simulation','robot','r'),
                                       ('c','physical','other','r'), ('d','physical','robot','other-run')]:
            repo.record_intent(AttemptRecord(key, run, key, mode, {'device_id': robot, 'state_owner': s.owner}))
        fact = ExecutionEvidence('pick', 'r', 'a', 'a', 'physical', 'completed', {}, {'tips': 1})
        journal.ingest(fact)
        report = manager.changes(s.snapshot, 'r')
        assert report['known_consumed'] == {'tips': 1}
        assert report['unconfirmed_reserved'] == {}
        assert [op.attempt.attempt_id for op in report['operations']] == ['a']
        assert s.inventory.usage('robot', mode='physical') == {}
        assert manager.apply(fact) == manager.apply(fact) == fact
        manager.restore('robot')
        assert manager.changes(s.snapshot, 'r') == report
        assert s.inventory.usage('robot', mode='physical') == {'tips': 1}
        assert s.inventory.usage('robot', mode='simulation') == {}


def test_manager_settlement_repairs_interrupted_posting_without_replaying_or_rededucting(station):
    from culsma_os.driver_framework.models import PlanContext
    from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
    from culsma_os.event_journal.models import ExecutionEvidence
    from culsma_os.resource_manager.interactors import InventoryUsageInteractor
    from culsma_os.system.state.consumables import ConsumableUsage
    from culsma_os.system.state.manager import SystemStateManager
    from culsma_os.scheduler.access.occupancy import ResourceOccupancy
    s = station
    with sqlite3.connect(s.entry.state.store.local.path) as connection:
        inventory = InventoryUsageInteractor(s.inventory)
        usage = ConsumableUsage(inventory, s.guard)
        journal = EvidenceInteractor(SqliteEvidenceRepository(connection), None, usage)
        from culsma_os.lifecycle_manager.run.finalization import RunFinalization
        manager = SystemStateManager(s.entry.state, device=s.snapshot, evidence=journal, usage=usage)
        access = ResourceOccupancy(SqliteOccupancyRepository(connection), manager)
        finalization = RunFinalization(None, None, None, None, None, access, journal)
        plan = SimpleNamespace(context=PlanContext('r', 'robot', 'physical', 'config-a', 'layout', 'cal', ('arm',)),
            effect_id='e', intent=SimpleNamespace(step_id='step'),
            description={'resource_requirements': {'tips': 2}, 'resource_positions': {'tips': ['1','2']}})
        permit = access.begin(plan, 'a')
        assert access.occupied() == ('arm',)
        assert s.inventory.usage('robot', mode='physical') == {}
        attempt = manager.record_intent(plan, 'a')
        access.authorize_dispatch(permit)
        receipt = ExecutionEvidence('pick', 'r', 'e', 'a', 'physical', 'unknown',
                                    {'consumable_positions': {'tips': ['1']}}, {'tips': 1})
        original = inventory.record
        inventory.record = Mock(side_effect=RuntimeError('station unavailable'))
        with pytest.raises(RuntimeError, match='station unavailable'):
            manager.apply(receipt)
        assert journal.find_evidence('e') == receipt and not s.inventory.matches_usage('pick', 'robot', {'tips': 1}, 'physical', {'tips': ['1']})
        inventory.record = Mock(wraps=original)
        journal.request_cancellation('r')
        manager.apply_stop(attempt, {'attempt_id':'a', 'mode':'physical', 'state':'stopped', 'evidence_ref':'ref'})
        assert s.inventory.position_history('robot', 'physical')[0]['positions'] == {'tips': ['1']}
        finalization.settle_run('r')
        assert inventory.recorded(receipt, 'robot') and not access.occupied()
        assert s.inventory.usage('robot', mode='physical') == {'tips': 2}
        inventory.record.reset_mock()
        finalization.settle_run('r')
        manager.restore('robot')
        inventory.record.assert_not_called()
        report = manager.changes(s.snapshot, 'r')
        assert report['known_consumed'] == report['unconfirmed_reserved'] == {'tips': 1}
        view = manager.get(s.snapshot)
        assert view['consumables']['tips']['available_from_records'] == 1
        view['positions']['current']['plate'] = 'edited-copy'
        assert manager.get(s.snapshot)['positions']['current'] == {'plate':'E4'}


def test_committed_get_and_execution_use_current_rows_without_reading_history(station, monkeypatch):
    from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
    from culsma_os.event_journal.models import AttemptRecord, ExecutionEvidence
    from culsma_os.resource_manager.interactors import InventoryUsageInteractor
    from culsma_os.system.state.consumables import ConsumableUsage
    from culsma_os.system.state.manager import SystemStateManager
    s = station
    with sqlite3.connect(s.entry.state.store.local.path) as local:
        usage = ConsumableUsage(InventoryUsageInteractor(s.inventory), s.guard)
        repo = SqliteEvidenceRepository(local)
        journal = EvidenceInteractor(repo, None, usage)
        manager = SystemStateManager(s.entry.state, device=s.snapshot, evidence=journal, usage=usage)
        s.inventory.stock.configure('robot', 'physical', {'tips': 3}, {'tips': ['1', '2', '3']})
        repo.record_intent(AttemptRecord('a','r','e','physical',{'device_id':'robot', 'state_owner': s.owner}))
        assert len(manager.get(s.snapshot)['unresolved_operations']) == 1
        receipt = ExecutionEvidence('pick','r','e','a','physical','completed',
                                    {'consumable_positions': {'tips':['2']}}, {'tips':1})
        manager.apply(receipt)
        manager.apply(receipt)
        row = s.inventory.stock.current('robot','physical')['tips']
        assert row['remaining'] == 2 and row['available'] == ['1','3']
        assert not local.execute('SELECT * FROM os_open_attempts').fetchall()
        manager.update(s.snapshot, {'action':'update', 'request_id':'refill', 'resource_id':'tips',
                                   'available_positions':['2','3']}, 'operator', s.guard, s.idle)
        manager.apply(receipt)
        repo.record_intent(AttemptRecord('b','r','f','physical',{'device_id':'robot', 'state_owner': s.owner}))
        manager.apply(ExecutionEvidence('next','r','f','b','physical','completed',
                                       {'consumable_positions': {'tips':['3']}}, {'tips':1}))
        worker = LoadedConsumables(DeviceInteractor(None, None, s.snapshot).get, journal,
                                            s.loads, stock=s.inventory.stock)
        original = sqlite3.connect
        sql = []
        def traced(*args, **kwargs):
            db = original(*args, **kwargs)
            db.set_trace_callback(sql.append)
            return db
        monkeypatch.setattr(sqlite3, 'connect', traced)
        s.connection.set_trace_callback(sql.append)
        local.set_trace_callback(sql.append)
        for _ in range(2):
            view = manager.get(s.snapshot)
            assert not view['unresolved_operations']
            tips = view['consumables']['tips']
            assert tips['available_from_records'] == 1 and tips['available_positions'] == ['2']
            assert worker.current_consumption('robot') == {'tips': 1}
            assert worker.position_history('robot') == [{'consumption': {'tips':1}, 'positions':{'tips':['3']}}]
            worker.require('robot', {'tips':1})
        assert sum('FROM os_open_attempts' in q for q in sql) == 2
        for table in ('os_supply_loads', 'os_station_usage', 'os_evidence', 'os_attempt_stops',
                      'os_attempts', 'os_motion_registrations', 'os_workspace_updates'):
            assert not any(table in statement for statement in sql), (table, sql)
        assert not any(q.startswith(('INSERT','UPDATE','DELETE','CREATE')) for q in sql)


def test_failed_stock_write_rolls_back_ledger_positions_and_current_row(station):
    s = station
    s.inventory.stock.configure('robot','physical',{'tips': 3}, {'tips':['1','2','3']})
    with s.connection:
        s.connection.execute("""CREATE TRIGGER fail_stock BEFORE UPDATE ON os_current_stock
                                BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
    with pytest.raises(sqlite3.IntegrityError, match='interrupted'):
        s.inventory.record_usage('pick','robot',{'tips':1},'physical',{'tips':['3']})
    assert s.inventory.position_history('robot','physical') == []
    assert not s.connection.execute('SELECT * FROM os_station_usage_positions').fetchall()
    assert s.inventory.stock.current('robot','physical')['tips']['remaining'] == 3
    with pytest.raises(sqlite3.IntegrityError, match='interrupted'):
        s.entry.execute({'action':'update','request_id':'new','resource_id':'tips','available_positions':['1']}, 'operator')
    assert s.loads.records() == []
    assert s.inventory.stock.current('robot','physical')['tips']['available'] == ['1','2','3']


def test_receipt_posted_after_replacement_and_new_pick_cannot_block_new_box(station):
    from culsma_os.event_journal.models import AttemptRecord, ExecutionEvidence
    s = station
    with sqlite3.connect(s.entry.state.store.local.path) as local:
        journal = SqliteEvidenceRepository(local)
        journal.record_intent(AttemptRecord('old','r','old','physical',{'device_id':'robot', 'state_owner': s.owner}))
        journal.ingest(ExecutionEvidence('old-pick','r','old','old','physical','completed',
                                        {'consumable_positions':{'tips':['1']}}, {'tips':1}))
        s.entry.execute({'action':'update','request_id':'refill','resource_id':'tips',
                         'available_positions':['1','2','3']}, 'operator')
        s.inventory.record_usage('new-pick','robot',{'tips':1},'physical',{'tips':['2']})
        assert s.inspector.state.editor(s.entry.snapshot, s.idle)['supplies']['tips']['available_positions'] == ['1','3']
        s.inventory.record_usage('old-pick','robot',{'tips':1},'physical',{'tips':['1']})
        journal.acknowledge('old')
        stock = s.inventory.stock.current('robot','physical')['tips']
        assert stock['blocked'] == ['2'] and stock['remaining'] == 2
        assert s.inspector.state.editor(s.entry.snapshot, s.idle)['supplies']['tips']['available_positions'] == ['1','3']


def test_startup_reconciles_pending_receipt_once_without_scanning_closed_actions(station):
    from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
    from culsma_os.event_journal.models import AttemptRecord, ExecutionEvidence
    from culsma_os.resource_manager.interactors import InventoryUsageInteractor
    from culsma_os.system.state.consumables import ConsumableUsage
    from culsma_os.system.state.manager import SystemStateManager
    s = station
    with sqlite3.connect(s.entry.state.store.local.path) as db:
        repo = SqliteEvidenceRepository(db)
        journal = EvidenceInteractor(repo, None)
        inventory = InventoryUsageInteractor(s.inventory)
        manager = SystemStateManager(s.entry.state, device=s.snapshot, evidence=journal,
            usage=ConsumableUsage(inventory, s.guard, 'source'))
        manager.restore('robot')
        assert inventory.source_imported('robot', 'source')
        for key in ('closed', 'pending', 'unknown', 'other'):
            repo.record_intent(AttemptRecord(key, 'run', key, 'physical',
                                {'device_id': 'other' if key == 'other' else 'robot', 'state_owner': s.owner}))
        manager.apply(ExecutionEvidence('prior', 'run', 'closed', 'closed', 'physical', 'completed', {}, {'tips': 1}))
        journal.ingest(ExecutionEvidence('second', 'run', 'pending', 'pending', 'physical', 'completed', {}, {'tips': 1}))
        journal.ingest(ExecutionEvidence('uncertain', 'run', 'unknown', 'unknown', 'physical', 'unknown', {}, {}))
        sql = []
        db.set_trace_callback(sql.append)
        manager.restore('robot')
        manager.restore('robot')
        assert not [q for q in sql if 'FROM os_attempts' in q or 'FROM os_evidence' in q or 'FROM os_attempt_stops' in q]
        assert [o.attempt.attempt_id for o in journal.pending_for_device('robot')] == ['unknown']
        assert [o.attempt.attempt_id for o in journal.pending_for_device('other')] == ['other']
        assert s.inventory.usage('robot', mode='physical') == {'tips': 2}


def test_read_and_receipt_queries_never_dispatch_to_update_or_open_writers(station, monkeypatch):
    from culsma_os.system.operator_requests import ResidentWorkspaceStateInteractor
    s = station
    panel = ResidentWorkspaceStateInteractor(lambda: s.snapshot, s.inspector.state, s.guard)
    requests = [
        {'action': 'update', 'request_id': 'move', 'labware_positions': {'plate': 'E3'}},
        {'action': 'update', 'request_id': 'replace', 'resource_id': 'tips', 'available_positions': ['2']},
    ]
    receipts = [panel.execute(req, 'operator', s.idle) for req in requests]
    def unexpected(*args):
        pytest.fail('A query attempted to mutate the workstation')
    monkeypatch.setattr(s.inspector.state, 'update', unexpected)
    monkeypatch.setattr('culsma_os.storage.DatabaseConnection.open', unexpected)
    assert panel.execute({'action': 'read'}, 'operator', s.idle)['positions'] == {'plate': 'E3'}
    for receipt in receipts:
        request = {'action': 'status', 'request_id': receipt['request_id']}
        assert panel.execute(request, 'operator', s.idle) == receipt
    with pytest.raises(ValueError, match='WORKSPACE_UPDATE_NOT_FOUND'):
        panel.execute({'action': 'status', 'request_id': 'missing'}, 'operator', s.idle)


def test_legacy_receipts_need_station_proof_before_display_or_posting(station):
    from culsma_os.event_journal.interactors.evidence import EvidenceInteractor
    from culsma_os.event_journal.models import AttemptRecord, ExecutionEvidence
    from culsma_os.resource_manager.interactors import InventoryUsageInteractor
    from culsma_os.system.state.consumables import ConsumableUsage
    from culsma_os.system.state.manager import SystemStateManager

    s = station
    store = s.entry.state.store
    with sqlite3.connect(store.local.path) as db:
        repo = SqliteEvidenceRepository(db)
        journal = EvidenceInteractor(repo, None)
        manager = SystemStateManager(s.entry.state, device=s.snapshot, evidence=journal,
            usage=ConsumableUsage(InventoryUsageInteractor(s.inventory), s.guard))
        repo.record_intent(AttemptRecord('a', 'r', 'e', 'physical', {'device_id': 'robot'}))
        journal.ingest(ExecutionEvidence('pick', 'r', 'e', 'a', 'physical', 'completed', {}, {'tips': 1}))
        manager.restore('robot')
        assert manager.changes(s.snapshot, 'r')['operations'] == ()
        assert manager.get()['consumables']['tips']['known_consumed'] == 0
        assert s.inventory.usage('robot', mode='physical') == {}
        assert len(journal.pending_for_device('robot')) == 1
        reservation = s.guard.claim(store.scope.station_id, 'r', 'worker', str(store.local.path), ())
        s.guard.release_run(reservation, {})
        assert manager.get()['consumables']['tips']['known_consumed'] == 1
        manager.restore('robot')
        assert not journal.pending_for_device('robot')
        assert s.inventory.usage('robot', mode='physical') == {'tips': 1}


def test_long_history_is_not_a_current_state_query(station, monkeypatch):
    s = station
    state = s.inspector.state
    count = 1000
    with s.connection:
        s.connection.execute("BEGIN IMMEDIATE")
        for n in range(count):
            s.loads.insert(dict(request_id=f'load-{n}', device_id='robot', mode='physical',
                                resource_id='tips', status='applied', baseline=n, positions=['1','2','3']))
            s.inventory.record_usage(f'pick-{n}', 'robot', {'tips': 1}, 'physical', {'tips': ['1']})
            s.positions.update_manual('robot', 'config-a', {}, n, {'plate': 'E3'},
                                      dict(request_id=f'move-{n}', device_id='robot', mode='physical'))
    sql = []
    original = sqlite3.connect
    def trace(*args, **kwargs):
        db = original(*args, **kwargs)
        db.set_trace_callback(sql.append)
        return db
    monkeypatch.setattr(sqlite3, 'connect', trace)
    current = state.get(s.snapshot)['consumables']['tips']
    assert current['known_consumed'] == count
    assert current['available_positions'] == ['2','3']
    assert not any('FROM '+name in q for q in sql for name in
                   ('os_supply_loads', 'os_station_usage', 'os_workspace_updates', 'os_evidence'))
    panel = state.editor(s.snapshot, s.idle)
    assert panel['history_truncated'] == {'loads': True, 'position_updates': True}
    assert [r['request_id'] for r in panel['loads']] == [f'load-{n}' for n in range(950, 1000)]
    assert [r['request_id'] for r in panel['position_updates']] == [f'move-{n}' for n in range(950,1000)]
    assert panel['supplies']['tips']['available_count'] == 2
    for name in ('os_supply_loads', 'os_workspace_updates'):
        query, = [q for q in sql if 'FROM '+name in q]
        assert 'LIMIT 51' in query
        plan = list(s.connection.execute('EXPLAIN QUERY PLAN ' + query))
        assert any('USING INDEX' in row[3] for row in plan)
        assert not any('TEMP B-TREE' in row[3] for row in plan)
    assert state.update_receipt('load-0')['baseline'] == 0
    assert state.update_receipt('move-0')['request_id'] == 'move-0'
    assert s.connection.execute('SELECT count(*) FROM os_current_stock').fetchone() == (1,)


def test_returned_tips_remain_used_until_replacement(station):
    from culsma_os.resource_manager.interactors import InventoryUsageInteractor
    s = station
    usage = InventoryUsageInteractor(s.inventory)
    s.inventory.stock.configure('robot', 'physical', {'tips': 3}, {'tips': ['1', '2', '3']})
    receipt = SimpleNamespace(mode='physical', evidence_id='pick', consumed_resources={'tips': 2},
        payload={'consumable_positions': {'tips': ['1', '2']}, 'returned_tip_positions': {'tips': ['2']}})
    usage.record(receipt, 'robot')
    usage.record(receipt, 'robot')
    assert usage.recorded(receipt, 'robot')
    stock = s.inspector.execute()['devices'][0]['consumables']['tips']
    assert stock['available_positions'] == ['3']
    assert stock['returned_tip_positions'] == ['2']
    assert stock['current_load_consumed'] == 2
    assert s.inspector.state.editor(s.snapshot, s.idle)['supplies']['tips']['returned_tip_positions'] == ['2']
    s.entry.execute({'action': 'update', 'request_id': 'refill', 'resource_id': 'tips',
                     'available_positions': ['1', '2', '3']}, 'operator')
    usage.record(receipt, 'robot')
    stock = s.inspector.execute()['devices'][0]['consumables']['tips']
    assert not stock.get('returned_tip_positions')
    assert stock['available_positions'] == ['1', '2', '3']
    assert usage.position_history('robot', 'physical')[0]['returned_tip_positions'] == {'tips': ['2']}
