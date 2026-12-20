"""Translate one language request into a pending OS action without dispatching it."""

from copy import deepcopy
from culsma.common.diagnostics import Diagnostic
from culsma.pipeline.plan_nodes import PlanStepTree
from culsma.driver.interface import (
    DriverCapabilities, DriverCapabilityResult,
)
from culsma_os.program_manager.interactors.workspace import WorkspaceCheckpointInteractor
from culsma_os.program_manager.interactors.workflow_simulation import WorkflowSimulationInteractor
from culsma_os.program_manager.models import (
    PreparedRuntimeStep,
    PendingEffect,
    HostContractError,
    PendingEffectGroup,
)


class ActionMapping:
    projection_only = False
    bootstrap_ops = frozenset(
        {"AllocContainer", "DefineContent", "LoadContent", "AnnotateContent"}
    )

    def __init__(self, data, codec):
        self.driver_capabilities = DriverCapabilities(
            projection_only=self.projection_only,
            supports_group_execution=WorkspaceCheckpointInteractor.groups_enabled(data),
        )
        self.data = data
        self.codec = codec
        self.pending = None
        self.last_effect_material = None
        self.in_place_outputs = {}

    def continue_after(self, pending):
        last = pending.members[-1] if isinstance(pending, PendingEffectGroup) else pending
        # A request stores locations before its action. Include that action's
        # outputs when rebuilding the next boundary, including the last group member.
        self.last_effect_material = deepcopy(last.prepared.material_result.material_state)
        self.in_place_outputs = dict(last.in_place_outputs or {})
        delta = last.prepared.material_result.delta
        if delta.get("op") == "sep" and delta.get("program_kind") == "magnetic_program":
            for slot, output in (delta.get("slots") or {}).items():
                self.in_place_outputs[output] = (last.physical_id(delta["source"]), last.step_id, slot)

    def check(self, step):
        route = WorkflowSimulationInteractor.routes(self.data).get(step.step_id)
        allowed = (step.op in self.bootstrap_ops or step.op in {"Mutation", "env_hold", "agit", "sep", "frac"}
                   or route is not None and route["operation"] == step.op)
        return DriverCapabilityResult(
            allowed, "HOST_SUPPORTED" if allowed else "HOST_OPERATION_UNSUPPORTED"
        )

    def prepare_effect(self, request):
        """Bind one language proposal to the preceding external material boundary."""
        if request.material_result is None or not request.material_result.ok:
            raise HostContractError("HOST_MATERIAL_PROPOSAL_INVALID")
        prepared = PreparedRuntimeStep(request.runtime_step, request.driver_step, request.material_result)
        before = request.before_material_state
        effect_id = f'{self.data["scope_id"]}:{request.runtime_step.step_id}'
        base = None
        if self.last_effect_material is not None and self.last_effect_material != before and self.codec is not None:
            base = self.codec.fingerprint(self.last_effect_material)
        pending = PendingEffect(effect_id, prepared, before, base, dict(self.in_place_outputs) or None)
        self.continue_after(pending)
        return pending

    def prepare_group_effect(self, request):
        members = tuple(self.prepare_effect(member) for member in request.members)
        if not members:
            raise HostContractError("HOST_GROUP_EMPTY")
        return PendingEffectGroup(f'{self.data["scope_id"]}:{request.step_id}', request.step_id, members, request.source_member_ids)

class ProgramAdmission:
    def __init__(self, processing_capabilities=None, preflight=None):
        self.processing_capabilities = processing_capabilities
        self.preflight = preflight

    def validate_plan(self, plan, routes=None):
        declarations = ActionMapping.bootstrap_ops | {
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
