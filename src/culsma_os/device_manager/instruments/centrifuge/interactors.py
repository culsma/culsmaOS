"""Prepare the centrifuge instrument independently through the driver contract."""
from dataclasses import replace
from .rounds import plan_spin_rounds
from .balance import estimate_spin_load
from ..execution import InstrumentExecutionPreparationInteractor
from ..interactors import ModuleProfileResolutionInteractor
from ..models import MethodResolutionRequest, ResolvedModuleMethod, ModuleProfileError


class CentrifugeProfileInteractor(ModuleProfileResolutionInteractor):
    def prepare_step_method(self, request: MethodResolutionRequest) -> ResolvedModuleMethod:
        if request.related_profiles:
            raise ModuleProfileError('CENTRIFUGE_RELATED_PROFILE_UNSUPPORTED')
        profile = self.selection.load_and_validate_profile_revision(request, 'centrifuge')
        result = self.methods.validate_and_select_step_method(request, profile, ())
        return self.selection.verify_selection_matches_request(request, profile, (), result)


class CentrifugeExecutionPreparationInteractor(InstrumentExecutionPreparationInteractor):
    capability = 'centrifuge'

    @staticmethod
    def plan_rounds(bound, layout, state, capability):
        plates = {b.labware for b in layout.bindings if b.reference in bound.targets}
        if len(plates) > 2:
            return plan_spin_rounds(bound, layout, state, capability)
        checks = estimate_spin_load(bound, layout, state, capability)
        if checks:
            return replace(bound, rotor_loading=checks[0]['rotor_loading']), checks
        return bound, ()

    def select_module(self, intent, layout, device, physical_positions):
        indexed = {b.reference: b for b in layout.bindings}
        if not intent.targets or any(t not in indexed for t in intent.targets):
            return super().select_module(intent, layout, device, physical_positions)
        plates = {indexed[t].labware for t in intent.targets}
        if len(plates) == 1:
            return super().select_module(intent, layout, device, physical_positions)
        if len(indexed) != len(layout.bindings):
            raise ValueError('PROCESSING_TARGET_UNBOUND')
        available = device.processing_modules(intent)
        modules = tuple(name for name, cap in available.items()
                        if cap.get('sample_bucket_count') == 2
                        and plates <= set(cap['labware']))
        if len(modules) != 1:
            raise ValueError('PROCESSING_CENTRIFUGE_PAIR_UNAVAILABLE')
        module = modules[0]
        capability = available[module]
        primary, *others = (plate for plate in capability['labware'] if plate in plates)
        if any(b.labware in others and b.reference not in intent.targets for b in layout.bindings):
            raise ValueError('PROCESSING_COLLATERAL_EXPOSURE')
        if self.placement is not None:
            for other in others:
                self.placement.require_module(other, module, physical_positions)
        return indexed, primary, module, capability

    def validate_intent(self, intent, capability):
        from math import isfinite
        if intent.requires_coast and capability.get('supports_coast') is not True:
            raise ValueError('PROCESSING_CENTRIFUGE_COAST_UNSUPPORTED: The selected centrifuge does not advertise a brake-off method.')
        super().validate_intent(intent, capability)
        if 'drive_ranges' not in capability:
            return
        ranges = capability['drive_ranges']
        limits = ranges.get(intent.drive_unit) if isinstance(ranges, dict) else None
        if limits is None:
            raise ValueError(f'PROCESSING_CENTRIFUGE_DRIVE_UNSUPPORTED: The configured module does not accept {intent.drive_unit}.')
        if (not isinstance(limits, (list, tuple)) or len(limits) != 2
                or any(type(value) not in (int, float) or not isfinite(value) for value in limits)
                or not 0 < limits[0] <= limits[1]):
            raise ValueError('PROCESSING_CENTRIFUGE_DRIVE_CAPABILITY_INVALID')
        if not limits[0] <= intent.drive_value <= limits[1]:
            raise ValueError(f'PROCESSING_CENTRIFUGE_DRIVE_UNSUPPORTED: Requested {intent.drive_value:g} {intent.drive_unit}; '
                             f'the configured module accepts {limits[0]:g}–{limits[1]:g} {intent.drive_unit}.')


class CentrifugeMethodBindingInteractor:
    def bind(self, intent, capability):
        from math import isfinite
        from culsma_os.device_manager.instruments.execution_models import CentrifugeIntent, CentrifugeSeparationIntent, ProcessingMethodProfile
        if isinstance(intent, CentrifugeIntent):
            return intent  # agit already contains its explicit language duration.
        if not isinstance(intent, CentrifugeSeparationIntent):
            raise ValueError("PROCESSING_METHOD_INTENT_UNSUPPORTED")
        if intent.duration_seconds is not None:
            if (type(intent.duration_seconds) not in (int, float)
                    or not isfinite(intent.duration_seconds) or intent.duration_seconds <= 0):
                raise ValueError("PROCESSING_DURATION_INVALID")
            return CentrifugeIntent(intent.step_id, intent.targets, intent.drive_value, intent.drive_unit,
                                    intent.duration_seconds, None, intent.program_kind, intent.environment_conditions, intent.requires_coast)
        profiles = capability.get("method_profiles", {})
        if not isinstance(profiles, dict):
            raise ValueError("PROCESSING_METHOD_PROFILE_INVALID")
        profile = profiles.get(intent.program_kind)
        if profile is None:
            raise ValueError("PROCESSING_METHOD_PROFILE_REQUIRED")
        if (not isinstance(profile, dict) or set(profile) != {"profile_id", "revision", "duration_seconds"}
                or any(not isinstance(profile.get(k), str) or not profile[k].strip()
                       for k in ("profile_id", "revision"))
                or type(profile["duration_seconds"]) not in {int, float}
                or not isfinite(profile["duration_seconds"]) or profile["duration_seconds"] <= 0):
            raise ValueError("PROCESSING_METHOD_PROFILE_INVALID")
        binding = ProcessingMethodProfile(profile["profile_id"], profile["revision"], float(profile["duration_seconds"]))
        return CentrifugeIntent(intent.step_id, intent.targets, intent.drive_value, intent.drive_unit,
                                binding.duration_seconds, binding, intent.program_kind, intent.environment_conditions, intent.requires_coast)
