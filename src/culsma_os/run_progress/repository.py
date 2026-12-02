"""Latest display observations; never completion or material-accounting evidence."""
import json
from datetime import datetime, timezone


class RunProgressRepository:
    def __init__(self, connection):
        self.connection = connection
        with connection:
            connection.execute('CREATE TABLE IF NOT EXISTS os_run_progress '
                               '(run_id TEXT PRIMARY KEY, record TEXT NOT NULL)')

    def save_latest_observation(self, run_id, observation):
        with self.connection:
            row = self.connection.execute('SELECT record FROM os_run_progress WHERE run_id=?', (run_id,)).fetchone()
            previous = json.loads(row[0]) if row else {}
            if {k: v for k, v in previous.items() if k != 'observed_at'} == observation:
                return
            value = {**observation, 'observed_at': datetime.now(timezone.utc).isoformat()}
            self.connection.execute('INSERT OR REPLACE INTO os_run_progress VALUES (?,?)',
                                    (run_id, json.dumps(value)))

    @staticmethod
    def load_latest_observation(snapshot, run_id):
        rows = snapshot.rows('os_run_progress', 'SELECT record FROM os_run_progress WHERE run_id=?', (run_id,))
        return json.loads(rows[0][0]) if rows else None
