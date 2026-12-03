"""Offline layout-planning experiment. Not connected to resident or device execution.

Phases are already dependency-separated; this probe does not infer independence.
Candidate addresses and the wave estimator stand in for driver capabilities.
Only initially empty, explicitly relocatable logical samples may be reassigned.
"""
from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from math import ceil
import json


@dataclass(frozen=True, order=True)
class Address:
    plate: str
    row: int
    column: int


@dataclass(frozen=True)
class Phase:
    members: tuple[str, ...]
    repetitions: int = 1


@dataclass(frozen=True)
class FrozenLayout:
    bindings: tuple[tuple[str, Address], ...]

    def locate(self, sample):
        return dict(self.bindings)[sample]

    def logical_results(self, physical_results):
        """Restore result identity, not move liquid or change physical state."""
        return {sample: physical_results[address] for sample, address in self.bindings}


class ColumnWaveEstimate:
    """Synthetic equal-pitch plate fixture, NOT a Hamilton feasibility checker."""
    def __init__(self, channels):
        if type(channels) is not int or channels < 1:
            raise ValueError('channels must be a positive integer')
        self.channels = channels

    def __call__(self, phase, layout):
        counts = Counter((layout[s].plate, layout[s].column) for s in phase.members)
        return sum(ceil(count / self.channels) for count in counts.values())


class LayoutPlanningProbe:
    """Bounded beam search, with a feasible baseline fallback.

Moves and pair swaps optimize estimated command count over all known phases.
This is deterministic but does not claim a globally optimal layout or runtime.
"""
    def validate(self, baseline, candidates, fixed, phases):
        if set(baseline) != set(candidates) or not set(fixed) <= set(baseline):
            raise ValueError('sample coverage mismatch')
        if len(set(baseline.values())) != len(baseline):
            raise ValueError('occupied address conflict')
        if any(address not in candidates[sample] for sample, address in baseline.items()):
            raise ValueError('baseline must be feasible')
        if any(baseline[sample] != address for sample, address in fixed.items()):
            raise ValueError('fixed position differs from baseline')
        for phase in phases:
            if (not phase.members or len(set(phase.members)) != len(phase.members)
                    or not set(phase.members) <= set(baseline)
                    or type(phase.repetitions) is not int or phase.repetitions < 1):
                raise ValueError('invalid phase')

    def score(self, layout, baseline, phases, estimate):
        # A tie-breaker, not a feasibility proof: prefer compatible members
        # concentrated together over several half-filled columns.
        affinity = sum(phase.repetitions
                       for phase in phases for pair in combinations(phase.members, 2)
                       if estimate(Phase(pair), layout) == 1)
        return (sum(phase.repetitions * estimate(phase, layout) for phase in phases),
                -affinity,
                sum(layout[s] != baseline[s] for s in layout))

    def alternatives(self, layout, candidates, fixed):
        movable = sorted(set(layout) - set(fixed))
        occupied = set(layout.values())
        for sample in movable:
            for address in sorted(set(candidates[sample]) - occupied):
                yield {**layout, sample: address}
        for left, right in combinations(movable, 2):
            if layout[right] in candidates[left] and layout[left] in candidates[right]:
                yield {**layout, left: layout[right], right: layout[left]}

    def plan_before_loading(self, baseline, candidates, fixed, phases, estimate):
        self.validate(baseline, candidates, fixed, phases)
        selected = dict(baseline)
        best_score = self.score(selected, baseline, phases, estimate)
        frontier = [selected]
        visited = {tuple(sorted(selected.items()))}
        # Search may cross equal-cost intermediate layouts to consolidate columns.
        # Width/depth bound optimization effort, never valid execution capacity.
        for _ in range(len(baseline)):
            next_frontier = []
            for layout in frontier:
                for candidate in self.alternatives(layout, candidates, fixed):
                    key = tuple(sorted(candidate.items()))
                    if key in visited:
                        continue
                    visited.add(key)
                    score = self.score(candidate, baseline, phases, estimate)
                    next_frontier.append((score, key, candidate))
                    if score < best_score:
                        selected, best_score = candidate, score
            if not next_frontier:
                break
            next_frontier.sort(key=lambda item: (item[0], item[1]))
            frontier = [item[2] for item in next_frontier[:8]]
        return FrozenLayout(tuple(sorted(selected.items())))

    def estimate_after_loading(self, frozen, known_phases, estimate):
        """New branch: reevaluate waves using the SAME frozen mapping."""
        layout = dict(frozen.bindings)
        self.validate(layout, {s: (a,) for s, a in layout.items()}, layout, known_phases)
        return tuple(estimate(phase, layout) * phase.repetitions for phase in known_phases)


def example():
    samples = tuple(f'S{i}' for i in range(1, 9))
    addresses = tuple(Address('P', row, col) for row in range(8) for col in range(8))
    baseline = {sample: Address('P', 0, i) for i, sample in enumerate(samples)}
    candidates = {sample: addresses for sample in samples}
    phases = (Phase(samples, repetitions=3),)
    planner, estimate = LayoutPlanningProbe(), ColumnWaveEstimate(8)
    layout = planner.plan_before_loading(baseline, candidates, {}, phases, estimate)
    preserved = planner.plan_before_loading(baseline, candidates, baseline, phases, estimate)
    return {
        'scope': 'offline synthetic geometry; no resident, device or SDK calls',
        'metric': 'estimated commands for three independent dispensing phases, not total time',
        'baseline_commands': planner.score(baseline, baseline, phases, estimate)[0],
        'optimized_commands': planner.score(dict(layout.bindings), baseline, phases, estimate)[0],
        'preserved_commands': planner.score(dict(preserved.bindings), baseline, phases, estimate)[0],
        'mapping': {s: f'{a.plate}/{chr(65+a.row)}{a.column+1}' for s, a in layout.bindings},
        'later_branch_commands': planner.estimate_after_loading(layout, (Phase(samples[::2]),), estimate),
        'logical_results': layout.logical_results({a: s for s, a in layout.bindings}),
    }


if __name__ == '__main__':
    print(json.dumps(example(), indent=2, ensure_ascii=False))
