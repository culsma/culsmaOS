from types import SimpleNamespace

import pytest

from culsma.runtime.state import init_state
from culsma_os.device_manager.instruments.centrifuge.rounds import best_cover, choose_rounds, plan_spin_rounds
from culsma_os.device_manager.instruments.execution_models import CentrifugeIntent
from culsma_os.driver_framework.models import DeviceRounds
from culsma_os.device_manager.layout.models import LayoutSnapshot, ResolvedContainerRef, SpaceBinding
from tests.support.processing_engine.plate_rounds import FourPlates


def test_complete_pairing_can_require_reconsidering_first_match():
    options = {('a', 'b'), ('a', 'c'), ('b', 'd')}
    assert choose_rounds('abcd', options) == (('a', 'c'), ('b', 'd'))
    assert choose_rounds('abc', options) is None
    memo = {}
    assert best_cover(('a', 'd'), options, memo) is None
    assert memo == {('a', 'd'): None}


def test_round_identity_and_parent_registration():
    rounds = DeviceRounds(tuple(SimpleNamespace(step_id=f's{i}') for i in range(2)))
    operations = rounds.operations('parent', ())
    assert [op.effect_id for op in operations] == ['parent/round/1', 'parent']
    assert [op.description['round'] for op in operations] == [1, 2]


def test_three_targets_cannot_use_another_sample_as_a_counterweight():
    refs = tuple(ResolvedContainerRef(p) for p in 'ABCD')
    layout = LayoutSnapshot('test', 'r1', tuple(SpaceBinding(r, r.container_id, 'A1', 2200, r.container_id)
                                                for r in refs))
    contents = {p: {'volume_uL': 20, 'component_quantities': {'WATER':
                    {'dimension': 'volume', 'unit': 'uL', 'value': 20}}} for p in 'ABCD'}
    state = {'containers': contents}
    cap = {'sample_bucket_count': 2, 'labware': list('ABCD')}
    intent = CentrifugeIntent('spin', refs[:3], 500, 'g', 1)
    with pytest.raises(ValueError, match='CENTRIFUGE_ROUNDS_UNAVAILABLE'):
        plan_spin_rounds(intent, layout, state, cap)
    rounds, checks = plan_spin_rounds(intent, layout, state, {**cap, 'balance_labware': 'D'})
    assert len(rounds.intents) == len(checks) == 2
    assert checks[-1]['balance_labware'] == 'D'


@pytest.mark.integration
@pytest.mark.parametrize(('count', 'outcome'), [(3, 'completed'), (4, 'completed'), (4, 'unknown')])
def test_protocol_group_runs_as_two_spins(tmp_path, count, outcome):
    names = list('abcd')
    source = '\n'.join([
        'let water=tube(capacity=2mL,load=[content(kind=chemical,type=solvent,code="WATER"):1000uL]);',
        *(f'let p{n}=plate(format=PlateFormat.WELL_96,capacity=2200uL); let {n}=p{n}[A1];' for n in names),
        *(f'{n} << [water:200uL];' for n in names[:count]),
        'let selected=group([' + ','.join(n+'[0]' for n in names[:count]) + ']);',
        'agit(sample=selected,mode=centrifuge,drive=1200g,duration=10s);'])
    fixture = FourPlates()
    fixture.outcome = outcome
    plan, _, app = fixture.open(tmp_path, source)
    try:
        result = app.execute(plan, init_state(plan))
        if outcome == 'unknown':
            run_id = result.user_result['os']['run_id']
            assert app.client.run_until_settled(run_id).status == 'needs_reconciliation'
            assert len(fixture.port.executions) == 1
            return
        assert result.ok, result.user_result
        method, = [method for method, _ in fixture.port.executions]
        spins = [op.intent for op in method.operations if getattr(op.intent, 'capability', None) == 'centrifuge']
        assert len(spins) == 2
        samples = []
        for spin in spins:
            for i, p in spin.rotor_loading['buckets'].items():
                if spin.rotor_loading['roles'][i] == 'sample':
                    samples.append(p)
                else:
                    assert p == 'D' and count == 3
            assert spin.drive_value == 1200 and spin.duration_seconds == 10
        assert sorted(samples) == list('ABCD')[:count]
    finally:
        app.close()
