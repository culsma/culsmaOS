"""Choose complete, balanced rounds for a two-bucket centrifuge."""
from dataclasses import replace
from itertools import combinations

from culsma_os.driver_framework.models import DeviceRounds
from .balance import estimate_spin_load, projected_water_volume


def choose_rounds(plates, options):
    """Cover each target exactly once, minimizing spins. A singleton uses a balance plate."""
    return best_cover(tuple(plates), options, {})


def best_cover(remaining, options, memo):
    """Try compatible partners first and reuse the solution for each remaining set."""
    if not remaining:
        return ()
    if remaining in memo:
        return memo[remaining]
    first, *others = remaining
    best = None
    groups = [(first, other) for other in others] + [(first,)]
    for group in groups:
        if group not in options:
            continue
        tail = best_cover(tuple(p for p in others if p not in group), options, memo)
        if tail is None or (best is not None and 1 + len(tail) >= len(best)):
            continue
        best = (group, *tail)
        if len(best) == (len(remaining) + 1) // 2:
            break
    memo[remaining] = best
    return best


def plan_spin_rounds(intent, layout, state, capability):
    by_ref = {binding.reference: binding.labware for binding in layout.bindings}
    if not intent.targets or any(t not in by_ref for t in intent.targets):
        raise ValueError('CENTRIFUGE_TARGET_UNBOUND')
    targets = {by_ref[ref] for ref in intent.targets}
    plates = tuple(p for p in capability['labware'] if p in targets)
    if set(plates) != targets or capability.get('sample_bucket_count') != 2:
        raise ValueError('CENTRIFUGE_TARGET_UNBOUND')
    if any(b.labware in targets and b.reference not in intent.targets for b in layout.bindings):
        raise ValueError('PROCESSING_COLLATERAL_EXPOSURE')
    counters = []
    for plate in capability['labware']:
        if plate in targets:
            continue
        contents = [state['containers'].get(b.reference.container_id) for b in layout.bindings if b.labware == plate]
        if contents and (plate == capability.get('balance_labware') or
                         all(projected_water_volume(c) == 0 for c in contents)):
            counters.append(plate)
    options = {}
    diagnostics = []
    for group in [*combinations(plates, 2), *((p,) for p in plates)]:
        members = tuple(t for t in intent.targets if by_ref[t] in group)
        child = replace(intent, targets=members)
        sites = list(group) if len(group) == 2 else [*group, *counters]
        rules = {**capability, 'labware': sites}
        if rules.get('balance_labware') not in counters or len(group) == 2:
            rules.pop('balance_labware', None)
        try:
            report, = estimate_spin_load(child, layout, state, rules)
        except ValueError as exc:
            if not str(exc).startswith('CENTRIFUGE_SAMPLE_LOAD_UNCONFIRMED'):
                raise
            diagnostics.append(str(exc))
            continue
        options[group] = child, report
    groups = choose_rounds(plates, options)
    if groups is None:
        raise ValueError('CENTRIFUGE_ROUNDS_UNAVAILABLE: ' + '; '.join(diagnostics))
    intents, reports = [], []
    for index, group in enumerate(groups, 1):
        child, report = options[group]
        step_id = f'{intent.step_id}/round/{index}'
        intents.append(replace(child, step_id=step_id, rotor_loading=report['rotor_loading']))
        reports.append({**report, 'step_id': step_id, 'parent_step_id': intent.step_id, 'round': index})
    return DeviceRounds(tuple(intents)), tuple(reports)
