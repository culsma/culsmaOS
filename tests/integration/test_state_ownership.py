"""State belongs to a station and an execution environment, never a run database path."""
from dataclasses import replace
import json

import pytest

from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.driver_framework.execution_mode import SimulationExecutionImplementation
from culsma_os.program_manager.models import CommandRequest, HostBuildContext
from tests.support.common import ProgramFixture
from tests.support.integration.hamilton import fixture as hamilton_fixture
from tests.support.integration.resident_host import ResidentHarness
from tests.support.workspace_manager.manual_update import ManualStockFactory


class SimulationProvider(ManualStockFactory):
    run_only = False
    placement = None

    def execution_implementations(self):
        return tuple(SimulationExecutionImplementation(key, key, self.selected)
                     for key in ('one', 'two', 'scratch'))

    def selected(self, context, selection):
        port, device, *rest = self.build(context)
        scope = 'run' if selection.simulator == 'scratch' or self.run_only else 'station'
        port.simulation_scope = scope
        port.begin_simulation_run = lambda run_id: None
        return port, replace(device, simulation_scope=scope, motion_capabilities=self.placement or {}), *rest


class Station:
    def __init__(self, root):
        self.root = root
        self.provider = SimulationProvider()
        self.factory = OSApplicationFactory({'fake': self.provider})

    def context(self, station, db, simulator):
        path = self.root / (simulator + '.json')
        path.write_text(json.dumps({'execution_selection': {'mode': 'simulation', 'simulator': simulator}}))
        return HostBuildContext(self.root / (db + '.sqlite3'), 'fake', path, self.root / 'out', station)

    def run(self, station, db, simulator):
        c = self.context(station, db, simulator)
        result = self.factory.build_program_runner().execute(CommandRequest(
            [ProgramFixture.source], driver_name='fake', driver_config_path=c.config_path,
            driver_artifacts_dir=c.artifacts_dir, host_database_path=c.database_path, station_id=station))
        assert result['output']['ok']

    def read(self, station, db, simulator):
        app = self.factory.build(self.context(station, db, simulator))
        try:
            app.client.start()
            current = app.system.state.get()['consumables']['tips']
            assert app.system.state.current_loads('fake')[1].get('tips', 0) == current['current_load_consumed']
            return current['known_consumed'], current['available_from_records']
        finally:
            app.close()


pytestmark = pytest.mark.integration


def test_first_open_order_cannot_assign_foreign_receipts(tmp_path):
    station = Station(tmp_path)
    assert station.read('early', 'shared', 'one') == (0, 96)
    station.run('origin', 'shared', 'one')
    assert station.read('origin', 'shared', 'one') == (2, 94)
    assert station.read('early', 'shared', 'one') == (0, 96)
    assert station.read('late', 'shared', 'one') == (0, 96)
    station.run('late', 'shared', 'one')
    assert station.read('late', 'shared', 'one') == (2, 94)
    assert station.read('origin', 'shared', 'one') == (2, 94)


@pytest.mark.parametrize('other', ['two', 'scratch'])
def test_simulators_and_run_only_history_cannot_charge_station(tmp_path, other):
    station = Station(tmp_path)
    station.run('A', 'same', other)
    assert station.read('A', 'same', 'one') == (0, 96)
    station.run('A', 'same', 'one')
    station.run('A', 'same', other)
    assert station.read('A', 'same', 'one') == (2, 94)
    assert station.read('A', 'another', 'one') == (2, 94)


def test_idle_station_can_change_stock_from_another_run_store(tmp_path):
    for index, db in enumerate(('first', 'second', 'first')):
        host = ResidentHarness(tmp_path, ManualStockFactory(), database=tmp_path / (db + '.sqlite3')).start()
        try:
            command = {'action': 'workspace-state', 'workspace_state_origin': 'operator'}
            before = host.client.execute({**command, 'workspace_state_request': {'action': 'read'}})
            assert before['editable'], before
            if db == 'second':
                assert before['supplies']['tips']['available_count'] == 94
                update = {'action': 'update', 'request_id': 'refill', 'resource_id': 'tips',
                          'available_positions': ['9', '10']}
                result = host.client.execute({**command, 'workspace_state_request': update})
                assert result['status'] == 'applied'
            elif index == 2:
                assert before['supplies']['tips']['current_load']['request_id'] == 'refill'
                assert before['supplies']['tips']['available_count'] == 2
            else:
                run = host.submit(request_id='initial')['run_id']
                host.wait(lambda: host.status(run)['status'] == 'completed')
                host.wait(lambda: not host.client.execute({'action': 'device-status'})['resources']['station_reservations'])
        finally:
            host.stop()


def test_resume_posts_interrupted_consumption_before_next_action(tmp_path, monkeypatch):
    station = Station(tmp_path)
    app = station.factory.build(station.context('owner', 'shared', 'one'))
    try:
        app.client.start()
        run_id = app.client.submit_run(ProgramFixture.request())
        def interrupted(*args):
            raise RuntimeError('after journal commit')
        with monkeypatch.context() as patch:
            patch.setattr(app.system.state.usage, 'record', interrupted)
            assert app.client.run_until_settled(run_id).status == 'needs_reconciliation'
        pending, = app.system.journal.pending_for_device('fake')
        assert pending.evidence.consumed_resources == {'tips': 1}
        assert not app.system.state.usage.inventory.recorded(pending.evidence, 'fake')
        assert app.client.resume_run(run_id).status == 'ready'
        assert not app.system.journal.pending_for_device('fake')
        assert app.system.state.usage.inventory.recorded(pending.evidence, 'fake')
        assert app.system.state.get()['consumables']['tips']['known_consumed'] == 1
        assert len(app.host.gateway.port.executions) == 1
        assert app.client.run_until_settled(run_id).status == 'completed'
        assert app.system.state.get()['consumables']['tips']['known_consumed'] == 2
    finally:
        app.close()


def test_unposted_receipt_remains_with_owner_across_restarts(tmp_path, monkeypatch):
    from culsma.runtime.state import init_state

    station = Station(tmp_path)
    owner = station.context('owner', 'shared', 'one')
    app = station.factory.build(owner)

    def interrupted(*args):
        raise KeyboardInterrupt('after journal commit')

    try:
        request = ProgramFixture.request()
        monkeypatch.setattr(app.system.state.usage, 'record', interrupted)
        with pytest.raises(KeyboardInterrupt, match='after journal commit'):
            app.execute(request.plan, init_state(request.plan))
        pending, = app.system.journal.pending_for_device('fake')
        assert pending.evidence.consumed_resources == {'tips': 1}
        assert pending.attempt.context['state_owner']['station_id'] == 'owner'
    finally:
        app.close()

    for name, sim in [('another', 'one'), ('owner', 'two')]:
        foreign = station.factory.build(station.context(name, 'shared', sim))
        try:
            foreign.client.start()
            assert foreign.system.state.get()['consumables']['tips']['known_consumed'] == 0
            assert not foreign.system.state.changes(foreign.system.state.device, pending.attempt.run_id)['operations']
            assert foreign.system.journal.pending_for_device('fake') == (pending,)
            with pytest.raises(ValueError, match='EVIDENCE_ATTEMPT_MISMATCH'):
                foreign.system.state.apply(pending.evidence)
        finally:
            foreign.close()
    for _ in range(2):
        restored = station.factory.build(owner)
        try:
            restored.client.start()
            assert not restored.system.journal.pending_for_device('fake')
            assert restored.system.state.get()['consumables']['tips']['known_consumed'] == 1
            assert not restored.host.gateway.port.executions
        finally:
            restored.close()


@pytest.mark.parametrize('simulator', ['one', 'scratch'])
def test_stop_reservation_never_migrates_to_another_inventory(tmp_path, simulator):
    from types import SimpleNamespace
    from culsma_os.driver_framework.models import PlanContext

    station = Station(tmp_path)
    app = station.factory.build(station.context('A', 'shared', simulator))
    try:
        app.client.start()
        plan = SimpleNamespace(context=PlanContext('run', 'fake', 'simulation', 'r1', 'l', 'c', ()),
                               effect_id='test', intent=SimpleNamespace(step_id='step'),
                               description={'resource_requirements': {'tips': 1}})
        attempt = app.system.state.record_intent(plan, 'try')
        app.system.journal.request_cancellation('run')
        app.system.state.apply_stop(attempt, {'attempt_id': 'try', 'mode': 'simulation',
                                             'state': 'stopped', 'evidence_ref': 'stopped'})
        assert app.system.state.changes(app.system.state.device, 'run')['unconfirmed_reserved'] == {'tips': 1}
        assert app.system.resources.known('fake') == ({'tips': 1} if simulator == 'one' else {})
    finally:
        app.close()
    assert station.read('B', 'shared', 'one') == (0, 96)
    assert station.read('A', 'shared', 'two') == (0, 96)


def test_manual_load_receipt_is_local_to_selected_environment(tmp_path):
    station = Station(tmp_path)
    for name, simulator, expected in [('A', 'one', 96), ('A', 'two', 96), ('B', 'one', 96), ('A', 'one', 2)]:
        app = station.factory.build(station.context(name, 'shared', simulator))
        try:
            app.client.start()
            manager = app.system.state
            before = manager.editor(manager.device, lambda: None)
            assert before['supplies']['tips']['available_count'] == expected
            assert (manager.update_receipt('new-box') is None) == (expected == 96)
            if name == 'A' and simulator == 'one' and expected == 96:
                manager.update(manager.device, {'action': 'update', 'request_id': 'new-box',
                               'resource_id': 'tips', 'available_positions': ['3','4']},
                               'operator', app.system.lifecycle.reservations.repository, lambda: None)
        finally:
            app.close()


def test_official_cli_same_database_different_stations(tmp_path):
    import subprocess
    import sys
    from tests.support.paths import ROOT

    pytest.importorskip('culsma_opentrons')
    deck = ROOT / 'tests/fixtures/driver_framework/opentrons'
    for name, db in [('A', 'shared'), ('B', 'control'), ('C', 'shared')]:
        path = tmp_path / (db + '.sqlite3')
        result = subprocess.run([sys.executable, '-m', 'culsma_os.cli', 'run', str(deck / 'transfer.culs'),
            '--driver', 'opentrons-simulator', '--driver-config', str(deck / 'deck.json'),
            '--station-id', name, '--host-db', str(path), '--artifacts-dir', str(tmp_path / name)],
            capture_output=True, text=True)
        assert result.returncode == 0, result.stderr + result.stdout
        context = HostBuildContext(path, 'opentrons-simulator', deck / 'deck.json', tmp_path / name, name)
        status = OSApplicationFactory().build_device_inspector(context).execute()
        stock = status['devices'][0]['consumables']['tips']
        assert (stock['known_consumed'], stock['available_from_records']) == (2, 94)


def test_hamilton_model_and_motion_share_os_environment_boundaries(tmp_path, hamilton_fixture, monkeypatch):
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory
    from culsma_os.driver_framework.execution_mode import ExecutionSelection, ExecutionMode
    from culsma_os.system.state.storage import StationPathInteractor
    from tests.support.integration.hamilton import HamiltonOperationTestBackend
    _, base = hamilton_fixture
    config = json.loads(base.config_path.read_text())

    paths = StationPathInteractor()
    driver = HamiltonOSDeviceFactory(backend_factory=HamiltonOperationTestBackend())
    root = tmp_path / 'model'
    model = HamiltonOSDeviceFactory()
    monkeypatch.setenv("CULSMA_HAMILTON_LOCAL_WORKSPACE", str(root))
    monkeypatch.setenv("CULSMA_HAMILTON_LOCAL_LOADOUT", str(base.config_path))
    observed = []
    for station, simulator in [('A', 'local_model'), ('A', 'venus'), ('B', 'local_model'), ('A', 'local_model')]:
        selection = ExecutionSelection(ExecutionMode.SIMULATION, simulator)
        context = paths.bind(replace(base, station_id=station, execution_selection=selection))
        port, *_ = driver.build_selected(context, selection)
        try:
            motion = port.motion.repository.path
            assert motion.parent == context.device_state_dir
        finally:
            port.close()
        if simulator == 'local_model':
            backend = model.build_backend(context, driver.configuration_for_execution(config, selection))
            workspace = backend.repository.directory
            assert workspace.is_relative_to(root)
        else:
            workspace = None
        observed.append((motion, workspace))
    assert observed[0] == observed[3]
    assert len({m for m, _ in observed}) == 3
    assert observed[0][1] != observed[2][1]


def test_run_history_does_not_read_station_totals_or_manual_loads(tmp_path):
    station = Station(tmp_path)
    station.run('A', 'shared', 'one')
    app = station.factory.build(station.context('A', 'shared', 'one'))
    try:
        app.client.start()
        manager = app.system.state
        manager.update(manager.device, {'action': 'update', 'request_id': 'refill',
                       'resource_id': 'tips', 'available_positions': ['3', '4']},
                       'operator', app.system.lifecycle.reservations.repository, lambda: None)
    finally:
        app.close()
    station.provider.run_only = True
    for expected in [0, 2]:
        if expected:
            station.run('A', 'shared', 'one')
        view = station.factory.build(station.context('A', 'shared', 'one'))
        try:
            view.client.start()
            state = view.system.state
            history = state.get()['consumables']['tips']
            assert history['known_consumed'] == expected
            assert history['status'] == 'history_only'
            assert state.position_history('fake') == []
            panel = state.editor(state.device, lambda: None)
            assert panel['supplies']['tips']['current_load'] is None
            assert panel['loads'] == []
            assert state.update_receipt('refill') is None
            inspector = station.factory.build_device_inspector(
                station.context('A', 'shared', 'one'), lambda: state.device)
            assert inspector.execute()['resources']['supply_loads'] == []
        finally:
            view.close()
    station.provider.run_only = False
    assert station.read('A', 'shared', 'one') == (2, 2)


def test_another_simulator_with_its_own_run_store_can_initialize_placement(tmp_path):
    station = Station(tmp_path)
    station.run('A', 'first', 'one')
    station.provider.placement = {'initial_locations': {'plate': 'D1'}}
    app = station.factory.build(station.context('A', 'second', 'two'))
    try:
        app.client.start()
        assert app.system.state.get()['positions']['current'] == {'plate': 'D1'}
    finally:
        app.close()
