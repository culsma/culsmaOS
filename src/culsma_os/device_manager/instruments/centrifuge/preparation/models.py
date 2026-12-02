from dataclasses import dataclass


@dataclass(frozen=True)
class CounterbalancePlan:
    operations: tuple
    checks: tuple
