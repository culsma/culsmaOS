from dataclasses import asdict, dataclass, field
from culsma_os.resource_manager.models import ConsumableContract, ConsumableReceipt, ConsumableUsage
from typing import Any
from enum import StrEnum


class ReceiptOutcome(StrEnum):
    """The three outcomes a device receipt can attest, distinct from run status."""
    COMPLETED = 'completed'
    REJECTED = 'rejected'
    UNKNOWN = 'unknown'

    @classmethod
    def parse(cls, value):
        try:
            return cls(value)
        except ValueError as error:
            raise ValueError('EVIDENCE_OUTCOME_INVALID') from error


@dataclass(frozen=True, init=False)
class ExecutionEvidence(ConsumableReceipt):
    evidence_id: str
    run_id: str
    effect_id: str
    attempt_id: str
    mode: str
    outcome: ReceiptOutcome
    payload: dict[str, Any]
    consumables: tuple[ConsumableUsage, ...]

    def __init__(self, evidence_id, run_id, effect_id, attempt_id, mode, outcome, payload,
                 consumed_resources=None, *, consumables: tuple[ConsumableUsage, ...] | None = None):
        object.__setattr__(self, 'evidence_id', evidence_id)
        object.__setattr__(self, 'run_id', run_id)
        object.__setattr__(self, 'effect_id', effect_id)
        object.__setattr__(self, 'attempt_id', attempt_id)
        object.__setattr__(self, 'mode', mode)
        object.__setattr__(self, 'outcome', ReceiptOutcome.parse(outcome))
        self._init_consumables(payload, consumed_resources, consumables)

    def to_record(self):
        """Keep the original journal and run-report schema for older readers."""
        data = asdict(self)
        data.pop('consumables')
        data['outcome'] = self.outcome.value
        data['consumed_resources'] = self.consumed_resources
        positions = ConsumableContract.positions(self.consumables)
        returns = ConsumableContract.returns(self.consumables)
        if positions:
            data['payload']['consumable_positions'] = positions
        if returns:
            data['payload']['returned_tip_positions'] = returns
        return data

    @classmethod
    def from_record(cls, data):
        data = dict(data)
        if 'consumables' in data:
            rows = data['consumables']
            if not isinstance(rows, (tuple, list)) or not all(isinstance(row, dict) for row in rows):
                raise ValueError('STATION_USAGE_INVALID')
            data['consumables'] = tuple(ConsumableUsage(
                row.get('resource_id'), row.get('quantity'),
                tuple(row['positions']) if isinstance(row.get('positions'), list) else row.get('positions'),
                tuple(row['returned_positions']) if isinstance(row.get('returned_positions'), list)
                else row.get('returned_positions', ())) for row in rows)
        elif not data.get('consumed_resources') and data['payload'].get('shared_evidence_id'):
            # Older derived member receipts copied the batch payload without owning any pickups.
            data['payload'] = {k: v for k, v in data['payload'].items()
                               if k not in ('consumable_positions', 'returned_tip_positions')}
        return cls(**data)


@dataclass(frozen=True)
class AttemptRecord:
    attempt_id: str
    run_id: str
    effect_id: str
    mode: str
    context: dict[str, Any]

    def restart_candidate(self, evidence):
        """Only a stopped dispatch can propose a contiguous, nonempty prefix for review."""
        boundary = self.stop_boundary(evidence)
        return boundary if boundary and boundary['returned_step_ids'] else None

    def stop_boundary(self, evidence):
        """Verify which steps could have started, including a stop in the first block."""
        if not self.matches_evidence(evidence) or evidence.outcome != ReceiptOutcome.UNKNOWN:
            return None
        candidate = evidence.payload.get('restart_candidate')
        description = self.context['description']
        if (not isinstance(candidate, dict) or candidate.get('attempt_id') != self.attempt_id
                or candidate.get('state') != 'stopped' or not isinstance(candidate.get('evidence_ref'), str)
                or not candidate['evidence_ref'].strip() or 'dispatch_stages' in description
                or 'execution_batch' not in description):
            return None
        done, active = candidate.get('returned_step_ids'), candidate.get('interrupted_step_ids')
        if not (isinstance(done, list) and isinstance(active, list) and active):
            return None
        steps = [m['step_id'] for m in description['execution_batch']['members']]
        if steps[:len(done)+len(active)] != done + active or steps != description.get('member_step_ids'):
            return None
        return candidate

    def matches_evidence(self, evidence):
        return evidence is not None and (
            self.attempt_id, self.run_id, self.effect_id, self.mode
        ) == (evidence.attempt_id, evidence.run_id, evidence.effect_id, evidence.mode)


@dataclass(frozen=True)
class LogicalCompletion:
    completion_id: str
    run_id: str
    effect_id: str
    mode: str
    prepared_fingerprint: str
    before_fingerprint: str
    proposed_state_fingerprint: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class AttemptObservation:
    attempt: AttemptRecord
    evidence: ExecutionEvidence | None
    stop: dict | None = None

    @classmethod
    def from_row(cls, row):
        import json
        attempt, receipt, stop = row
        return cls(AttemptRecord(**json.loads(attempt)),
                   ExecutionEvidence.from_record(json.loads(receipt)) if receipt else None,
                   json.loads(stop) if stop else None)


@dataclass(frozen=True)
class DeviceEvidenceObservation:
    operations: tuple[AttemptObservation, ...]
    known_consumption: dict[str, int]
    evidence_ids: tuple[str, ...]
    accounting: str = 'recorded'
    reserved_consumption: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class RunJournalObservation:
    operations: tuple[AttemptObservation, ...]
    logical_completions: tuple[LogicalCompletion, ...]
    mismatched_effect_ids: tuple[str, ...]
    accounting: str
