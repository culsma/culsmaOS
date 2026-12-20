"""Use Hamilton's real HSL generation against a stopped, offline backend."""
import json
import pytest
from tests.support.integration.hamilton import fixture, HamiltonOperationTestBackend
from tests.support.integration.hamilton_setup import SetupFixture


class StoppedBackend(HamiltonOperationTestBackend):
    stop_index = 1

    def cancel_attempt(self, attempt_id, mode, description):
        assert self.calls[-1][1] == attempt_id
        return {'attempt_id': attempt_id, 'mode': mode, 'state': 'stopped', 'evidence_ref': 'stopped-job'}

    def execute(self, plan, attempt_id):
        if self.calls:
            return super().execute(plan, attempt_id)
        from culsma_driver_hamilton.device_models import HamiltonOperationOutcome
        self.calls.append((plan, attempt_id))
        steps = plan.report['member_step_ids']
        return HamiltonOperationOutcome('unknown', {'restart_candidate': {
            'state': 'stopped', 'evidence_ref': 'test-stop', 'returned_step_ids': steps[:self.stop_index],
            'interrupted_step_ids': [steps[self.stop_index]]}}, self.stop_index)


def interrupted(fixture, spare=True, stop_index=1):
    compiled, context = fixture
    config = json.loads(context.config_path.read_text())
    config.update(mode='physical')
    if spare:
        config['execution']['tips']['available_positions'].append('3')
    context.config_path.write_text(json.dumps(config))
    backend = StoppedBackend()
    backend.stop_index = stop_index
    app = SetupFixture.app(context, backend)
    client = app.client
    run, plan = SetupFixture.submit(app, compiled)
    client.begin_setup(run, plan['fingerprint'])
    client.confirm_setup(run, plan['fingerprint'], True)
    assert client.run_until_settled(run).status == 'needs_reconciliation'
    return app, run, plan, backend


def test_first_step_stop_holds_only_first_pickup_without_advancing_checkpoint(fixture):
    app, run, _, backend = interrupted(fixture, stop_index=0)
    try:
        client = app.client
        assert client.cancel_run(run).status == 'cancelled'
        stop = client.lifecycle.run_execution.evidence.find_stop(backend.calls[0][1])
        assert sum(stop['reserved_consumption'].values()) == 1
        assert 'restart_candidate' not in stop
        assert client.lifecycle.operations.material.get(run)[2] == 0
    finally:
        app.close()


def test_stopped_method_requires_new_loading_and_only_emits_remaining_hsl(fixture, monkeypatch):
    app, run, original, backend = interrupted(fixture)
    try:
        client = app.client
        before = client.get_run(run)
        assert client.resume_run(run).status == 'awaiting_setup'
        new = client.setup_plan(run)
        assert new['fingerprint'] != original['fingerprint'] and not new['confirmation']
        assert new['preflight']['checked_effects'] == 1
        assert new['bindings'] == original['bindings']
        assert [i['initial_volume_uL'] for i in new['items']] == [150, 50]
        assert client.get_run(run).checkpoint == before.checkpoint
        assert client.run_until_settled(run).status == 'awaiting_setup'
        assert len(backend.calls) == 1
        with pytest.raises(ValueError, match='SETUP_PLAN_STALE'):
            client.begin_setup(run, original['fingerprint'])
        client.begin_setup(run, new['fingerprint'])
        with pytest.raises(ValueError, match='SETUP_EXPLICIT_CONFIRMATION_REQUIRED'):
            client.confirm_setup(run, new['fingerprint'])
        def unexpected_reconciliation(*_):
            pytest.fail('A confirmed restart must not go through the previous unknown result')

        execution = client.lifecycle.run_execution
        monkeypatch.setattr(execution, 'reconcile_unknown_result', unexpected_reconciliation)
        client.confirm_setup(run, new['fingerprint'], True)
        ready = client.get_run(run)
        assert ready.status == 'ready' and ready.checkpoint != before.checkpoint
        assert execution.root_attempt(run) is None
        assert client.lifecycle.operations.material.get(run)[2] == 1
        client.confirm_setup(run, new['fingerprint'], True)
        assert client.get_run(run) == ready and len(backend.calls) == 1
        # The very first normal scheduling turn must dispatch the remaining method.
        result = client.advance_run(run)
        assert len(backend.calls) == 2
        result = client.run_until_settled(run)
        assert result.status == 'completed', (result.status, result.error)
        (first, old_id), (second, new_id) = backend.calls
        assert old_id != new_id
        a, b = first.report['member_step_ids']
        assert second.report['member_step_ids'] == [b]
        method = next(x.content.decode() for x in second.artifacts if x.name == second.report['entrypoint'])
        assert f'STEP_BEGIN {a}"' not in method and f'STEP_BEGIN {b}"' in method
        assert second.start_tip_index >= 2
        ops = client.lifecycle.operations
        assert ops.material.get(run)[2] == 2
        assert not ops.resource.occupied()
        assert client.lifecycle.reservations.released_safely(run)
        assert client.run_until_settled(run).status == 'completed' and len(backend.calls) == 2
    finally:
        app.close()


@pytest.mark.parametrize("entry", ["startup", "takeover"])
def test_missing_context_after_confirmed_prefix_isolated_to_run(fixture, entry):
    from dataclasses import replace

    app, run, _, backend = interrupted(fixture)
    try:
        client = app.client
        assert client.resume_run(run).status == "awaiting_setup"
        plan = client.setup_plan(run)
        client.begin_setup(run, plan["fingerprint"])
        client.confirm_setup(run, plan["fingerprint"], True)
        record = client.get_run(run)
        codec = client.execution.host.codec
        data = codec.loads(record.checkpoint)
        assert record.status == "ready" and len(data["confirmed"]) == 1
        # The old format retained the prefix and pending request but no execution frame.
        data.pop("context_version")
        data.pop("boundary_identity")
        data["state"].continuation = None
        checkpoint = codec.dumps(data)
        client.tasks.repository.save(replace(record, checkpoint=checkpoint))
    finally:
        app.close()

    restarted = SetupFixture.app(fixture[1], backend)
    try:
        client = restarted.client
        if entry == "startup":
            client.lifecycle.reservations.take_over(run)
            decision, = client.start()
        else:
            assert client.start() == ()
            decision = client.take_over_run(run)
        blocked = client.get_run(run)
        assert decision.run_id == run and decision.action == "wait"
        assert "HOST_CHECKPOINT_CONTEXT_VERSION_UNSUPPORTED" in decision.reason
        assert blocked.status == "needs_reconciliation" and blocked.error == decision.reason
        assert blocked.checkpoint == checkpoint
        assert client.lifecycle.reservations.get(run).status == "active"
        assert client.resume_run(run) == blocked
        assert client.lifecycle.operations.material.get(run)[2] == 1
        assert len(backend.calls) == 1
        assert client.cancel_run(run).status == "cancelled"
        assert client.lifecycle.reservations.get(run).status == "released"
    finally:
        restarted.close()


@pytest.mark.parametrize('point', ['stopped', 'review', 'confirmed', 'material', 'registered'])
def test_reopen_interrupted_run(fixture, point, monkeypatch):
    app, run, original, backend = interrupted(fixture)
    try:
        if point != 'stopped':
            assert app.client.resume_run(run).status == 'awaiting_setup'
            plan = app.client.setup_plan(run)
            if point != 'review':
                app.client.begin_setup(run, plan['fingerprint'])
                old = app.client.get_run(run)
                if point in {'confirmed', 'material'}:
                    def crash(*_):
                        raise KeyboardInterrupt('power loss during confirmation')
                    setup = app.client.tasks.setup
                    with monkeypatch.context() as patch:
                        if point == 'confirmed':
                            patch.setattr(setup, 'resolve_prefix', crash)
                        else:
                            patch.setattr(setup.state, 'confirm_setup', crash)
                        with pytest.raises(KeyboardInterrupt):
                            app.client.confirm_setup(run, plan['fingerprint'], True)
                    assert app.client.setup_plan(run)['phase'] == 'confirmed'
                    assert app.client.get_run(run) == old
                    assert app.client.lifecycle.operations.material.get(run)[2] == int(point == 'material')
                else:
                    app.client.confirm_setup(run, plan['fingerprint'], True)
                    assert app.client.get_run(run).status == 'ready'
                    assert app.client.get_run(run).checkpoint != old.checkpoint
        assert len(backend.calls) == 1
    finally:
        app.close()
    restarted = SetupFixture.app(fixture[1], backend)
    try:
        client = restarted.client
        client.start()
        client.take_over_run(run)
        assert len(backend.calls) == 1
        if point == 'stopped':
            assert client.resume_run(run).status == 'awaiting_setup'
        if point in {'stopped', 'review'}:
            plan = client.setup_plan(run)
            assert not client.tasks.setup.start_automatic(run)
            assert client.resume_run(run).status == 'awaiting_setup'
            client.begin_setup(run, plan['fingerprint'])
            client.confirm_setup(run, plan['fingerprint'], True)
        assert client.get_run(run).status == 'ready'
        assert client.lifecycle.operations.material.get(run)[2] == 1
        assert len(backend.calls) == 1
        result = client.run_until_settled(run)
        assert result.status == 'completed', (result.status, result.error)
        assert len(backend.calls) == 2 and backend.calls[1][0].start_tip_index >= 2
        assert client.lifecycle.operations.material.get(run)[2] == 2
    finally:
        restarted.close()


@pytest.mark.parametrize('volumes, stock, expected', [
    ((50, 50, 50), ['tips/61', 'tips/62', 'tips/63', 'tips/64'], ['tips/63', 'tips/64']),
    ((50, 50, 50), ['tips/61', 'tips/62', 'tips/70', 'tips/91'], ['tips/70', 'tips/91']),
    ((5, 150, 5), ['tips/13', 'tips/14', 'large/61', 'large/62'], ['large/62', 'tips/14']),
    # Spare stock and non-numeric order must not displace unrelated, still valid assignments.
    ((5, 100, 5, 5), ['tips/13', 'tips/77', 'tips/14', 'tips/2', 'large/61', 'large/62', 'large/63'],
     ['large/62', 'tips/77', 'tips/14']),
])
def test_restart_replans_all_remaining_pickups_after_reopen(fixture, tmp_path, volumes, stock, expected):
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    from culsma_driver_hamilton.device_models import HamiltonOperationOutcome

    class StopDuringSecondPickup(StoppedBackend):
        def execute(self, plan, attempt_id):
            if self.calls:
                return super().execute(plan, attempt_id)
            self.calls.append((plan, attempt_id))
            first, second = plan.report['member_step_ids'][:2]
            pickup = plan.report['tip_selections'][0]
            return HamiltonOperationOutcome('unknown', {
                'pipetting': {'actions': [{'action': 'tip_pickup', 'main_error': 0,
                    'step_id': first, 'stroke_id': pickup['action_id']}]},
                'restart_candidate': {'state': 'stopped', 'evidence_ref': attempt_id,
                    'returned_step_ids': [first], 'interrupted_step_ids': [second]}}, 1)

    _, context = fixture
    config = json.loads(context.config_path.read_text())
    config['mode'] = 'physical'  # Offline backend with persistent station stock.
    config['layout']['labware']['tips']['model'] = 'TIP_50ulF_L.rck'
    config['layout']['labware']['large'] = dict(model='ST_L.rck', carrier='tips_carrier', site='2')
    execution = config['execution']
    execution['channel'].update(min_volume_uL=1, max_volume_uL=1000)
    execution['tip_methods'] = {
        'TIP_50ulF_L.rck': dict(min_volume_uL=1, max_volume_uL=50,
                               liquid_class='Tip_50ulFilter_Water_DispenseJet_Empty'),
        'ST_L.rck': dict(min_volume_uL=10, max_volume_uL=300,
                         liquid_class='StandardVolume_Water_DispenseJet_Empty'),
    }
    execution['tips']['available_positions'] = stock
    context.config_path.write_text(json.dumps(config))
    source = tmp_path / 'three.culs'
    declarations = (tmp_path / 'transfer.culs').read_text().split('destination <<')[0]
    source.write_text(declarations + ''.join(f'destination << [source:{v}uL];\n' for v in volumes))
    compiled = CompilationInteractor().compile([source])
    backend = StopDuringSecondPickup()
    app = SetupFixture.app(context, backend)
    try:
        run, plan = SetupFixture.submit(app, compiled)
        client = app.client
        client.begin_setup(run, plan['fingerprint'])
        client.confirm_setup(run, plan['fingerprint'], True)
        assert client.run_until_settled(run).status == 'needs_reconciliation'
        assert client.resume_run(run).status == 'awaiting_setup'
        assert client.setup_plan(run)['preflight']['checked_effects'] == len(volumes) - 1
    finally:
        app.close()

    reopened = SetupFixture.app(context, backend)
    try:
        client = reopened.client
        client.start()
        client.take_over_run(run)
        plan = client.setup_plan(run)
        client.begin_setup(run, plan['fingerprint'])
        client.confirm_setup(run, plan['fingerprint'], True)
        assert client.run_until_settled(run).status == 'completed'
        original, resumed = [p.report for p, _ in backend.calls]
        assert resumed['member_step_ids'] == original['member_step_ids'][1:]
        before, after = [
            [f"{s['rack']}/{s['position']}" for s in report['tip_selections'] if s['pickup']]
            for report in (original, resumed)]
        assert before[2] in after
        assert after == expected
        assert len(set(before[:2] + after)) == 2 + len(after)
        assert set(before[:2] + after) <= set(stock)
        if before[1].split('/')[0] != before[2].split('/')[0]:
            assert before[2:] == after[1:]
    finally:
        reopened.close()


def test_second_interruption_and_pause_keep_one_run_and_shorten_each_new_method(fixture, tmp_path):
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    from culsma_driver_hamilton.device_models import HamiltonOperationOutcome

    class TwiceStopped(StoppedBackend):
        def execute(self, plan, attempt_id):
            steps = plan.report['member_step_ids']
            if len(steps) == 1:
                return HamiltonOperationTestBackend.execute(self, plan, attempt_id)
            self.calls.append((plan, attempt_id))
            return HamiltonOperationOutcome('unknown', {'restart_candidate': {
                'state': 'stopped', 'evidence_ref': attempt_id, 'returned_step_ids': steps[:1],
                'interrupted_step_ids': steps[1:2]}}, 1)

    _, context = fixture
    config = json.loads(context.config_path.read_text())
    # Three steps plus two interrupted pickups, with no spare for an untouched suffix.
    config['execution']['tips']['available_positions'] = [str(n) for n in range(1, 6)]
    context.config_path.write_text(json.dumps(config))
    source = tmp_path / 'three.culs'
    original = (tmp_path / 'transfer.culs').read_text() + '\ndestination << [alias:50uL];\n'
    source.write_text(original)
    compiled = CompilationInteractor().compile([source])
    backend = TwiceStopped()
    app = SetupFixture.app(context, backend)
    try:
        run, plan = SetupFixture.submit(app, compiled)
        client = app.client
        for index in range(3):
            assert plan['run_id'] == run
            client.begin_setup(run, plan['fingerprint'])
            client.confirm_setup(run, plan['fingerprint'], True)
            if index:
                assert client.pause_run(run).status == 'paused'
                assert client.run_until_settled(run).status == 'paused'
                assert len(backend.calls) == index
                client.resume_run(run)
            result = client.run_until_settled(run)
            assert result.run_id == run and len(backend.calls) == index + 1
            if index < 2:
                assert result.status == 'needs_reconciliation', result.error
                assert client.resume_run(run).status == 'awaiting_setup'
                plan = client.setup_plan(run)
                assert not plan['confirmation'] and plan['preflight']['checked_effects'] == 2 - index
        assert result.status == 'completed', result.error
        methods = [p.report['member_step_ids'] for p, _ in backend.calls]
        assert methods == [methods[0], methods[0][1:], methods[0][2:]]
        assert [p.start_tip_index for p, _ in backend.calls] == [0, 2, 4]
        assert len({identity for _, identity in backend.calls}) == 3
        assert client.lifecycle.operations.material.get(run)[2] == 3
        assert source.read_text() == original
    finally:
        app.close()


def test_restart_checks_bound_locations_without_reallocating_on_catalogue_changes(fixture, monkeypatch):
    app, run, original, backend = interrupted(fixture)
    try:
        client = app.client
        setup = client.tasks.setup
        confirmed = client.setup_plan(run)
        describe = setup.device.readiness.describe_workspace
        bound = original['items'][0]['address']
        unavailable = True

        def changed_catalogue():
            catalogue = describe()
            catalogue['locations'].reverse()
            for row in catalogue['locations']:
                if all(row[k] == v for k, v in bound.items()):
                    row['available'] = not unavailable
            return catalogue

        monkeypatch.setattr(setup.device.readiness, 'describe_workspace', changed_catalogue)
        with pytest.raises(ValueError, match='SETUP_PLAN_STALE'):
            client.resume_run(run)
        assert client.setup_plan(run) == confirmed
        assert len(backend.calls) == 1
        unavailable = False
        assert client.resume_run(run).status == 'awaiting_setup'
        restart = client.setup_plan(run)
        assert restart['bindings'] == original['bindings']
        client.begin_setup(run, restart['fingerprint'])
        unavailable = True
        with pytest.raises(ValueError, match='SETUP_PLAN_STALE'):
            client.confirm_setup(run, restart['fingerprint'], True)
        assert len(backend.calls) == 1
        assert client.setup_plan(run)['confirmation'] is None
        unavailable = False
        client.confirm_setup(run, restart['fingerprint'], True)
        assert client.run_until_settled(run).status == 'completed'
    finally:
        app.close()


def test_restart_keeps_fixed_and_automatic_addresses_and_auxiliary_loadout(fixture, tmp_path, monkeypatch):
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    _, context = fixture
    config = json.loads(context.config_path.read_text())
    config.update(mode='physical', bindings={})
    labware = config['layout']['labware']
    labware['counterplate'] = {**labware['destination_plate'], 'site': '2'}
    labware['spare_plate'] = {**labware['destination_plate'], 'site': '3'}
    config['well_positions'] = {key: {'A1': '1', 'B1': '2'} for key in
                                ('destination_plate', 'spare_plate', 'counterplate')}
    config['execution']['capacities_uL'].update(counterplate=2000, spare_plate=2000)
    config['execution']['tips']['available_positions'] = ['1', '2', '3']
    context.config_path.write_text(json.dumps(config))
    source = tmp_path / 'locations.culs'
    source.write_text('let source=tube(capacity=2000uL,load=[content(kind=formulation,type=buffer,code="BUFFER"):200uL]);'
                      'let p=plate(format="96well",capacity=2000uL); let w=p[A1:B1];'
                      'w[0] << [source:50uL]; w[1] << [source:50uL];')
    backend = StoppedBackend()
    app = SetupFixture.app(context, backend)
    try:
        client = app.client
        run, initial = SetupFixture.submit(app, CompilationInteractor().compile([source]))
        well = next(item for item in initial['items'] if item['kind'] == 'well')
        plan = client.revise_setup(run, {
            'fixed': {well['allocation_id']: {'labware': 'spare_plate', 'well': 'A1'}},
            'counterbalance': {'plate': 'counterplate', 'initial_wells_uL': {},
                               'water_source': {'labware': 'source_vessel', 'well': '1', 'volume_uL': 500}}})
        assert {item['address']['labware'] for item in plan['items']} == {'spare_plate', 'source_other'}
        client.begin_setup(run, plan['fingerprint'])
        client.confirm_setup(run, plan['fingerprint'], True)
        assert client.run_until_settled(run).status == 'needs_reconciliation'
        def unexpected_allocation(*args, **kwargs):
            pytest.fail('A restart must not allocate new containers')
        monkeypatch.setattr(client.tasks.setup.planner, 'plan', unexpected_allocation)
        assert client.resume_run(run).status == 'awaiting_setup'
        restart = client.setup_plan(run)
        for key in ('bindings', 'counterbalance', 'preferences'):
            assert restart[key] == plan[key]
        assert [row['labware'] for row in restart['loadout']] == [row['labware'] for row in plan['loadout']]
        assert restart['loadout'][-2:] == plan['loadout'][-2:]
        client.begin_setup(run, restart['fingerprint'])
        client.confirm_setup(run, restart['fingerprint'], True)
        assert client.run_until_settled(run).status == 'completed'
        first, second = [p.report for p, _ in backend.calls]
        assert first['bindings'] == second['bindings']
    finally:
        app.close()


def test_cancel_before_confirmation_does_not_register_prefix(fixture):
    app, run, _, backend = interrupted(fixture)
    try:
        client = app.client
        client.resume_run(run)
        assert client.cancel_run(run).status == 'cancelled'
        assert client.resume_run(run).status == 'cancelled'
        assert client.lifecycle.operations.material.get(run)[2] == 0
        assert len(backend.calls) == 1
    finally:
        app.close()


@pytest.mark.parametrize('remaining', [2, 3], ids=['during-pickup-step', 'before-pickup-step'])
def test_retained_plate_restarts_without_repeating_the_load(fixture, tmp_path, remaining):
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    _, context = fixture
    config = json.loads(context.config_path.read_text())
    config.update(mode='physical', bindings={}, well_positions={'destination_plate':{'A1':'A1'}})
    config['layout']['carriers']['plates'] = {'model':'CAR_HHS_3DWP', 'track':'29'}
    config['layout']['labware']['destination_plate']['model'] = 'ABg_96_VB_DWP_2200ul'
    config['processing'] = {'magnet': {'module_id':'magnet','kind':'passive_rack','execution':'venus_simulation',
        'labware':['destination_plate'],'placement':{'carrier':'plates','site':'3'}}}
    config['execution']['capacities_uL']['destination_plate']=2200
    source = tmp_path / 'fixture.culs'
    source.write_text('''let p=plate(format=PlateFormat.WELL_96,capacity=2200uL);
let sample=p[A1];
let source=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):400uL]);
sample[0] << [source:200uL];
with env(field=magnetic_rack) {
  hold(sample);
  sep(sample=sample[0],program=magnetic_program(duration=5min),component_fates={WATER:{bound:0%,flowthrough:100%}});
  source << [sample[0].contents[1]:50uL];
}''')
    compiled = CompilationInteractor().compile([source])

    class PlateBackend(StoppedBackend):
        supports_native_magnetic = True

        def execute(self, plan, attempt_id):
            if self.calls:
                return HamiltonOperationTestBackend.execute(self, plan, attempt_id)
            from culsma_driver_hamilton.device_models import HamiltonOperationOutcome
            self.calls.append((plan, attempt_id))
            ids = plan.report['member_step_ids']
            return HamiltonOperationOutcome('unknown', {'restart_candidate': {
                'state': 'stopped', 'evidence_ref': 'test-stop', 'returned_step_ids': ids[:-remaining],
                'interrupted_step_ids': [ids[-remaining]]}}, 1)

    backend = PlateBackend()
    config['execution']['tips']['available_positions'].append('3')
    context.config_path.write_text(json.dumps(config))
    app = SetupFixture.app(context, backend)
    try:
        run, plan = SetupFixture.submit(app, compiled)
        client = app.client
        client.begin_setup(run, plan['fingerprint'])
        client.confirm_setup(run, plan['fingerprint'], True)
        result = client.run_until_settled(run)
        assert result.status == 'needs_reconciliation', result.error
        assert client.resume_run(run).status == 'awaiting_setup'
        new = client.setup_plan(run)
        assert new['bindings'] == plan['bindings']
        assert ('destination_plate remains on magnet' in new['scope']) == (remaining == 2)
        client.begin_setup(run, new['fingerprint'])
        client.confirm_setup(run, new['fingerprint'], True)
        result = client.run_until_settled(run)
        assert result.status == 'completed', result.error
        first, second = [p for p, _ in backend.calls]
        assert second.report['member_step_ids'] == first.report['member_step_ids'][-remaining:]
        assert second.start_tip_index == (2 if remaining == 2 else 1)
        hsl = next(a.content.decode() for a in second.artifacts if a.name == second.report['entrypoint'])
        assert ('"destination_plate","culsma_magnet_plate_endpoint"' in hsl) == (remaining == 3)
        assert '"culsma_magnet_plate_endpoint","destination_plate"' in hsl
    finally:
        app.close()


def test_resident_manual_restart_after_automatic_start(tmp_path):
    from tests.support.integration.shared_setup import SharedSetupHarness
    harness = SharedSetupHarness(tmp_path, submit=False)
    path = harness.context.config_path
    config = json.loads(path.read_text())
    config['execution']['tips']['available_positions'].append('3')
    path.write_text(json.dumps(config))
    harness.backend = StoppedBackend()
    with harness as h:
        run = h.client.execute({'action':'start', 'source':str(h.source)})['run_id']
        h.wait(lambda: h.status(run)['status'] == 'needs_reconciliation')
        status = h.status(run)
        from culsma_os.program_manager.interactors.guidance import RunGuidanceInteractor
        assert 'resume' in RunGuidanceInteractor().describe(status)['actions']
        h.client.execute({'action':'resume', 'run_id':run})
        h.wait(lambda: h.status(run)['status'] == 'awaiting_setup')
        plan = h.client.execute({'action':'setup-show','run_id':run})
        assert plan['restart'] and not plan['confirmation'] and len(h.backend.calls) == 1
        for action in ('begin','confirm'):
            h.client.execute({'action': 'setup-' + action,'run_id':run,'request_id':action,
                              'setup_fingerprint':plan['fingerprint'],'setup_acknowledged':True})
            h.wait(lambda: h.client.execute({'action':'setup-status','run_id':run,
                                             'request_id':action})['status'] != 'pending')
            assert h.client.execute({'action':'setup-status','run_id':run,
                                     'request_id':action})['status'] == 'completed'
        h.wait(lambda: h.status(run)['status'] == 'completed')
        assert len(h.backend.calls) == 2
        from culsma_os.run_progress.presentation import RunProgressPresentation
        evidence = h.client.execute({'action':'run-evidence', 'run_id':run})
        assert evidence['progress']['attempt_id'] == h.backend.calls[-1][1]
        view = RunProgressPresentation().build_progress_view({
            'run_id': run, 'status': 'completed', 'execution_evidence': evidence})
        assert view['scope'] == 'Original device sequence'
        assert view['step_count'] == 2 and view['confirmed_prefix_count'] == 1
        assert view['completed_count'] == 2 and view['fraction'] == 1


def test_reconcile_stale_snapshot_leaves_original_run_for_review(fixture, monkeypatch):
    app, run, original, backend = interrupted(fixture)
    try:
        client = app.client

        def stale(*_):
            raise ValueError('BATCH_SNAPSHOT_STALE')

        monkeypatch.setattr(client.lifecycle.recovery.scheduler.execution, 'verify_batch_snapshot', stale)
        decision = client.lifecycle.recovery.reconcile(run)
        assert decision.action == 'wait'
        record = client.get_run(run)
        assert record.status == 'needs_reconciliation' and 'BATCH_SNAPSHOT_STALE' in record.error
        assert client.setup_plan(run)['fingerprint'] == original['fingerprint']
        assert len(backend.calls) == 1
    finally:
        app.close()


def test_restart_refuses_unconfirmed_shutdown(fixture):
    app, run, original, backend = interrupted(fixture)
    try:
        backend.cancel_attempt = lambda *args: {'state':'busy'}
        with pytest.raises(ValueError, match='ATTEMPT_STOP_INVALID'):
            app.client.resume_run(run)
        assert app.client.get_run(run).status == 'needs_reconciliation'
        assert app.client.setup_plan(run)['fingerprint'] == original['fingerprint']
        assert len(backend.calls) == 1
    finally:
        app.close()


def test_insufficient_remaining_stock_does_not_consume_or_confirm(fixture):
    from culsma_os.lifecycle_manager.run.setup import SetupPreflightRejected
    app, run, original, backend = interrupted(fixture, spare=False)
    try:
        for _ in range(2):
            with pytest.raises(SetupPreflightRejected) as exc:
                app.client.resume_run(run)
            assert exc.value.diagnostics
            assert app.client.get_run(run).status == 'needs_reconciliation'
            assert app.client.lifecycle.operations.material.get(run)[2] == 0
            assert app.client.setup_plan(run)['fingerprint'] == original['fingerprint']
        assert len(backend.calls) == 1
    finally:
        app.close()
