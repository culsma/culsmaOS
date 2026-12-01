"""Estimate the water load on matched plates from the pre-spin program ledger."""
from math import isclose, isfinite


def projected_water_volume(container):
    """Return microlitres for an empty or pure-water well with a consistent ledger."""
    if not isinstance(container, dict):
        return None
    volume = container.get('volume_uL')
    if type(volume) not in (float, int) or not isfinite(volume) or volume < 0:
        return None
    quantities = container.get('component_quantities')
    if quantities == {} and volume == 0 and not container.get('mass_mg'):
        return 0.0
    if not isinstance(quantities, dict) or quantities.keys() != {'WATER'}:
        return None
    water = quantities['WATER']
    if (not isinstance(water, dict) or water.get('status') == 'unknown'
            or water.get('dimension') != 'volume' or water.get('unit') != 'uL'):
        return None
    quantity = water.get('value')
    if type(quantity) not in (int, float) or not isclose(volume, quantity, abs_tol=1e-9):
        return None
    return volume


def estimate_water_counterload(intent, layout, material_state, counter, *, sample=None):
    """Describe projected loads. Unmodelled counter contents cannot authorize a refill."""
    sample = sample or next(b.labware for b in layout.bindings if b.reference == intent.targets[0])
    plates = {sample: {}, counter: {}}
    containers = material_state['containers']
    for binding in layout.bindings:
        if binding.labware in plates:
            wells = plates[binding.labware]
            volume = projected_water_volume(containers.get(binding.reference.container_id))
            wells[binding.well] = None if binding.well in wells else volume
    sample_wells, counter_wells = plates[sample], plates[counter]
    report = {
        'check': 'centrifuge_balance', 'step_id': intent.step_id, 'basis': 'projected_pre_spin_water',
        'sample_labware': sample, 'balance_labware': counter,
        'assumptions': ['matched_unloaded_assemblies', 'corresponding_well_orientation',
                        'only_declared_contents', 'water_density_1_mg_per_uL'],
        'sample_water_uL': sample_wells, 'counter_water_uL': counter_wells,
        'counter_inventory_source': 'current_program_only',
        'status': 'unknown_sample_load',
    }
    if any(volume is None for volume in sample_wells.values()):
        return report
    report['target_water_mass_g'] = sum(sample_wells.values()) / 1000
    # A signed difference describes the programme's ledger, including excess counter water.
    # An earlier job's physical additions may not be present in this ledger.
    differences = {}
    for well in sorted(sample_wells.keys() | counter_wells.keys()):
        left, right = sample_wells.get(well), counter_wells.get(well)
        differences[well] = None if left is None or right is None else left - right
    report.update(status='estimated', projected_difference_uL=differences)
    return report


def liquid_composition(container):
    """Known volumes per formulation, without assuming that all liquids weigh like water."""
    if not isinstance(container, dict):
        return None
    quantities = container.get('component_quantities')
    volume = container.get('volume_uL')
    if not isinstance(quantities, dict) or type(volume) not in (int, float) or not isfinite(volume):
        return None
    result = {}
    for code, amount in quantities.items():
        if (not isinstance(amount, dict) or amount.get('status') == 'unknown'
                or amount.get('dimension') != 'volume' or amount.get('unit') != 'uL'):
            return None
        value = amount.get('value')
        if type(value) not in (float, int) or not isfinite(value) or value < 0:
            return None
        if value:
            result[code] = value
    if not result and container.get('mass_mg'):
        return None
    return result if isclose(sum(result.values()), volume, rel_tol=1e-12, abs_tol=1e-8) else None


def matching_sample_contents(layout, state, pair):
    """Equal modelled quantities of each formulation cancel without a density conversion."""
    profiles = {plate: {} for plate in pair}
    for binding in layout.bindings:
        if binding.labware not in profiles:
            continue
        wells = profiles[binding.labware]
        composition = liquid_composition(state['containers'].get(binding.reference.container_id))
        if composition is None or binding.well in wells:
            return False
        wells[binding.well] = composition
    left, right = profiles.values()
    if not left or left.keys() != right.keys():
        return False
    for well in left:
        a, b = left[well], right[well]
        if a.keys() != b.keys() or any(not isclose(a[k], b[k], rel_tol=1e-12, abs_tol=1e-8) for k in a):
            return False
    return True


def balance_tolerance(capability):
    """Resolve the bucket policy while preserving explicitly supplied legacy limits."""
    policy = capability.get('balance_policy')
    if 'balance_policy' not in capability:
        limit = capability.get('sample_pair_tolerance_mg', 0)
        if type(limit) not in (float, int) or not isfinite(limit) or limit < 0:
            raise ValueError('CENTRIFUGE_SAMPLE_TOLERANCE_INVALID')
        return {'comparison_metric': 'sum_absolute_well_differences', 'tolerance_mg': limit}
    if ('sample_pair_tolerance_mg' in capability or not isinstance(policy, dict)
            or set(policy) != {'rated_imbalance_mg', 'tolerance_factor'}
            or any(type(v) not in (int, float) or not isfinite(v) for v in policy.values())
            or policy['rated_imbalance_mg'] <= 0 or not 0 < policy['tolerance_factor'] <= 1):
        raise ValueError('CENTRIFUGE_BALANCE_POLICY_INVALID')
    return {'comparison_metric': 'absolute_bucket_mass_difference',
            'tolerance_mg': policy['rated_imbalance_mg'] * policy['tolerance_factor'],
            'rated_imbalance_mg': policy['rated_imbalance_mg'],
            'tolerance_factor': policy['tolerance_factor'],
            'policy_source': capability.get('balance_policy_source', 'device_capability')}


def water_load_difference(report, metric):
    """Evaluate declared water masses; missing or duplicate well data stays unknown."""
    if metric == 'sum_absolute_well_differences':
        differences = report.get('projected_difference_uL', {})
        if differences and all(v is not None for v in differences.values()):
            return sum(abs(v) for v in differences.values())
        return None
    if metric != 'absolute_bucket_mass_difference':
        raise ValueError('CENTRIFUGE_BALANCE_METRIC_INVALID')
    left, right = report['sample_water_uL'], report['counter_water_uL']
    if not left or not right or any(v is None for v in (*left.values(), *right.values())):
        return None
    return abs(sum(left.values()) - sum(right.values()))


def estimate_spin_load(intent, layout, state, capability):
    """Choose two opposed loads from the ledger at this spin's entry."""
    fallback = capability.get('balance_labware')
    if capability.get('sample_bucket_count') != 2 and not fallback:
        return ()
    policy = balance_tolerance(capability)
    tolerance = policy['tolerance_mg']
    targets = set(intent.targets)
    bound_targets = {b.reference: b.labware for b in layout.bindings if b.reference in targets}
    installed = capability['labware']
    active = set(bound_targets.values())
    if (set(bound_targets) != targets or not 1 <= len(active) <= 2
            or not active.issubset(installed)):
        raise ValueError('CENTRIFUGE_TARGET_UNBOUND')
    sample = next(plate for plate in installed if plate in active)
    two_samples = len(active) == 2
    candidates = [plate for plate in installed if plate != sample and (not two_samples or plate in active)]
    if not two_samples and fallback and fallback != sample:
        candidates = [fallback, *(p for p in candidates if p != fallback)]
    reasons = []
    for opposite in candidates:
        report = estimate_water_counterload(intent, layout, state, opposite, sample=sample)
        report.update(policy)
        deviation = water_load_difference(report, policy['comparison_metric'])
        if deviation is not None:
            if deviation > tolerance + 1e-8:
                reasons.append(f'{sample}/{opposite}: {deviation:g} mg exceeds {tolerance:g} mg')
                continue
            report.update(comparison='projected_water_load', projected_difference_mg=deviation,
                          tolerance_mg=tolerance)
        elif ((two_samples or opposite == fallback)
                and matching_sample_contents(layout, state, (sample, opposite))):
            report.update(status='estimated', basis='matched_declared_composition',
                          comparison='matching_amounts_by_formulation')
            report['assumptions'].remove('water_density_1_mg_per_uL')
        else:
            reasons.append(f'{sample}/{opposite}: corresponding contents unknown or unmatched')
            continue
        second_role = 'sample' if two_samples else 'counterbalance'
        report['bucket_roles'] = ['sample', second_role]
        report['rotor_loading'] = {'buckets': {'0': sample, '1': opposite},
                                   'roles': {'0': 'sample', '1': second_role}}
        return (report,)
    detail = '; '.join(reasons) or f'no opposing plate registered for {sample}'
    raise ValueError(f'CENTRIFUGE_SAMPLE_LOAD_UNCONFIRMED: {intent.step_id}: {detail}')
