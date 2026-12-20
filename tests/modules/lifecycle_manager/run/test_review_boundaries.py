from dataclasses import replace
import json
from pathlib import Path
import pytest
from culsma_os.bootstrap import OSApplicationFactory
from culsma_os.cli import CulsmaOSCLI
from culsma_os.program_manager.models import HostBuildContext, RunControlRequest, HostContractError
from culsma_os.lifecycle_manager.run.language import LanguageExecution
from culsma_os.lifecycle_manager.run.verification import CheckpointVerification
from tests.support.common import FakeSessionFactory, ProgramFixture
import culsma_os.lifecycle_manager.run.language as semantics
from tests.support.lifecycle_manager.review_boundaries import ChangedSessionFactory


class TestReviewBoundaries:
    @pytest.mark.integration
    @pytest.mark.parametrize('action', ['status', 'pause', 'cancel'])
    def test_control_never_loads_or_registers_device(self, tmp_path, action):
        factory = FakeSessionFactory()
        app = factory.open(tmp_path)
        app.client.start()
        run_id = app.client.submit_run(ProgramFixture.request())
        app.client.lifecycle.runs.prepare_ready_run(run_id)
        before = app.client.lifecycle.device.get('fake')
        def forbidden(*args):
            raise AssertionError('Control loaded an execution session')
        observer = OSApplicationFactory({'fake': ChangedSessionFactory()})
        observer.build = forbidden
        observer.build_run_inspector = lambda *_: pytest.fail("Control opened the report reader")
        context = HostBuildContext(tmp_path/'os.sqlite3', 'missing-driver', tmp_path/'missing.json', tmp_path/'observer')
        try:
            result = observer.build_run_controller().execute(RunControlRequest(action, run_id, context))
            assert result['status'] == {'status':'waiting','pause':'paused','cancel':'cancel_requested'}[action]
            assert app.client.lifecycle.device.get('fake') == before
            assert factory.ports[0].executions == []
            if action == 'status':
                assert app.client.run_until_settled(run_id).status == 'completed'
            elif action == 'cancel':
                assert app.client.run_until_settled(run_id).status == 'cancelled'
        finally:
            app.close()

    @pytest.mark.integration
    def test_incompatible_resume_does_not_change_owner_or_catalog(self, tmp_path):
        app = FakeSessionFactory().open(tmp_path)
        app.client.start()
        run_id = app.client.submit_run(ProgramFixture.request())
        app.client.lifecycle.runs.prepare_ready_run(run_id)
        app.client.pause_run(run_id)
        owner = app.client.lifecycle.reservations.get(run_id)
        before = app.client.lifecycle.device.get('fake')
        changed = ChangedSessionFactory()
        context = HostBuildContext(tmp_path/'os.sqlite3', 'fake', None, tmp_path/'observer')
        try:
            with pytest.raises(ValueError, match='DEVICE_SESSION_CONFIGURATION_MISMATCH'):
                OSApplicationFactory({'fake':changed}).build_run_controller().execute(RunControlRequest('resume',run_id,context))
            assert app.client.lifecycle.reservations.get(run_id) == owner
            assert app.client.lifecycle.device.get('fake') == before
            assert changed.ports[0].executions == []
        finally:
            app.close()

    def test_control_missing_database_never_creates_it(self, tmp_path):
        context = HostBuildContext(tmp_path/'absent.sqlite3', 'missing', None, tmp_path/'artifacts')
        with pytest.raises(ValueError, match='RUN_DATABASE_NOT_FOUND'):
            OSApplicationFactory().build_run_controller().execute(RunControlRequest('status','absent',context))
        assert not context.database_path.exists()

    @pytest.mark.integration
    @pytest.mark.parametrize("reason", ["CONTEXT_VERSION_UNSUPPORTED", "REPLAY_MISMATCH"])
    def test_unreadable_execution_context_isolated_to_its_run(self, tmp_path, monkeypatch, capsys, reason):
        factory = FakeSessionFactory()
        app = factory.open(tmp_path)
        try:
            client = app.client
            run_id = client.submit_run(ProgramFixture.request())
            host = client.execution.host
            record = client.tasks.get(run_id)
            data = host.codec.loads(host.prepare_next_action(record.checkpoint))
            if reason == "CONTEXT_VERSION_UNSUPPORTED":
                data.pop("context_version")
                data.pop("boundary_identity")
                data["state"].continuation = None
                data["state"].history.pop()
            else:
                data["boundary_identity"] = "damaged"
            old_checkpoint = host.codec.dumps(data)
            client.tasks.repository.save(replace(record, status="waiting", checkpoint=old_checkpoint))
            client.lifecycle.reservations.acquire(run_id)

            with monkeypatch.context() as patch:
                patch.setattr(semantics, "run", lambda *a, **kw: pytest.fail("replayed the old program"))
                with pytest.raises(HostContractError, match=reason):
                    host.prepare_next_action(old_checkpoint)
                decisions = client.start()
            assert any(d.run_id == run_id and d.action == "wait" for d in decisions)
            blocked = client.tasks.get(run_id)
            assert blocked.status == "needs_reconciliation"
            assert reason in blocked.error
            assert blocked.checkpoint == old_checkpoint
            assert not factory.ports[0].executions
            # Startup must not silently release a previously reserved device.
            assert client.lifecycle.reservations.get(run_id).status == "active"
            args = [run_id, "--host-db", str(tmp_path / "os.sqlite3"), "--driver", "missing"]
            capsys.readouterr()
            with pytest.raises(SystemExit) as detail:
                CulsmaOSCLI.main(["status", *args, "--report"])
            assert detail.value.code == 0
            report = json.loads(capsys.readouterr().out)
            assert report["status"] == blocked.status and report["error"] == blocked.error
            assert report["result"] == {} and reason in report["report_error"]
            for action, expected in (("status", "needs_reconciliation"), ("pause", "needs_reconciliation"),
                                     ("cancel", "cancel_requested"), ("status", "cancel_requested")):
                with pytest.raises(SystemExit) as exit_info:
                    CulsmaOSCLI.main([action, *args])
                output = capsys.readouterr()
                assert exit_info.value.code == 0, output.err
                reply = json.loads(output.out)
                stored = client.tasks.get(run_id)
                assert reply["status"] == stored.status == expected
                assert reply["revision"] == stored.revision
                assert reply["error"] == blocked.error
                assert stored.checkpoint == old_checkpoint
            assert client.cancel_run(run_id).status == "cancelled"
            assert not factory.ports[0].executions
            assert client.lifecycle.reservations.get(run_id).status == "released"
            other = client.submit_run(ProgramFixture.request())
            assert client.run_until_settled(other).status == "completed"
        finally:
            app.close()

    @pytest.mark.integration
    @pytest.mark.parametrize("damaged", [False, True])
    def test_embedded_resume_verifies_checkpoint_independently_of_report(self, tmp_path, damaged, capsys):
        factory = FakeSessionFactory()
        app = factory.open(tmp_path)
        try:
            client = app.client
            client.start()
            run_id = client.submit_run(ProgramFixture.request())
            client.lifecycle.runs.prepare_ready_run(run_id)
            if damaged:
                record = client.tasks.get(run_id)
                codec = client.execution.host.codec
                data = codec.loads(record.checkpoint)
                data["boundary_identity"] = "damaged"
                client.tasks.repository.save(replace(record, checkpoint=codec.dumps(data)))
        finally:
            app.close()
        db = tmp_path / "os.sqlite3"
        context = HostBuildContext(db, "fake", None, tmp_path / "observer")
        controller = OSApplicationFactory({"fake": factory}).build_run_controller()
        response = controller.execute(RunControlRequest("resume", run_id, context))
        assert response["status"] == ("needs_reconciliation" if damaged else "completed")
        assert len(factory.ports[-1].executions) == (0 if damaged else 2)
        assert "result" not in response
        if damaged:
            assert "REPLAY_MISMATCH" in response["error"]
        else:
            capsys.readouterr()
            with pytest.raises(SystemExit) as detail:
                CulsmaOSCLI.main(["status", run_id, "--host-db", str(db), "--report"])
            assert detail.value.code == 0
            report = json.loads(capsys.readouterr().out)
            assert report["result"]["os"]["run_id"] == run_id
            assert report["revision"] == response["revision"]

    def test_verified_checkpoint_cache_does_not_skip_changed_or_cold_inputs(self, monkeypatch):
        request = ProgramFixture.request()
        host = LanguageExecution()
        producer = LanguageExecution()
        checkpoint = producer.prepare_next_action(producer.create(request.plan, request.state, 'review'))
        calls = []
        original = semantics.run
        def observe(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)
        monkeypatch.setattr(semantics, 'run', observe)
        decoded = host.decode_checkpoint(checkpoint)
        assert calls == []
        decoded['state'].artifacts['mutated_returned_copy'] = True
        restored = host.decode_checkpoint(checkpoint)
        assert calls == []
        assert 'mutated_returned_copy' not in restored['state'].artifacts
        cold = LanguageExecution()
        cold.decode_checkpoint(checkpoint)
        assert calls == []
        damaged = host.codec.loads(checkpoint)
        damaged['pending'].prepared.driver_step.args['target'] = {'kind':'IRIdentifier','name':'wrong'}
        for _ in range(2):
            with pytest.raises(HostContractError, match='REPLAY_MISMATCH'):
                host.decode_checkpoint(host.codec.dumps(damaged))
        assert calls == []

    def test_cold_restore_never_executes_the_program(self, monkeypatch):
        request = ProgramFixture.request()
        host = LanguageExecution()
        calls = []
        original = semantics.run

        def observe(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)

        monkeypatch.setattr(semantics, 'run', observe)
        checkpoint = host.prepare_next_action(host.create(request.plan, request.state, 'computed'))
        assert len(calls) == 1
        first = host.decode_checkpoint(checkpoint)
        first['state'].artifacts['caller_change'] = True
        second = host.decode_checkpoint(checkpoint)
        assert 'caller_change' not in second['state'].artifacts
        assert len(calls) == 1
        LanguageExecution().decode_checkpoint(checkpoint)
        assert len(calls) == 1  # Only the initial execution runs the program.

    def test_verification_cache_is_bounded_and_does_not_survive_eviction(self):
        cache = CheckpointVerification(2)
        cache.remember('one'); cache.remember('two')
        assert cache.is_verified('one')
        cache.remember('three')
        assert not cache.is_verified('two')
        assert cache.is_verified('one') and cache.is_verified('three')
        assert len(cache.verified) == 2

    @pytest.mark.integration
    def test_two_transfer_interpretation_count_is_bounded(self, tmp_path, monkeypatch):
        factory = FakeSessionFactory()
        app = factory.open(tmp_path)
        calls = []
        original = semantics.run
        def observe(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)
        monkeypatch.setattr(semantics, 'run', observe)
        try:
            request = ProgramFixture.request()
            assert app.execute(request.plan, request.state).ok
            assert len(factory.ports[0].executions) == 2
            assert len(calls) <= 5
        finally:
            app.close()

    @pytest.mark.integration
    def test_generic_registration_code_is_vendor_independent(self, tmp_path):
        app = FakeSessionFactory().open(tmp_path)
        try:
            request = ProgramFixture.request()
            result = app.execute(request.plan, request.state)
            assert result.ok
            codes = [event.payload.get('driver_code') for event in result.events]
            assert codes.count('OS_MATERIAL_REGISTERED') == 2
            assert 'DRV_OT_SIMULATED' not in codes
        finally:
            app.close()

