"""Direct tests of the offline proposal; no production planner wiring claimed."""
from copy import deepcopy
from itertools import permutations
import pytest
from tools.layout_planning_probe import (
    Address, ColumnWaveEstimate, FrozenLayout, LayoutPlanningProbe, Phase, example,
)


def test_eight_logical_samples_are_rearranged_before_loading_only():
    result = example()
    assert result['baseline_commands'] == result['preserved_commands'] == 24
    assert result['optimized_commands'] == 3
    assert result['later_branch_commands'] == (1,)
    assert result['logical_results'] == {f'S{i}': f'S{i}' for i in range(1, 9)}


def test_loaded_and_explicitly_fixed_samples_do_not_move_or_mutate_inputs():
    a, b, c = Address('P', 0, 0), Address('P', 0, 1), Address('P', 1, 0)
    baseline, candidates = {'loaded': a, 'new': b}, {'loaded': (a, b, c), 'new': (a, b, c)}
    fixed, phases = {'loaded': a}, (Phase(('loaded', 'new')),)
    before = deepcopy((baseline, candidates, fixed, phases))
    layout = LayoutPlanningProbe().plan_before_loading(baseline, candidates, fixed, phases, ColumnWaveEstimate(8))
    assert layout.locate('loaded') == a and layout.locate('new') == c
    assert (baseline, candidates, fixed, phases) == before


def test_driver_capacity_partial_batches_and_plate_identity():
    layout = {str(i): Address('P', i, 0) for i in range(8)}
    phase = Phase(tuple(layout))
    assert ColumnWaveEstimate(3)(phase, layout) == 3
    assert ColumnWaveEstimate(1)(phase, layout) == 8
    layout['7'] = Address('Q', 0, 0)
    assert ColumnWaveEstimate(8)(phase, layout) == 2


def test_later_branch_and_collection_keep_the_frozen_mapping():
    a, b = Address('P', 0, 0), Address('P', 1, 0)
    frozen = FrozenLayout((('x', a), ('y', b)))
    phases = (Phase(('y',)), Phase(('x',)))  # two dependency-separated phases
    assert LayoutPlanningProbe().estimate_after_loading(frozen, phases, ColumnWaveEstimate(8)) == (1, 1)
    assert frozen.bindings == (('x', a), ('y', b))
    assert frozen.logical_results({b: 150, a: 20}) == {'x': 20, 'y': 150}


def test_known_future_phases_change_the_preloading_choice():
    positions = tuple(Address('P', row, col) for row in range(2) for col in range(2))
    baseline = dict(zip(('a', 'b', 'c', 'd'), positions))
    candidates = {s: positions for s in baseline}
    planner, estimate = LayoutPlanningProbe(), ColumnWaveEstimate(2)
    first = (Phase(('a', 'b')),)
    future = first + (Phase(('a', 'c'), 4), Phase(('b', 'd'), 4))
    early = planner.plan_before_loading(baseline, candidates, {}, first, estimate)
    whole = planner.plan_before_loading(baseline, candidates, {}, future, estimate)
    assert early != whole
    assert planner.score(dict(whole.bindings), baseline, future, estimate) < planner.score(dict(early.bindings), baseline, future, estimate)
    # Independent exhaustive oracle for this small fixture only.
    optimum = min(planner.score(dict(zip(baseline, slots)), baseline, future, estimate)
                  for slots in permutations(positions))
    assert planner.score(dict(whole.bindings), baseline, future, estimate) == optimum


def test_no_lookahead_keeps_baseline_and_no_legal_improvement_is_not_an_error():
    baseline = {'a': Address('P', 0, 0), 'b': Address('P', 0, 1)}
    candidates = {s: (p,) for s, p in baseline.items()}
    for phases in ((), (Phase(('a', 'b')),)):
        result = LayoutPlanningProbe().plan_before_loading(baseline, candidates, {}, phases, ColumnWaveEstimate(8))
        assert dict(result.bindings) == baseline


def test_candidate_moves_and_swaps_preserve_unique_occupancy_and_fixed_bindings():
    a, b, c = Address('P', 0, 0), Address('P', 1, 0), Address('P', 2, 0)
    baseline = {'x': a, 'y': b}
    planner = LayoutPlanningProbe()
    candidates = {'x': (a, b, c), 'y': (a, b, c)}
    choices = list(planner.alternatives(baseline, candidates, {}))
    assert {'x': b, 'y': a} in choices
    assert all(len(set(choice.values())) == 2 for choice in choices)
    fixed_choices = list(planner.alternatives(baseline, candidates, {'x': a}))
    assert fixed_choices == [{'x': a, 'y': c}]


@pytest.mark.parametrize('fault', ['overlap', 'fixed', 'member', 'candidate'])
def test_rejects_inconsistent_probe_inputs(fault):
    a, b = Address('P', 0, 0), Address('P', 0, 1)
    baseline, candidates, fixed, phases = {'x': a, 'y': b}, {'x': (a,), 'y': (b,)}, {}, (Phase(('x', 'y')),)
    if fault == 'overlap': baseline['y'] = a
    if fault == 'fixed': fixed['x'] = b
    if fault == 'member': phases = (Phase(('unknown',)),)
    if fault == 'candidate': candidates['y'] = ()
    with pytest.raises(ValueError):
        LayoutPlanningProbe().validate(baseline, candidates, fixed, phases)
