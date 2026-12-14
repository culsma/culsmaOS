"""Resident reconfiguration and restart: fake devices, real OS worker lifecycle."""
from dataclasses import replace
import json
import pytest
from culsma_os.driver_framework.execution_mode import (
    ExecutionMode,SimulationExecutionImplementation,PhysicalExecutionImplementation)
from tests.support.common import FakeSessionFactory
from tests.support.integration.resident_host import ResidentHarness
from tests.support.integration.configuration_activation import activation_payload
from tests.support.workspace_manager.manual_update import ManualStockFactory


class ModeSessionFactory(FakeSessionFactory):
    def __init__(self):
        super().__init__()
        self.snapshots=[]

    def legacy_execution_selection(self, configuration):
        return {'mode':'simulation','simulator':'vendor'}

    def execution_implementations(self):
        return (SimulationExecutionImplementation('vendor','Simulator',self.build_selected),
                PhysicalExecutionImplementation('Hardware',self.build_selected))

    def build_selected(self, context, selection):
        assert all(port.closed for port in self.ports), 'Only one station worker may own devices'
        port,snapshot,positions,capacities,mapper=super().build(context)
        snapshot=replace(snapshot,mode=selection.mode,shared_resources=('fake:gantry',),
            instrument_drivers={'pipetting':('transfer',),'incubator':('thermal_hold',)})
        self.snapshots.append(snapshot)
        return port,snapshot,positions,capacities,mapper


def test_switch_physical_and_restart_preserves_selection_and_device_inventory(tmp_path):
    initial=tmp_path/'initial.json';initial.write_text(json.dumps({
        'execution_selection':{'mode':'simulation','simulator':'vendor'}}))
    sessions=ModeSessionFactory()
    resident=ResidentHarness(tmp_path,sessions,config=initial).start()
    try:
        baseline=sessions.snapshots[-1]
        target={'execution_selection':{'mode':'physical','simulator':None}}
        resident.client.execute(activation_payload(resident,target))
        resident.wait(lambda:resident.client.execute({'action':'configuration-status'})['receipt']['status']=='applied')
        assert sessions.snapshots[-1].mode is ExecutionMode.PHYSICAL
        assert sessions.snapshots[-1].instrument_drivers==baseline.instrument_drivers
        assert sessions.ports[0].closed and not sessions.ports[-1].closed
        assert not any(port.executions for port in sessions.ports)
    finally: resident.stop()
    restarted=ResidentHarness(tmp_path,sessions,config=initial).start()
    try:
        assert sessions.snapshots[-1].mode is ExecutionMode.PHYSICAL
        assert sessions.snapshots[-1].instrument_drivers==baseline.instrument_drivers
        restored=restarted.client.execute({'action':'configuration-status'})
        assert restored['active']['origin']['draft_id']=='test-draft'
        restarted.client.execute(activation_payload(restarted,
            {'execution_selection':{'mode':'simulation','simulator':'vendor'}},'back-to-simulation'))
        restarted.wait(lambda:restarted.client.execute({'action':'configuration-status'})['receipt']['status']=='applied')
        assert sessions.snapshots[-1].mode is ExecutionMode.SIMULATION
        assert sessions.snapshots[-1].instrument_drivers==baseline.instrument_drivers
    finally: restarted.stop()


class SwitchingSystems(ManualStockFactory):
    """One fake device with the same IDs in both systems. Never opens hardware."""
    def execution_implementations(self):
        return (SimulationExecutionImplementation('model', 'Virtual', self.selected),
                PhysicalExecutionImplementation('Physical test double', self.selected))

    def build_configuration_snapshot_reader(self):
        return self

    def execute(self, path):
        from culsma_os.device_manager.models import DeviceConfigurationSnapshot
        configuration = json.loads(path.read_text())
        capacity = configuration['capacity']
        return DeviceConfigurationSnapshot('fake', configuration['execution_selection']['mode'],
            'r1', ('fake:gantry',), consumable_capacities={'tips': capacity},
            consumable_positions={'tips': [str(i + 1) for i in range(capacity)]},
            motion_capabilities={'initial_locations': {'plate': 'left'},
                                 'destinations': ['left', 'right'], 'movable_labware': ['plate']})

    def selected(self, context, selection):
        port, _, *rest = super().build(context)
        port.restore_labware_positions = lambda revision, positions: setattr(port, 'placement', (revision, positions))
        execute = port.execute
        port.execute = lambda *args: {**execute(*args), 'mode': selection.mode.value}
        return port, self.execute(context.config_path), *rest


def configuration(virtual, capacity=96):
    return {'execution_selection': {'mode': 'simulation' if virtual else 'physical',
                                    'simulator': 'model' if virtual else None}, 'capacity': capacity}


def test_preflight_reads_only_the_selected_system_after_switch_and_reopen(tmp_path):
    from culsma_os.bootstrap import OSApplicationFactory
    from culsma_os.program_manager.models import HostBuildContext
    from tests.support.common import ProgramFixture

    class Systems(SwitchingSystems):
        def selected(self, context, selection):
            port, *rest = super().selected(context, selection)
            port.transfer_assessor = self
            return port, *rest

        def consumable_projection(self, stock):
            return self

        def project_transfer(self, intent, bindings, expectations):
            return [], {'tips': 1}

    factory = OSApplicationFactory({'fake': Systems()})
    config = tmp_path / 'system.json'
    database = tmp_path / 'system.sqlite3'
    context = HostBuildContext(database, 'fake', config, tmp_path / 'out', 'local')
    identities = {}
    for virtual, count in ((False, 1), (True, 3), (False, 1), (True, 3)):
        config.write_text(json.dumps(configuration(virtual)))
        app = factory.build(context)
        try:
            app.client.start()
            state = app.system.state
            if virtual not in identities:
                state.update(state.device, {'action': 'update', 'request_id': 'load', 'resource_id': 'tips',
                    'available_positions': [str(n + 1) for n in range(count)]},
                    'operator', app.system.lifecycle.reservations.repository, lambda: None)
                identities[virtual] = state.system_id
            before = state.get()
            request = ProgramFixture.request()
            report, errors = app.client.execution.host.preflight.inspect(request.plan, request.state, 'preview')
            assert report['system_id'] == identities[virtual]
            assert report['consumables']['tips'] == {'initial': count, 'required': 2, 'remaining': count - 2}
            assert report['status'] == ('passed' if virtual else 'rejected')
            assert bool(errors) == (count < 2)
            assert state.get() == before
        finally:
            app.close()
    assert identities[True] != identities[False]


def switch(host, target, request_id):
    host.client.execute(activation_payload(host, target, request_id))
    host.wait(lambda: host.client.execute({'action': 'activation-status', 'request_id': request_id})
              ['receipt']['status'] == 'applied')


def workspace(host, action='read', **values):
    return host.client.execute({'action': 'workspace-state', 'workspace_state_origin': 'operator',
                                'workspace_state_request': {'action': action, **values}})


def run_once(host, request_id):
    run = host.submit(request_id=request_id)['run_id']
    host.wait(lambda: host.status(run)['status'] in {'completed', 'failed', 'needs_reconciliation'})
    assert host.status(run)['status'] == 'completed', host.status(run)
    host.wait(lambda: not host.client.execute({'action': 'device-status'})['resources']['station_reservations'])


@pytest.mark.parametrize('virtual_first', [False, True])
def test_switch_validates_stock_in_target_system_before_replacing_worker(tmp_path, virtual_first):
    initial = tmp_path / 'initial.json'
    initial.write_text(json.dumps(configuration(virtual_first)))
    sessions = SwitchingSystems()
    host = ResidentHarness(tmp_path, sessions, config=initial).start()
    try:
        run_once(host, 'consume')
        assert workspace(host)['supplies']['tips']['available_count'] == 94
        switch(host, configuration(not virtual_first), 'other')
        assert workspace(host)['supplies']['tips']['available_count'] == 96
        worker = sessions.ports[-1]
        with pytest.raises(ValueError, match='CONFIGURATION_CONSUMABLE_HISTORY_CONFLICT'):
            host.client.execute(activation_payload(host, configuration(virtual_first, 1), 'too-small'))
        assert sessions.ports[-1] is worker and not worker.closed
        switch(host, configuration(virtual_first), 'return')
        assert workspace(host)['supplies']['tips']['available_count'] == 94
    finally:
        host.stop()


def test_virtual_and_physical_state_survive_switch_and_cold_start(tmp_path):
    initial = tmp_path / 'initial.json'
    initial.write_text(json.dumps(configuration(False)))
    sessions = SwitchingSystems()
    host = ResidentHarness(tmp_path, sessions, config=initial).start()
    try:
        physical = host.client.execute({'action': 'device-status'})
        receipt = workspace(host, 'update', request_id='box', resource_id='tips', available_positions=['1','3','5'])
        assert receipt['system_id'] == physical['system_id']
        switch(host, configuration(True), 'virtual')
        virtual = host.client.execute({'action': 'device-status'})
        setting = host.client.execute({'action': 'workflow-simulation-setting',
                                       'workflow_enabled': True, 'workflow_revision': 0})
        assert virtual['station_store'] == physical['station_store']
        assert virtual['system_id'] != physical['system_id']
        assert workspace(host)['supplies']['tips']['available_count'] == 96
        workspace(host, 'update', request_id='box', resource_id='tips', available_positions=['1','2','3','4'])
        workspace(host, 'update', request_id='plate', labware_positions={'plate': 'right'})
        run_once(host, 'virtual-run')
        assert sessions.ports[-1].placement == (1, {'plate': 'right'})
        assert workspace(host)['supplies']['tips']['available_count'] == 2
    finally:
        host.stop()
    host = ResidentHarness(tmp_path, sessions, config=initial).start()
    try:
        for request_id, target, location, count, positions in (
                (None, virtual, 'right', 2, ['1','2','3','4']),
                ('physical', physical, 'left', 3, ['1','3','5']),
                ('virtual-again', virtual, 'right', 2, ['1','2','3','4'])):
            if request_id:
                switch(host, configuration(target is virtual), request_id)
            panel = workspace(host)
            assert panel['system_id'] == target['system_id']
            status = host.client.execute({'action': 'host-status'})
            if target is virtual:
                assert status['workflow_simulation'] == setting
            else:
                assert 'workflow_simulation' not in status
            assert panel['positions'] == {'plate': location}
            assert panel['supplies']['tips']['available_count'] == count
            receipt = workspace(host, 'status', request_id='box')
            assert receipt['system_id'] == panel['system_id']
            assert receipt['positions'] == positions
            if target is physical:
                run_once(host, 'physical-test-double')
                assert workspace(host)['supplies']['tips']['available_count'] == 1
    finally:
        host.stop()
