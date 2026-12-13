"""Read-only access to EventJournal-owned attempt and receipt tables."""
import json
from typing import Protocol
from ..models import AttemptRecord, ExecutionEvidence, LogicalCompletion


class EvidenceInspectionRepository(Protocol):
    def pending(self, device_id, mode): ...
    def progress_for_run(self, run_id) -> dict | None: ...
    def stops(self) -> dict: ...
    def attempts(self, device_id) -> tuple[AttemptRecord, ...]: ...
    def evidence(self) -> tuple[ExecutionEvidence, ...]: ...
    def available(self) -> bool: ...
    def attempts_for_run(self, run_id) -> tuple[AttemptRecord, ...]: ...
    def logical_for_run(self, run_id) -> tuple[LogicalCompletion, ...]: ...


class SqliteEvidenceInspectionRepository:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def pending(self, device_id, mode):
        if 'os_open_attempts' not in self.snapshot.tables:
            return None
        from ..models import AttemptObservation
        return tuple(AttemptObservation.from_row(row) for row in self.snapshot.rows('os_open_attempts',
                        'SELECT attempt,receipt,stop FROM os_open_attempts WHERE device_id=? AND mode=? ORDER BY attempt_id',
                        (device_id, mode)))

    def available(self):
        return {'os_attempts', 'os_evidence'} <= self.snapshot.tables

    def progress_for_run(self, run_id):
        from culsma_os.run_progress.repository import RunProgressRepository
        return RunProgressRepository.load_latest_observation(self.snapshot, run_id)

    def stops(self):
        return {row[0]: json.loads(row[1]) for row in self.snapshot.rows(
            'os_attempt_stops', 'SELECT attempt_id,record FROM os_attempt_stops')}

    def attempts(self, device_id):
        records = (json.loads(row[0]) for row in self.snapshot.rows(
            "os_attempts", "SELECT record FROM os_attempts ORDER BY attempt_id"))
        return tuple(AttemptRecord(**r) for r in records if r['context']['device_id'] == device_id)

    def evidence(self):
        return tuple(ExecutionEvidence(**json.loads(row[0])) for row in self.snapshot.rows(
            "os_evidence", "SELECT record FROM os_evidence ORDER BY evidence_id"))


    def attempts_for_run(self, run_id):
        records = (json.loads(row[0]) for row in self.snapshot.rows(
            'os_attempts', 'SELECT record FROM os_attempts ORDER BY rowid'))
        return tuple(AttemptRecord(**r) for r in records if r['run_id'] == run_id)

    def logical_for_run(self, run_id):
        records = (json.loads(row[0]) for row in self.snapshot.rows(
            'os_logical_completions', 'SELECT record FROM os_logical_completions ORDER BY rowid'))
        return tuple(LogicalCompletion(**r) for r in records if r['run_id'] == run_id)
