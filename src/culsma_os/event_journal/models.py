from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ExecutionEvidence:
    evidence_id: str
    run_id: str
    effect_id: str
    attempt_id: str
    mode: str
    outcome: str
    payload: dict[str, Any]
    consumed_resources: dict[str, int]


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
        if not self.matches_evidence(evidence) or evidence.outcome != 'unknown':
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
                   ExecutionEvidence(**json.loads(receipt)) if receipt else None,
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
