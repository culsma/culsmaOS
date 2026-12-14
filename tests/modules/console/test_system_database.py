"""The local desktop and MCP process share one host file across upgrades."""
from contextlib import closing
from dataclasses import replace
import sqlite3

import pytest

from culsma_os.console.models import ConsoleSettings
from culsma_os.console.repository import ConsoleStorage
from culsma_os.console.providers import ConsoleApplicationFactory
from culsma_os.console_interaction.repository import SqliteViewInteractionRepository
from culsma_os.device_manager.configuration.repository import SqliteStationConfigurationRepository
from culsma_os.device_manager.instruments.sqlite_repository import SqliteModuleProfileRepository


@pytest.mark.integration
def test_product_console_and_mcp_share_the_existing_host(tmp_path):
    path = tmp_path / 'os.sqlite3'
    settings = ConsoleSettings(tmp_path / 'station.sock', 0, tmp_path / 'drafts.sqlite3',
                               system_database=path)
    with closing(sqlite3.connect(path)) as db:
        db.execute('CREATE TABLE os_runs(run_id TEXT)')
    factory = ConsoleApplicationFactory()
    server = factory.build(settings)
    try:
        factory.build_mcp(settings)
        bound = ConsoleStorage.bind(settings)
        assert ConsoleStorage.view_path(bound) == ConsoleStorage.profile_path(bound) == bound.drafts_path == path
        assert list(tmp_path.glob('*.sqlite3')) == [path]
        with closing(sqlite3.connect(path)) as db:
            assert {'os_runs','console_view_station','module_profile_revisions','configuration_drafts'} <= {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        server.server_close()


def test_product_upgrade_preserves_drafts_profiles_and_activity(tmp_path):
    old = ConsoleSettings(tmp_path / 'station.sock', 0, tmp_path / 'drafts.sqlite3')
    settings = replace(old, system_database=tmp_path / 'os.sqlite3')
    with closing(sqlite3.connect(old.drafts_path)) as db, db:
        SqliteStationConfigurationRepository.initialize_schema(db)
        db.execute("INSERT INTO configuration_drafts VALUES('first',3,'{}')")
    with closing(sqlite3.connect(ConsoleStorage.profile_path(old))) as db, db:
        SqliteModuleProfileRepository.initialize_schema(db)
        db.execute("INSERT INTO module_profile_revisions VALUES(1,'d','m','p','v1','{}')")
    SqliteViewInteractionRepository(ConsoleStorage.view_path(old), ConsoleStorage.station_id(old)).record_activity({'test':1})
    original = {path: path.read_bytes() for path in tmp_path.glob('*.sqlite3')}
    for _ in range(2):
        bound = ConsoleStorage.bind(settings)
        assert SqliteViewInteractionRepository(bound.view_store_path, ConsoleStorage.station_id(bound)).activities() == [
            {'sequence': 1, 'test': 1}]
        with closing(sqlite3.connect(bound.system_database)) as db:
            assert db.execute('SELECT revision FROM configuration_drafts').fetchall() == [(3,)]
            assert db.execute('SELECT revision FROM module_profile_revisions').fetchall() == [('v1',)]
        assert all(path.read_bytes() == data for path, data in original.items())


def test_unrelated_view_file_rolls_back_import(tmp_path):
    settings = ConsoleSettings(tmp_path/'s', system_database=tmp_path/'os.sqlite3')
    SqliteViewInteractionRepository(ConsoleStorage.view_path(settings), 'different').record_activity({'test': 1})
    with pytest.raises(ValueError, match='CONSOLE_VIEW_STORE_STATION_MISMATCH'):
        ConsoleStorage.bind(settings)
    with closing(sqlite3.connect(settings.system_database)) as db:
        assert not db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()


@pytest.mark.integration
def test_same_system_reopens_after_resident_address_changes(tmp_path):
    path = tmp_path / 'os.sqlite3'
    original = ConsoleSettings(tmp_path / 'first.sock', 0, system_database=path)
    factory = ConsoleApplicationFactory()
    factory.build(original).server_close()
    with closing(sqlite3.connect(path)) as db:
        identity, = db.execute('SELECT station_id FROM console_view_station').fetchone()
    records = SqliteViewInteractionRepository(path, identity)
    records.record_activity({'before': True})

    moved = replace(original, socket_path=tmp_path / 'second.sock')
    factory.build_mcp(moved)
    factory.build(moved).server_close()
    factory.build_mcp(original)
    assert records.activities() == [{'sequence': 1, 'before': True}]
    assert list(tmp_path.glob('*.sqlite3')) == [path]


def test_existing_merged_view_id_survives_first_reopen_at_new_address(tmp_path):
    path = tmp_path / 'os.sqlite3'
    settings = ConsoleSettings(tmp_path / 'old.sock', system_database=path)
    old_id = ConsoleStorage.station_id(settings)
    SqliteViewInteractionRepository(path, old_id).record_activity({'old': True})
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE console_imports(category TEXT PRIMARY KEY, source TEXT)')
        db.execute("INSERT INTO console_imports VALUES('console_renderer_sessions', 'previous')")
    bound = ConsoleStorage.bind(replace(settings, socket_path=tmp_path / 'new.sock'))
    assert ConsoleStorage.station_id(bound) == old_id
    assert SqliteViewInteractionRepository(path, old_id).activities() == [{'sequence': 1, 'old': True}]


def test_new_databases_do_not_inherit_the_same_address_as_their_identity(tmp_path):
    settings = ConsoleSettings(tmp_path / 'station.sock')
    first = ConsoleStorage.bind(replace(settings, system_database=tmp_path / 'one.sqlite3'))
    second = ConsoleStorage.bind(replace(settings, system_database=tmp_path / 'two.sqlite3'))
    assert ConsoleStorage.station_id(first) != ConsoleStorage.station_id(second)
    with pytest.raises(ValueError, match='CONSOLE_VIEW_STORE_STATION_MISMATCH'):
        SqliteViewInteractionRepository(second.view_store_path, ConsoleStorage.station_id(first))


def test_unrelated_standalone_view_is_not_adopted_as_a_system(tmp_path):
    path = tmp_path / 'views.sqlite3'
    records = SqliteViewInteractionRepository(path, 'unrelated')
    records.record_activity({'private': True})
    with pytest.raises(ValueError, match='CONSOLE_VIEW_STORE_STATION_MISMATCH'):
        ConsoleStorage.bind(ConsoleSettings(tmp_path / 'new.sock', system_database=path))
    assert records.activities() == [{'sequence': 1, 'private': True}]
