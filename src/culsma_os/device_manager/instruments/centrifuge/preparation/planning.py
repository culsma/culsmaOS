"""Choose opposing loads and prepare the water needed before each spin."""
from dataclasses import replace
from itertools import combinations

from culsma_os.driver_framework.models import BatchOperation
from ..balance import balance_tolerance, estimate_spin_load, projected_water_volume
from ..rounds import choose_rounds
from .execution import CounterbalanceTransferPreparation
from .models import CounterbalancePlan


class CounterbalancePlanner:
    @staticmethod
    def load_difference_mg(differences, metric):
        """For known water the difference in microlitres equals the difference in milligrams."""
        if metric == 'absolute_bucket_mass_difference':
            return abs(sum(differences.values()))
        if metric == 'sum_absolute_well_differences':
            return sum(abs(value) for value in differences.values())
        raise ValueError('CENTRIFUGE_BALANCE_METRIC_INVALID')

    @classmethod
    def allocate_fill_to_wells(cls, sample, ledger, policy):
        counter = ledger.counter_wells
        capacities = ledger.resources['well_capacities_uL']
        differences = {well: sample.get(well, 0) - counter.get(well, 0)
                       for well in sorted(sample.keys() | counter.keys())}
        metric = policy['comparison_metric']
        tolerance = policy['tolerance_mg']
        if cls.load_difference_mg(differences, metric) <= tolerance:
            return {}
        bucket_total = metric == 'absolute_bucket_mass_difference'
        deficit = sum(differences.values())
        if bucket_total and deficit < 0:
            raise ValueError('COUNTERBALANCE_PLATE_TOO_HEAVY')

        # Use corresponding wells first. Only the total-mass policy can use spare wells.
        fills = {}
        water = min(ledger.remaining_water, deficit) if bucket_total else ledger.remaining_water
        for well, difference in differences.items():
            room = capacities.get(well, 0) - counter.get(well, 0)
            amount = min(difference, room, water)
            if amount > 0:
                fills[well] = amount
                water -= amount
        if bucket_total and water > 0:
            for well, capacity in capacities.items():
                room = capacity - counter.get(well, 0) - fills.get(well, 0)
                amount = min(room, water)
                if amount > 0:
                    fills[well] = fills.get(well, 0) + amount
                    water -= amount
                if water == 0:
                    break
        for well, volume in fills.items():
            differences[well] = differences.get(well, 0) - volume
        if cls.load_difference_mg(differences, metric) > tolerance:
            raise ValueError('COUNTERBALANCE_FILL_INFEASIBLE')
        return fills

    @staticmethod
    def resolve_sample_loads(bound, layout, state, capability):
        targets = set(bound.targets)
        selected = {b.reference: b.labware for b in layout.bindings if b.reference in targets}
        if not targets or selected.keys() != targets or not set(selected.values()) <= set(capability['labware']):
            raise ValueError('CENTRIFUGE_TARGET_UNBOUND')
        loads = {plate: {} for plate in dict.fromkeys(selected.values())}
        for binding in layout.bindings:
            if binding.labware not in loads:
                continue
            if binding.reference not in targets:
                raise ValueError('PROCESSING_COLLATERAL_EXPOSURE')
            wells = loads[binding.labware]
            if binding.well in wells:
                raise ValueError('CENTRIFUGE_AMBIGUOUS_SAMPLE_WELL')
            wells[binding.well] = projected_water_volume(state['containers'].get(binding.reference.container_id))
        return selected, loads

    @classmethod
    def select_counterplate(cls, sample, wells, ledger, capability):
        if any(volume is None for volume in wells.values()):
            raise ValueError(f'CENTRIFUGE_SAMPLE_LOAD_UNCONFIRMED: {sample}')
        installed = {*capability['labware'], capability.get('balance_labware')}
        policy = balance_tolerance(capability)
        choices, reasons = [], []
        for name, plate in ledger.plates.items():
            models = plate['labware_models']
            if name not in installed or (sample in models and name in models and models[sample] != models[name]):
                reasons.append(f'{name}: incompatible plate')
                continue
            ledger.use_confirmed_plate(name)
            try:
                fills = cls.allocate_fill_to_wells(wells, ledger, policy)
            except ValueError as error:
                reasons.append(f'{name}: {error}')
            else:
                choices.append((sum(fills.values()), name, fills))
        if not choices:
            raise ValueError('COUNTERBALANCE_PLATE_UNAVAILABLE: ' + '; '.join(reasons))
        _, selected, fills = min(choices, key=lambda item: item[0])
        ledger.use_confirmed_plate(selected)
        return selected, fills

    @classmethod
    def choose_opposing_loads(cls, bound, layout, state, capability, ledger, selected, loads):
        if loads.keys() & ledger.plates.keys() or capability.get('sample_bucket_count') != 2:
            raise ValueError('COUNTERBALANCE_PLATE_INCOMPATIBLE')
        models = ledger.resources['labware_models']
        candidates, reasons = {}, []
        for plate, wells in loads.items():
            try:
                cls.select_counterplate(plate, wells, ledger, capability)
            except ValueError as error:
                reasons.append(f'{plate}: {error}')
            else:
                candidates[(plate,)] = None
        for pair in combinations(loads, 2):
            left, right = pair
            if left in models and right in models and models[left] != models[right]:
                continue
            targets = tuple(target for target in bound.targets if selected[target] in pair)
            try:
                check, = estimate_spin_load(replace(bound, targets=targets), layout, state, {**capability, 'labware': pair})
            except ValueError as error:
                if not str(error).startswith('CENTRIFUGE_SAMPLE_LOAD_UNCONFIRMED'):
                    raise
                reasons.append(str(error))
            else:
                candidates[pair] = check
        rounds = choose_rounds(tuple(loads), candidates)
        if rounds is None:
            raise ValueError('CENTRIFUGE_ROUNDS_UNAVAILABLE: ' + '; '.join(reasons))
        pairs = [group for group in rounds if len(group) == 2]
        singles = sorted((group for group in rounds if len(group) == 1), key=lambda group: sum(loads[group[0]].values()))
        return [(group, candidates[group]) for group in pairs + singles]

    @classmethod
    def plan_spin_preparation(cls, parent, bound, layout, state, capability, ledger):
        selected, loads = cls.resolve_sample_loads(bound, layout, state, capability)
        rounds = cls.choose_opposing_loads(bound, layout, state, capability, ledger, selected, loads)
        operations, checks = [], []
        for index, (group, report) in enumerate(rounds, 1):
            step_id = bound.step_id if len(rounds) == 1 else f'{bound.step_id}/round/{index}'
            targets = tuple(target for target in bound.targets if selected[target] in group)
            spin = replace(bound, step_id=step_id, targets=targets)
            bindings = layout.bindings
            if report is None:
                sample, = group
                counter, fills = cls.select_counterplate(sample, loads[sample], ledger, capability)
                policy = balance_tolerance(capability)
                added, bindings = CounterbalanceTransferPreparation.prepare_fill_transfers(parent, spin, layout, ledger, fills)
                operations.extend(added)
                report = {
                    'check': 'centrifuge_balance', 'sample_labware': sample, 'balance_labware': counter,
                    'basis': 'projected_pre_spin_water', 'status': 'estimated',
                    'sample_water_uL': loads[sample], 'planned_fill_uL': fills,
                    'projected_counter_water_uL': dict(ledger.counter_wells), **policy,
                    'rotor_loading': {'buckets': {'0': sample, '1': counter},
                                      'roles': {'0': 'sample', '1': 'counterbalance'}},
                }
            checks.append({**report, 'step_id': step_id, 'round': index})
            effect = parent if index == len(rounds) else f'{parent}/round/{index}'
            operations.append(BatchOperation(effect, replace(spin, rotor_loading=report['rotor_loading']),
                                             bindings, {'parent_effect_id': parent, 'round': index}))
        return CounterbalancePlan(tuple(operations), tuple(checks))
