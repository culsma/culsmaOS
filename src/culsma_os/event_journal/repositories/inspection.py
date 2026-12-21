"""Read-only access to EventJournal-owned attempt and receipt tables."""
import json
from typing import Protocol
from ..models import AttemptRecord, ExecutionEvidence, LogicalCompletion


class EvidenceInspectionRepository(Protocol):
    def pending(self, device_id, mode): ...
    def progress_for_run(self, run_id) -> dict | None: ...
    def stops(self, run_id=None) -> dict: ...
    def attempts(self, device_id) -> tuple[AttemptRecord, ...]: ...
    def evidence(self, run_id=None) -> tuple[ExecutionEvidence, ...]: ...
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

    def stops(self, run_id=None):
        query = 'SELECT attempt_id,record FROM os_attempt_stops'
        if run_id is not None:
            query += " WHERE attempt_id IN (SELECT attempt_id FROM os_attempts WHERE json_extract(record,'$.run_id')=?)"
        return {row[0]: json.loads(row[1]) for row in self.snapshot.rows(
            'os_attempt_stops', query, () if run_id is None else (run_id,))}

    def attempts(self, device_id):
        records = (json.loads(row[0]) for row in self.snapshot.rows(
            "os_attempts", "SELECT record FROM os_attempts ORDER BY attempt_id"))
        return tuple(AttemptRecord(**r) for r in records if r['context']['device_id'] == device_id)

    def evidence(self, run_id=None):
        query = 'SELECT record FROM os_evidence'
        if run_id is not None:
            query += " WHERE effect_id IN (SELECT effect_id FROM os_attempts WHERE json_extract(record,'$.run_id')=?)"
        return tuple(ExecutionEvidence.from_record(json.loads(row[0])) for row in self.snapshot.rows(
            "os_evidence", query + ' ORDER BY evidence_id', () if run_id is None else (run_id,)))


    def attempts_for_run(self, run_id):
        records = (json.loads(row[0]) for row in self.snapshot.rows(
            'os_attempts', "SELECT record FROM os_attempts WHERE json_extract(record,'$.run_id')=? ORDER BY rowid", (run_id,)))
        return tuple(AttemptRecord(**r) for r in records if r['run_id'] == run_id)

    def logical_for_run(self, run_id):
        records = (json.loads(row[0]) for row in self.snapshot.rows(
            'os_logical_completions', "SELECT record FROM os_logical_completions WHERE json_extract(record,'$.run_id')=? ORDER BY rowid", (run_id,)))
        return tuple(LogicalCompletion(**r) for r in records if r['run_id'] == run_id)
