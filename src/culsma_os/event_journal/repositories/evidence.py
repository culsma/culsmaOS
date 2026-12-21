from culsma_os.storage import DatabaseConnection
from dataclasses import asdict
import json
from typing import Protocol
from ..models import ExecutionEvidence, AttemptRecord, LogicalCompletion, AttemptObservation, ReceiptOutcome


class EvidenceRepository(Protocol):
    def acknowledge(self, attempt_id): ...
    def request_cancellation(self, run_id): ...
    def cancellation_requested(self, run_id): ...
    def record_stop(self, attempt_id, proof): ...
    def find_stop(self, attempt_id): ...
    def attempts_for_device(self, device_id): ...
    def pending_for_device(self, device_id): ...

    def record_logical_completion(self, completion: LogicalCompletion) -> None: ...

    def find_logical_completion(self, effect_id: str) -> LogicalCompletion | None: ...

    def record_intent(self, attempt: AttemptRecord) -> None: ...

    def find_attempt(self, effect_id: str) -> AttemptRecord | None: ...

    def ingest(self, evidence: ExecutionEvidence) -> None: ...

    def find_evidence(self, effect_id: str) -> ExecutionEvidence | None: ...

    def for_device(self, device_id: str) -> tuple[ExecutionEvidence, ...]: ...

    def find_attempt_by_id(self, attempt_id: str) -> AttemptRecord | None: ...

    def attempts_for_run(self, run_id: str) -> tuple[AttemptRecord, ...]: ...


class SqliteEvidenceRepository:

    def __init__(self, connection, *, requires_posting=None):
        self.requires_posting = requires_posting
        self.connection = connection
        with DatabaseConnection.transaction(connection):
            connection.execute('CREATE TABLE IF NOT EXISTS os_run_cancellations(run_id TEXT PRIMARY KEY)')
            connection.execute('CREATE TABLE IF NOT EXISTS os_attempt_stops(attempt_id TEXT PRIMARY KEY,record TEXT NOT NULL)')
            connection.execute(
                "CREATE TABLE IF NOT EXISTS os_attempts(attempt_id TEXT PRIMARY KEY,effect_id TEXT UNIQUE,record TEXT)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS os_logical_completions(effect_id TEXT PRIMARY KEY,record TEXT)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS os_evidence(evidence_id TEXT PRIMARY KEY,effect_id TEXT UNIQUE,record TEXT)"
            )

            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='os_open_attempts'").fetchone():
                connection.execute("""CREATE TABLE os_open_attempts(
                    attempt_id TEXT PRIMARY KEY, device_id TEXT, mode TEXT,
                    attempt TEXT NOT NULL, receipt TEXT, stop TEXT)""")
                for attempt, receipt, stop in connection.execute(
                        'SELECT a.record,e.record,s.record FROM os_attempts a '
                        'LEFT JOIN os_evidence e ON a.effect_id=e.effect_id '
                        'LEFT JOIN os_attempt_stops s ON a.attempt_id=s.attempt_id ORDER BY a.rowid'):
                    self.track(AttemptRecord(**json.loads(attempt)), receipt, stop)

            connection.execute('CREATE INDEX IF NOT EXISTS os_pending_device ON os_open_attempts(device_id,mode)')
            connection.execute("CREATE INDEX IF NOT EXISTS os_logical_run ON os_logical_completions(json_extract(record,'$.run_id'))")
            connection.execute("CREATE INDEX IF NOT EXISTS os_attempt_run ON os_attempts(json_extract(record,'$.run_id'))")

    def pending_for_device(self, device_id):
        """One snapshot covers both outstanding postings and unresolved operations."""
        return tuple(AttemptObservation.from_row(row) for row in self.connection.execute(
            'SELECT attempt,receipt,stop FROM os_open_attempts WHERE device_id=? ORDER BY rowid',
            (device_id,)))

    def track(self, attempt, receipt, stop):
        """Keep unresolved actions and cross-store postings until explicitly acknowledged."""
        fact = ExecutionEvidence.from_record(json.loads(receipt)) if receipt else None
        if fact and not attempt.matches_evidence(fact):
            receipt = fact = None
        if (fact and not fact.consumables and fact.outcome in (ReceiptOutcome.COMPLETED, ReceiptOutcome.REJECTED)
                and not stop and not (self.requires_posting and self.requires_posting(attempt))):
            self.connection.execute('DELETE FROM os_open_attempts WHERE attempt_id=?', (attempt.attempt_id,))
            return
        self.connection.execute('INSERT OR REPLACE INTO os_open_attempts VALUES(?,?,?,?,?,?)',
            (attempt.attempt_id, attempt.context.get('device_id'), attempt.mode,
             json.dumps(asdict(attempt)), receipt, stop))

    def acknowledge(self, attempt_id):
        """Retire only terminal results after the station commit. Unknown remains visible."""
        with DatabaseConnection.transaction(self.connection):
            self.connection.execute("""DELETE FROM os_open_attempts WHERE attempt_id=?
                AND (stop IS NOT NULL OR json_extract(receipt,'$.outcome') IN ('completed','rejected'))""",
                (attempt_id,))

    def request_cancellation(self, run_id):
        with DatabaseConnection.transaction(self.connection):
            self.connection.execute('INSERT OR IGNORE INTO os_run_cancellations VALUES(?)', (run_id,))

    def cancellation_requested(self, run_id):
        return self.connection.execute('SELECT 1 FROM os_run_cancellations WHERE run_id=?', (run_id,)).fetchone() is not None

    def record_stop(self, attempt_id, proof):
        payload = json.dumps(proof, sort_keys=True)
        with DatabaseConnection.transaction(self.connection):
            old = self.find_stop(attempt_id)
            if old is not None and old != proof:
                raise ValueError('ATTEMPT_STOP_CONFLICT')
            if self.connection.execute('INSERT OR IGNORE INTO os_attempt_stops VALUES(?,?)', (attempt_id, payload)).rowcount:
                attempt = self.find_attempt_by_id(attempt_id)
                if attempt:
                    fact = self.find_evidence(attempt.effect_id)
                    self.track(attempt, json.dumps(fact.to_record()) if fact else None, payload)

    def find_stop(self, attempt_id):
        row = self.connection.execute('SELECT record FROM os_attempt_stops WHERE attempt_id=?', (attempt_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def record_intent(self, attempt):
        payload = json.dumps(asdict(attempt), sort_keys=True)
        with DatabaseConnection.transaction(self.connection):
            if self.find_logical_completion(attempt.effect_id) is not None:
                raise ValueError("LOGICAL_PHYSICAL_CONFLICT")
            old = self.connection.execute(
                "SELECT record FROM os_attempts WHERE effect_id=?", (attempt.effect_id,)
            ).fetchone()
            if old and old[0] != payload:
                raise ValueError("ATTEMPT_CONFLICT")
            inserted = self.connection.execute(
                "INSERT OR IGNORE INTO os_attempts VALUES(?,?,?)",
                (attempt.attempt_id, attempt.effect_id, payload),
            )

            if inserted.rowcount:
                self.track(attempt, None, None)

    def find_attempt(self, effect_id):
        row = self.connection.execute(
            "SELECT record FROM os_attempts WHERE effect_id=?", (effect_id,)
        ).fetchone()
        return AttemptRecord(**json.loads(row[0])) if row else None

    def ingest(self, evidence):
        attempt = self.find_attempt(evidence.effect_id)
        if attempt is None or not attempt.matches_evidence(evidence):
            raise ValueError("EVIDENCE_ATTEMPT_MISMATCH")
        payload = json.dumps(evidence.to_record(), sort_keys=True)
        with DatabaseConnection.transaction(self.connection):
            old = self.connection.execute(
                "SELECT record FROM os_evidence WHERE effect_id=?",
                (evidence.effect_id,),
            ).fetchone()
            if old and old[0] != payload:
                previous = ExecutionEvidence.from_record(json.loads(old[0]))
                if json.dumps(previous.to_record(), sort_keys=True) != payload:
                    raise ValueError("EVIDENCE_CONFLICT")
            inserted = self.connection.execute(
                "INSERT OR IGNORE INTO os_evidence VALUES(?,?,?)",
                (evidence.evidence_id, evidence.effect_id, payload),
            )

            if inserted.rowcount:
                stop = self.find_stop(attempt.attempt_id)
                self.track(attempt, payload, json.dumps(stop) if stop else None)
            elif old is None:
                raise ValueError("EVIDENCE_CONFLICT")

    def find_evidence(self, effect_id):
        row = self.connection.execute(
            "SELECT record FROM os_evidence WHERE effect_id=?", (effect_id,)
        ).fetchone()
        return ExecutionEvidence.from_record(json.loads(row[0])) if row else None

    def for_device(self, device_id):
        rows = self.connection.execute(
            "SELECT e.record,a.record FROM os_evidence e JOIN os_attempts a ON e.effect_id=a.effect_id"
        )
        return tuple(
            (
                ExecutionEvidence.from_record(json.loads(e))
                for e, a in rows
                if json.loads(a)["context"]["device_id"] == device_id
            )
        )

    def find_attempt_by_id(self, attempt_id):
        row = self.connection.execute(
            "SELECT record FROM os_attempts WHERE attempt_id=?", (attempt_id,)
        ).fetchone()
        return AttemptRecord(**json.loads(row[0])) if row else None


    def attempts_for_run(self, run_id):
        rows = self.connection.execute(
            "SELECT record FROM os_attempts WHERE json_extract(record,'$.run_id')=? ORDER BY rowid", (run_id,))
        return tuple(AttemptRecord(**json.loads(row[0])) for row in rows)


    def record_logical_completion(self, completion):
        payload = json.dumps(asdict(completion), sort_keys=True)
        with DatabaseConnection.transaction(self.connection):
            if self.find_attempt(completion.effect_id) is not None:
                raise ValueError("LOGICAL_PHYSICAL_CONFLICT")
            old = self.find_logical_completion(completion.effect_id)
            if old is not None and old != completion:
                raise ValueError("LOGICAL_COMPLETION_CONFLICT")
            self.connection.execute("INSERT OR IGNORE INTO os_logical_completions VALUES(?,?)",
                                    (completion.effect_id, payload))

    def find_logical_completion(self, effect_id):
        row = self.connection.execute("SELECT record FROM os_logical_completions WHERE effect_id=?", (effect_id,)).fetchone()
        return LogicalCompletion(**json.loads(row[0])) if row else None

    def attempts_for_device(self, device_id):
        rows = self.connection.execute('SELECT record FROM os_attempts ORDER BY attempt_id')
        return tuple(AttemptRecord(**value) for row in rows
                     if (value := json.loads(row[0]))['context']['device_id'] == device_id)
