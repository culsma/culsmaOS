from dataclasses import replace
from types import SimpleNamespace
import pytest

from culsma.runtime.state import init_state
from culsma_os.device_manager.instruments.processing_rounds import LoadRoundPreparationInteractor
from tests.modules.device_manager.instruments.centrifuge.test_rounds import FourPlates
from tests.support.common import FakeDevicePort, TestAddress
from tests.support.processing_engine.processing_centrifuge_separation import SeparationContractFixture


class ShakerFixture(FourPlates):
    def build(self, context):
        port, device, slots, limits, mapper = super().build(context)
        capability = {'labware': list('ABCD'), 'plates_per_round': 1}
        return port, replace(device, processing_capabilities={self.operation: {'hhs': capability}}), slots, limits, mapper


@pytest.mark.parametrize(('operation', 'statement'), [
    ('orbital_shake', 'agit(sample=samples,mode=shake,motion=orbital,rate=500rpm,duration=10s);'),
    ('thermal_hold', 'with env(thermal=37C,duration=10s){hold(sample=samples);}')])
def test_three_plate_protocol_runs_complete_treatment_per_plate(tmp_path, operation, statement):
    names = 'abc'
    source = '\n'.join([
        'let water=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):1000uL]);',
        *(f'let p{n}=plate(format=PlateFormat.WELL_96,capacity=2200uL); let {n}=p{n}[A1];' for n in names),
        *(f'{n} << [water:200uL];' for n in names),
        'let samples=group([a[0],b[0],c[0]]);', statement])
    fixture = ShakerFixture()
    fixture.operation = operation
    plan, _, app = fixture.open(tmp_path, source)
    try:
        result = app.execute(plan, init_state(plan))
        assert result.ok, result.diagnostics
        method, = [method for method, _ in fixture.port.executions]
        rounds = [op.intent for op in method.operations if getattr(op.intent, 'capability', None) == operation]
        assert [op.description.get('module_id') for op in method.operations
                if getattr(op.intent, 'capability', None) == operation] == ['hhs'] * 3
        assert [len(r.targets) for r in rounds] == [1, 1, 1]
        assert len({r.targets[0] for r in rounds}) == 3
        assert all(r.duration_seconds == 10 for r in rounds)
        assert all(r.rate_rpm == 500 if operation == 'orbital_shake' else r.temperature_celsius == 37 for r in rounds)
    finally:
        app.close()


class TubePort(FakeDevicePort):
    def prepare_processing(self, intent, bindings):
        return intent

    def describe_processing(self, intent):
        return {'operation_kind': intent.capability, 'resource_requirements': {}}

    def execute(self, intent, attempt_id):
        self.executions.append(intent)
        return {'outcome': 'unknown' if len(self.executions) == self.fail_on else 'completed',
                'mode': 'simulation', 'step_id': intent.step_id, 'configuration_revision': 'r1',
                'consumed_resources': {}, 'payload': {}}


class TubeFixture(SeparationContractFixture):
    def build(self, context):
        _, device, _, _, mapper = super().build(context)
        self.port = TubePort()
        self.port.fail_on = self.fail_on
        cap = {'labware': ['rack'], 'holders_per_round': 1, 'exposure_groups': {'rack': [['1'], ['2'], ['3']]},
               'instrument_kind': 'vortexer', 'rate_range_rpm': [100, 1000], 'default_rate_rpm': 600}
        slots = {f'entry.s{i}::alloc': TestAddress('rack', str(i + 1)) for i in range(3)}
        return self.port, replace(device, processing_capabilities={'vortex': {'vortex': cap}}), slots, {
            (a.labware, a.well): 2000 for a in slots.values()}, mapper


class HolderFixture(TubeFixture):
    fail_on = 0

    def build(self, context):
        port, device, slots, limits, mapper = super().build(context)
        cap = {'instrument_kind': 'incubator', 'labware': ['rack'], 'holders_per_round': 1,
               'exposure_groups': {'rack': [['1','2'], ['3']]},
               'environment_conditions': {'co2': {'unit': '%', 'minimum': 0, 'maximum': 100}}}
        return port, replace(device, processing_capabilities={'thermal_hold': {'cabinet': cap}}), slots, limits, mapper


def test_tube_incubator_runs_each_complete_holder(tmp_path):
    source = '\n'.join([*(f'let {n}=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):100uL]);'
                          for n in 'abc'), 'let samples=group([a,c,b]);',
                          'with env(thermal=37C,co2=5%,duration=10s){hold(sample=samples);}'])
    fixture = HolderFixture()
    plan, _, app = fixture.open(tmp_path, source)
    try:
        result = app.execute(plan, init_state(plan))
        assert result.ok, result.diagnostics
        assert [len(r.targets) for r in fixture.port.executions] == [2,1]
        assert all(r.duration_seconds == 10 and r.environment_conditions[0].value == 5 for r in fixture.port.executions)
    finally:
        app.close()


@pytest.mark.parametrize('fail_on', [0, 2])
def test_stepwise_vortex_stops_at_first_unconfirmed_tube(tmp_path, fail_on):
    fixture = TubeFixture()
    fixture.fail_on = fail_on
    source = '\n'.join([*(f'let {n}=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):100uL]);'
                          for n in 'abc'), 'let samples=group([a,b,c]); agit(sample=samples,mode=vortex,duration=3s);'])
    plan, _, app = fixture.open(tmp_path, source)
    try:
        result = app.execute(plan, init_state(plan))
        assert result.ok == (fail_on == 0), result.diagnostics
        rounds = fixture.port.executions
        assert len(rounds) == (fail_on or 3), result.user_result
        assert len({r.targets[0] for r in rounds}) == len(rounds)
        assert all(len(r.targets) == 1 and r.rate_rpm == 600 and r.duration_seconds == 3 for r in rounds)
        if fail_on:
            assert app.client.run_until_settled(result.user_result['os']['run_id']).status == 'needs_reconciliation'
            assert len(rounds) == 2
    finally:
        app.close()


def test_holders_cannot_be_split_or_overlap():
    intent = SimpleNamespace(targets=('a','b','c'))
    bindings = {r: SimpleNamespace(well=w, labware='rack') for r, w in zip('abc', '132')}
    units = LoadRoundPreparationInteractor.holder_units
    assert units(intent, bindings, {'exposure_groups': {'rack': [['1','2'], ['3']]}}) == [[0,2],[1]]
    for groups in ([['1','2'], ['3','4']], [['1','2'], ['2','3']]):
        with pytest.raises(ValueError, match='MODULE_SCOPE'):
            units(intent, bindings, {'exposure_groups': {'rack': groups}})


@pytest.mark.parametrize(('operation', 'lost'), [('heat', False), ('shake', False), ('shake', True)])
def test_flex_two_plates_exchange_one_dock_without_user_moves(tmp_path, monkeypatch, operation, lost):
    from tests.support.workspace_manager.labware_motion import MotionFixture
    source = ('let pa=plate(format="96well",capacity=200uL); let a=pa[A1];'
              'let pb=plate(format="96well",capacity=200uL); let b=pb[A1];'
              'let stock=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):150uL]);'
              'a[0] << [stock:50uL]; b[0] << [stock:50uL]; let samples=group([a[0],b[0]]);')
    source += ('with env(thermal=37C,duration=1s){hold(sample=samples);}' if operation == 'heat' else
               'agit(sample=samples,mode=shake,motion=orbital,rate=500rpm,duration=1s);')

    def configure(raw):
        raw['labware_moves'] = {}
        raw['labware']['stock']['slot'] = 'B1'
        raw['labware']['second'] = {**raw['labware']['assay'], 'slot': 'D2'}
        plates = [addr for addr in raw['bindings'].values() if addr['labware'] == 'assay']
        plates[1]['labware'] = 'second'
        raw['modules'] = {'module': ({'model': 'temperature module gen2', 'slot': 'C1'} if operation == 'heat'
                                    else {'model': 'heaterShakerModuleV1', 'slot': 'C1',
                                          'adapter': 'opentrons_96_flat_bottom_adapter'})}

    plan, _, app = MotionFixture().build(tmp_path, configure, source)
    try:
        if lost:
            module = app.host.gateway.port.session.backend.modules['module']
            def fail_after_load(*args, **kwargs):
                raise RuntimeError("Injected unconfirmed shaker command")
            monkeypatch.setattr(module, 'set_and_wait_for_shake_speed', fail_after_load)
        result = app.execute(plan, init_state(plan))
        assert result.ok == (not lost), (result.diagnostics, result.user_result)
        revision, positions = app.client.lifecycle.operations.motions.motion.positions()
        if lost:
            assert (revision, positions['assay'], positions['second']) == (1, 'module:module', 'D2')
            assert app.client.run_until_settled(result.user_result['os']['run_id']).status == 'needs_reconciliation'
        else:
            assert (revision, positions['assay'], positions['second']) == (4, 'D1', 'D2')
    finally:
        app.close()


def test_tube_holder_rounds_keep_environment_and_contents_together():
    from culsma_os.device_manager.instruments.execution_models import (
        EnvironmentCondition, ProcessingMaterialVolume, ThermalHoldIntent)
    from culsma_os.workspace_manager.models import ResolvedContainerRef
    refs = tuple(ResolvedContainerRef(n) for n in 'abcd')
    layout = SimpleNamespace(bindings=[SimpleNamespace(reference=r, labware='rack', well=w)
                                       for r, w in zip(refs, '1324')])
    volumes = tuple(ProcessingMaterialVolume(r, 10 + i) for i, r in enumerate(refs))
    intent = ThermalHoldIntent('hold', refs, 37, 10, volumes, (EnvironmentCondition('co2', 5, '%'),))
    cap = {'holders_per_round': 1, 'exposure_groups': {'rack': [['1','2'], ['3','4']]}}
    result, _ = LoadRoundPreparationInteractor.plan_rounds(intent, layout, None, cap)
    assert [r.targets for r in result.intents] == [(refs[0], refs[2]), (refs[1], refs[3])]
    for r in result.intents:
        assert tuple(v.reference for v in r.material_volumes) == r.targets
        assert (r.duration_seconds, r.temperature_celsius, r.environment_conditions) == (10, 37, intent.environment_conditions)


def test_stepwise_parent_requires_distinct_rounds():
    from culsma_os.scheduler.rounds.execution import PreparedProcessingRounds
    intent = SimpleNamespace(step_id='hold', capability='thermal_hold')
    child = SimpleNamespace(context='context', intent=intent, effect_id='round/1', description={})
    with pytest.raises(ValueError, match='IDENTITIES_INVALID'):
        PreparedProcessingRounds.from_members('parent', intent, (child, child))


def test_round_completion_requires_the_matching_child_receipts():
    from culsma_os.program_manager.interactors.safety import RunSafetyInteractor
    parent = SimpleNamespace(effect_id='parent', context={'description': {'processing_rounds': True},
                                                         'member_effect_ids': ['first', 'second']})
    def receipt(identity):
        return SimpleNamespace(evidence_id=identity, outcome='completed', mode='simulation', run_id='run')
    receipts = {name: receipt(name) for name in ['first', 'second', 'parent']}
    receipts['parent'].payload = {'member_evidence_ids': ['first', 'second']}
    safety = RunSafetyInteractor(None, None, SimpleNamespace(find_evidence=receipts.get),
                                 SimpleNamespace(registered=lambda identity: identity == 'parent'))
    assert safety.confirmed_processing_rounds([parent], 'run', 'simulation') == set(receipts)
    receipts['parent'].payload['member_evidence_ids'].reverse()
    assert safety.confirmed_processing_rounds([parent], 'run', 'simulation') is None


def test_round_stop_needs_durable_evidence_for_motion_and_processing():
    from culsma_os.recovery_manager.cancellation import RunCancellationInteractor
    parent = SimpleNamespace(effect_id='hold', attempt_id='parent', mode='simulation')
    move = SimpleNamespace(effect_id='hold/round/1/load', attempt_id='move')
    process = SimpleNamespace(effect_id='hold/round/1', attempt_id='process')
    receipts = {move.effect_id: SimpleNamespace(evidence_id='returned', outcome='completed')}
    stops = {}
    cancellation = RunCancellationInteractor(SimpleNamespace(find_evidence=receipts.get, find_stop=stops.get), None)
    assert cancellation.processing_round_stop(parent, [parent, move, process]) is None
    stops['process'] = {'stop_id':'stopped'}
    assert cancellation.processing_round_stop(parent, [parent, move, process])['child_evidence_ids'] == ['returned','stopped']


class MultiRackFixture(TubeFixture):
    fail_on = 0
    operation = 'vortex'

    def build(self, context):
        port, device, slots, limits, mapper = super().build(context)
        slots = {key: replace(addr, labware='rack_a' if i == 0 else 'rack_b')
                 for i, (key, addr) in enumerate(slots.items())}
        cap = dict(device.processing_capabilities['vortex']['vortex'])
        cap.update(labware=['rack_a', 'rack_b'], exposure_groups={
            name: [['1'], ['2'], ['3']] for name in ['rack_a', 'rack_b']})
        if self.operation == 'thermal_hold':
            cap.update(instrument_kind='incubator', temperature_range_celsius=[22,50],
                       environment_conditions={'co2': {'unit':'%', 'minimum':0, 'maximum':100}})
        return port, replace(device, processing_capabilities={self.operation: {'module': cap}}), slots, {
            (a.labware, a.well):2000 for a in slots.values()}, mapper


@pytest.mark.parametrize('operation', ['vortex', 'thermal_hold'])
def test_program_rounds_can_span_two_tube_racks(tmp_path, operation):
    fixture = MultiRackFixture()
    fixture.operation = operation
    source = '\n'.join([*(f'let {n}=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):100uL]);'
                          for n in 'abc'), 'let samples=group([a,b,c]);',
        'agit(sample=samples,mode=vortex,duration=3s);' if operation == 'vortex' else
        'with env(thermal=37C,co2=5%,duration=3s){hold(sample=samples);}'])
    plan, _, app = fixture.open(tmp_path, source)
    try:
        result = app.execute(plan, init_state(plan))
        assert result.ok, result.diagnostics
        assert len(fixture.port.executions) == 3
        assert len({r.targets[0] for r in fixture.port.executions}) == 3
        assert all(r.duration_seconds == 3 for r in fixture.port.executions)
    finally:
        app.close()


def test_holder_exposure_is_scoped_to_its_own_rack():
    from culsma_os.device_manager.instruments.shaker.interactors import VortexExecutionPreparationInteractor
    from culsma_os.device_manager.instruments.execution_models import VortexIntent
    refs = ('a', 'b', 'unselected')
    bindings = {r: SimpleNamespace(reference=r, labware=p, well=w)
                for r,p,w in zip(refs, ['rack_a','rack_b','rack_a'], ['1','2','2'])}
    cap = {'labware':['rack_a','rack_b'], 'holders_per_round':1,
           'exposure_groups': {name:[['1'],['2']] for name in ['rack_a','rack_b']},
           'default_rate_rpm':500, 'rate_range_rpm':[100,1000]}
    owner = VortexExecutionPreparationInteractor(None)
    intent = VortexIntent('test', ('a','b'), 3)
    selection = owner.select_module(intent, SimpleNamespace(bindings=tuple(bindings.values())),
                                    SimpleNamespace(processing_modules=lambda _: {'v':cap}), None)
    assert owner.bind_selected(intent, selection, None)[0].rate_rpm == 500
    bindings['unselected'].well = '1'
    with pytest.raises(ValueError, match='COLLATERAL_EXPOSURE'):
        owner.select_module(intent, SimpleNamespace(bindings=tuple(bindings.values())),
                            SimpleNamespace(processing_modules=lambda _: {'v':cap}), None)
