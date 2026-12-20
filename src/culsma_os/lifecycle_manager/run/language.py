"""Start new programs and continue only the suspended language request."""

from copy import deepcopy
from culsma.pipeline.plan_nodes import PlanProgram
from culsma_os.program_manager.interactors.actions import ProgramAdmission
from culsma.runtime.executor import run, RuntimeExecutor
from culsma.driver.interface import GroupDriverResult
from culsma.runtime.user_result import build_unexecuted_report
from culsma_os.driver_framework.adapters.semantic import LanguageActionAdapter
from culsma_os.program_manager.models import (
    HostedRunResult,
    EffectRejection,
    RecordedEffect,
    HostContractError,
    PendingEffectGroup, GroupEffectResolution, RecordedEffectGroup, ProgramPreflightPort,
)
from .checkpoint import RunCheckpoint
from culsma_os.lifecycle_manager.run.actions import RunActions
from culsma_os.program_manager.interactors.workflow_simulation import WorkflowSimulationInteractor
from .verification import CheckpointVerification
from culsma_os.program_manager.interactors.workspace import WorkspaceCheckpointInteractor


class LanguageExecution:
    def __init__(self, codec=None, processing_capabilities=None, preflight: ProgramPreflightPort | None = None, execution_mode=None):
        self.codec = codec or RunCheckpoint()
        self.preflight = preflight
        self.execution_mode = execution_mode
        self.processing_capabilities = deepcopy(processing_capabilities)
        self.verification = CheckpointVerification()

    def validate_plan(self, plan, routes=None):
        return ProgramAdmission(self.processing_capabilities, self.preflight).validate_plan(plan, routes)

    def create(self, plan, state, scope_id, *, workflow_simulation=None):
        if any(status != 'pending' for status in state.step_status.values()) or state.locks or state.history:
            raise HostContractError('HOST_INITIAL_STATE_NOT_FRESH: continue through the saved checkpoint')
        initial = deepcopy(state)
        data = {
            "schema": 3 if any(step.op == "MutationGroup" for p in plan.plans for step in p.steps) else 2,
            "scope_id": scope_id,
            "carrier_contract": 1, "context_version": 1,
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

    def decode_checkpoint(self, checkpoint):
        """Decode and validate a saved execution without advancing the program."""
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
            if (pending.step_id not in waiting
                or pending.effect_id != f'{data["scope_id"]}:{pending.step_id}'
                or data["finished"]
                or (isinstance(pending, PendingEffectGroup) and not WorkspaceCheckpointInteractor.groups_enabled(data))):
                raise HostContractError("HOST_CHECKPOINT_EFFECT_MISMATCH")
            if pending.before_material_state != data["state"].artifacts.get(
                "material_state"
            ):
                raise HostContractError("HOST_CHECKPOINT_MATERIAL_MISMATCH")
            if "context_version" not in data:
                raise HostContractError(
                    "HOST_CHECKPOINT_CONTEXT_VERSION_UNSUPPORTED: pending action has no saved execution context"
                )
            if not self.verification.is_verified(checkpoint):
                if (data["state"].continuation is None or data["state"].awaiting_host != pending.step_id or
                        self.codec.boundary_identity(data) != data.get("boundary_identity")):
                    raise HostContractError("HOST_CHECKPOINT_REPLAY_MISMATCH")
                self.verification.remember(checkpoint)
        return data

    @staticmethod
    def record_result(data, result, pending):
        if pending is not None:
            if result.awaiting_host != pending.step_id:
                raise HostContractError("HOST_CHECKPOINT_EFFECT_MISMATCH")
            data.update(state=result.state, pending=pending, finished=False, result=None)
        else:
            if "waiting" in result.state.step_status.values():
                raise HostContractError("HOST_CHECKPOINT_PENDING_UNREACHABLE")
            data.update(state=result.state, pending=None, finished=True, result=result)

    def encode_checkpoint(self, data):
        data["context_version"] = 1
        if data["pending"] is None:
            data.pop("boundary_identity", None)
        else:
            data["boundary_identity"] = self.codec.boundary_identity(data)
        checkpoint = self.codec.dumps(data)
        if data["pending"] is not None:
            self.verification.remember(checkpoint)
        return checkpoint

    def start_program(self, data):
        state = deepcopy(data["initial_state"])
        effects = RunActions(data, self.codec)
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
            result = run(data["plan"], LanguageActionAdapter(effects), state)
        self.record_result(data, result, effects.pending)

    def apply_receipt(self, data, pending, receipt, *, confirmed=True):
        effects = RunActions(data, self.codec)
        if confirmed:
            effects.continue_after(pending)
        result = RuntimeExecutor.resume(data["state"], LanguageActionAdapter(effects),
                                        step_id=pending.step_id, receipt=receipt)
        self.record_result(data, result, effects.pending)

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

    def prepare_next_action(self, checkpoint):
        data = self.decode_checkpoint(checkpoint)
        self.require_workflow_mode(data)
        if data["pending"] is not None or data["finished"]:
            return checkpoint
        self.validate_admission(data)
        self.start_program(data)
        return self.encode_checkpoint(data)

    def get_pending_action(self, checkpoint):
        return self.decode_checkpoint(checkpoint)["pending"]

    def require_resolution_mode(self, resolution):
        members = resolution.members if isinstance(resolution, GroupEffectResolution) else (resolution,)
        if self.execution_mode is not None and any(value.mode != self.execution_mode for value in members):
            raise HostContractError('HOST_RESOLUTION_MODE_MISMATCH')

    def resume(self, checkpoint, resolution):
        data = self.decode_checkpoint(checkpoint)
        if isinstance(resolution, EffectRejection):
            pending = self.require_pending(data, resolution)
            self.apply_receipt(data, pending, RunActions.rejected(resolution, pending), confirmed=False)
            if not data["finished"] or data["result"].ok:
                raise HostContractError("HOST_CHECKPOINT_EFFECT_MISMATCH")
        else:
            self.confirm_action(data, resolution)
        return self.encode_checkpoint(data)

    def require_pending(self, data, resolution):
        self.require_workflow_mode(data)
        self.require_resolution_mode(resolution)
        pending = data["pending"]
        if pending is None or pending.effect_id != resolution.effect_id:
            raise HostContractError("HOST_RESOLUTION_EFFECT_MISMATCH")
        return pending

    def confirm_action(self, data, resolution):
        pending = self.require_pending(data, resolution)
        if isinstance(pending, PendingEffectGroup):
            if (not isinstance(resolution, GroupEffectResolution)
                    or tuple(r.effect_id for r in resolution.members) != tuple(m.effect_id for m in pending.members)
                    or any(self.codec.fingerprint(m.prepared.material_result.material_state) != value.proposed_state_fingerprint
                           for m, value in zip(pending.members, resolution.members))):
                raise HostContractError("HOST_GROUP_RESOLUTION_MISMATCH")
            data["confirmed"].append(RecordedEffectGroup(pending.effect_id, self.codec.fingerprint(pending), resolution))
            receipt = GroupDriverResult(
                tuple(member.step_id for member in pending.members),
                tuple(RunActions.confirmed(value, member.step_id)
                      for member, value in zip(pending.members, resolution.members, strict=True)))
            return self.apply_receipt(data, pending, receipt)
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
        receipt = RunActions.confirmed(resolution, pending.step_id)
        return self.apply_receipt(data, pending, receipt)

    def resume_batch(self, checkpoint, confirmations):
        # A device batch has one durable commit. Keep intermediate language
        # states private so a mismatch cannot publish a partially applied batch.
        if not confirmations:
            return checkpoint
        data = self.decode_checkpoint(checkpoint)
        for expected, resolution in confirmations:
            if self.codec.fingerprint(data["pending"]) != self.codec.fingerprint(expected):
                raise HostContractError('BATCH_REPLAY_MISMATCH')
            self.confirm_action(data, resolution)
        return self.encode_checkpoint(data)

    def batch_applied(self, checkpoint, effect_ids):
        data = self.decode_checkpoint(checkpoint)
        recorded = tuple(record.effect_id for record in data['confirmed'])
        return bool(effect_ids) and recorded[-len(effect_ids):] == tuple(effect_ids)

    def get_progress_source(self, checkpoint):
        data = self.decode_checkpoint(checkpoint)
        return data["plan"], data["initial_state"].artifacts.get("program_statements", {})

    def get_report_inputs(self, checkpoint) -> tuple[HostedRunResult, PlanProgram, dict | None, dict | None]:
        """Read one revision. Keep checkpoint fields and runtime artifacts inside the adapter."""
        data = self.decode_checkpoint(checkpoint)
        workflow = WorkflowSimulationInteractor.build_report(
            data.get("workflow_simulation"), data["state"].artifacts.get("data_objects", {}))
        return self.build_result(data), data["plan"], data.get("preflight"), workflow

    def get_result(self, checkpoint):
        return self.build_result(self.decode_checkpoint(checkpoint))

    @staticmethod
    def build_result(data) -> HostedRunResult:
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
