from types import SimpleNamespace
from culsma_os.device_manager.instruments.centrifuge.interactors import CentrifugeExecutionPreparationInteractor

import pytest
from culsma_os.device_manager.instruments.centrifuge.balance import (
    estimate_water_counterload, projected_water_volume,
)
from culsma_os.device_manager.layout.models import LayoutSnapshot, ResolvedContainerRef, SpaceBinding


def water(volume):
    return {'volume_uL': volume, 'component_quantities': {
        'WATER': {'dimension': 'volume', 'unit': 'uL', 'value': volume}}}


def test_projected_water_volume():
    assert projected_water_volume(water(20)) == 20
    assert projected_water_volume({'volume_uL': 0, 'component_quantities': {}}) == 0
    for value in (None, {}, water(-10), water(float('nan')), {**water(20), 'volume_uL': 50},
                  {**water(20), 'component_quantities': {'BUFFER': {}}}):
        assert projected_water_volume(value) is None


@pytest.mark.parametrize('existing, difference', [(0, 300), (280, 20), (300, 0), (310, -10)])
def test_whole_plate_pre_spin_water(existing, difference):
    contents = {'E4': {'F4': 20, 'F5': 60, 'F6': 300}, 'E2': {'F6': existing}}
    bindings, containers = [], {}
    for plate, wells in contents.items():
        for well, volume in wells.items():
            ref = ResolvedContainerRef(plate + well)
            bindings.append(SpaceBinding(ref, plate, well, 2200, ref.container_id))
            containers[ref.container_id] = water(volume)
    layout = LayoutSnapshot('preview', 'r1', tuple(bindings))
    intent = SimpleNamespace(step_id='spin', targets=(bindings[2].reference,))
    report = estimate_water_counterload(intent, layout, {'containers': containers}, 'E2')
    assert report['target_water_mass_g'] == .380
    assert report['projected_difference_uL'] == {'F4': None, 'F5': None, 'F6': difference}
    from culsma_os.device_manager.instruments.centrifuge.balance import estimate_spin_load
    capability = {'sample_bucket_count': 2, 'labware': ['E4', 'E2'], **bucket_policy()}
    checked, = estimate_spin_load(intent, layout, {'containers': containers}, capability)
    assert checked['projected_difference_mg'] == 380 - existing
    assert checked['tolerance_mg'] == 25000
    del containers['E4F4']
    report = estimate_water_counterload(intent, layout, {'containers': containers}, 'E2')
    assert report['status'] == 'unknown_sample_load' and 'target_water_mass_g' not in report


def test_formulation_pair_and_mass_tolerance():
    from culsma_os.device_manager.instruments.centrifuge.balance import (
        estimate_spin_load, liquid_composition, matching_sample_contents,
    )
    pair = ['E4', 'E2']
    bindings = tuple(SpaceBinding(ResolvedContainerRef(p), p, 'F6', 2200, p) for p in pair)
    layout = LayoutSnapshot('preview', 'r1', bindings)
    state = {'containers': {p: water(200) for p in pair}}
    intent = SimpleNamespace(step_id='shared', targets=tuple(b.reference for b in reversed(bindings)))
    capability = {'sample_bucket_count': 2, 'labware': pair, 'balance_labware': 'E2'}
    for container in state['containers'].values():
        quantities = container['component_quantities']
        quantities['PBS'] = quantities.pop('WATER')
    assert liquid_composition(state['containers']['E4']) == {'PBS': 200}
    assert matching_sample_contents(layout, state, pair)
    report, = estimate_spin_load(intent, layout, state, capability)
    assert report['basis'] == 'matched_declared_composition'
    assert report['sample_labware'] == 'E4' and report['bucket_roles'] == ['sample', 'sample']
    state['containers']['E2'] = water(200)
    with pytest.raises(ValueError, match='SAMPLE_LOAD_UNCONFIRMED'):
        estimate_spin_load(intent, layout, state, capability)
    state['containers']['E4'] = water(201)
    with pytest.raises(ValueError, match='SAMPLE_LOAD_UNCONFIRMED'):
        estimate_spin_load(intent, layout, state, capability)
    report, = estimate_spin_load(intent, layout, state, {**capability, 'sample_pair_tolerance_mg': 1})
    assert report['comparison'] == 'projected_water_load'
    intent.targets = (bindings[1].reference,)
    with pytest.raises(ValueError, match='1 mg exceeds 0 mg'):
        estimate_spin_load(intent, layout, state, capability)
    report, = estimate_spin_load(intent, layout, state, {**capability, 'sample_pair_tolerance_mg': 1})
    assert (report['sample_labware'], report['balance_labware']) == ('E2', 'E4')

@pytest.mark.parametrize('extra', ['E2', 'E4'])
def test_unreported_opposite_well_is_unknown_on_either_side(extra):
    from culsma_os.device_manager.instruments.centrifuge.balance import estimate_spin_load
    pair = ['E4', 'E2']
    wells = [(p, 'A1', 200) for p in pair] + [(extra, 'B1', 1)]
    def snapshot(wells):
        bindings = tuple(SpaceBinding(ResolvedContainerRef(p+w), p, w, 2200, p+w) for p,w,_ in wells)
        return (LayoutSnapshot('preview', 'r1', bindings),
                {'containers': {p+w: water(vol) for p,w,vol in wells}},
                SimpleNamespace(step_id='spin', targets=tuple(b.reference for b in bindings)))
    capability = {'labware': pair, 'sample_bucket_count': 2, 'sample_pair_tolerance_mg': 2}
    layout, state, intent = snapshot(wells)
    with pytest.raises(ValueError, match='unknown or unmatched'):
        estimate_spin_load(intent, layout, state, capability)
    layout, state, intent = snapshot(wells + [(next(p for p in pair if p != extra), 'B1', 0)])
    report, = estimate_spin_load(intent, layout, state, capability)
    assert report['projected_difference_mg'] == 1


def test_execution_rechecks_current_ledger_before_sending_load_plan():
    from unittest.mock import Mock
    from culsma_os.device_manager.instruments.execution_models import CentrifugeIntent
    from culsma_os.program_manager.interactors.processing_preparation import ProcessingPreparationInteractor

    plates = ['E4', 'E2']
    bindings = tuple(SpaceBinding(ResolvedContainerRef(p), p, 'A1', 2200, p) for p in plates)
    layout = LayoutSnapshot('run', 'r1', bindings)
    state = {'containers': {plate: water(200) for plate in plates}}
    intent = CentrifugeIntent('spin', (bindings[0].reference,), 1200, 'g', 10)
    space, registry, router, preparer = Mock(), Mock(), Mock(), Mock()
    capability = {'labware': plates, 'sample_bucket_count': 2}
    space.bind.return_value = layout
    preparer.plan_rounds.side_effect = CentrifugeExecutionPreparationInteractor.plan_rounds
    router.select.return_value = preparer, ({}, 'E4', 'rotor', capability)
    preparer.bind_selected.return_value = intent, 'rotor'
    interactor = ProcessingPreparationInteractor(space, registry, None, 'device', devices=router)
    interactor.intents = Mock()
    interactor.intents.resolve.return_value = intent
    pending = Mock(effect_id='op')
    pending.physical_material_state.return_value = state
    request = SimpleNamespace(run_id='run', pending=pending, allocation_steps=())
    interactor.prepare(request)
    bound = preparer.prepare_bound_execution.call_args.args[1]
    assert bound.rotor_loading == {'buckets': {'0': 'E4', '1': 'E2'},
                                  'roles': {'0': 'sample', '1': 'counterbalance'}}
    state['containers']['E4'] = water(180)
    with pytest.raises(ValueError, match='20 mg exceeds 0 mg'):
        interactor.prepare(request)
    preparer.prepare_bound_execution.assert_called_once()


def bucket_policy(factor=.5):
    return {'balance_policy': {'rated_imbalance_mg': 50000, 'tolerance_factor': factor}}


def test_bucket_tolerance_configuration():
    from culsma_os.device_manager.instruments.centrifuge.balance import balance_tolerance
    assert balance_tolerance(bucket_policy())['tolerance_mg'] == 25000
    assert balance_tolerance(bucket_policy(.2))['tolerance_mg'] == 10000
    assert balance_tolerance({'sample_pair_tolerance_mg': 0})['tolerance_mg'] == 0
    for capability in ({'balance_policy': None}, {'balance_policy': {}}, bucket_policy(0),
                       bucket_policy(1.1), bucket_policy(True), bucket_policy(float('nan')),
                       {**bucket_policy(), 'sample_pair_tolerance_mg': 0}):
        with pytest.raises(ValueError):
            balance_tolerance(capability)


def test_bucket_difference_uses_total_not_per_well_difference():
    from culsma_os.device_manager.instruments.centrifuge.balance import water_load_difference
    report = {'sample_water_uL': {'A1': 100, 'B1': 0}, 'counter_water_uL': {'A1': 0, 'B1': 100},
              'projected_difference_uL': {'A1': 100, 'B1': -100}}
    assert water_load_difference(report, 'absolute_bucket_mass_difference') == 0
    assert water_load_difference(report, 'sum_absolute_well_differences') == 200
    report['counter_water_uL'] = {'C2': 100}
    assert water_load_difference(report, 'absolute_bucket_mass_difference') == 0
    for contents in ({}, {'A1': None}):
        report['counter_water_uL'] = contents
        assert water_load_difference(report, 'absolute_bucket_mass_difference') is None
    with pytest.raises(ValueError):
        water_load_difference(report, 'typo')


@pytest.mark.parametrize('difference, accepted', [(380, True), (25000, True), (25001, False)])
def test_bucket_tolerance_original_case_and_boundary(difference, accepted):
    from culsma_os.device_manager.instruments.centrifuge.balance import estimate_spin_load
    bindings = [SpaceBinding(ResolvedContainerRef('empty'), 'E2', 'F6', 2200, 'empty')]
    containers = {'empty': water(0)}
    # Distribute the load over 20 wells so all volumes are within plate capacity.
    for i in range(20):
        key = f'water{i}'
        bindings.append(SpaceBinding(ResolvedContainerRef(key), 'E4', f'A{i % 10 + 1}' if i < 10
                                     else f'B{i % 10 + 1}', 2200, key))
        containers[key] = water(difference / 20)
    layout = LayoutSnapshot('preview', 'r1', tuple(bindings))
    intent = SimpleNamespace(step_id='spin', targets=tuple(b.reference for b in bindings[1:]))
    capability = {'sample_bucket_count': 2, 'labware': ['E4', 'E2'], **bucket_policy()}
    if not accepted:
        with pytest.raises(ValueError, match='exceeds 25000 mg'):
            estimate_spin_load(intent, layout, {'containers': containers}, capability)
        return
    report, = estimate_spin_load(intent, layout, {'containers': containers}, capability)
    assert report['projected_difference_mg'] == pytest.approx(difference)
    assert report['tolerance_mg'] == 25000
    assert report['comparison_metric'] == 'absolute_bucket_mass_difference'
    assert report['rotor_loading']['buckets'] == {'0': 'E4', '1': 'E2'}
    del containers['empty']
    with pytest.raises(ValueError, match='unknown or unmatched'):
        estimate_spin_load(intent, layout, {'containers': containers}, capability)


def test_execution_rechecks_discounted_bucket_tolerance():
    from culsma_os.device_manager.instruments.execution_models import CentrifugeIntent
    from culsma_os.program_manager.interactors.processing_preparation import ProcessingPreparationInteractor
    bindings = tuple(SpaceBinding(ResolvedContainerRef(p), p, 'A1', 2200, p) for p in ['E4', 'E2'])
    layout = LayoutSnapshot('run', 'r1', bindings)
    state = {'containers': {'E4': water(380), 'E2': water(0)}}
    intent = CentrifugeIntent('spin', (bindings[0].reference,), 1200, 'g', 10)
    capability = {'labware': ['E4', 'E2'], 'sample_bucket_count': 2, **bucket_policy()}
    bound, checks = CentrifugeExecutionPreparationInteractor.plan_rounds(intent, layout, state, capability)
    assert bound.rotor_loading['buckets'] == {'0': 'E4', '1': 'E2'}
    assert checks[0]['projected_difference_mg'] == 380
    capability.update(bucket_policy(.001))  # 50 mg at this station's chosen discount.
    with pytest.raises(ValueError, match='380 mg exceeds 50 mg'):
        CentrifugeExecutionPreparationInteractor.plan_rounds(intent, layout, state, capability)
