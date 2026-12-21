from dataclasses import replace

import pytest
from culsma.runtime.state import init_state
from culsma_os.program_manager.models import RunRequest
from culsma_os.device_manager.instruments.centrifuge.preparation.loading import CounterbalanceLoading
from culsma_os.device_manager.instruments.centrifuge.preparation.planning import CounterbalancePlanner
from culsma_os.device_manager.instruments.centrifuge.preparation.state import CounterbalanceLedger
from tests.support.processing_engine.plate_rounds import FourPlates

SOURCE = '''
let water=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):1000uL]);
let plate1=plate(format=PlateFormat.WELL_96,capacity=2200uL);
let sample=plate1[A1];
sample << [water:200uL];
agit(sample=sample,mode=centrifuge,drive=1200g,duration=10s);
'''
AUX = {'plate': 'D', 'initial_wells_uL': {'A1': 40},
       'water_source': {'labware': 'aux-water', 'well': '1', 'volume_uL': 500}}
LOCATIONS = [
    {'labware': plate, 'well': 'A1', 'kinds': ['well'], 'capacity_uL': 2200,
     'model': 'DWP', 'geometry': [8, 12]} for plate in 'ABCD'
] + [{'labware': name, 'well': '1', 'kinds': ['tube'], 'capacity_uL': 2000, 'model': '2ml'}
     for name in ('source', 'aux-water')]


class LoadedRotor(FourPlates):
    def build(self, context):
        port, snapshot, positions, capacities, mapper = super().build(context)
        return self.with_loading_catalogue(port, snapshot, positions, capacities, mapper)

    def with_loading_catalogue(self, port, snapshot, positions, capacities, mapper):
        rules = {'rotor': {'sample_bucket_count': 2, 'labware': list('ABCD'),
                           'balance_policy': {'rated_imbalance_mg': 2, 'tolerance_factor': .5}}}
        caps = {'centrifuge': rules}
        catalogue = {'schema': 'culsma_workspace_catalogue_v1', 'locations': LOCATIONS,
                     'device_id': 'fake', 'configuration_revision': 'r1', 'processing_capabilities': caps}
        port.describe_workspace = lambda: catalogue
        capacities.update({(p['labware'], p['well']): p['capacity_uL'] for p in LOCATIONS})
        return port, replace(snapshot, setup_required=True, processing_capabilities=caps), positions, capacities, mapper


def test_fill_within_tolerance_needs_no_water():
    ledger = CounterbalanceLedger(CounterbalanceLoading.resolve_loading_resources(AUX, LOCATIONS))
    sample = {'F4': 20, 'F5': 60, 'F6': 300}
    assert CounterbalancePlanner.allocate_fill_to_wells(sample, ledger, {
        'comparison_metric': 'absolute_bucket_mass_difference', 'tolerance_mg': 25000}) == {}
    assert ledger.remaining_water == 500


@pytest.mark.integration
@pytest.mark.parametrize('failed_stage', [None, 2, 3])
def test_confirm_loading_fill_before_spin_and_preserve_receipts(tmp_path, failed_stage):
    fixture = LoadedRotor()
    plan, _, app = fixture.open(tmp_path, SOURCE)
    try:
        app.client.start()
        run_id = app.client.submit_run(RunRequest(plan, init_state(plan), {'counterbalance': AUX}))
        setup = app.client.setup_plan(run_id)
        assert setup['preflight']['status'] == 'passed', setup['preflight']
        assert setup['preflight']['centrifuge_balance_estimates'][0]['planned_fill_uL'] == {'A1': 160}
        water, = [r for r in setup['preflight']['supply_estimates'] if r['kind'] == 'counterbalance_water']
        assert water == {'kind': 'counterbalance_water', 'resource_id': 'aux-water', 'well': '1',
                         'unit': 'uL', 'basis': 'declared', 'initial': 500, 'required': 160, 'remaining': 340}
        assert 'aux-water' not in setup['preflight']['consumables']
        app.client.begin_setup(run_id, setup['fingerprint'])
        app.client.confirm_setup(run_id, setup['fingerprint'], True, 'simulation_fixture')
        if failed_stage is not None:
            execute = fixture.port.execute
            def fault_on_next_stage(method, attempt_id):
                if len(fixture.port.executions) + 1 == failed_stage:
                    fixture.port.outcome = 'unknown'
                return execute(method, attempt_id)
            fixture.port.execute = fault_on_next_stage
        result = app.client.run_until_settled(run_id)
        assert result.status == ('needs_reconciliation' if failed_stage else 'completed'), (result.status, result.error)
        ops = [op for method, _ in fixture.port.executions for op in method.operations]
        assert len(ops) == (failed_stage or 3)
        assert ops[1].intent.aliquots[0].volume_uL == 160
        journal = app.client.lifecycle.operations.evidence
        fill, = [a for a in journal.attempts_for_run(run_id) if 'fill_effect_id' in a.context['description']]
        assert journal.find_evidence(fill.effect_id).outcome == ('unknown' if failed_stage == 2 else 'completed')
        if failed_stage:
            app.client.take_over_run(run_id)
            assert app.client.resume_run(run_id).status == 'needs_reconciliation'
            assert len(fixture.port.executions) == failed_stage
        else:
            assert ops[-1].intent.rotor_loading['buckets'] == {'0': 'A', '1': 'D'}
            assert journal.known_run_consumption('fake', run_id) == {'tips': 2}
    finally:
        app.close()


@pytest.mark.integration
def test_stepwise_second_spin_uses_first_fill_receipt(tmp_path):
    from tests.support.processing_engine.processing_centrifuge_separation import SeparationContractPort
    class StepwiseRotor(LoadedRotor):
        def build(self, context):
            batch, snapshot, positions, capacities, mapper = super().build(context)
            self.port = SeparationContractPort()
            self.port.describe_workspace = batch.describe_workspace
            self.port.prepare_processing = lambda intent, bindings: intent
            return self.port, snapshot, positions, capacities, mapper

    fixture = StepwiseRotor()
    source = SOURCE + 'sample << [water:20uL]; agit(sample=sample,mode=centrifuge,drive=800g,duration=5s);'
    plan, _, app = fixture.open(tmp_path, source)
    try:
        app.client.start()
        run_id = app.client.submit_run(RunRequest(plan, init_state(plan), {'counterbalance': AUX}))
        setup = app.client.setup_plan(run_id)
        assert setup['preflight']['status'] == 'passed', setup['preflight']
        app.client.begin_setup(run_id, setup['fingerprint'])
        app.client.confirm_setup(run_id, setup['fingerprint'], True)
        result = app.client.run_until_settled(run_id)
        assert result.status == 'completed', result.error
        assert [spin.drive_value for spin in fixture.port.processing] == [1200, 800]
        water, = [r for r in setup['preflight']['supply_estimates'] if r['kind'] == 'counterbalance_water']
        assert (water['initial'], water['required'], water['remaining']) == (500, 180, 320)
        journal = app.client.lifecycle.operations.evidence
        ledger = CounterbalanceLedger.restore_confirmed_fills(setup['counterbalance'], run_id, journal)
        assert ledger.counter_wells == {'A1': 220} and ledger.remaining_water == 320

        # A partial replay cannot use the original source load as fresh stock.
        host = app.client.execution.host
        data = host.decode_checkpoint(app.client.get_run(run_id).checkpoint)
        report, errors = host.preflight.inspect(
            data['plan'], data['initial_state'], data['scope_id'],
            completed=[item.effect_id for item in data['confirmed'][:-1]],
            counterbalance=data['workspace']['counterbalance'])
        assert not errors, report
        assert 'counterbalance water after restart' in report['deferred_checks']
        assert all(row['kind'] != 'counterbalance_water' for row in report['supply_estimates'])
        assert journal.known_run_consumption('fake', run_id) == {'tips': 4}
    finally:
        app.close()


@pytest.mark.integration
@pytest.mark.parametrize('interruption,restart', [(KeyboardInterrupt, True), (RuntimeError, True), (RuntimeError, False)])
def test_resume_between_fill_and_spin_never_repeats_fill(tmp_path, monkeypatch, interruption, restart):
    from culsma_os.scheduler.rounds.acknowledged_batches import AcknowledgedBatchStages

    fixture = LoadedRotor()
    plan, _, app = fixture.open(tmp_path, SOURCE)
    try:
        app.client.start()
        run_id = app.client.submit_run(RunRequest(plan, init_state(plan), {'counterbalance': AUX}))
        setup = app.client.setup_plan(run_id)
        app.client.begin_setup(run_id, setup['fingerprint'])
        app.client.confirm_setup(run_id, setup['fingerprint'], True)
        prepare = AcknowledgedBatchStages.prepare_device_batch_for_stage

        def interrupt_after_fill(gateway, parent_id, step_id, index, operations, context):
            if index == 3 and len(fixture.port.executions) == 2:
                raise interruption
            return prepare(gateway, parent_id, step_id, index, operations, context)

        with monkeypatch.context() as patch:
            patch.setattr(AcknowledgedBatchStages, 'prepare_device_batch_for_stage', staticmethod(interrupt_after_fill))
            if interruption is KeyboardInterrupt:
                with pytest.raises(KeyboardInterrupt):
                    app.client.run_until_settled(run_id)
            else:
                assert app.client.run_until_settled(run_id).status == 'needs_reconciliation'
        previous = list(fixture.port.executions)
        assert len(previous) == 2
        if restart:
            app.close()
            _, _, app = fixture.open(tmp_path, SOURCE)
            app.client.start()
            app.client.take_over_run(run_id)
            assert not fixture.port.executions
            if interruption is RuntimeError:
                assert app.client.get_run(run_id).status == 'paused'
        else:
            journal = app.client.lifecycle.operations.evidence
            find_attempt, find_evidence = journal.find_attempt, journal.find_evidence
            # A later receipt cannot fill a gap in the sequence.
            with monkeypatch.context() as patch:
                patch.setattr(journal, 'find_attempt', lambda key: None if key.endswith('/stage/1') else find_attempt(key))
                patch.setattr(journal, 'find_evidence', lambda key: None if key.endswith('/stage/1') else find_evidence(key))
                blocked = app.client.resume_run(run_id)
                assert blocked.status == 'needs_reconciliation' and blocked.error == 'BATCH_STAGE_RECEIPT_MISMATCH'
                assert fixture.port.executions == previous
        if interruption is RuntimeError:
            assert app.client.resume_run(run_id).status == 'waiting'
            assert fixture.port.executions == ([] if restart else previous)
        assert app.client.run_until_settled(run_id).status == 'completed'
        executions = previous + fixture.port.executions if restart else fixture.port.executions
        ops = [op for method, _ in executions for op in method.operations]
        assert [op.intent.aliquots[0].volume_uL for op in ops if 'counterbalance_fill' in op.description] == [160]
        assert len(ops) == 3
    finally:
        app.close()


def test_clean_water_original_wells_and_capacity_policy():
    locations = [*LOCATIONS, *[dict(LOCATIONS[3], well=w) for w in ('F4', 'F5', 'F6')]]
    resources = CounterbalanceLoading.resolve_loading_resources({**AUX, 'initial_wells_uL': {}}, locations)
    ledger = CounterbalanceLedger(resources)
    wells = {'F4': 20, 'F5': 60, 'F6': 280 + 20}
    assert CounterbalancePlanner.allocate_fill_to_wells(wells, ledger, {
        'comparison_metric': 'absolute_bucket_mass_difference', 'tolerance_mg': 1}) == wells
    assert CounterbalanceLoading.describe_auxiliary_loadout(resources)[0]['containers'][0]['volume_uL'] == 0
    assert CounterbalanceLoading.describe_water_well('A1', 40)['contents']['WATER']['value'] == 40
    with pytest.raises(ValueError, match='COUNTERBALANCE_FILL_INFEASIBLE'):
        CounterbalancePlanner.allocate_fill_to_wells({'F6': 800}, ledger, {
            'comparison_metric': 'absolute_bucket_mass_difference', 'tolerance_mg': 1})
    ledger.project_planned_fill('F6', 300)
    with pytest.raises(ValueError, match='COUNTERBALANCE_PLATE_TOO_HEAVY'):
        CounterbalancePlanner.allocate_fill_to_wells({'F6': 20}, ledger, {
            'comparison_metric': 'absolute_bucket_mass_difference', 'tolerance_mg': 1})


def test_select_lighter_confirmed_plate_when_first_plate_is_too_heavy():
    request = {**AUX, 'initial_wells_uL': {'A1': 210},
               'alternative_plates': [{'plate': 'C', 'initial_wells_uL': {'A1': 180}}]}
    resources = CounterbalanceLoading.resolve_loading_resources(request, LOCATIONS)
    ledger = CounterbalanceLedger(resources)
    capability = {'sample_bucket_count': 2, 'labware': list('ABCD'),
                  'balance_policy': {'rated_imbalance_mg': 2, 'tolerance_factor': .5}}
    assert CounterbalancePlanner.select_counterplate('A', {'A1': 200}, ledger, capability) == ('C', {'A1': 20})
    ledger.project_planned_fill('A1', 20)
    ledger.use_confirmed_plate('D')
    assert ledger.counter_wells == {'A1': 210} and ledger.remaining_water == 480
    checklist = CounterbalanceLoading.describe_auxiliary_loadout(resources)
    assert [row['labware'] for row in checklist] == ['D', 'C', 'aux-water']


@pytest.mark.parametrize('volumes,expected_spins,expected_fill', [
    ([200, 200], 1, []), ([200, 200, 180], 2, [140]), ([200, 200, 180, 180], 2, []),
])
def test_prefer_sample_pairs_before_using_counterplate(volumes, expected_spins, expected_fill):
    from culsma_os.device_manager.instruments.execution_models import CentrifugeIntent
    from culsma_os.system.layout.models import LayoutSnapshot, ResolvedContainerRef, SpaceBinding

    samples = list('ABCE')[:len(volumes)]
    resources = CounterbalanceLoading.resolve_loading_resources(AUX, [*LOCATIONS, dict(LOCATIONS[0], labware='E')])
    ledger = CounterbalanceLedger(resources)
    refs = tuple(ResolvedContainerRef(name) for name in samples)
    layout = LayoutSnapshot('run', 'revision', tuple(SpaceBinding(ref, ref.container_id, 'A1', 2200,
                                                                  ref.container_id) for ref in refs))
    state = {'containers': {name: {'volume_uL': volume, 'component_quantities':
             CounterbalanceLoading.describe_water_well('A1', volume)['contents']}
             for name, volume in zip(samples, volumes, strict=True)}}
    intent = CentrifugeIntent('spin', refs, 1000, 'g', 5)
    capability = {'sample_bucket_count': 2, 'labware': list('ABCDE'),
                  'balance_policy': {'rated_imbalance_mg': 2, 'tolerance_factor': .5}}
    result = CounterbalancePlanner.plan_spin_preparation('effect', intent, layout, state, capability, ledger)
    spins = [op.intent for op in result.operations if isinstance(op.intent, CentrifugeIntent)]
    assert len(spins) == expected_spins
    assert sorted(ref.container_id for spin in spins for ref in spin.targets) == sorted(samples)
    assert [op.description['counterbalance_fill']['volume_uL'] for op in result.operations
            if 'counterbalance_fill' in op.description] == expected_fill


@pytest.mark.integration
def test_normal_counterbalance_run_persists_display_progress(tmp_path):
    from culsma.runtime.state import init_state
    from culsma_os.program_manager.models import RunRequest
    fixture = LoadedRotor()
    program, _, app = fixture.open(tmp_path, SOURCE)
    try:
        app.client.start()
        run = app.client.submit_run(RunRequest(program, init_state(program), {'counterbalance': AUX}))
        setup = app.client.setup_plan(run)
        app.client.begin_setup(run, setup['fingerprint'])
        app.client.confirm_setup(run, setup['fingerprint'], True)
        assert app.client.run_until_settled(run).status == 'completed'
        progress = app.client.lifecycle.operations.gateway.progress.repository
        row = progress.connection.execute('SELECT record FROM os_run_progress WHERE run_id=?', (run,)).fetchone()
        assert row and 'driver_return' in row[0]
    finally:
        app.close()
