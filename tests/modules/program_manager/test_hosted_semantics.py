from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import pytest
from culsma.frontend.resolver import resolve_files
from culsma.pipeline.compile import compile_ast
from culsma.pipeline.validate import validate
from culsma.pipeline.typecheck import typecheck
from culsma.pipeline.plan import lower_ir_to_plan
from culsma.pipeline.entrypoints import resolve_entry
from culsma.runtime.state import init_state
from culsma.runtime.executor import run
from culsma_os.lifecycle_manager.run.language import LanguageExecution
from culsma_os.lifecycle_manager.run.actions import (
    RunActions as SemanticBoundaryDriver,
)
from culsma_os.program_manager.models import EffectRejection, EffectResolution, HostContractError
from culsma.driver.interface import DriverResult, ExecutionStatus, GroupDriverResult
from culsma_os.driver_framework.adapters.semantic import LanguageActionAdapter
from tests.support.program_manager.hosted_semantics import StandaloneTestDriver, HostedRuntimeFixture


@pytest.fixture
def observe_handoffs(monkeypatch):
    """Check the real adapter before the language runtime consumes its return value."""
    handoffs = []
    active = []
    from culsma.runtime.executor import RuntimeExecutor

    execute = RuntimeExecutor._execute

    def observe_run(executor, plan, driver, runtime_state, *args, **kwargs):
        active.append(runtime_state)
        try:
            return execute(executor, plan, driver, runtime_state, *args, **kwargs)
        finally:
            active.pop()

    monkeypatch.setattr(RuntimeExecutor, "_execute", observe_run)

    def observe(method):
        def invoke(driver, request):
            state = active[-1]
            before = deepcopy(state)
            result = method(driver, request)
            assert state == before
            receipt = result.handoff if isinstance(result, GroupDriverResult) else result
            if receipt is not None and receipt.status is ExecutionStatus.AWAITING_HOST:
                identity = request.step_id if isinstance(result, GroupDriverResult) else request.runtime_step.step_id
                assert state.step_status[identity] == "running"
                handoffs.append(identity)
            return result
        return invoke

    monkeypatch.setattr(LanguageActionAdapter, "execute_prepared", observe(LanguageActionAdapter.execute_prepared))
    monkeypatch.setattr(LanguageActionAdapter, "execute_group", observe(LanguageActionAdapter.execute_group))
    return handoffs


class TestHostedRuntime(HostedRuntimeFixture):

    def test_hosted_semantics_match_standalone(self, observe_handoffs):
        plan = self.plan()
        standalone = run(plan, StandaloneTestDriver(), init_state(plan))
        host = LanguageExecution()
        checkpoint = host.create(plan, init_state(plan), "run")
        while True:
            checkpoint = host.prepare_next_action(checkpoint)
            pending = host.get_pending_action(checkpoint)
            if pending is None:
                break
            # Fresh object restores each boundary; no Python live-stack dependency.
            host = LanguageExecution()
            checkpoint = host.resume(checkpoint, self.resolution(host, pending))
        result = host.get_result(checkpoint)
        assert observe_handoffs
        assert result.ok and standalone.ok
        assert result.state.to_dict() == standalone.state.to_dict()
        assert result.events == standalone.events
        assert result.material_accounting == standalone.material_accounting
        assert result.user_result == standalone.user_result

    def test_pending_history_preserves_the_host_handoff(self):
        host = LanguageExecution()
        plan = self.plan()
        checkpoint = host.prepare_next_action(host.create(plan, init_state(plan), "run"))
        pending = host.get_pending_action(checkpoint)
        data = host.codec.loads(checkpoint)
        assert host.get_result(checkpoint).awaiting_host == pending.step_id
        assert data["state"].history[-1] == {
            "step_id": pending.step_id, "status": "waiting", "driver_status": "awaiting_host"
        }
        data["state"].history[-1]["driver_status"] = "accepted"
        with pytest.raises(HostContractError, match="REPLAY_MISMATCH"):
            LanguageExecution().get_pending_action(host.codec.dumps(data))

    def test_completed_report_without_context_version_remains_readable(self, monkeypatch):
        host = LanguageExecution()
        plan = self.plan()
        checkpoint = host.prepare_next_action(host.create(plan, init_state(plan), "run"))
        while (pending := host.get_pending_action(checkpoint)) is not None:
            checkpoint = host.resume(checkpoint, self.resolution(host, pending))
        expected = host.get_result(checkpoint)
        data = host.codec.loads(checkpoint)
        data.pop("context_version")
        historical = host.codec.dumps(data)
        monkeypatch.setattr("culsma_os.lifecycle_manager.run.language.run",
                            lambda *a, **kw: pytest.fail("reading history executed the program"))
        assert expected.ok and LanguageExecution().get_result(historical) == expected

    def test_unsettled_receipt_cannot_confirm_pending_effect(self):
        host = LanguageExecution()
        plan = self.plan()
        checkpoint = host.prepare_next_action(host.create(plan, init_state(plan), "run"))
        pending = host.get_pending_action(checkpoint)
        resolution = self.resolution(host, pending)
        with pytest.raises(HostContractError, match="REPLAY_EFFECT_MISMATCH"):
            host.resume(checkpoint, replace(resolution, payload={"execution_status": "accepted"}))
        assert host.get_pending_action(checkpoint) == pending

    def test_checkpoint_restore_and_duplicate_resolution(self):
        host = LanguageExecution()
        plan = self.plan()
        checkpoint = host.prepare_next_action(host.create(plan, init_state(plan), "run"))
        assert not host.get_result(checkpoint).ok
        pending = host.get_pending_action(checkpoint)
        resolution = self.resolution(host, pending)
        restored = LanguageExecution()
        resolved = restored.resume(checkpoint, resolution)
        with pytest.raises(HostContractError):
            restored.resume(resolved, resolution)
        with pytest.raises(HostContractError):
            restored.resume(checkpoint, replace(resolution, effect_id="other"))
        with pytest.raises(HostContractError):
            restored.resume(
                checkpoint, replace(resolution, proposed_state_fingerprint="bad")
            )

    def test_batch_confirms_in_order_with_one_checkpoint_write(self, monkeypatch):
        plan = self.plan()
        host = LanguageExecution()
        start = host.prepare_next_action(host.create(plan, init_state(plan), "run"))
        first = host.get_pending_action(start)
        receipt = self.resolution(host, first)
        middle = host.resume(start, receipt)
        second = host.get_pending_action(middle)
        final_receipt = self.resolution(host, second)
        expected = host.resume(middle, final_receipt)
        writes = []
        encode = host.encode_checkpoint

        def observe(data):
            writes.append(len(data["confirmed"]))
            return encode(data)

        monkeypatch.setattr(host, "encode_checkpoint", observe)
        with pytest.raises(HostContractError, match="BATCH_REPLAY_MISMATCH"):
            host.resume_batch(start, ((first, receipt), (first, final_receipt)))
        assert not writes and host.get_pending_action(start) == first
        actual = host.resume_batch(start, ((first, receipt), (second, final_receipt)))
        assert writes == [2]
        assert host.get_result(actual) == host.get_result(expected)

    def test_resolution_requires_registration(self):
        with pytest.raises(ValueError):
            EffectResolution("effect", "evidence", "", "hash", "simulation", "ok", {})
        with pytest.raises(ValueError):
            EffectResolution(
                "effect", "evidence", "registration", "hash", "invalid", "ok", {}
            )

    def test_unsupported_operation_has_no_actions(self):
        plan = self.plan()
        protocol = plan.plans[0]
        first = replace(protocol.steps[0], op="UnsupportedDeviceOperation")
        plan = replace(
            plan, plans=[replace(protocol, steps=[first, *protocol.steps[1:]])]
        )
        host = LanguageExecution()
        checkpoint = host.prepare_next_action(host.create(plan, init_state(plan), "run"))
        assert host.get_pending_action(checkpoint) is None
        assert not host.get_result(checkpoint).ok

    def test_legacy_checkpoint_is_rejected(self):
        host = LanguageExecution()
        plan = self.plan()
        data = host.codec.loads(host.create(plan, init_state(plan), "run"))
        data["schema"] = 1
        with pytest.raises(HostContractError, match="SCHEMA_UNSUPPORTED"):
            host.decode_checkpoint(host.codec.dumps(data))

    def test_tampered_pending_request_is_rejected(self):
        host = LanguageExecution()
        plan = self.plan()
        checkpoint = host.prepare_next_action(host.create(plan, init_state(plan), "run"))
        data = host.codec.loads(checkpoint)
        data["pending"].prepared.driver_step.args["target"] = {
            "kind": "IRIdentifier",
            "name": "other",
        }
        with pytest.raises(HostContractError, match="REPLAY_MISMATCH"):
            host.decode_checkpoint(host.codec.dumps(data))

    def test_changed_initial_state_is_rejected(self):
        host = LanguageExecution()
        plan = self.plan()
        data = host.codec.loads(host.create(plan, init_state(plan), "run"))
        data["initial_state"].artifacts["unexpected"] = True
        with pytest.raises(HostContractError, match="INITIAL_MISMATCH"):
            host.decode_checkpoint(host.codec.dumps(data))


class TestHostedGroupRuntime(TestHostedRuntime):
    def test_group_checkpoint_roundtrip(self, observe_handoffs):
        from culsma.frontend.resolver import resolve_program
        from culsma.parser import parse
        from culsma.pipeline.plan_nodes import PlanStepTree
        source = '''let stock=tube(label="Stock",capacity=2000uL,load=[content(kind=formulation,type=buffer,code="BUFFER"):200uL]);
        let assay=plate(label="Assay",format="96well",capacity=200uL);
        assay[A1:A2] << [stock:20uL];'''
        compiled=compile_ast(resolve_program(parse(source)).prepared_program)
        plan=lower_ir_to_plan(compiled.ir)
        group=next(s for p in plan.plans for s in p.steps if s.op=="MutationGroup")
        member_ids=[s.step_id for s in PlanStepTree.children(group)]
        standalone=run(plan,StandaloneTestDriver(),init_state(plan))
        host=LanguageExecution()
        checkpoint=host.create(plan,init_state(plan),"group-run")
        seen=[]
        for _ in range(3):
            host=LanguageExecution()
            checkpoint=host.prepare_next_action(checkpoint)
            pending=host.get_pending_action(checkpoint)
            if pending is None:
                break
            state = host.codec.loads(checkpoint)["state"]
            assert state.history[-1] == {"step_id": group.step_id, "status": "waiting", "driver_status": "awaiting_host"}
            assert all(state.step_status[key] == "pending" for key in member_ids)
            seen.extend(m.prepared.runtime_step.step_id for m in pending.members)
            checkpoint=host.resume(checkpoint,self.resolution(host,pending))
        result=host.get_result(checkpoint)
        assert observe_handoffs == [group.step_id]
        assert result.ok and seen==member_ids
        assert result.state.to_dict()==standalone.state.to_dict()
        assert result.events==standalone.events
        # Same envelope is retained in the durable plan throughout member recovery.
        saved=host.codec.loads(checkpoint)
        assert any(s.op=="MutationGroup" for p in saved["plan"].plans for s in p.steps)



class TestProtocolEntry(HostedRuntimeFixture):
    @pytest.mark.parametrize("value,valid", [('3', True), ('"wrong"', False)])
    def test_protocol_input_check_stays_local_across_replay(self, tmp_path, value, valid):
        pytest.importorskip("culsma.runtime.protocol_inputs", reason="Requires protocol entry checks")
        from culsma_os.program_manager.interactors.compilation import CompilationInteractor

        source = tmp_path / "entry.culs"
        source.write_text("""protocol Use(x, s, d) {
    d << [s:1uL];
    let y = x * 2;
    return y;
}
let a = tube(capacity=10uL, load=[content(kind=formulation,type=buffer,code="A"):5uL]);
let b = tube(capacity=10uL);
let n = 1;
n = VALUE;
let r = Use(x=n, s=a, d=b);""".replace("VALUE", value))
        compiled = CompilationInteractor().compile([source])
        plan = compiled.plan
        check, = [step for p in plan.plans for step in p.steps if step.op == "check_protocol_inputs"]
        host = LanguageExecution()
        assert not host.validate_plan(plan)
        checkpoint = host.prepare_next_action(host.create(plan, compiled.state, "run"))
        restored = LanguageExecution()
        pending = restored.get_pending_action(checkpoint)
        if valid:
            assert pending.prepared.runtime_step.op == "Mutation"
            checkpoint = restored.resume(checkpoint, self.resolution(restored, pending))
        else:
            assert pending is None
        result = restored.get_result(checkpoint)
        reference = run(plan, StandaloneTestDriver(), init_state(plan))
        assert result.ok == reference.ok == valid
        assert result.state.step_status == reference.state.step_status
        assert result.state.artifacts["material_state"] == reference.state.artifacts["material_state"]
        assert len(restored.decode_checkpoint(checkpoint)["confirmed"]) == int(valid)
        if not valid:
            assert any(d.code == "RT_PROTOCOL_INPUT_INVALID" and d.node_id == check.step_id
                       for d in result.diagnostics)


class TestExecutionMode(HostedRuntimeFixture):
    def test_refusal_must_match_the_waiting_request_and_cannot_be_applied_twice(self):
        plan = self.plan()
        host = LanguageExecution(execution_mode="simulation")
        checkpoint = host.prepare_next_action(host.create(plan, init_state(plan), "run"))
        pending = host.get_pending_action(checkpoint)
        refused = EffectRejection(pending.effect_id, "receipt", "attempt", "simulation", "DEVICE_REJECTED")
        with pytest.raises(HostContractError, match="HOST_RESOLUTION_MODE_MISMATCH"):
            host.resume(checkpoint, replace(refused, mode="physical"))
        with pytest.raises(HostContractError, match="HOST_RESOLUTION_EFFECT_MISMATCH"):
            host.resume(checkpoint, replace(refused, effect_id="unrelated"))
        terminal = host.resume(checkpoint, refused)
        with pytest.raises(HostContractError, match="HOST_RESOLUTION_EFFECT_MISMATCH"):
            host.resume(terminal, refused)
        assert host.prepare_next_action(terminal) == terminal
        assert host.get_result(terminal).state.artifacts["material_state"] == pending.before_material_state

    @pytest.mark.parametrize('mode,other', [('physical', 'simulation'), ('simulation', 'physical')])
    def test_resume_and_restore_cannot_switch_completed_effect_mode(self, mode, other):
        plan = self.plan()
        host = LanguageExecution(execution_mode=mode)
        checkpoint = host.prepare_next_action(host.create(plan, init_state(plan), 'mode-bound-run'))
        resolution = replace(self.resolution(host, host.get_pending_action(checkpoint)), mode=mode)
        with pytest.raises(HostContractError, match='HOST_RESOLUTION_MODE_MISMATCH'):
            host.resume(checkpoint, replace(resolution, mode=other))
        completed = host.resume(checkpoint, resolution)
        assert host.decode_checkpoint(completed)
        with pytest.raises(HostContractError, match='HOST_RESOLUTION_MODE_MISMATCH'):
            LanguageExecution(execution_mode=other).decode_checkpoint(completed)

    def test_no_action_group_recovery_uses_the_station_mode(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from culsma_os.lifecycle_manager.run.recovery import RunRecovery
        pending = SimpleNamespace(effect_id='group', members=(object(), object()))
        evidence = Mock(); evidence.find_attempt.return_value = None
        logical = Mock(); logical.is_no_action.return_value = True
        execution = SimpleNamespace(host=LanguageExecution(execution_mode='physical'))
        recovery = RunRecovery(Mock(), execution, evidence, Mock(), Mock(), Mock(), logical=logical)
        recovery.reconcile_group('run', pending)
        logical.complete_group.assert_called_once_with('run', pending, 'physical')


def test_resume_evaluates_only_the_next_transfer(monkeypatch):
    from culsma.runtime.material.compute import MaterialCompute

    calls = []
    apply_step = MaterialCompute.apply_step

    def observe(self, step, *args, **kwargs):
        if step.op == "Mutation":
            calls.append(step.step_id)
        return apply_step(self, step, *args, **kwargs)

    def volumes(material):
        return sorted(c["volume_uL"] for c in material["containers"].values())

    monkeypatch.setattr(MaterialCompute, "apply_step", observe)
    fixture = HostedRuntimeFixture()
    plan = fixture.plan()
    host = LanguageExecution()
    from culsma_os.program_manager.interactors.setup_requirements import SetupRequirementsInteractor

    initial = host.create(plan, init_state(plan), "run")
    SetupRequirementsInteractor(host.codec).inspect(initial)
    assert calls == ["entry.s3", "entry.s4"]

    calls.clear()
    checkpoint = host.prepare_next_action(initial)
    first = host.get_pending_action(checkpoint)
    assert calls == [first.step_id]
    assert volumes(first.before_material_state) == [0, 200]
    assert volumes(first.prepared.material_result.material_state) == [50, 150]

    calls.clear()
    host = LanguageExecution()
    checkpoint = host.resume(checkpoint, fixture.resolution(host, first))
    second = host.get_pending_action(checkpoint)
    assert calls == [second.step_id]
    assert volumes(second.before_material_state) == [50, 150]
    assert volumes(second.prepared.material_result.material_state) == [100, 100]
    calls.clear()
    host = LanguageExecution()
    completed = host.resume(checkpoint, fixture.resolution(host, second))
    assert host.get_result(completed).ok
    assert calls == []


def test_same_order_group_reuses_certified_results(monkeypatch):
    from culsma_os.program_manager.interactors.projection import GroupProjectionInteractor
    from culsma_os.program_manager.models import PendingEffectGroup

    fixture = HostedRuntimeFixture()
    plan = fixture.plan()
    host = LanguageExecution()
    checkpoint = host.prepare_next_action(host.create(plan, init_state(plan), "run"))
    first = host.get_pending_action(checkpoint)
    second = host.get_pending_action(host.resume(checkpoint, fixture.resolution(host, first)))
    ids = (first.step_id, second.step_id)
    group = PendingEffectGroup("run:group", "group", (first, second), ids)
    projection = GroupProjectionInteractor(host.codec)
    calls = []
    evaluate = projection.material.apply_step

    def observe(step, material):
        calls.append(step.step_id)
        return evaluate(step, material)

    monkeypatch.setattr(projection.material, "apply_step", observe)
    waves = [{"member_step_ids": ids}]
    results = projection.prepare(group, waves)
    assert calls == list(ids)
    assert results[-1].after == second.prepared.material_result.material_state
    damaged = deepcopy(group)
    damaged.members[-1].prepared.material_result.material_state["containers"].clear()
    with pytest.raises(ValueError, match="REFERENCE_MISMATCH"):
        projection.prepare(damaged, waves)


def test_restored_action_mapping_includes_outputs_created_by_the_last_receipt():
    from culsma_os.program_manager.interactors.actions import ActionMapping
    host = LanguageExecution()
    plan = HostedRuntimeFixture().plan()
    checkpoint = host.prepare_next_action(host.create(plan, init_state(plan), "run"))
    data = host.decode_checkpoint(checkpoint)
    pending = data["pending"]
    material = pending.prepared.material_result
    delta = {"op": "sep", "program_kind": "magnetic_program",
             "source": "previous", "slots": {"slot": "new"}}
    prepared = replace(pending.prepared, material_result=replace(material, delta=delta))
    pending = replace(pending, prepared=prepared, in_place_outputs={"previous": ("original", "s0", "slot")})
    mapping = ActionMapping(data, host.codec)
    mapping.continue_after(pending)
    assert mapping.in_place_outputs["new"] == ("original", pending.step_id, "slot")
    assert set(pending.in_place_outputs) == {"previous"}
