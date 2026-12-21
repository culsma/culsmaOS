"""Prepare a pipetting profile selection; never dispatch a transfer."""
from culsma_os.device_manager.models import LimitationStatus, TransferConstraintError, TransferLimitation
from culsma_os.resource_manager.models import ConsumableContract
from ..interactors import ModuleProfileResolutionInteractor
from ..models import MethodResolutionRequest, ResolvedModuleMethod, ModuleProfileError


class PipettingProfileInteractor(ModuleProfileResolutionInteractor):
    def prepare_step_method(self, request: MethodResolutionRequest) -> ResolvedModuleMethod:
        """Prepare pipetting from an exact saved profile revision; do not execute devices."""
        if request.related_profiles:
            raise ModuleProfileError('PIPETTING_RELATED_PROFILE_UNSUPPORTED')
        profile = self.selection.load_and_validate_profile_revision(request, 'pipetting')
        result = self.methods.validate_and_select_step_method(request, profile, ())
        return self.selection.verify_selection_matches_request(request, profile, (), result)


class PipettingCapabilityInteractor:
    def require_supported(self, requirements, device):
        missing = dict.fromkeys(r for r in requirements if r not in device.transfer_requirements)
        if missing:
            known = {item.requirement: item for item in getattr(device, 'transfer_limitations', ())}
            raise TransferConstraintError(tuple(
                known.get(name) or TransferLimitation(name, LimitationStatus.UNDECLARED,
                    'The driver does not declare support for this requirement in the current configuration.')
                for name in missing))

    def validate_intent(self, intent, device):
        device.require_transfer()
        self.require_supported(intent.requirements, device)
        from ..execution import InstrumentExecutionPreparationInteractor
        InstrumentExecutionPreparationInteractor.require_environment_conditions(
            intent.environment_conditions, device.transfer_environment_conditions, 'TRANSFER')
        kind = getattr(intent, 'selection_kind', None)
        if kind is not None and kind not in device.transfer_selection_capabilities:
            raise ValueError('DRIVER_TRANSFER_SELECTION_UNSUPPORTED')


class PipettingExecutionPreparationInteractor(PipettingCapabilityInteractor):
    def __init__(self, gateway):
        self.gateway = gateway

    def prepare_context(self, run_id, layout, device, expectations=()):
        from culsma_os.driver_framework.models import PlanContext
        resources = tuple(sorted((
            *device.shared_resources,
            *(f'{device.mode}:{device.device_id}:{b.labware}:{b.well}' for b in layout.bindings),
        )))
        return PlanContext(run_id, device.device_id, device.mode, device.configuration_revision,
                           layout.revision, device.calibration_revision, resources, tuple(expectations))

    def prepare_execution(self, effect_id, intent, context, bindings, completion_unit='operation'):
        return self.gateway.prepare(effect_id, intent, context, bindings, completion_unit=completion_unit)

    def prepare_group(self, effect_id, step_id, member_ids, intents, context, bindings, *, memberwise=False):
        from .models import TransferGroupIntent
        from culsma_os.driver_framework.models import PreparedTransferGroup
        if not intents or len(intents) != len(member_ids):
            raise ValueError('TRANSFER_GROUP_EMPTY')
        if not memberwise and getattr(self.gateway, 'supports_collective_execution', False):
            return self.gateway.prepare_collective_group(effect_id, step_id, member_ids, intents, context, bindings)
        plans = tuple(self.prepare_execution(identity, intent, context, bindings, completion_unit='member')
                      for identity, intent in zip(member_ids, intents))
        requirements = {}
        for plan in plans:
            if 'resource_requirements' not in plan.description and 'consumables' not in plan.description:
                raise ValueError('TRANSFER_GROUP_RESOURCE_REQUIREMENTS_INVALID')
            try:
                items = ConsumableContract.from_plan(plan)
            except ValueError as error:
                raise ValueError('TRANSFER_GROUP_RESOURCE_REQUIREMENTS_INVALID') from error
            for item in items:
                requirements[item.resource_id] = requirements.get(item.resource_id, 0) + item.quantity
        return PreparedTransferGroup(effect_id, TransferGroupIntent(step_id, tuple(p.intent for p in plans)),
            context, plans, {'resource_requirements': requirements, 'member_effect_ids': [p.effect_id for p in plans]})
