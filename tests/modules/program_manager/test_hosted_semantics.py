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
from culsma_os.program_manager.interactors.semantics import HostedRuntimeInteractor
from culsma_os.program_manager.interactors.replay import (
    ReplayEffectInteractor as SemanticBoundaryDriver,
)
from culsma_os.program_manager.models import EffectResolution, HostContractError
from culsma.driver.base import DriverResult
from tests.support.program_manager.hosted_semantics import StandaloneTestDriver, HostedRuntimeFixture


class TestHostedRuntime(HostedRuntimeFixture):


    def test_hosted_semantics_match_standalone(self):
        plan = self.plan()
        standalone = run(plan, StandaloneTestDriver(), init_state(plan))
        host = HostedRuntimeInteractor()
        checkpoint = host.create(plan, init_state(plan), "run")
        while True:
            checkpoint = host.advance(checkpoint)
            pending = host.pending(checkpoint)
            if pending is None:
                break
            # Fresh object restores each boundary; no Python live-stack dependency.
            host = HostedRuntimeInteractor()
            checkpoint = host.resume(checkpoint, self.resolution(host, pending))
        result = host.result(checkpoint)
        assert result.ok and standalone.ok
        assert result.state.to_dict() == standalone.state.to_dict()
        assert result.events == standalone.events
        assert result.material_accounting == standalone.material_accounting
        assert result.user_result == standalone.user_result

    def test_checkpoint_restore_and_duplicate_resolution(self):
        host = HostedRuntimeInteractor()
        plan = self.plan()
        checkpoint = host.advance(host.create(plan, init_state(plan), "run"))
        assert not host.result(checkpoint).ok
        pending = host.pending(checkpoint)
        resolution = self.resolution(host, pending)
        restored = HostedRuntimeInteractor()
        resolved = restored.resume(checkpoint, resolution)
        with pytest.raises(HostContractError):
            restored.resume(resolved, resolution)
        with pytest.raises(HostContractError):
            restored.resume(checkpoint, replace(resolution, effect_id="other"))
        with pytest.raises(HostContractError):
            restored.resume(
                checkpoint, replace(resolution, proposed_state_fingerprint="bad")
            )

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
        host = HostedRuntimeInteractor()
        checkpoint = host.advance(host.create(plan, init_state(plan), "run"))
        assert host.pending(checkpoint) is None
        assert not host.result(checkpoint).ok

    def test_legacy_checkpoint_is_rejected(self):
        host = HostedRuntimeInteractor()
        plan = self.plan()
        data = host.codec.loads(host.create(plan, init_state(plan), "run"))
        data["schema"] = 1
        with pytest.raises(HostContractError, match="SCHEMA_UNSUPPORTED"):
            host.restore(host.codec.dumps(data))

    def test_tampered_pending_request_is_rejected(self):
        host = HostedRuntimeInteractor()
        plan = self.plan()
        checkpoint = host.advance(host.create(plan, init_state(plan), "run"))
        data = host.codec.loads(checkpoint)
        data["pending"].prepared.driver_step.args["target"] = {
            "kind": "IRIdentifier",
            "name": "other",
        }
        with pytest.raises(HostContractError, match="REPLAY_MISMATCH"):
            host.restore(host.codec.dumps(data))

    def test_changed_initial_state_is_rejected(self):
        host = HostedRuntimeInteractor()
        plan = self.plan()
        data = host.codec.loads(host.create(plan, init_state(plan), "run"))
        data["initial_state"].artifacts["unexpected"] = True
        with pytest.raises(HostContractError, match="INITIAL_MISMATCH"):
            host.restore(host.codec.dumps(data))


class TestHostedGroupRuntime(TestHostedRuntime):
    def test_group_checkpoint_roundtrip(self):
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
        host=HostedRuntimeInteractor()
        checkpoint=host.create(plan,init_state(plan),"group-run")
        seen=[]
        for _ in range(3):
            host=HostedRuntimeInteractor()
            checkpoint=host.advance(checkpoint)
            pending=host.pending(checkpoint)
            if pending is None:
                break
            seen.extend(m.prepared.runtime_step.step_id for m in pending.members)
            checkpoint=host.resume(checkpoint,self.resolution(host,pending))
        result=host.result(checkpoint)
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
        host = HostedRuntimeInteractor()
        assert not host.validate_plan(plan)
        checkpoint = host.advance(host.create(plan, compiled.state, "run"))
        restored = HostedRuntimeInteractor()
        pending = restored.pending(checkpoint)
        if valid:
            assert pending.prepared.runtime_step.op == "Mutation"
            checkpoint = restored.resume(checkpoint, self.resolution(restored, pending))
        else:
            assert pending is None
        result = restored.result(checkpoint)
        reference = run(plan, StandaloneTestDriver(), init_state(plan))
        assert result.ok == reference.ok == valid
        assert result.state.step_status == reference.state.step_status
        assert result.state.artifacts["material_state"] == reference.state.artifacts["material_state"]
        assert len(restored.restore(checkpoint)[0]["confirmed"]) == int(valid)
        if not valid:
            assert any(d.code == "RT_PROTOCOL_INPUT_INVALID" and d.node_id == check.step_id
                       for d in result.diagnostics)


class TestExecutionMode(HostedRuntimeFixture):
    @pytest.mark.parametrize('mode,other', [('physical', 'simulation'), ('simulation', 'physical')])
    def test_resume_and_restore_cannot_switch_completed_effect_mode(self, mode, other):
        plan = self.plan()
        host = HostedRuntimeInteractor(execution_mode=mode)
        checkpoint = host.advance(host.create(plan, init_state(plan), 'mode-bound-run'))
        resolution = replace(self.resolution(host, host.pending(checkpoint)), mode=mode)
        with pytest.raises(HostContractError, match='HOST_RESOLUTION_MODE_MISMATCH'):
            host.resume(checkpoint, replace(resolution, mode=other))
        completed = host.resume(checkpoint, resolution)
        assert host.restore(completed)
        with pytest.raises(HostContractError, match='HOST_RESOLUTION_MODE_MISMATCH'):
            HostedRuntimeInteractor(execution_mode=other).restore(completed)

    def test_no_action_group_recovery_uses_the_station_mode(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from culsma_os.recovery_manager.interactors import RecoveryInteractor
        pending = SimpleNamespace(effect_id='group', members=(object(), object()))
        evidence = Mock(); evidence.find_attempt.return_value = None
        logical = Mock(); logical.is_no_action.return_value = True
        execution = SimpleNamespace(host=HostedRuntimeInteractor(execution_mode='physical'))
        recovery = RecoveryInteractor(Mock(), execution, evidence, Mock(), Mock(), Mock(), logical=logical)
        recovery.reconcile_group('run', pending)
        logical.complete_group.assert_called_once_with('run', pending, 'physical')
