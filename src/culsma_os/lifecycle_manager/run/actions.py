"""Turn a language handoff into an OS request, and evidence into a semantic receipt."""
from copy import deepcopy
from culsma.driver.interface import DriverError, DriverResult, ExecutionStatus, GroupDriverResult
from culsma_os.program_manager.interactors.actions import ActionMapping
from culsma_os.program_manager.interactors.workflow_simulation import WorkflowSimulationInteractor
from culsma_os.program_manager.models import EffectRejection, HostContractError, PendingEffectGroup


class RunActions(ActionMapping):
    def execute_prepared(self, request):
        step = request.driver_step
        simulated = WorkflowSimulationInteractor.execute_step(self.data, step)
        if simulated is not None:
            return simulated
        if step.op in self.bootstrap_ops:
            return DriverResult.from_status(ExecutionStatus.COMPLETED, "HOST_LANGUAGE_DECLARATION", {"internal": True})
        if step.op not in {"Mutation", "env_hold", "agit", "sep", "frac"}:
            raise HostContractError("HOST_OPERATION_UNSUPPORTED")
        pending = self.prepare_effect(request)
        self.pending = pending
        return DriverResult.from_status(ExecutionStatus.AWAITING_HOST, "HOST_PENDING")

    @staticmethod
    def confirmed(resolution, step_id):
        result = DriverResult.from_status(ExecutionStatus.COMPLETED, resolution.code, deepcopy(resolution.payload))
        if not result.for_step(step_id, projection_only=False).ok:
            raise HostContractError("HOST_REPLAY_EFFECT_MISMATCH")
        return result

    @staticmethod
    def rejected(rejection: EffectRejection, pending):
        result = DriverResult.from_status(
            ExecutionStatus.REJECTED, rejection.code,
            {"evidence_refs": [rejection.evidence_id], "attempt_id": rejection.attempt_id},
            error=DriverError(rejection.code, phase="dispatch"))
        if isinstance(pending, PendingEffectGroup):
            ids = tuple(member.step_id for member in pending.members)
            return GroupDriverResult(ids, (result,) * len(ids))
        return result

    def execute_group(self, request):
        pending = self.prepare_group_effect(request)
        self.pending = pending
        return GroupDriverResult(request.member_ids, (), handoff=DriverResult.from_status(
            ExecutionStatus.AWAITING_HOST, "HOST_PENDING"))
