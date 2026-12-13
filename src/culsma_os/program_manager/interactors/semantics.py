"""Hosted execution over the unchanged public Culsma run/Driver boundary."""

from copy import deepcopy
from culsma.common.diagnostics import Diagnostic
from culsma.runtime.executor import run
from culsma.pipeline.plan_nodes import PlanStepTree
from culsma.runtime.user_result import build_unexecuted_report
from culsma_os.driver_framework.adapters.semantic import SemanticReplayDriver
from ..models import (
    HostedRunResult,
    RecordedEffect,
    HostContractError,
    HostedEffectPending,
    PendingEffectGroup, GroupEffectResolution, RecordedEffectGroup, ProgramPreflightPort,
)
from .codec import RuntimeCheckpointCodecInteractor
from .replay import ReplayEffectInteractor
from .workflow_simulation import WorkflowSimulationInteractor
from .verification import CheckpointVerificationInteractor
from .workspace import WorkspaceCheckpointInteractor


class HostedRuntimeInteractor:
    def __init__(self, codec=None, processing_capabilities=None, preflight: ProgramPreflightPort | None = None, execution_mode=None):
        self.codec = codec or RuntimeCheckpointCodecInteractor()
        self.preflight = preflight
        self.execution_mode = execution_mode
        self.processing_capabilities = deepcopy(processing_capabilities)
        self.verification = CheckpointVerificationInteractor()

    def validate_plan(self, plan, routes=None):
        declarations = ReplayEffectInteractor.bootstrap_ops | {
            "FinalizeContainerContents", "replace"
        }
        allowed = declarations | {
            "Mutation",
            "env_hold",
            "agit",
            "sep",
            "frac",
            # Culsma validates protocol arguments locally before entering the body.
            "check_protocol_inputs",
            "assign_local",
            "assign_member",
            "append",
            "control_break",
            "control_continue",
        }
        diagnostics = []
        for protocol in plan.plans:
            for step in PlanStepTree.leaves(protocol.steps):
                program = step.args.get("program", {})
                unsupported_separation = (step.op == "sep" and (
                    not isinstance(program, dict) or program.get("kind") != "IRCall"
                    or program.get("name") not in {"magnetic_program", "centrifuge_program"}
                    or (program.get("name") == "centrifuge_program"
                        # When a station preflight is wired, it owns capability checks
                        # and can explain all reachable failures against the same layout.
                        and self.preflight is None
                        and self.processing_capabilities is not None
                        and not self.processing_capabilities.get("centrifuge"))))
                if step.op == "frac":
                    unsupported_separation = (
                        not isinstance(program, dict) or program.get("name") != "density_gradient_program"
                        or not any(field.get("name") == "drive" for field in program.get("args", ()))
                        or (self.preflight is None and self.processing_capabilities is not None
                            and not self.processing_capabilities.get("centrifuge")))
                if step.op == "img" and step.step_id in (routes or {}) and routes[step.step_id]["operation"] == "img":
                    continue
                if step.op not in allowed or unsupported_separation:
                    diagnostics.append(
                        Diagnostic(
                            "HOST_OPERATION_UNSUPPORTED",
                            f"Hosted profile supports declarations throughout execution, liquid Transfer, explicit thermal hold, orbital agitation, centrifugation and in-place magnetic/centrifugal separation; unsupported {step.op}",
                            step.span,
                            node_id=step.step_id,
                        )
                    )
        return diagnostics

    def create(self, plan, state, scope_id, *, workflow_simulation=None):
        if any(status != 'pending' for status in state.step_status.values()) or state.locks or state.history:
            raise HostContractError('HOST_INITIAL_STATE_NOT_FRESH: continue through the saved checkpoint')
        initial = deepcopy(state)
        data = {
            "schema": 3 if any(step.op == "MutationGroup" for p in plan.plans for step in p.steps) else 2,
            "scope_id": scope_id,
            "carrier_contract": 1,
            "plan": deepcopy(plan),
            "plan_fingerprint": self.codec.fingerprint(plan),
            "initial_state": initial,
            "initial_fingerprint": self.codec.fingerprint(initial),
            "state": deepcopy(initial),
            "diagnostics": list(plan.diagnostics) + self.validate_plan(
                plan, (workflow_simulation or {}).get("routes")),
            "pending": None,
            "confirmed": [],
            "finished": False,
            "result": None,
        }
        if workflow_simulation is not None:
            data["group_execution"] = data["schema"] == 3
            data["schema"] = 5
            data["workflow_simulation"] = deepcopy(workflow_simulation)
            data["workflow_fingerprint"] = self.codec.fingerprint(workflow_simulation)
        return self.codec.dumps(data)

    def restore(self, checkpoint):
        data = self.codec.loads(checkpoint)
        if type(data.get("schema")) is not int or data.get("schema") not in {2, 3, 4, 5}:
            raise HostContractError(
                "HOST_CHECKPOINT_SCHEMA_UNSUPPORTED: requires version 2, 3, 4 or 5; historical records remain isolated"
            )
        if self.codec.fingerprint(data["plan"]) != data["plan_fingerprint"]:
            raise HostContractError("HOST_CHECKPOINT_PLAN_MISMATCH")
        if self.codec.fingerprint(data["initial_state"]) != data["initial_fingerprint"]:
            raise HostContractError("HOST_CHECKPOINT_INITIAL_MISMATCH")
        for recorded in data['confirmed']:
            self.require_resolution_mode(recorded.resolution)
        contract = data.get('carrier_contract', 0)
        if type(contract) is not int or contract not in {0, 1}:
            raise HostContractError('HOST_CHECKPOINT_LANGUAGE_CONTRACT_UNSUPPORTED')
        if data["schema"] == 5:
            workflow = data.get("workflow_simulation")
            if (not isinstance(workflow, dict) or workflow.get("mode") != "simulation"
                    or not isinstance(workflow.get("routes"), dict)
                    or self.codec.fingerprint(workflow) != data.get("workflow_fingerprint")):
                raise HostContractError("WORKFLOW_SIMULATION_CHECKPOINT_INVALID")
        elif "workflow_simulation" in data or "workflow_fingerprint" in data:
            raise HostContractError("WORKFLOW_SIMULATION_CHECKPOINT_INVALID")
        WorkspaceCheckpointInteractor(self.codec).read(data)
        pending = data["pending"]
        waiting = [k for k, v in data["state"].step_status.items() if v == "waiting"]
        if pending is None:
            if waiting:
                raise HostContractError("HOST_CHECKPOINT_PENDING_MISSING")
        else:
            expected_step = pending.step_id if isinstance(pending, PendingEffectGroup) else pending.prepared.runtime_step.step_id
            if (waiting != [expected_step]
                or pending.effect_id != f'{data["scope_id"]}:{expected_step}'
                or data["finished"]
                or (isinstance(pending, PendingEffectGroup) and not WorkspaceCheckpointInteractor.groups_enabled(data))):
                raise HostContractError("HOST_CHECKPOINT_EFFECT_MISMATCH")
            if pending.before_material_state != data["state"].artifacts.get(
                "material_state"
            ):
                raise HostContractError("HOST_CHECKPOINT_MATERIAL_MISMATCH")
        if pending is not None and not self.verification.is_verified(checkpoint):
            self.verify_pending(data)
            self.verification.remember(checkpoint)
        return data, None

    def verify_pending(self, data):
        state = deepcopy(data["initial_state"])
        effects = ReplayEffectInteractor(data, state, self.codec)
        try:
            run(data["plan"], SemanticReplayDriver(effects), state)
        except HostedEffectPending:
            if (
                effects.cursor != len(data["confirmed"])
                or self.codec.fingerprint(effects.pending)
                != self.codec.fingerprint(data["pending"])
                or self.codec.fingerprint(state)
                != self.codec.fingerprint(data["state"])
            ):
                raise HostContractError("HOST_CHECKPOINT_REPLAY_MISMATCH")
            return
        raise HostContractError("HOST_CHECKPOINT_PENDING_UNREACHABLE")

    def recompute(self, data):
        state = deepcopy(data["initial_state"])
        effects = ReplayEffectInteractor(data, state, self.codec)
        if any(d.severity == "error" for d in data["diagnostics"]):
            report = build_unexecuted_report(
                ok=False,
                diagnostics=data["diagnostics"],
                state=state,
                plan=data["plan"],
                initial_material_state=state.artifacts.get("material_state"),
            )
            result = HostedRunResult(
                state, diagnostics=data["diagnostics"], user_result=report, settled=True
            )
        else:
            try:
                result = run(data["plan"], SemanticReplayDriver(effects), state)
            except HostedEffectPending:
                if effects.cursor != len(data["confirmed"]):
                    raise HostContractError("HOST_REPLAY_JOURNAL_INCOMPLETE")
                data.update(
                    state=state, pending=effects.pending, finished=False, result=None
                )
                checkpoint = self.codec.dumps(data)
                # This exact pending state was just produced by semantic replay,
                # including validation of every confirmed effect. Do not replay
                # it again on its first read; changed or cold bytes still verify.
                self.verification.remember(checkpoint)
                return checkpoint
            if effects.cursor != len(data["confirmed"]):
                raise HostContractError("HOST_REPLAY_JOURNAL_INCOMPLETE")
        data.update(state=result.state, pending=None, finished=True, result=result)
        return self.codec.dumps(data)

    def validate_admission(self, data):
        # Queued programs can be created by the device-free resident command channel.
        # Recheck the worker's concrete capability snapshot before any external effect.
        if data["confirmed"] or data["pending"] is not None or data["finished"]:
            return
        known = {(d.code, d.message, d.node_id) for d in data["diagnostics"]}
        for diagnostic in self.validate_plan(data["plan"], WorkflowSimulationInteractor.routes(data)):
            key = (diagnostic.code, diagnostic.message, diagnostic.node_id)
            if key not in known:
                data["diagnostics"].append(diagnostic)
                known.add(key)

        if self.preflight is not None and not any(d.severity == "error" for d in data["diagnostics"]):
            options = {"workflow": data["workflow_simulation"]} if "workflow_simulation" in data else {}
            if 'counterbalance' in (data.get('workspace') or {}):
                options['counterbalance'] = data['workspace']['counterbalance']
            report, diagnostics = self.preflight.inspect(data["plan"], data["initial_state"], data["scope_id"], **options)
            data["preflight"] = report
            data["diagnostics"].extend(diagnostics)

    def require_workflow_mode(self, data):
        if data["schema"] == 5 and self.execution_mode != "simulation":
            raise HostContractError("RUN_SIMULATION_MODE_REQUIRED")

    def advance(self, checkpoint):
        data, _ = self.restore(checkpoint)
        self.require_workflow_mode(data)
        if data["pending"] is not None or data["finished"]:
            return checkpoint
        self.validate_admission(data)
        return self.recompute(data)

    def pending(self, checkpoint):
        return self.restore(checkpoint)[0]["pending"]

    def require_resolution_mode(self, resolution):
        members = resolution.members if isinstance(resolution, GroupEffectResolution) else (resolution,)
        if self.execution_mode is not None and any(value.mode != self.execution_mode for value in members):
            raise HostContractError('HOST_RESOLUTION_MODE_MISMATCH')

    def resume(self, checkpoint, resolution):
        data, _ = self.restore(checkpoint)
        self.require_workflow_mode(data)
        self.require_resolution_mode(resolution)
        pending = data["pending"]
        if pending is None or pending.effect_id != resolution.effect_id:
            raise HostContractError("HOST_RESOLUTION_EFFECT_MISMATCH")
        if isinstance(pending, PendingEffectGroup):
            if (not isinstance(resolution, GroupEffectResolution)
                    or tuple(r.effect_id for r in resolution.members) != tuple(m.effect_id for m in pending.members)
                    or any(self.codec.fingerprint(m.prepared.material_result.material_state) != value.proposed_state_fingerprint
                           for m, value in zip(pending.members, resolution.members))):
                raise HostContractError("HOST_GROUP_RESOLUTION_MISMATCH")
            data["confirmed"].append(RecordedEffectGroup(pending.effect_id, self.codec.fingerprint(pending), resolution))
            data["pending"] = None
            return self.recompute(data)
        if (
            self.codec.fingerprint(pending.prepared.material_result.material_state)
            != resolution.proposed_state_fingerprint
        ):
            raise HostContractError("HOST_RESOLUTION_MATERIAL_MISMATCH")
        data["confirmed"].append(
            RecordedEffect(
                pending.effect_id,
                self.codec.fingerprint(pending.prepared),
                self.codec.fingerprint(pending.before_material_state),
                resolution,
            )
        )
        data["pending"] = None
        return self.recompute(data)

    def resume_batch(self, checkpoint, confirmations):
        for expected, resolution in confirmations:
            current = self.pending(checkpoint)
            if self.codec.fingerprint(current) != self.codec.fingerprint(expected):
                raise HostContractError('BATCH_REPLAY_MISMATCH')
            checkpoint = self.resume(checkpoint, resolution)
        return checkpoint

    def batch_applied(self, checkpoint, effect_ids):
        data, _ = self.restore(checkpoint)
        recorded = tuple(record.effect_id for record in data['confirmed'])
        return bool(effect_ids) and recorded[-len(effect_ids):] == tuple(effect_ids)

    def result(self, checkpoint):
        data, _ = self.restore(checkpoint)
        if data["finished"]:
            result = data["result"]
            return HostedRunResult(
                result.state,
                result.events,
                result.diagnostics,
                result.user_result,
                result.material_accounting,
                settled=True,
            )
        report = build_unexecuted_report(
            ok=False,
            diagnostics=data["diagnostics"],
            state=data["state"],
            plan=data["plan"],
            initial_material_state=data["initial_state"].artifacts.get(
                "material_state"
            ),
        )
        return HostedRunResult(
            data["state"],
            diagnostics=data["diagnostics"],
            user_result=report,
            settled=False,
        )
