from contextlib import closing

import pytest

from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.lifecycle_manager.run.checkpoint import RunCheckpoint
from culsma_os.lifecycle_manager.run.repository import SqliteTaskRepository
from culsma_os.program_manager.models import HostBuildContext, RunControlRequest
from tests.support.common import FakeSessionFactory, ProgramFixture


@pytest.mark.integration
@pytest.mark.parametrize("phase", ["waiting", "paused", "completed"])
def test_report_uses_one_record_and_one_decode(tmp_path, monkeypatch, phase):
    sessions = FakeSessionFactory()
    context = HostBuildContext(tmp_path / "os.sqlite3", "fake", None, tmp_path / "artifacts")
    factory = OSApplicationFactory({"fake": sessions})
    with closing(factory.build(context)) as app, closing(factory.build_run_inspector(context)) as inspector:
        client = app.client
        client.start()
        run_id = client.submit_run(ProgramFixture.request())
        client.lifecycle.runs.prepare_ready_run(run_id)
        if phase == "paused":
            client.pause_run(run_id)
        if phase == "completed":
            client.run_until_settled(run_id)
        before = client.get_run(run_id)
        assert before.status == phase
        executions = list(sessions.ports[0].executions)
        reads, decodes = [], []
        get, loads = SqliteTaskRepository.get, RunCheckpoint.loads

        def read(repository, key):
            reads.append(key)
            return get(repository, key)

        def decode(codec, text):
            decodes.append(text)
            return loads(codec, text)

        with monkeypatch.context() as guard:
            guard.setattr(SqliteTaskRepository, "get", read)
            guard.setattr(RunCheckpoint, "loads", decode)
            report = client.result(run_id)
            assert reads == [run_id] and decodes == [before.checkpoint]
            assert report.settled == (phase == "completed")
            reads.clear()
            decodes.clear()
            detail = inspector.execute(RunControlRequest("status", run_id, context))
            assert reads == [run_id] and decodes == [before.checkpoint]
            assert detail["revision"] == before.revision
            assert detail["result"] == report.user_result
            assert detail["result"]["os"]["status"] == phase
        assert client.get_run(run_id) == before
        assert sessions.ports[0].executions == executions


@pytest.mark.integration
def test_external_source_reads_registered_material_without_report(tmp_path, monkeypatch):
    factory = OSApplicationFactory({"fake": FakeSessionFactory()})
    context = HostBuildContext(tmp_path / "os.sqlite3", "fake", None, tmp_path / "artifacts")
    with closing(factory.build(context, external_simulation=True)) as app:
        client = app.client
        client.start()
        run_id = client.submit_run(ProgramFixture.request())
        handoff = client.external_simulation
        with pytest.raises(ValueError, match="EXTERNAL_SOURCE_NOT_COMPLETED"):
            handoff.get_source_material(run_id)
        record = client.run_until_settled(run_id)
        expected = client.result(run_id).user_result["os"]["registered_material"]
        monkeypatch.setattr(RunCheckpoint, "loads", lambda *_: pytest.fail("Source read decoded a checkpoint"))
        assert handoff.get_source_material(run_id) == (record, expected)
        request = {"station": handoff.station(), "source_run_id": run_id, "source_revision": record.revision,
                   "source_material_fingerprint": handoff.codec.fingerprint(expected)}
        handoff.validate_source(request)
        with pytest.raises(ValueError, match="EXTERNAL_SOURCE_CHANGED"):
            handoff.validate_source(dict(request, source_revision=record.revision + 1))
        with pytest.raises(ValueError, match="EXTERNAL_SOURCE_CHANGED"):
            handoff.validate_source(dict(request, source_material_fingerprint="changed"))
        monkeypatch.setattr(app.system.materials, "get", lambda _: ("physical", {}, 1))
        with pytest.raises(ValueError, match="EXTERNAL_SOURCE_SIMULATION_EVIDENCE_REQUIRED"):
            handoff.get_source_material(run_id)

        def missing(key):
            raise KeyError(key)

        monkeypatch.setattr(app.system.materials, "get", missing)
        with pytest.raises(ValueError, match="EXTERNAL_SOURCE_SIMULATION_EVIDENCE_REQUIRED"):
            handoff.get_source_material(run_id)
