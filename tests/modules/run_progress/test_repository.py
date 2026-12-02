import sqlite3

from culsma_os.run_progress.repository import RunProgressRepository
from culsma_os.storage import ReadOnlyDatabaseSnapshot


def test_observation_survives_reopen_and_never_crosses_runs(tmp_path):
    path = tmp_path / 'progress.db'
    connection = sqlite3.connect(path)
    repository = RunProgressRepository(connection)
    repository.save_latest_observation('run-1', {'run_id': 'run-1', 'state': 'observed'})
    with ReadOnlyDatabaseSnapshot(path) as snapshot:
        first = repository.load_latest_observation(snapshot, 'run-1')
        assert repository.load_latest_observation(snapshot, 'run-2') is None
    repository.save_latest_observation('run-1', {'run_id': 'run-1', 'state': 'observed'})
    connection.close()
    with ReadOnlyDatabaseSnapshot(path) as snapshot:
        assert repository.load_latest_observation(snapshot, 'run-1') == first
    with ReadOnlyDatabaseSnapshot(tmp_path / 'absent.db') as snapshot:
        assert repository.load_latest_observation(snapshot, 'run-1') is None
