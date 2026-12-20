"""One scheduler entry, with or without a driver method compiler."""
from dataclasses import replace

import pytest

from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.device_manager.models import ExecutionFeedbackCapabilities
from culsma_os.program_manager.models import HostBuildContext
from culsma_os.scheduler.interactors import RunExecution
from tests.support.common import FakeSessionFactory, ProgramFixture
from tests.support.scheduler.batch_device import BatchDevicePort


class RunProbe(RunExecution):
    def __init__(self, tasks, runs, operations):
        super().__init__(tasks, runs, operations)
        self.calls = []

    def execute(self, run_id):
        self.calls.append(run_id)
        return self.tasks.get(run_id)


@pytest.mark.parametrize('status', ['awaiting_setup','paused','needs_reconciliation','cancel_requested','finalizing','completed','failed','cancelled'])
def test_non_runnable_run_never_reaches_a_driver(status):
    from unittest.mock import Mock
    from culsma_os.lifecycle_manager.run.context import RunRecord
    record = RunRecord("run", status, "checkpoint")
    tasks, runs, operations = Mock(setup=None), Mock(), Mock()
    tasks.get.return_value = record
    assert RunExecution(tasks, runs, operations).execute("run") is record
    runs.prepare_ready_run.assert_not_called()
    operations.dispatch_owned.assert_not_called()
    operations.gateway.execute.assert_not_called()


@pytest.mark.integration
@pytest.mark.parametrize("interrupt", [False, True])
def test_second_request_rejected_preserves_first_registration(tmp_path, monkeypatch, interrupt):
    session = FakeSessionFactory()
    app = session.open(tmp_path)
    try:
        app.client.start()
        run_id = app.client.submit_run(ProgramFixture.request())
        port = session.ports[0]
        execute = port.execute

        def reject_second(plan, attempt_id):
            if not port.executions:
                return execute(plan, attempt_id)
            port.executions.append(attempt_id)
            return {"outcome": "rejected", "mode": "simulation", "step_id": plan.step_id,
                    "configuration_revision": "r1", "consumed_resources": {}, "payload": {}}

        def crash(*args):
            raise KeyboardInterrupt("rejection already journalled")

        monkeypatch.setattr(port, "execute", reject_second)
        if interrupt:
            monkeypatch.setattr(app.client.lifecycle.operations.state, "register_rejection", crash)
            with pytest.raises(KeyboardInterrupt):
                app.client.run_until_settled(run_id)
            app.close()
            app = session.open(tmp_path)
            app.client.take_over_run(run_id)
            app.client.start()
        assert app.client.run_until_settled(run_id).status == "failed"
        record = app.client.get_run(run_id)
        result = app.client.execution.host.get_result(record.checkpoint)
        assert record.error == "DEVICE_REJECTED" and result.settled and not result.ok
        assert result.state.step_status["entry.s3"] == "completed"
        assert result.state.step_status["entry.s4"] == "failed"
        assert app.client.lifecycle.operations.material.get(run_id)[2] == 1
        assert not app.client.lifecycle.operations.resource.occupied()
        assert app.client.resume_run(run_id).status == "failed"
        assert sum(len(p.executions) for p in session.ports) == 2
    finally:
        app.close()


@pytest.mark.integration
def test_no_fallback_to_individual_operations_when_method_preparation_fails(tmp_path):
    session = FakeSessionFactory()
    original = session.build
    attempts = []

    class BrokenCompiler(BatchDevicePort):
        def prepare_batch(self, step_id, operations):
            attempts.append(step_id)
            raise ValueError('METHOD_REJECTED')

    def build(context):
        _, snapshot, positions, capacities, mapper = original(context)
        session.ports[-1] = BrokenCompiler()
        snapshot = replace(snapshot, feedback_capabilities=ExecutionFeedbackCapabilities(('operation', 'batch')))
        return session.ports[-1], snapshot, positions, capacities, mapper

    session.build = build
    app = session.open(tmp_path)
    try:
        app.client.start()
        run = app.client.submit_run(ProgramFixture.request())
        result = app.client.run_until_settled(run)
        assert result.status == 'failed' and 'METHOD_REJECTED' in result.error
        assert len(attempts) == 1 and not session.ports[0].executions
    finally:
        app.close()


@pytest.mark.integration
class TestRunExecution:
    def test_default_path_completes_transfer_and_releases_reservation(self, tmp_path):
        factory = FakeSessionFactory()
        app = factory.open(tmp_path)
        try:
            assert app.host.gateway.method_compiler is None
            app.client.start()
            run_id = app.client.submit_run(ProgramFixture.request())
            assert app.client.run_until_settled(run_id).status == "completed"
            assert len(factory.ports[0].executions) == 2
            assert app.client.lifecycle.operations.material.get(run_id)[2] == 2
            assert app.client.lifecycle.reservations.get(run_id).status == "released"
        finally:
            app.close()

    def test_lifecycle_uses_the_same_entry_for_an_injected_executor(self, tmp_path):
        session = FakeSessionFactory()
        app = OSApplicationFactory({"fake": session}, RunProbe).build(
            HostBuildContext(tmp_path / "os.sqlite3", "fake", None, tmp_path / "artifacts")
        )
        try:
            app.client.start()
            run_id = app.client.submit_run(ProgramFixture.request())
            before = app.client.get_run(run_id)
            assert app.client.run_until_settled(run_id) == before
            assert app.client.lifecycle.run_execution.calls == [run_id]
            assert session.ports[0].executions == []
            with pytest.raises(KeyError):
                app.client.lifecycle.operations.material.get(run_id)
            assert app.client.lifecycle.reservations.get(run_id) is None
        finally:
            app.close()

    def test_batch_receipts_alone_do_not_advertise_a_method_compiler(self, tmp_path, monkeypatch):
        session = FakeSessionFactory()
        build = session.build
        def with_capability(context):
            port, snapshot, positions, capacities, mapper = build(context)
            snapshot = replace(snapshot, feedback_capabilities=ExecutionFeedbackCapabilities(("operation", "batch")))
            return port, snapshot, positions, capacities, mapper
        monkeypatch.setattr(session, "build", with_capability)
        app = session.open(tmp_path)
        try:
            app.client.start()
            run_id = app.client.submit_run(ProgramFixture.request())
            assert app.client.run_until_settled(run_id).status == "completed"
            assert app.host.gateway.method_compiler is None
            assert len(session.ports[0].executions) == 2
        finally:
            app.close()
