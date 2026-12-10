from contextlib import contextmanager
from types import SimpleNamespace
import sqlite3

import pytest
from culsma_os.run_progress.execution import RunProgressExecution, BoundExecutionProgress
from culsma_os.run_progress.repository import RunProgressRepository
from culsma_os.storage import ReadOnlyDatabaseSnapshot


def plan(run='run-1'):
    return SimpleNamespace(context=SimpleNamespace(run_id=run, mode='simulation'),
        effect_id='effect', intent=SimpleNamespace(step_id='step-1'),
        description={'operation_kind': 'thermal_hold'})



class ObservingPort:
    @contextmanager
    def observe_progress(self, callback):
        self.callback = callback
        try:
            yield
        finally:
            self.callback = None



def test_observed_dispatch_keeps_identity_and_last_action(tmp_path):
    connection = sqlite3.connect(tmp_path / 'progress.db')
    repository = RunProgressRepository(connection)
    port = ObservingPort()
    def operation():
        port.callback({'run_id': 'forged', 'state': 'observed', 'source': 'vendor_trace',
                       'action': 'Aspirate', 'action_state': 'start'})
        return {'outcome': 'completed'}
    result = RunProgressExecution(repository).execute_with_progress(port, plan(), 'attempt', operation)
    assert result == {'outcome': 'completed'} and port.callback is None
    with ReadOnlyDatabaseSnapshot(tmp_path / 'progress.db') as snapshot:
        saved = repository.load_latest_observation(snapshot, 'run-1')
    assert saved['run_id'] == 'run-1' and saved['attempt_id'] == 'attempt'
    assert saved['state'] == 'returned' and saved['action'] == 'Aspirate'
    connection.close()



def test_progress_failure_does_not_change_device_result():
    def unavailable(*args):
        raise OSError('display storage unavailable')
    repository = SimpleNamespace(save_latest_observation=unavailable)
    assert RunProgressExecution(repository).execute_with_progress(object(), plan(), 'a',
        lambda: {'outcome': 'completed'}) == {'outcome': 'completed'}



def test_opentrons_adapter_delivers_progress_with_os_dispatch_identity():
    from culsma_opentrons.progress import OpentronsRunProgress
    from culsma_opentrons.integrations.culsma_os.adapters import OpentronsExecutionAdapter
    progress, records = OpentronsRunProgress(), []
    adapter = OpentronsExecutionAdapter(SimpleNamespace(observe_progress=progress.observe))
    repository = SimpleNamespace(save_latest_observation=lambda run, value: records.append(value))
    def operation():
        progress.execute(SimpleNamespace(step_id='step-1'), 'transfer',
                         lambda: SimpleNamespace(outcome='completed'))
        return {'outcome': 'completed'}
    result = RunProgressExecution(repository).execute_with_progress(adapter, plan(), 'attempt', operation)
    assert result == {'outcome': 'completed'}
    assert [r['completed_count'] for r in records if r['source'] == 'opentrons_simulator'] == [0, 1]
    assert all(r['run_id'] == 'run-1' and r['attempt_id'] == 'attempt' for r in records)
    assert records[-1]['state'] == 'returned' and records[-1]['completed_count'] == 1
    assert progress.observer.get() is None



def test_opentrons_legacy_session_needs_no_progress_api():
    from culsma_opentrons.integrations.culsma_os.adapters import OpentronsExecutionAdapter
    records = []
    RunProgressExecution(SimpleNamespace(save_latest_observation=lambda run, value: records.append(value))).execute_with_progress(
        OpentronsExecutionAdapter(object()), plan(), 'attempt', lambda: {'outcome': 'completed'})
    assert [r['state'] for r in records] == ['dispatched', 'returned']
    assert all('completed_count' not in r for r in records)



def test_exception_records_interruption_and_restores_observer():
    records = []
    port = ObservingPort()
    def fail():
        raise RuntimeError('device failure')
    with pytest.raises(RuntimeError, match='device failure'):
        RunProgressExecution(SimpleNamespace(save_latest_observation=lambda run, value: records.append(value))).execute_with_progress(
            port, plan(), 'attempt', fail)
    assert records[-1]['state'] == 'interrupted' and port.callback is None


def test_bound_observations_keep_each_attempt_separate_and_reject_identity_overrides():
    records = []
    repository = SimpleNamespace(save_latest_observation=lambda run, value: records.append(value))
    first = BoundExecutionProgress(repository, {'run_id': 'r1', 'attempt_id': 'a1'})
    second = BoundExecutionProgress(repository, {'run_id': 'r2', 'attempt_id': 'a2'})
    first.record_driver_observation({'action': 'aspirate', 'completed_count': 0,
                                    'attempt_id': 'forged', 'run_id': 'r2', 'extra': 'ignored'})
    second.record_driver_observation({'state': 'dispatched'})
    first.record_driver_observation({'action_state': 'complete', 'completed_count': 1})
    assert records[0] == {'run_id': 'r1', 'attempt_id': 'a1', 'action': 'aspirate', 'completed_count': 0}
    assert records[1] == {'run_id': 'r2', 'attempt_id': 'a2', 'state': 'dispatched'}
    assert records[2] == {**records[0], 'action_state': 'complete', 'completed_count': 1}
