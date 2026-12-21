"""Operator preparation over the real Hamilton preparer, with no vendor/device execution."""
from copy import deepcopy
from dataclasses import replace
import json
import pytest
from culsma_os.bootstrap import OSApplicationFactory
from tests.support.integration.hamilton import fixture, HamiltonOperationTestBackend


from tests.support.integration.hamilton_setup import SetupFixture


def test_loading_plan_contains_materials_and_native_locations_and_requires_confirmation(fixture):
    compiled, context = fixture
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        run_id, plan = SetupFixture.submit(app, compiled)
        assert plan['preflight']['status'] == 'passed'
        assert app.client.get_run(run_id).status == 'awaiting_setup'
        assert len(plan['items']) == 2
        assert plan['items'][0]['initial_volume_uL'] == 200
        assert plan['items'][0]['initial_contents']['BUFFER']['value'] == 200
        assert all({'carrier','track','site'} <= set(row['placement']) for row in plan['items'])
        assert app.client.lifecycle.reservations.get(run_id) is None
        app.client.run_until_settled(run_id)
        app.client.resume_run(run_id)
        assert not backend.calls
        app.client.begin_setup(run_id, plan['fingerprint'])
        assert app.client.lifecycle.reservations.get(run_id).status == 'active'
        with pytest.raises(ValueError, match='SETUP_EXPLICIT_CONFIRMATION_REQUIRED'):
            app.client.confirm_setup(run_id, plan['fingerprint'])
        app.client.confirm_setup(run_id, plan['fingerprint'], True, 'simulation_fixture')
        app.client.run_until_settled(run_id)
        assert app.client.get_run(run_id).status == 'completed'
        assert len(backend.calls) == 1 and len(backend.calls[0][0].report['member_step_ids']) == 2
        assert backend.calls[0][0].start_tip_index == 0 and backend.calls[0][0].tip_count == 2
        assert not app.client.lifecycle.operations.resource.occupied()
    finally:
        app.close()


def test_next_start_refreshes_the_loading_plan_from_current_stock(fixture):
    compiled, context = fixture
    config = json.loads(context.config_path.read_text())
    config.update(mode='physical')
    config['execution']['tips']['available_positions'] = ['1', '2', '3', '4']
    context.config_path.write_text(json.dumps(config))
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        run, first = SetupFixture.submit(app, compiled)
        assert first['supplies'][0]['positions'] == ['1', '2', '3', '4']
        app.client.begin_setup(run, first['fingerprint'])
        app.client.confirm_setup(run, first['fingerprint'], True)
        assert app.client.run_until_settled(run).status == 'completed'
        other, second = SetupFixture.submit(app, compiled)
        assert other != run and second['supplies'][0]['positions'] == ['3', '4']
        assert len(backend.calls) == 1
    finally:
        app.close()


def test_begin_loading_excludes_other_programs_and_confirmation_cannot_be_skipped(fixture):
    compiled, context = fixture
    app = SetupFixture.app(context)
    try:
        first, plan1 = SetupFixture.submit(app, compiled)
        second, plan2 = SetupFixture.submit(app, compiled)
        app.client.begin_setup(first, plan1['fingerprint'])
        with pytest.raises(ValueError): app.client.begin_setup(second, plan2['fingerprint'])
        with pytest.raises(ValueError): app.client.confirm_setup(second, plan2['fingerprint'], True)
        app.client.run_until_settled(second)
        assert app.client.get_run(second).status == 'awaiting_setup'
    finally:
        app.close()


def test_revision_invalidates_confirmation_and_does_not_release_loading_reservation(fixture):
    compiled, context = fixture
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        run_id, plan = SetupFixture.submit(app, compiled)
        app.client.begin_setup(run_id, plan['fingerprint'])
        app.client.confirm_setup(run_id, plan['fingerprint'], True)
        allocation = plan['items'][0]['allocation_id']
        revised = app.client.revise_setup(run_id, {'fixed': {allocation: {'labware':'source_vessel','well':'1'}}})
        assert revised['fingerprint'] != plan['fingerprint']
        assert revised['confirmation'] is None and revised['phase'] == 'loading'
        assert app.client.lifecycle.reservations.get(run_id).status == 'active'
        with pytest.raises(ValueError, match='SETUP_PLAN_STALE'):
            app.client.confirm_setup(run_id, plan['fingerprint'], True)
        app.client.run_until_settled(run_id)
        assert not backend.calls
        app.client.confirm_setup(run_id, revised['fingerprint'], True, 'simulation_fixture')
        app.client.run_until_settled(run_id)
        assert len(backend.calls) == 1 and len(backend.calls[0][0].report['member_step_ids']) == 2
        assert backend.calls[0][0].report['bindings'][0]['labware'] == 'source_vessel'
    finally:
        app.close()


@pytest.mark.parametrize('confirmed', [False, True])
def test_restart_preserves_loading_gate_and_matching_confirmation(fixture, confirmed):
    compiled, context = fixture
    app = SetupFixture.app(context)
    run_id, plan = SetupFixture.submit(app, compiled)
    app.client.begin_setup(run_id, plan['fingerprint'])
    if confirmed: app.client.confirm_setup(run_id, plan['fingerprint'], True, 'simulation_fixture')
    app.close()
    backend = HamiltonOperationTestBackend()
    restarted = SetupFixture.app(context, backend)
    try:
        restarted.client.take_over_run(run_id)
        restarted.client.start()
        restarted.client.run_until_settled(run_id)
        assert len(backend.calls) == (1 if confirmed else 0)
        if confirmed:
            assert len(backend.calls[0][0].report['member_step_ids']) == 2
        assert restarted.client.get_run(run_id).status == ('completed' if confirmed else 'awaiting_setup')
    finally:
        restarted.close()


def test_configuration_change_rejects_old_confirmation(fixture):
    compiled, context = fixture
    app = SetupFixture.app(context)
    run_id, plan = SetupFixture.submit(app, compiled)
    app.close()
    raw = json.loads(context.config_path.read_text())
    raw['execution']['liquid_class'] = 'changed'
    context.config_path.write_text(json.dumps(raw))
    app = SetupFixture.app(context)
    try:
        with pytest.raises(ValueError, match='SETUP_PLAN_STALE'):
            app.client.begin_setup(run_id, plan['fingerprint'])
    finally:
        app.close()


def test_confirmation_and_cancellation_are_idempotent_before_any_device_action(fixture):
    compiled, context = fixture
    app = SetupFixture.app(context)
    try:
        run_id, plan = SetupFixture.submit(app, compiled)
        app.client.begin_setup(run_id, plan['fingerprint'])
        first = app.client.confirm_setup(run_id, plan['fingerprint'], True)
        assert app.client.confirm_setup(run_id, plan['fingerprint'], True) == first
        app.client.cancel_run(run_id)
        assert app.client.get_run(run_id).status == 'cancelled'
        assert app.client.lifecycle.reservations.get(run_id).status == 'released'
    finally:
        app.close()


def test_plate_group_is_automatically_bound_as_one_physical_plate(fixture):
    _, context = fixture
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    raw = json.loads(context.config_path.read_text())
    raw['bindings'] = {}
    raw['well_positions'] = {'destination_plate': {'A1':'1', 'B1':'2'}}
    context.config_path.write_text(json.dumps(raw))
    source = context.config_path.parent/'plate.culs'
    source.write_text('let source=tube(capacity=2000uL,load=[content(kind=formulation,type=buffer,code="BUFFER"):200uL]);'
        'let p=plate(format="96well",capacity=2000uL); let w=p[A1:B1];'
        'w[0] << [source:50uL]; w[1] << [source:50uL];')
    compiled = CompilationInteractor().compile([source])
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        run_id, plan = SetupFixture.submit(app, compiled)
        wells = [row for row in plan['items'] if row['kind']=='well']
        assert len(plan['loadout'])==2
        plate_load = next(row for row in plan['loadout'] if row['labware']=='destination_plate')
        assert len(plate_load['containers'])==2
        assert len(wells)==2
        assert {row['address']['labware'] for row in wells}=={'destination_plate'}
        assert {row['address']['well'] for row in wells}=={'A1','B1'}
        source_row = next(row for row in plan['items'] if row['kind']=='tube')
        assert source_row['address']['labware']=='source_vessel'
        app.client.begin_setup(run_id, plan['fingerprint'])
        app.client.confirm_setup(run_id, plan['fingerprint'], True, 'simulation_fixture')
        app.client.run_until_settled(run_id)
        assert app.client.get_run(run_id).status=='completed'
        assert len(backend.calls) == 1 and len(backend.calls[0][0].report['member_step_ids']) == 2
        report = backend.calls[0][0].report
        positions = {b['container_id']: b['position'] for b in report['bindings']}
        assert [positions[r['intent']['target']['container_id']] for r in report['requests']] == ['1','2']
    finally:
        app.close()


def test_local_cli_show_begin_confirm_and_resume_use_the_same_saved_plan(fixture, monkeypatch, capsys):
    compiled, context = fixture
    backend = HamiltonOperationTestBackend()
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonVenusBackendFactory
    from culsma_os.cli import CulsmaOSCLI
    monkeypatch.setattr(HamiltonVenusBackendFactory, 'build', lambda self, configuration, workspace: backend)
    app = SetupFixture.app(context)
    run_id, plan = SetupFixture.submit(app, compiled)
    app.close()
    common = [run_id, '--host-db', str(context.database_path), '--driver', 'hamilton-agent',
              '--driver-config', str(context.config_path)]
    for action in ['show','begin','confirm']:
        args = ['setup', *common, '--action', action]
        if action != 'show': args += ['--fingerprint', plan['fingerprint']]
        if action == 'confirm': args += ['--acknowledge']
        with pytest.raises(SystemExit) as result: CulsmaOSCLI.main(args)
        assert result.value.code == 0
        response = json.loads(capsys.readouterr().out)
        assert response['fingerprint'] == plan['fingerprint']
        assert not backend.calls
    with pytest.raises(SystemExit) as result: CulsmaOSCLI.main(['resume', *common])
    assert result.value.code == 0
    response = json.loads(capsys.readouterr().out)
    assert response['status']=='completed' and len(backend.calls) == 1 and len(backend.calls[0][0].report['member_step_ids']) == 2


def test_dispatch_guard_rejects_a_confirmation_removed_after_runtime_preparation(fixture):
    compiled, context = fixture
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        run_id, plan = SetupFixture.submit(app, compiled)
        app.client.begin_setup(run_id, plan['fingerprint'])
        app.client.confirm_setup(run_id, plan['fingerprint'], True, 'simulation_fixture')
        # Reach the first hardware boundary without invoking the operation scheduler.
        app.client.lifecycle.runs.prepare_ready_run(run_id)
        assert app.client.get_run(run_id).status=='waiting'
        setup = app.client.tasks.setup
        record = setup.get(run_id)
        record.update(phase='loading', confirmation=None)
        setup.repository.save(run_id, record, record['revision'])
        app.client.lifecycle.operations.dispatch_ready(run_id)
        assert not backend.calls
        assert app.client.get_run(run_id).status=='needs_reconciliation'
    finally:
        app.close()


def test_resident_submission_waits_for_the_same_operator_setup_and_durable_commands(fixture):
    from culsma_os.lifecycle_manager.models import ResidentHostSettings
    from tests.support.integration.resident_host import ResidentHarness
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory
    _, context = fixture
    backend = HamiltonOperationTestBackend()
    class HamiltonHarness(ResidentHarness):
        def serve(self):
            try:
                applications = OSApplicationFactory({'hamilton-agent': HamiltonOSDeviceFactory(backend_factory=backend)})
                self.host = applications.build_resident_host(self.settings)
                self.host.serve()
            except BaseException as error:
                self.errors.append(error)
    harness = HamiltonHarness(context.database_path.parent)
    harness.context = context
    harness.settings = ResidentHostSettings(context, harness.endpoint, 0.01)
    try:
        harness.start()
        receipt = harness.client.execute({'action':'submit','source':str(context.config_path.parent/'transfer.culs')})
        run_id = receipt['run_id']
        harness.wait(lambda: harness.status(run_id)['status']=='awaiting_setup')
        # Admission precedes asynchronous plan generation. setup-show explicitly
        # returns not_generated until the worker has persisted the fingerprint.
        harness.wait(lambda: 'fingerprint' in harness.client.execute({'action':'setup-show','run_id':run_id}))
        plan = harness.client.execute({'action':'setup-show','run_id':run_id})
        assert not backend.calls
        for action in ['begin','confirm']:
            request_id = 'test-setup-'+action
            payload = {'action':'setup-'+action,'run_id':run_id,'request_id':request_id,
                       'setup_fingerprint':plan['fingerprint'],'setup_acknowledged':action=='confirm'}
            harness.client.execute(payload)
            status = {'action':'setup-status','run_id':run_id,'request_id':request_id}
            harness.wait(lambda: harness.client.execute(status)['status']!='pending')
            completed = harness.client.execute(status)
            assert completed['status']=='completed', completed
            assert harness.client.execute(payload)['status']=='completed'
            if action=='begin':
                assert not backend.calls
                assert harness.status(run_id)['status']=='awaiting_setup'
        harness.wait(lambda: harness.status(run_id)['status']=='completed')
        assert len(backend.calls) == 1 and len(backend.calls[0][0].report['member_step_ids']) == 2
    finally:
        harness.stop()


def test_automatic_setup_is_simulation_only_and_idempotent(fixture):
    compiled,context=fixture
    backend=HamiltonOperationTestBackend()
    app=SetupFixture.app(context,backend)
    try:
        run_id,plan=SetupFixture.submit(app,compiled)
        setup=app.client.tasks.setup
        original=setup.snapshot
        setup.snapshot=replace(original,mode='physical')
        assert setup.start_automatic(run_id) is False
        assert app.client.get_run(run_id).status == 'awaiting_setup'
        assert setup.reservations.get(run_id) is None and not backend.calls
        setup.snapshot=original
        assert setup.start_automatic(run_id) is True
        confirmed=setup.get(run_id)
        assert setup.start_automatic(run_id) is True and setup.get(run_id) == confirmed
        assert confirmed['confirmation']['source'] == 'simulation_fixture'
        app.client.run_until_settled(run_id)
        assert app.client.get_run(run_id).status == 'completed' and len(backend.calls) == 1 and len(backend.calls[0][0].report['member_step_ids']) == 2
    finally:
        app.close()


def test_small_water_prepare_cancel_prepare_uses_compiled_allocations_without_config_edits(fixture):
    _, context = fixture
    compiled = SetupFixture.small_water(context)
    before = context.config_path.read_bytes()
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        plans = []
        for _ in range(2):
            run_id, initial = SetupFixture.submit(app, compiled)
            ids = {item['kind']: item['allocation_id'] for item in initial['items']}
            assert set(ids) == {'tube','well'}
            plan = app.client.revise_setup(run_id, {'fixed':{
                ids['tube']:{'labware':'source_vessel','well':'1'},
                ids['well']:{'labware':'destination_plate','well':'A4'}}})
            assert plan['preflight']['status'] == 'passed', plan['preflight']
            assert [(i['address']['labware'],i['address']['well']) for i in plan['items']] == [
                ('source_vessel','1'),('destination_plate','A4')]
            assert plan['items'][0]['placement']['site'] == '4'
            plans.append(plan)
            app.client.begin_setup(run_id,plan['fingerprint'])
            app.client.cancel_run(run_id)
            assert app.client.get_run(run_id).status == 'cancelled'
            assert app.client.lifecycle.reservations.get(run_id).status == 'released'
        assert [i['allocation_id'] for i in plans[0]['items']] == [i['allocation_id'] for i in plans[1]['items']]
        assert context.config_path.read_bytes() == before
        assert not backend.calls
    finally:
        app.close()


def test_small_water_position_receipts_survive_restart_and_new_run_store(fixture):
    _, context = fixture
    compiled = SetupFixture.small_water(context)
    observed = []
    for index in range(2):
        backend = HamiltonOperationTestBackend()
        current = replace(context, database_path=context.database_path.with_name(f'run-{index}.sqlite3'))
        app = SetupFixture.app(current, backend)
        try:
            run_id, plan = SetupFixture.submit(app, compiled)
            app.client.begin_setup(run_id,plan['fingerprint'])
            app.client.confirm_setup(run_id,plan['fingerprint'],True,'simulation_fixture')
            app.client.run_until_settled(run_id)
            assert app.client.get_run(run_id).status == 'completed'
            assert len(backend.calls) == 1
            observed.append(backend.calls[0][0].report['resource_positions'])
        finally:
            app.close()
    assert observed == [{'tips':['65']},{'tips':['66']}]


def test_planned_return_does_not_create_return_evidence(fixture):
    compiled, context = fixture
    config = json.loads(context.config_path.read_text())
    config['execution']['pipetting']['tip_disposal'] = 'return_to_origin'
    context.config_path.write_text(json.dumps(config))
    backend = HamiltonOperationTestBackend()
    app = SetupFixture.app(context, backend)
    try:
        run, plan = SetupFixture.submit(app, compiled)
        assert plan['preflight']['status'] == 'passed'
        app.client.begin_setup(run, plan['fingerprint'])
        app.client.confirm_setup(run, plan['fingerprint'], True, 'simulation_fixture')
        app.client.run_until_settled(run)
        assert app.client.get_run(run).status == 'completed'
        prepared, _ = backend.calls[0]
        assert prepared.report['tip_disposal'] == 'return_to_origin'
        assert prepared.tip_count == 2
        from culsma_os.driver_framework.models import ConsumableUsage
        evidence = app.client.lifecycle.evidence
        facts = [evidence.find_evidence(a.effect_id) for a in evidence.attempts_for_device(config['device_id'])]
        assert [item for fact in facts if fact for item in fact.consumables] == [
            ConsumableUsage(rack, len(positions), tuple(positions))
            for rack, positions in prepared.report['resource_positions'].items()]
        history = evidence.consumable_position_history(config['device_id'], 'simulation')
        assert len(history) == 1
        assert history[0]['positions'] == prepared.report['resource_positions']
        assert 'returned_tip_positions' not in history[0]
    finally:
        app.close()
