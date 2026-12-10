"""Simulation must never consume physical tip inventory, including old stores."""
import sqlite3
import pytest
from culsma_os.resource_manager.repository import SqliteInventoryUsageRepository


def test_usage_migrates_legacy_records_and_partitions_execution_modes(tmp_path):
    connection = sqlite3.connect(tmp_path / 'station.db')
    connection.execute('CREATE TABLE os_station_usage(evidence_id TEXT PRIMARY KEY,device_id TEXT NOT NULL,consumption TEXT NOT NULL)')
    connection.execute('INSERT INTO os_station_usage VALUES(?,?,?)', ('old', 'hamilton', '{"tips":3}'))
    connection.commit()
    repo = SqliteInventoryUsageRepository(connection)
    repo.record_usage('wet-run', 'hamilton', {'tips': 1}, mode='physical')
    repo.record_usage('wet-run', 'hamilton', {'tips': 1}, mode='physical')
    assert repo.usage('hamilton') == {'tips': 3}
    assert repo.usage('hamilton', mode='physical') == {'tips': 1}
    with pytest.raises(ValueError, match='STATION_USAGE_CONFLICT'):
        repo.record_usage('wet-run', 'hamilton', {'tips': 1}, mode='simulation')
    connection.close()
