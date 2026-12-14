"""One worker exposes the same services to direct users, the host and the client."""
from culsma_os.system import System
from tests.support.common import FakeSessionFactory, ProgramFixture


def test_system_services_are_shared_by_the_runtime_and_client(tmp_path):
    app = FakeSessionFactory().open(tmp_path)
    try:
        system = app.system
        assert isinstance(system, System) and system is app.client.system
        assert system.programs is app.client.tasks is app.host.tasks
        assert system.lifecycle is app.client.lifecycle is app.host.lifecycle
        assert system.materials is app.host.material
        assert system.execution is app.client.execution is app.host.execution
        assert system.report is app.client.report is app.host.report
        assert system.external_simulation is app.client.external_simulation
        assert system.scheduler is system.lifecycle.runs
        assert system.devices is system.lifecycle.device
        assert system.recovery is system.lifecycle.recovery
        assert system.journal is system.state.journal is system.lifecycle.evidence
        assert system.resources is system.state.usage.inventory
        assert system.state is system.devices.system_state
        assert system.state is system.lifecycle.operations.resource.system_state
    finally:
        app.close()


def test_system_get_reads_the_same_committed_state_after_restart(tmp_path):
    factory = FakeSessionFactory()
    app = factory.open(tmp_path)
    try:
        request = ProgramFixture.request()
        assert app.execute(request.plan, request.state).ok
        current = app.system.state.get()
        assert current['system_id'] == app.system.system_id == app.system.state.system_id
        assert current == app.system.state.get(app.system.devices.configured_snapshot)
        sources = app.system.state.sources()
    finally:
        app.close()
    reopened = factory.open(tmp_path)
    try:
        reopened.client.start()
        assert reopened.system is not app.system
        assert reopened.system.state.sources() == sources
        assert reopened.system.state.get() == current
    finally:
        reopened.close()


def test_one_station_scope_for_worker_reads_and_scheduler(tmp_path, monkeypatch):
    from hashlib import sha256
    from pathlib import Path
    monkeypatch.setenv('CULSMA_OS_STATION_ROOT', str(tmp_path / 'stations'))
    monkeypatch.setenv('CULSMA_OS_STATION_ID', 'test-station')
    app = FakeSessionFactory().open(tmp_path)
    try:
        system = app.system
        assert system.station_id == system.lifecycle.reservations.station_id == 'test-station'
        assert system.station_id != system.devices.configured_snapshot.device_id
        expected = tmp_path / 'os.sqlite3'
        assert Path(system.state.sources()['run_store']) == expected.resolve()
        assert Path(system.state.sources()['station_store']) == expected.resolve()
    finally:
        app.close()
