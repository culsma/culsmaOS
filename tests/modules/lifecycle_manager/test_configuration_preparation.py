"""Reject incompatible stock before requesting a worker switch."""
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
import json
import pytest
from culsma_os.lifecycle_manager.resident.configuration import ConfigurationStockCheck
from culsma_os.system.state.current import CurrentSystemState
from culsma_driver_hamilton.integrations.culsma_os.interactors.configuration_snapshot import HamiltonConfigurationSnapshotInteractor
from tests.support.integration.hamilton import fixture


def history_devices(device_id, rack, consumed):
    resources = dict(station_usage=[dict(device_id=device_id, mode='simulation', evidence_id='prior',
                                         consumption={rack:consumed})],
                     permits=[], locks=[], station_reservations=[], station_locks=[], supply_loads=[],
                     local_accounting='recorded', station_accounting='recorded')
    evidence = SimpleNamespace(known_consumption={},reserved_consumption={},evidence_ids=[],accounting='recorded')
    inspection = CurrentSystemState(None, SimpleNamespace(read=nullcontext), None,
        SimpleNamespace(inspect=lambda *args,**kw:evidence))
    inspection.observe = lambda: resources
    return SimpleNamespace(system_id='test', stock=inspection.stock)


def test_original_short_pool_conflict_is_detected_before_activation(fixture):
    _, context = fixture
    original = json.loads(context.config_path.read_text())
    rack = original['execution']['tips']['labware']
    original['execution']['tips']['available_positions'] = [str(i) for i in range(3,97)]
    context.config_path.write_text(json.dumps(original))
    candidate = deepcopy(original)
    candidate['execution']['tips']['available_positions'] = [str(i) for i in range(61,67)]
    path = context.config_path.with_name('candidate.json'); path.write_text(json.dumps(candidate))
    checker = ConfigurationStockCheck(HamiltonConfigurationSnapshotInteractor(),
        lambda path: history_devices(original['device_id'],rack,56))
    with pytest.raises(ValueError,match='CONFIGURATION_CONSUMABLE_HISTORY_CONFLICT'):
        checker.validate(path,context.config_path)
    assert json.loads(context.config_path.read_text()) == original
    candidate['execution']['tips']['available_positions'] = list(reversed(original['execution']['tips']['available_positions']))
    path.write_text(json.dumps(candidate))
    with pytest.raises(ValueError,match='preserve the installed ordered pool'):
        checker.validate(path,context.config_path)
    path.write_text(json.dumps(original))
    checker.validate(path,context.config_path)
    selected = deepcopy(original)
    selected['execution']['tips']['selection_positions'] = [str(i) for i in range(61,67)]
    model = selected['layout']['labware'][rack]['model']
    selected['execution']['tip_methods'] = {model:{'min_volume_uL':1,'max_volume_uL':1000,
        'liquid_class':selected['execution']['liquid_class']}}
    path.write_text(json.dumps(selected))
    checker.validate(path,context.config_path)
    selected['execution']['tips']['selection_positions'] = ['97']
    path.write_text(json.dumps(selected))
    with pytest.raises(ValueError,match='installed tip pool'):
        checker.validate(path,context.config_path)


def test_configuration_request_rejects_history_before_worker_stop(fixture):
    import hashlib
    import sqlite3
    from culsma_os.lifecycle_manager.resident.configuration import ResidentConfiguration
    from culsma_os.lifecycle_manager.resident.status import ResidentStatus
    from culsma_os.lifecycle_manager.repository import SqliteResidentConfigurationRepository
    _, context = fixture
    raw = json.loads(context.config_path.read_text())
    rack = raw['execution']['tips']['labware']
    raw['execution']['tips']['available_positions'] = [str(i) for i in range(3,97)]
    context.config_path.write_text(json.dumps(raw))
    candidate = deepcopy(raw)
    candidate['execution']['tips']['available_positions'] = [str(i) for i in range(61,67)]
    connection = sqlite3.connect(':memory:')
    configuration = ResidentConfiguration(SqliteResidentConfigurationRepository(connection),connection)
    configuration.bind(context)
    fingerprint = configuration.fingerprint
    status = ResidentStatus(); status.mark_ready()
    request = SimpleNamespace(request_id='short-pool',driver=context.driver_name,configuration=candidate,
        configuration_fingerprint=fingerprint,configuration_origin={'draft_id':'draft','revision':1,'title':'test',
        'fingerprint':hashlib.sha256(json.dumps(candidate,sort_keys=True,separators=(',',':')).encode()).hexdigest()})
    checker = ConfigurationStockCheck(HamiltonConfigurationSnapshotInteractor(),
        lambda path: history_devices(raw['device_id'],rack,56))
    with pytest.raises(ValueError,match='CONSUMABLE_HISTORY_CONFLICT'):
        configuration.request(request,context,status,checker)
    assert status.snapshot()['status'] == 'ready'
    assert not status.rebuild_requested.is_set()
    assert configuration.repository.receipt('short-pool') is None
    assert configuration.fingerprint == fingerprint
    configuration.close()


def test_candidate_only_becomes_durable_after_ready_and_restart_keeps_old(fixture):
    import hashlib
    import sqlite3
    from culsma_os.lifecycle_manager.resident.configuration import ResidentConfiguration
    from culsma_os.lifecycle_manager.resident.status import ResidentStatus
    from culsma_os.lifecycle_manager.repository import SqliteResidentConfigurationRepository
    _, context = fixture
    path = context.database_path.with_name('activation.sqlite3')
    connection = sqlite3.connect(path)
    configuration = ResidentConfiguration(SqliteResidentConfigurationRepository(connection),connection)
    configuration.bind(context)
    original = configuration.fingerprint
    raw = json.loads(context.config_path.read_text())
    raw['bindings'] = {}
    request = SimpleNamespace(request_id='candidate',driver=context.driver_name,configuration=raw,
        configuration_fingerprint=original,configuration_origin={'draft_id':'draft','revision':1,'title':'test',
        'fingerprint':hashlib.sha256(json.dumps(raw,sort_keys=True,separators=(',',':')).encode()).hexdigest()})
    status = ResidentStatus(); status.mark_ready()
    configuration.request(request,context,status)
    candidate = configuration.apply('candidate',context)
    configuration.verify(candidate)
    assert configuration.repository.active() is None
    assert configuration.repository.receipt('candidate')['status'] == 'starting'
    with pytest.raises(ValueError,match='HOST_RECONFIGURING'):
        status.require_admission()
    configuration.observe(status)
    assert configuration.repository.active() is None
    configuration.close()
    connection = sqlite3.connect(path)
    restarted = ResidentConfiguration(SqliteResidentConfigurationRepository(connection),connection)
    assert restarted.restore(context) == context
    restarted.bind(context)
    assert restarted.fingerprint == original
    assert restarted.repository.receipt('candidate')['status'] == 'interrupted'
    # Retry uses a new request, and only the ready observation commits the candidate.
    request.request_id = 'candidate-again'
    reader = HamiltonConfigurationSnapshotInteractor()
    status = ResidentStatus()
    original_device = reader.execute(context.config_path)
    status.mark_ready(original_device)
    assert status.current_device() is original_device
    restarted.request(request,context,status)
    assert status.current_device() is None
    candidate = restarted.apply(request.request_id,context)
    next_device = reader.execute(candidate.config_path)
    status.mark_ready(next_device)
    assert status.current_device() is None
    restarted.observe(status)
    assert status.current_device() is next_device
    assert restarted.repository.receipt(request.request_id)['status'] == 'applied'
    assert restarted.repository.active()['fingerprint'] == restarted.calculate_fingerprint(candidate)
    assert not status.activation_pending
    restarted.close()


def test_stock_transition_allows_unconsumed_pool_and_independent_mode(fixture):
    _, context = fixture
    original = json.loads(context.config_path.read_text())
    candidate = deepcopy(original)
    rack = original['execution']['tips']['labware']
    candidate['execution']['tips']['available_positions'].reverse()
    path = context.config_path.with_name('candidate.json'); path.write_text(json.dumps(candidate))
    reader = HamiltonConfigurationSnapshotInteractor()
    reader.validate_stock_transition(path,context.config_path,{rack:0})
    candidate['mode']='physical'; path.write_text(json.dumps(candidate))
    reader.validate_stock_transition(path,context.config_path,{rack:1})
    reader.validate_stock_transition(path,None,{rack:1})
