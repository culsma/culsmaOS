"""Original OS device contract with an external Hamilton plugin and labelled doubles."""
import json
import pytest
from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.program_manager.interactors.compilation import CompilationInteractor
from tests.support.integration.hamilton import fixture, HamiltonOperationTestBackend, HamiltonSetupFixture


def test_original_os_pipeline_executes_two_transfers_through_external_device_port(fixture,monkeypatch):
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory
    compiled,context=fixture
    backend=HamiltonOperationTestBackend()
    factory=HamiltonOSDeviceFactory(backend_factory=backend)
    class Entry:
        def load(self): return lambda:factory
    import culsma_os.bootstrap as composition
    calls=[]
    def entries(**kwargs):
        calls.append(kwargs)
        return [Entry()]
    monkeypatch.setattr(composition,'entry_points',entries)
    app=OSApplicationFactory(session_factories={}).build(context)
    try:
        assert callable(app.host.gateway.port.prepare) and callable(app.host.gateway.port.execute)
        result=HamiltonSetupFixture.execute(app,compiled)
        assert result.ok, result.diagnostics
        assert calls==[{'group':'culsma.os_devices','name':'hamilton-agent'}]
        assert len(backend.calls) == 1
        method, attempt_id = backend.calls[0]
        requests = method.report['requests']
        assert [r['intent']['aliquots'][0]['volume_uL'] for r in requests] == [50, 50]
        assert [r['step_id'] for r in requests] == method.report['member_step_ids']
        run_id=result.user_result['os']['run_id']
        attempts=app.client.lifecycle.evidence.attempts_for_run(run_id)
        assert len(attempts) == 3  # method receipt and two corresponding action records
        assert sum(a.attempt_id == attempt_id for a in attempts) == 1
        assert all(app.client.lifecycle.evidence.find_evidence(a.effect_id).outcome=='completed' for a in attempts)
        assert sorted(c['volume_uL'] for c in result.state.artifacts['material_state']['containers'].values())==[100,100]
        assert app.host.material.get(run_id)[2]==2
        assert not app.client.lifecycle.operations.resource.occupied()
        assert method.start_tip_index == 0 and method.tip_count == 2
    finally: app.close()


def test_unknown_remote_operation_uses_original_isolation_and_blocks_next_transfer(fixture):
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory
    compiled,context=fixture
    backend=HamiltonOperationTestBackend('unknown')
    app=OSApplicationFactory(session_factories={'hamilton-agent':HamiltonOSDeviceFactory(backend_factory=backend)}).build(context)
    try:
        result=HamiltonSetupFixture.execute(app,compiled)
        assert not result.ok
        run_id=result.user_result['os']['run_id']
        assert app.client.get_run(run_id).status=='needs_reconciliation'
        assert len(backend.calls)==1
        assert app.client.lifecycle.operations.resource.occupied()
        assert app.host.gateway.port.next_tip_index==0
        _, material, version=app.host.material.get(run_id)
        assert version==0
        assert sorted(c['volume_uL'] for c in material['containers'].values())==[0,200]
    finally: app.close()


def test_original_language_cli_routes_through_installed_hamilton_os_entries(fixture,monkeypatch,tmp_path,capsys):
    import sys
    from culsma import cli
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonVenusBackendFactory
    _,context=fixture
    backend=HamiltonOperationTestBackend()
    monkeypatch.setattr(HamiltonVenusBackendFactory,'build',lambda self,configuration,workspace:backend)
    source=context.config_path.parent/'transfer.culs'
    monkeypatch.setattr(sys,'argv',['culsma','run',str(source),'--driver','hamilton-agent',
        '--driver-config',str(context.config_path),'--artifacts-dir',str(tmp_path/'cli-artifacts'),'--json'])
    with pytest.raises(SystemExit) as exit_result:
        cli.main()
    assert exit_result.value.code == 1
    output=json.loads(capsys.readouterr().out)
    assert output['report']['os']['status']=='awaiting_setup'
    assert output['report']['os']['setup']['phase']=='planned'
    assert len(backend.calls)==0


def test_transfer_session_does_not_advertise_unimplemented_processing(fixture):
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory
    _, context = fixture
    port, snapshot, _, _, _ = HamiltonOSDeviceFactory(
        backend_factory=HamiltonOperationTestBackend()).build(context)
    try:
        assert snapshot.supports_transfer is True
        assert snapshot.processing_capabilities == {}
        assert snapshot.motion_capabilities == {}
        assert snapshot.feedback_capabilities.completion_units == ('operation', 'batch')
    finally:
        port.close()


@pytest.mark.parametrize('operation', [
    'Incubate(sample=destination,temp=37C,duration=30s);',
    'agit(sample=destination,mode=centrifuge,drive=500g,duration=30s);',
])
def test_unsupported_processing_is_rejected_before_any_hamilton_transfer(fixture, operation):
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory
    _, context = fixture
    source = context.config_path.parent / 'transfer.culs'
    source.write_text(source.read_text() + '\n' + operation)
    compiled = CompilationInteractor().compile([source])
    backend = HamiltonOperationTestBackend()
    app = OSApplicationFactory(session_factories={
        'hamilton-agent': HamiltonOSDeviceFactory(backend_factory=backend)}).build(context)
    try:
        result = app.execute(compiled.plan, compiled.state)
        assert not result.ok
        assert not backend.calls
        assert app.host.gateway.port.next_tip_index == 0
    finally:
        app.close()
